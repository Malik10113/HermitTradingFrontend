"""Phase B event table (events.py): taker BUYs, skill join, phase, goal state, placebos.

Synthetic inline frames only: no network, no sibling repo, no var/.  The goal state is the
real ``match_events.events_state_asof`` on a synthetic ESPN frame (not mocked).
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone

import polars as pl
import pytest

from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import events as E

MONTH = "2026-02"
M1 = "epl-ars-che-2026-02-07"
M2 = "lal-bar-rma-2026-02-20"
K = int(datetime(2026, 2, 7, 15, tzinfo=timezone.utc).timestamp())   # M1 kickoff
END = K + 6300                                                           # M1 end of regular time
M2_TS = int(datetime(2026, 2, 20, 12, tzinfo=timezone.utc).timestamp())  # M2 has no lifecycle row
MARCH_TS = int(datetime(2026, 3, 2, 12, tzinfo=timezone.utc).timestamp())


def _month_of(ts: int) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m")


def _spine_row(wallet, role, side, cid, sym, match, leg, league, ts, log, price, usd) -> dict:
    return {
        "wallet": wallet, "role": role, "side": side, "condition_id": cid, "token_symbol": sym,
        "token_key": f"{cid}:{sym}", "match_key": match, "leg": leg, "league": league,
        "ts_s": ts, "log_index": log, "tx_fingerprint": 1000 + log, "price": price,
        "shares": usd / price, "usd": usd, "y": None, "month": _month_of(ts),
    }


def _spine(rows: list[dict]) -> pl.DataFrame:
    return C.conform(pl.DataFrame(rows, schema=C.SPINE_SCHEMA), C.SPINE_SCHEMA)


def _taker(wallet, cid, sym, match, leg, league, ts, log, price, usd, side="BUY") -> dict:
    return _spine_row(wallet, "taker", side, cid, sym, match, leg, league, ts, log, price, usd)


def _skill_row(wallet, p, *, month=MONTH) -> dict:
    return {
        "month": month, "wallet": wallet, "n_lots": 40, "n_matches": 12,
        "own_edge_mean": 0.05, "own_edge_se": 0.02, "own_edge_shrunk": 0.04, "p_skilled": p,
        "maker_share": 0.0, "wash_share": 0.0,
    }


def _world():
    """Two matches (M1 observed, M2 without lifecycle), a goal, and the rows the tests rely on."""

    rows = [
        _taker("w_skill", "c_home", "YES", M1, "home", "epl", K - 600, 0, 0.40, 4.0),     # skilled, pre
        _taker("w_weak", "c_home", "YES", M1, "home", "epl", K - 600, 1, 0.42, 9.0),      # p 0.2, pre
        _taker("w_skill", "c_home", "YES", M1, "home", "epl", K + 1500, 2, 0.70, 20.0),   # home goal 1 down
        _taker("w_absent", "c_away", "YES", M1, "away", "epl", K + 100, 3, 0.30, 3.0),    # no skill row
        _taker("w_skill", "c_home", "YES", M1, "home", "epl", K - 300, 4, 0.41, 2.0, side="SELL"),
        _spine_row("w_maker", "maker", "BUY", "c_home", "YES", M1, "home", "epl", K - 200, 5, 0.40, 3.0),
        _taker("w_edge", "c_home", "YES", M1, "home", "epl", K - 500, 6, 0.40, 6.0),      # p == floor
        _taker("w_skill", "c2_home", "YES", M2, "home", "lal", M2_TS, 7, 0.10, 1.0),      # unknown phase
        _taker("w_skill", "c_away", "YES", M1, "away", "epl", K + 1500, 8, 0.30, 5.0),    # away YES
        _taker("w_weak", "c_home", "NO", M1, "home", "epl", K + 1500, 9, 0.55, 7.0),      # home NO
        _taker("w_skill", "c_home", "YES", M1, "home", "epl", MARCH_TS, 10, 0.40, 1.0),   # other month
    ]
    spine = _spine(rows)
    tokens = C.conform(
        pl.DataFrame(
            [
                {"token_key": "c_home:YES", "condition_id": "c_home", "token_symbol": "YES", "match_key": M1,
                 "leg": "home", "league": "epl", "y": 1.0, "resolved": True, "resolved_ts_s": END + 3600},
                {"token_key": "c_home:NO", "condition_id": "c_home", "token_symbol": "NO", "match_key": M1,
                 "leg": "home", "league": "epl", "y": 0.0, "resolved": True, "resolved_ts_s": END + 3600},
                {"token_key": "c_away:YES", "condition_id": "c_away", "token_symbol": "YES", "match_key": M1,
                 "leg": "away", "league": "epl", "y": 0.0, "resolved": True, "resolved_ts_s": END + 3600},
                {"token_key": "c2_home:YES", "condition_id": "c2_home", "token_symbol": "YES", "match_key": M2,
                 "leg": "home", "league": "lal", "y": None, "resolved": False, "resolved_ts_s": None},
            ],
            schema=C.TOKENS_SCHEMA,
        ),
        C.TOKENS_SCHEMA,
    )
    matches = C.conform(
        pl.DataFrame(
            [{"match_key": M1, "league": "epl", "kickoff_s": K, "end_s": END,
              "lifecycle_status": "observed", "month": MONTH}],
            schema=C.MATCHES_SCHEMA,
        ),
        C.MATCHES_SCHEMA,
    )
    skill = C.conform(
        pl.DataFrame(
            [
                _skill_row("w_skill", 0.9),
                _skill_row("w_weak", 0.2),
                _skill_row("w_edge", 0.5),
                _skill_row("w_absent", 0.99, month="2026-01"),   # other month: must be ignored
            ],
            schema=C.SKILL_V2_SCHEMA,
        ),
        C.SKILL_V2_SCHEMA,
    )
    match_events = C.conform(
        pl.DataFrame(
            [{"match_key": M1, "event_ts_s": K + 1200, "visible_ts_s": K + 1200, "kind": "goal",
              "is_home": True, "home_score": 1, "away_score": 0}],
            schema=C.MATCH_EVENTS_SCHEMA,
        ),
        C.MATCH_EVENTS_SCHEMA,
    )
    covered = pl.DataFrame({"match_key": [M1]})
    return dict(spine=spine, tokens=tokens, matches=matches, skill=skill,
                match_events=match_events, covered=covered)


def _build(world=None, **overrides) -> pl.DataFrame:
    w = dict(_world() if world is None else world)
    w.update(overrides)
    skill = w.pop("skill")
    return E.build_events_month(MONTH, skill, **w)


def _event_id(wallet: str, token_key: str, ts: int, log: int) -> str:
    return hashlib.sha256(f"{wallet}|{token_key}|{ts}|{log}".encode()).hexdigest()[:16]


def _row(out: pl.DataFrame, wallet: str, token_key: str, ts: int, log: int) -> dict:
    hit = out.filter(pl.col("event_id") == _event_id(wallet, token_key, ts, log))
    assert hit.height == 1, f"expected one event for {wallet} {token_key} {ts}"
    return hit.row(0, named=True)


# ---------------------------------------------------------------------------
# build_events_month
# ---------------------------------------------------------------------------


def test_schema_and_only_taker_buys_of_the_month():
    out = _build()
    C.check_schema(out, C.SKILL_EVENT_SCHEMA)
    # 8 Feb taker BUYs: SELL, maker row and the March row are excluded.
    assert out.height == 8
    assert set(out["month"].to_list()) == {MONTH}
    assert "w_maker" not in out["wallet"].to_list()
    assert out.filter(pl.col("t0_s") == K - 300).height == 0  # the SELL
    assert out.filter(pl.col("t0_s") == MARCH_TS).height == 0
    assert out["is_placebo"].to_list() == [False] * 8


def test_skill_join_floor_and_absent_wallet():
    out = _build()
    skilled = _row(out, "w_skill", "c_home:YES", K - 600, 0)
    assert skilled["p_skilled"] == pytest.approx(0.9)
    assert skilled["own_edge_shrunk"] == pytest.approx(0.04)
    assert skilled["is_skilled"] is True

    weak = _row(out, "w_weak", "c_home:YES", K - 600, 1)
    assert weak["p_skilled"] == pytest.approx(0.2)
    assert weak["is_skilled"] is False

    # p_skilled exactly at the floor is skilled (>= floor)
    edge = _row(out, "w_edge", "c_home:YES", K - 500, 6)
    assert edge["p_skilled"] == pytest.approx(0.5)
    assert edge["is_skilled"] is True

    # absent from skill_v2 for this month (the 2026-01 row does not count): null, not skilled
    absent = _row(out, "w_absent", "c_away:YES", K + 100, 3)
    assert absent["p_skilled"] is None
    assert absent["own_edge_shrunk"] is None
    assert absent["is_skilled"] is False


def test_floor_argument_moves_the_cut():
    out = _build(floor=0.95)
    assert _row(out, "w_skill", "c_home:YES", K - 600, 0)["is_skilled"] is False
    assert _row(out, "w_absent", "c_away:YES", K + 100, 3)["is_skilled"] is False


def test_duplicate_skill_wallet_in_month_is_rejected():
    w = _world()
    dup = pl.concat([w["skill"], w["skill"].filter(pl.col("wallet") == "w_skill")])
    with pytest.raises(ValueError, match="duplicate wallets"):
        E.build_events_month(MONTH, dup, **{k: v for k, v in w.items() if k != "skill"})


def test_phase_and_secs_to_kickoff_from_observed_lifecycle():
    out = _build()
    pre = _row(out, "w_skill", "c_home:YES", K - 600, 0)
    assert pre["phase"] == "pre_match"
    assert pre["secs_to_kickoff"] == 600

    in_play = _row(out, "w_skill", "c_home:YES", K + 1500, 2)
    assert in_play["phase"] == "in_play"
    assert in_play["secs_to_kickoff"] == -1500

    assert _row(out, "w_absent", "c_away:YES", K + 100, 3)["phase"] == "in_play"


def test_null_kickoff_gives_unknown_phase_and_null_secs():
    # M2 has no lifecycle row: kickoff null -> phase unknown, secs_to_kickoff null, not 0.
    out = _build()
    unknown = _row(out, "w_skill", "c2_home:YES", M2_TS, 7)
    assert unknown["phase"] == "unknown"
    assert unknown["secs_to_kickoff"] is None
    assert unknown["goal_diff"] is None
    assert unknown["y"] is None


def test_post_match_phase_after_observed_end():
    w = _world()
    late = _taker("w_skill", "c_home", "YES", M1, "home", "epl", END + 60, 20, 0.80, 2.0)
    spine = pl.concat([w["spine"], _spine([late])])
    out = _build(w, spine=spine)
    row = _row(out, "w_skill", "c_home:YES", END + 60, 20)
    assert row["phase"] == "post_match"
    assert row["secs_to_kickoff"] == -(END + 60 - K)


def test_goal_diff_is_from_the_token_side():
    out = _build()
    assert _row(out, "w_skill", "c_home:YES", K + 1500, 2)["goal_diff"] == 1      # home YES, home 1-0
    assert _row(out, "w_weak", "c_home:NO", K + 1500, 9)["goal_diff"] == -1       # home NO
    assert _row(out, "w_skill", "c_away:YES", K + 1500, 8)["goal_diff"] == -1     # away YES
    # before the goal is visible: covered match, score 0-0 -> 0 (not null)
    assert _row(out, "w_absent", "c_away:YES", K + 100, 3)["goal_diff"] == 0
    # match without ESPN coverage -> null
    assert _row(out, "w_skill", "c2_home:YES", M2_TS, 7)["goal_diff"] is None


def test_y_comes_from_tokens_and_null_when_unresolved():
    out = _build()
    assert _row(out, "w_skill", "c_home:YES", K - 600, 0)["y"] == 1.0
    assert _row(out, "w_absent", "c_away:YES", K + 100, 3)["y"] == 0.0
    assert _row(out, "w_skill", "c2_home:YES", M2_TS, 7)["y"] is None


def test_event_id_is_deterministic_and_matches_the_contract_hash():
    a = _build()
    b = _build()
    assert a.equals(b)
    ids = a["event_id"].to_list()
    assert len(set(ids)) == len(ids)
    assert all(len(i) == 16 and int(i, 16) >= 0 for i in ids)
    assert _event_id("w_skill", "c_home:YES", K - 600, 0) == a.filter(pl.col("t0_s") == K - 600).filter(
        pl.col("wallet") == "w_skill"
    )["event_id"].item()


def test_entry_price_size_and_price_band_labels():
    out = _build()
    row = _row(out, "w_weak", "c_home:YES", K - 600, 1)
    assert row["entry_price"] == pytest.approx(0.42)
    assert row["size_usd"] == pytest.approx(9.0)
    assert row["price_band"] == "40c-45c"
    assert _row(out, "w_skill", "c_home:YES", K + 1500, 2)["price_band"] == "70c-75c"


def test_price_band_label_edges():
    frame = pl.DataFrame({"p": [0.0, 0.10, 0.15, 0.95, 1.0, None]}, schema={"p": pl.Float64})
    labels = frame.select(E._price_band_label(pl.col("p"))).to_series().to_list()
    assert labels == ["00c-05c", "10c-15c", "15c-20c", "95c-100c", "95c-100c", None]


def test_empty_month_returns_empty_schema_frame():
    out = _build(
        spine=C.empty_frame(C.SPINE_SCHEMA),
        tokens=C.empty_frame(C.TOKENS_SCHEMA),
        matches=C.empty_frame(C.MATCHES_SCHEMA),
    )
    C.check_schema(out, C.SKILL_EVENT_SCHEMA)
    assert out.height == 0


def test_invalid_month_is_rejected():
    w = _world()
    with pytest.raises(ValueError, match="YYYY-MM"):
        E.build_events_month("2026-13", w["skill"], **{k: v for k, v in w.items() if k != "skill"})


# ---------------------------------------------------------------------------
# match_placebos
# ---------------------------------------------------------------------------


def _event(eid, *, skilled, phase, band, size, month=MONTH) -> dict:
    return {
        "event_id": eid, "month": month, "wallet": f"w_{eid}", "token_key": f"c:{eid}:YES",
        "match_key": M1, "league": "epl", "t0_s": K - 600, "entry_price": 0.42, "size_usd": size,
        "p_skilled": 0.9 if skilled else 0.1, "own_edge_shrunk": 0.04, "is_skilled": skilled,
        "is_placebo": False, "phase": phase, "secs_to_kickoff": 600, "goal_diff": 0,
        "price_band": band, "y": 1.0,
    }


def _placebo_world() -> pl.DataFrame:
    rows = [
        # stratum (pre, 40c-45c, small): 2 skilled, 3 candidates -> 2 placebos
        _event("sA1", skilled=True, phase="pre_match", band="40c-45c", size=1.0),
        _event("sA2", skilled=True, phase="pre_match", band="40c-45c", size=1.0),
        _event("cA1", skilled=False, phase="pre_match", band="40c-45c", size=1.0),
        _event("cA2", skilled=False, phase="pre_match", band="40c-45c", size=1.0),
        _event("cA3", skilled=False, phase="pre_match", band="40c-45c", size=1.0),
        # stratum (pre, 40c-45c, large): 1 skilled, 1 candidate -> that candidate
        _event("sB1", skilled=True, phase="pre_match", band="40c-45c", size=50.0),
        _event("cB1", skilled=False, phase="pre_match", band="40c-45c", size=50.0),
        # stratum (in_play, 40c-45c, small): 1 skilled, 1 candidate
        _event("sC1", skilled=True, phase="in_play", band="40c-45c", size=1.0),
        _event("cC1", skilled=False, phase="in_play", band="40c-45c", size=1.0),
        # no skilled event in this stratum -> never a placebo
        _event("cD1", skilled=False, phase="pre_match", band="70c-75c", size=1.0),
        # skilled with no candidate in its stratum -> stays unmatched
        _event("sD1", skilled=True, phase="pre_match", band="90c-95c", size=1.0),
        # null phase is never matched
        _event("cE1", skilled=False, phase=None, band="40c-45c", size=1.0),
    ]
    return C.conform(pl.DataFrame(rows, schema=C.SKILL_EVENT_SCHEMA), C.SKILL_EVENT_SCHEMA)


def test_placebos_match_on_phase_band_quartile_and_never_skilled():
    events = _placebo_world()
    out = E.match_placebos(events, seed=C.SEED)
    C.check_schema(out, C.SKILL_EVENT_SCHEMA)
    assert out["event_id"].to_list() == events["event_id"].to_list()  # input order kept

    placebo = set(out.filter(pl.col("is_placebo"))["event_id"].to_list())
    assert "cB1" in placebo and "cC1" in placebo          # single-candidate strata are fully matched
    assert len(placebo & {"cA1", "cA2", "cA3"}) == 2      # 2 skilled -> 2 of 3 candidates
    assert len(placebo) == 4
    assert "cD1" not in placebo and "cE1" not in placebo  # no skilled peer / null phase
    assert "sD1" not in placebo
    assert out.filter(pl.col("is_skilled") & pl.col("is_placebo")).height == 0  # never skilled

    # 1:1 and no reuse: each candidate at most once (ids are unique by construction)
    assert out.filter(pl.col("is_placebo"))["event_id"].is_duplicated().any() is False


def test_placebos_are_deterministic_for_a_seed():
    events = _placebo_world()
    a = E.match_placebos(events, seed=20261215)
    b = E.match_placebos(events, seed=20261215)
    assert a.equals(b)


def test_placebo_count_never_exceeds_skilled_count_per_stratum():
    out = E.match_placebos(_placebo_world(), seed=7)
    skilled = out.filter(pl.col("is_skilled"))
    placebo = out.filter(pl.col("is_placebo"))
    for key in [("pre_match", "40c-45c"), ("in_play", "40c-45c"), ("pre_match", "70c-75c")]:
        n_s = skilled.filter((pl.col("phase") == key[0]) & (pl.col("price_band") == key[1])).height
        n_p = placebo.filter((pl.col("phase") == key[0]) & (pl.col("price_band") == key[1])).height
        assert n_p <= n_s


def test_placebos_do_not_cross_months():
    rows = [
        _event("sM1", skilled=True, phase="pre_match", band="40c-45c", size=1.0, month="2026-01"),
        _event("cM2", skilled=False, phase="pre_match", band="40c-45c", size=1.0, month="2026-02"),
    ]
    events = C.conform(pl.DataFrame(rows, schema=C.SKILL_EVENT_SCHEMA), C.SKILL_EVENT_SCHEMA)
    out = E.match_placebos(events, seed=1)
    assert out.filter(pl.col("is_placebo")).height == 0


def test_placebo_on_built_events_keeps_schema_and_no_placebo_without_candidates():
    out = E.match_placebos(_build(), seed=C.SEED)
    C.check_schema(out, C.SKILL_EVENT_SCHEMA)
    # every Feb row here is either skilled or in a unique stratum; no skilled row is a placebo
    assert out.filter(pl.col("is_skilled") & pl.col("is_placebo")).height == 0
