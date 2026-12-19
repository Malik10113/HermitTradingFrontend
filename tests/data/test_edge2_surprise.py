"""edge2 surprise tests (atom-owned; extend, do not delete the import smoke test)."""

import math

import numpy as np
import polars as pl
import pytest

from backend.data.challenge.edge2 import common as C
from backend.data.challenge.edge2 import contracts as K
from backend.data.challenge.edge2 import surprise
from backend.data.challenge.edge2.contracts import Inputs


def test_surprise_imports():
    assert surprise.__doc__


def _ev(match, minute, kind, is_home=None):
    return {"match_key": match, "event_ts_s": 0, "minute": float(minute), "kind": kind,
            "is_home": is_home, "home_score": None, "away_score": None}


def _events(rows):
    return pl.DataFrame(rows, schema=K.EVENT_SCHEMA)


def _snap(match, leg, token, minute, price, outcome=None):
    return {"match_key": match, "condition_id": f"c-{match}-{leg}-{token}", "token": token, "leg": leg,
            "month": "2025-01", "minute": float(minute), "price": float(price),
            "outcome": outcome, "home_score": None, "away_score": None}


def _snaps(rows):
    return pl.DataFrame(rows, schema=K.SNAPSHOT_SCHEMA)


def _entry(match, leg, token, minute, price, phase="in_play"):
    return {"match_key": match, "condition_id": f"c-{match}-{leg}-{token}", "token": token, "leg": leg,
            "league": "L", "ts": None, "month": "2025-01", "phase": phase, "minute": float(minute),
            "price": float(price), "outcome": None, "fee": 0.05 * price * (1 - price),
            "kickoff_price": None, "ref_price_2": None, "ref_price_5": None, "ref_price_10": None,
            "home_score": None, "away_score": None, "price_band": None, "timing": None}


def _entries(rows):
    return pl.DataFrame(rows, schema=K.ENTRY_SCHEMA)


def _inputs(events_rows, snap_rows, entry_rows=()):
    return Inputs(entries=_entries(list(entry_rows)), tokens=pl.DataFrame(schema=K.TOKEN_SCHEMA),
                  snapshots=_snaps(snap_rows), events=_events(events_rows))


def _simulate(n_goals=600, seed=7, alpha=0.3, beta=-0.5):
    """Goals at uniform minutes; pre-goal YES prices for both legs; scorer's YES obs every minute for 30
    minutes; outcomes drawn from logit(Y) = logit(p) + alpha_b + beta_b * s with the true parameters."""
    rng = np.random.default_rng(seed)
    ev, snap = [], []
    for i in range(n_goals):
        m = f"m{i}"
        g_min = float(rng.uniform(10.0, 60.0))
        is_home = bool(rng.random() < 0.5)
        p_home, p_away = (float(x) for x in rng.uniform(0.15, 0.85, size=2))
        s = (p_away - p_home) if is_home else (p_home - p_away)
        leg = "home" if is_home else "away"
        ev.append(_ev(m, g_min, "goal", is_home))
        snap.append(_snap(m, "home", "YES", g_min - 1.0, p_home))
        snap.append(_snap(m, "away", "YES", g_min - 1.0, p_away))
        q = float(rng.uniform(0.2, 0.8))
        for k in range(1, 31):
            tau = float(k)
            b = 0 if tau <= 5 else (1 if tau <= 15 else 2)
            a_b, b_b = alpha, beta
            lin = math.log(q / (1 - q)) + a_b + b_b * s
            y = float(rng.random() < 1.0 / (1.0 + math.exp(-lin)))
            snap.append(_snap(m, leg, "YES", g_min + tau, q, y))
    return _inputs(ev, snap)


def test_fit_recovers_known_parameters_within_three_se():
    state = surprise._fit(_simulate(), {})
    assert len(state["buckets"]) == 3
    for rec in state["buckets"]:
        assert rec["usable"], rec
        se_a, se_b = math.sqrt(rec["V"][0, 0]), math.sqrt(rec["V"][1, 1])
        assert abs(rec["alpha"] - 0.3) < 3 * se_a, rec
        assert abs(rec["beta"] - (-0.5)) < 3 * se_b, rec


def test_surprise_sign_favourite_scoring_is_negative():
    events = _events([_ev("a", 20, "goal", True)])
    snaps = _snaps([_snap("a", "home", "YES", 19.0, 0.70), _snap("a", "away", "YES", 19.0, 0.30)])
    g = surprise._goal_table(events, snaps)
    assert g["qualifying"].to_list() == [True]
    assert math.isclose(g["s"][0], -0.4)  # home (favourite, p=0.70) scores: P(away) - P(home)
    away_scores = _events([_ev("a", 20, "goal", False)])
    g2 = surprise._goal_table(away_scores, snaps)
    assert math.isclose(g2["s"][0], 0.4)  # away (p=0.30) scores: P(home) - P(away) > 0


def test_next_goal_cuts_off_post_goal_observations():
    events = _events([_ev("a", 10, "goal", True), _ev("a", 15, "goal", False)])
    snaps = _snaps([
        _snap("a", "home", "YES", 9.0, 0.5), _snap("a", "away", "YES", 9.0, 0.5),
        _snap("a", "home", "YES", 14.0, 0.5), _snap("a", "away", "YES", 14.0, 0.5),
        *[_snap("a", "home", "YES", m, 0.5, 1.0) for m in (11.0, 12.0, 13.0, 14.0, 16.0, 20.0, 25.0)],
    ])
    g = surprise._goal_table(events, snaps)
    assert g["next_minute"].to_list() == [15.0, None]
    obs = surprise._observations(g, snaps)
    home_goal = int(g.filter(pl.col("is_home"))["gid"][0])
    mins = sorted(obs.filter(pl.col("gid") == home_goal)["snap_minute"].to_list())
    assert mins == [11.0, 12.0, 13.0, 14.0]  # 16+ is after the next goal at 15


def test_missing_pre_goal_price_skips_goal():
    events = _events([_ev("a", 20, "goal", True)])
    # home price present; away only outside the [m - 3, m) window (15 < 17)
    snaps = _snaps([_snap("a", "home", "YES", 19.0, 0.6), _snap("a", "away", "YES", 15.0, 0.3),
                    _snap("a", "home", "YES", 21.0, 0.6, 1.0)])
    g = surprise._goal_table(events, snaps)
    assert g["qualifying"].to_list() == [False]
    assert g["s"][0] is None
    assert surprise._observations(g, snaps).height == 0
    state = surprise._fit(_inputs([_ev("a", 20, "goal", True)], [*snaps.to_dicts()]), {})
    assert all(rec["n_goals"] == 0 and not rec["usable"] for rec in state["buckets"])


def _flat_state(alpha=0.0, beta=0.0):
    return {"buckets": [{"label": lab, "n_goals": 30, "n_obs": 1, "usable": True, "alpha": alpha,
                         "beta": beta, "V": np.zeros((2, 2))} for lab in surprise.BUCKET_LABELS]}


def test_no_token_edge_uses_one_minus_price_for_probability():
    events = _events([_ev("a", 20, "goal", True)])
    snaps = _snaps([_snap("a", "home", "YES", 19.0, 0.6), _snap("a", "away", "YES", 19.0, 0.3)])
    entries = _entries([_entry("a", "home", "NO", 25.0, 0.4), _entry("a", "home", "YES", 25.0, 0.4)])
    test = Inputs(entries=entries, tokens=pl.DataFrame(schema=K.TOKEN_SCHEMA), snapshots=snaps,
                  events=events)
    # alpha = 0.5, beta = 0: NO at 0.40 means p_yes = 0.60; YES at 0.40 means p_yes = 0.40
    state = _flat_state(alpha=0.5, beta=0.0)
    scored = surprise._score_entries(state, test).sort("token")
    assert scored["token"].to_list() == ["NO", "YES"]
    q_no_from_yes = 1.0 - C.expit(C.logit(np.array([0.6])) + 0.5)[0]
    q_yes_from_yes = C.expit(C.logit(np.array([0.4])) + 0.5)[0]
    fee = 0.05 * 0.4 * 0.6
    assert math.isclose(scored["model_edge"][0], q_no_from_yes - 0.4 - fee, abs_tol=1e-9)
    assert math.isclose(scored["model_edge"][1], q_yes_from_yes - 0.4 - fee, abs_tol=1e-9)


def test_entries_after_next_goal_or_on_other_leg_are_excluded():
    events = _events([_ev("a", 20, "goal", True), _ev("a", 25, "goal", False)])
    snaps = _snaps([
        _snap("a", "home", "YES", 19.0, 0.6), _snap("a", "away", "YES", 19.0, 0.3),
        _snap("a", "home", "YES", 24.0, 0.6), _snap("a", "away", "YES", 24.0, 0.3),
    ])
    entries = _entries([
        _entry("a", "home", "YES", 22.0, 0.5),  # after home goal, before away goal: kept
        _entry("a", "home", "YES", 27.0, 0.5),  # last goal is the away goal: excluded
        _entry("a", "away", "YES", 22.0, 0.5),  # last goal scored by home: leg mismatch, excluded
        _entry("a", "home", "YES", 22.0, 0.5, phase="pre_match"),  # not in-play
    ])
    test = Inputs(entries=entries, tokens=pl.DataFrame(schema=K.TOKEN_SCHEMA), snapshots=snaps,
                  events=events)
    scored = surprise._score_entries(_flat_state(), test)
    assert scored.height == 1
    assert scored["minute"][0] == 22.0 and scored["leg"][0] == "home"


def test_estimate_returns_estimate_schema_rows():
    sim = _simulate(n_goals=200, seed=3)
    state = surprise._fit(sim, {})
    events = sim.events
    goals = events.filter(pl.col("kind") == "goal").head(5)
    entries = _entries([
        _entry(r["match_key"], "home" if r["is_home"] else "away", "YES", r["minute"] + 5.0, 0.5)
        for r in goals.to_dicts()
    ])
    test = Inputs(entries=entries, tokens=pl.DataFrame(schema=K.TOKEN_SCHEMA), snapshots=sim.snapshots,
                  events=events)
    out = surprise._estimate(state, test, {})
    assert out.height >= 2
    assert out.schema == pl.Schema(K.ESTIMATE_SCHEMA)
    assert out["method"].unique().to_list() == ["goal_surprise"]
    assert set(out["estimand"].unique().to_list()) == {"surprise_predicted", "surprise_selected_realised"}
    assert out["clv"].null_count() == out.height
    # outcomes are None in these entries: no realised outcome, so the selected_realised rows are empty
    assert out.filter(pl.col("estimand") == "surprise_selected_realised")["n_entries"].sum() == 0


def test_own_goal_is_credited_to_the_benefiting_side_so_is_home_is_the_scorer_leg():
    # ASSUMPTION (documented, not checked): ESPN credits an own goal to the side that benefits, so
    # ``is_home`` is the scorer's leg for own goals too. An away player's own goal is a home goal.
    events = _events([_ev("a", 20, "goal", True)])
    snaps = _snaps([_snap("a", "home", "YES", 19.0, 0.4), _snap("a", "away", "YES", 19.0, 0.5)])
    g = surprise._goal_table(events, snaps)
    assert g["scorer_leg"].to_list() == ["home"]
    assert g["qualifying"].to_list() == [True]
    assert math.isclose(g["s"][0], 0.5 - 0.4)  # home benefits: P(away) - P(home)


def _outcome_fixture(outcomes):
    """Four matches, each with a home goal at minute 20; in-play home entries at minute 22, price 0.30:
    three YES tokens and one NO token. ``outcomes`` is the realised outcome per entry."""
    ev, snap = [], []
    for i in range(4):
        m = f"o{i}"
        ev.append(_ev(m, 20, "goal", True))
        snap.append(_snap(m, "home", "YES", 19.0, 0.6))
        snap.append(_snap(m, "away", "YES", 19.0, 0.3))
    rows = []
    for i, (token, y) in enumerate(zip(["YES", "YES", "YES", "NO"], outcomes)):
        rows.append({**_entry(f"o{i}", "home", token, 22.0, 0.3), "outcome": y})
    return Inputs(entries=_entries(rows), tokens=pl.DataFrame(schema=K.TOKEN_SCHEMA),
                  snapshots=_snaps(snap), events=_events(ev))


def _hand_e_hat(token, price, alpha):
    """Model edge for a token at ``price`` under logit(q_yes) = logit(p_yes) + alpha (beta = 0)."""
    fee = 0.05 * price * (1 - price)
    p_yes = price if token == "YES" else 1.0 - price
    q_yes = 1.0 / (1.0 + math.exp(-(math.log(p_yes / (1 - p_yes)) + alpha)))
    q_side = q_yes if token == "YES" else 1.0 - q_yes
    return q_side - price - fee


def _row(out, estimand):
    rows = out.filter(pl.col("estimand") == estimand).to_dicts()
    assert len(rows) == 1, out
    return rows[0]


def test_predicted_row_ignores_outcomes_and_selected_realised_uses_them():
    state = _flat_state(alpha=1.0)
    a = surprise._estimate(state, _outcome_fixture([1.0, 0.0, 1.0, 1.0]), {})
    b = surprise._estimate(state, _outcome_fixture([0.0, 1.0, 0.0, 0.0]), {})
    pa, pb = _row(a, "surprise_predicted"), _row(b, "surprise_predicted")
    assert pa["edge"] == pb["edge"] and pa["se"] == pb["se"] and pa["n_entries"] == pb["n_entries"] == 4
    ra, rb = _row(a, "surprise_selected_realised"), _row(b, "surprise_selected_realised")
    assert ra["edge"] != rb["edge"]
    assert ra["calib"] == rb["calib"]  # calib is the mean e_hat over the selected entries: outcome-free


def test_predicted_row_is_the_mean_model_edge_with_sampling_se():
    state = _flat_state(alpha=1.0)
    out = surprise._estimate(state, _outcome_fixture([1.0, 0.0, 0.0, 1.0]), {})
    e = np.array([_hand_e_hat("YES", 0.3, 1.0)] * 3 + [_hand_e_hat("NO", 0.3, 1.0)])
    p = _row(out, "surprise_predicted")
    assert p["edge"] == pytest.approx(e.mean(), abs=1e-9)
    assert p["se"] == pytest.approx(e.std(ddof=1) / 2.0, abs=1e-9)  # V = 0 in the flat state
    assert p["n_entries"] == 4 and p["n_matches"] == 4 and p["clv"] is None
    assert "not an outcome test" in p["note"]


def test_selected_realised_excludes_nonpositive_model_edge_and_uses_realised_outcome():
    state = _flat_state(alpha=1.0)
    # the NO entry (e_hat < 0) has outcome 1.0: if it were included it would lift the mean
    out = surprise._estimate(state, _outcome_fixture([1.0, 0.0, 0.0, 1.0]), {})
    r = _row(out, "surprise_selected_realised")
    fee = 0.05 * 0.3 * 0.7
    realised = np.array([1.0 - 0.3 - fee, 0.0 - 0.3 - fee, 0.0 - 0.3 - fee])
    assert r["n_entries"] == 3 and r["n_matches"] == 3
    assert r["edge"] == pytest.approx(realised.mean(), abs=1e-9)
    assert r["se"] == pytest.approx(realised.std(ddof=1) / math.sqrt(3), abs=1e-9)
    assert r["calib"] == pytest.approx(_hand_e_hat("YES", 0.3, 1.0), abs=1e-9)
    assert r["clv"] is None


def test_selected_realised_keeps_only_positive_model_edge_under_negative_alpha():
    state = _flat_state(alpha=-1.0)
    # under alpha = -1 the three YES entries at 0.30 have e_hat < 0 and the NO entry (p_yes = 0.70) has
    # e_hat > 0. Only the NO entry is selected, so its realised outcome (0.0) is the whole estimate.
    out = surprise._estimate(state, _outcome_fixture([1.0, 1.0, 1.0, 0.0]), {})
    r = _row(out, "surprise_selected_realised")
    fee = 0.05 * 0.3 * 0.7
    assert _hand_e_hat("YES", 0.3, -1.0) < 0 < _hand_e_hat("NO", 0.3, -1.0)
    assert r["n_entries"] == 1 and r["n_matches"] == 1
    assert r["edge"] == pytest.approx(0.0 - 0.3 - fee, abs=1e-9)
    assert r["calib"] == pytest.approx(_hand_e_hat("NO", 0.3, -1.0), abs=1e-9)


def test_predicted_rows_carry_no_p_value():
    import inspect
    from backend.data.challenge.edge2 import surprise
    src = inspect.getsource(surprise._estimate)
    assert '"estimand": ESTIMAND_PREDICTED' in src and '"p_value": None' in src
