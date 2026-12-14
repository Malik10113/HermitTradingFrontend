"""Known-answer tests for the edge ESPN match-event layer (A3).  Synthetic data only."""

from __future__ import annotations

from datetime import datetime, timezone

import polars as pl
import pytest

from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import match_events as ME
from tests.data.fixtures.edge import synthetic as S

K1 = S.K1
M1 = S.M1
M2 = S.M2


@pytest.fixture(autouse=True)
def _netting_on(monkeypatch):
    """Most tests pin the netting path (fixture has a VAR overturn); default is off."""

    monkeypatch.setattr(ME, "NET_DISALLOWED_GOALS", True)


def test_netting_default_is_off():
    import importlib

    mod = importlib.reload(ME)
    assert mod.NET_DISALLOWED_GOALS is False


@pytest.fixture()
def inputs(tmp_path):
    return S.write_inputs(tmp_path)


@pytest.fixture()
def events(inputs):
    return ME.load_match_events(path=inputs["match_events"])


@pytest.fixture()
def covered(inputs):
    return ME.covered_matches(path=inputs["fixture_map"])


def _espn_rows(rows: list[tuple[int, int, str, bool]]) -> pl.DataFrame:
    """Minimal ESPN-shaped frame: (sequence, ts, event_type, is_home) for one match M1."""

    frame = pl.DataFrame(
        {
            "match_key": [M1] * len(rows),
            "sequence": [r[0] for r in rows],
            "event_type": [r[2] for r in rows],
            "is_home": [r[3] for r in rows],
            "wallclock_utc": [datetime.fromtimestamp(r[1], timezone.utc) for r in rows],
        },
        schema_overrides={"wallclock_utc": pl.Datetime("us", "UTC")},
    )
    return frame


def _write_espn(tmp_path, rows) -> str:
    path = tmp_path / "match_events.parquet"
    _espn_rows(rows).write_parquet(path)
    return path


def _query(token_key: str, ts: int, match_key: str, leg: str, symbol: str) -> dict:
    return {
        "token_key": token_key, "ts_s": ts, "match_key": match_key, "leg": leg, "token_symbol": symbol,
    }


def _queries(rows: list[dict]) -> pl.DataFrame:
    return pl.DataFrame(rows, schema={
        "token_key": pl.Utf8, "ts_s": pl.Int64, "match_key": pl.Utf8, "leg": pl.Utf8, "token_symbol": pl.Utf8,
    })


def _state(events, covered, rows: list[dict]) -> list[dict]:
    return ME.events_state_asof(_queries(rows), events, covered).to_dicts()


# ---------------------------------------------------------------- load / netting


def test_load_schema_and_rows_on_fixture(events):
    C.check_schema(events, C.MATCH_EVENTS_SCHEMA)
    assert events.get_column("kind").to_list() == ["goal", "goal", "var", "red_card"]
    assert events.get_column("event_ts_s").to_list() == [K1 + 1200, K1 + 2400, K1 + 2520, K1 + 3000]
    assert events.get_column("visible_ts_s").to_list() == [K1 + 1200, K1 + 2400, K1 + 2520, K1 + 3000]


def test_running_score_nets_var(events):
    # home goal 1-0; away goal 1-1; VAR removes away goal -> 1-0; red card leaves 1-0.
    assert events.get_column("home_score").to_list() == [1, 1, 1, 1]
    assert events.get_column("away_score").to_list() == [0, 1, 0, 0]


def test_kickoff_is_not_an_event(events):
    assert "kickoff" not in events.get_column("kind").to_list()


def test_lag_shifts_visibility(inputs):
    lagged = ME.load_match_events(path=inputs["match_events"], lag_s=60)
    assert lagged.get_column("visible_ts_s").to_list() == [K1 + 1260, K1 + 2460, K1 + 2580, K1 + 3060]
    assert lagged.get_column("event_ts_s").to_list() == [K1 + 1200, K1 + 2400, K1 + 2520, K1 + 3000]


def test_negative_lag_rejected(inputs):
    with pytest.raises(ValueError):
        ME.load_match_events(path=inputs["match_events"], lag_s=-1)


def test_default_lag_is_contract_value(inputs):
    default = ME.load_match_events(path=inputs["match_events"])
    explicit = ME.load_match_events(path=inputs["match_events"], lag_s=C.ESPN_OBSERVATION_LAG_S)
    assert default.equals(explicit)


def test_missing_file_fails_loudly(tmp_path):
    with pytest.raises(FileNotFoundError, match="espn_match_events"):
        ME.load_match_events(path=tmp_path / "absent.parquet")


def test_netting_switch_off_keeps_goal_score(tmp_path, monkeypatch):
    rows = [(2, K1 + 1200, "goal", True), (3, K1 + 2400, "goal", False), (4, K1 + 2520, "deleted-after-review", False)]
    path = _write_espn(tmp_path, rows)
    monkeypatch.setattr(ME, "NET_DISALLOWED_GOALS", False)
    out = ME.load_match_events(path=path)
    assert out.get_column("away_score").to_list()[-1] == 1


def test_var_without_prior_goal_does_not_net(tmp_path):
    rows = [(2, K1 + 1200, "goal", True), (3, K1 + 2520, "deleted-after-review", False)]
    out = ME.load_match_events(path=_write_espn(tmp_path, rows))
    assert out.get_column("home_score").to_list() == [1, 1]
    assert out.get_column("away_score").to_list() == [0, 0]


def test_var_cancels_latest_same_side_goal(tmp_path):
    # Two away goals; the review cancels the later one (seq 4), leaving 1-1 -> 1-1 with away=1.
    rows = [
        (2, K1 + 100, "goal", False),
        (3, K1 + 200, "goal", False),
        (4, K1 + 300, "deleted-after-review", False),
    ]
    out = ME.load_match_events(path=_write_espn(tmp_path, rows))
    assert out.get_column("away_score").to_list() == [1, 2, 1]


# ---------------------------------------------------------------- kinds


@pytest.mark.parametrize(
    "event_type, kinds",
    [
        ("goal", ("goal",)),
        ("goal---header", ("goal",)),
        ("own-goal", ("goal",)),
        ("penalty---scored", ("goal", "penalty")),
        ("penalty---missed", ("penalty",)),
        ("penalty---saved", ("penalty",)),
        ("penalty---hit-woodwork", ("penalty",)),
        ("red-card", ("red_card",)),
        ("second-yellow-card", ("red_card",)),
        ("deleted-after-review", ("var",)),
        ("var---referee-decision-cancelled", ("var",)),
        ("var---referee-decision-confirmed", ("var",)),
        ("yellow-card", ()),
        (None, ()),
    ],
)
def test_event_kinds_mapping(event_type, kinds):
    assert ME.event_kinds(event_type) == kinds


def test_scored_penalty_yields_goal_and_penalty_rows(tmp_path):
    rows = [(2, K1 + 500, "penalty---scored", True), (3, K1 + 600, "penalty---missed", False)]
    out = ME.load_match_events(path=_write_espn(tmp_path, rows))
    assert out.get_column("kind").to_list() == ["goal", "penalty", "penalty"]
    assert out.get_column("home_score").to_list() == [1, 1, 1]
    assert out.get_column("away_score").to_list() == [0, 0, 0]


def test_yellow_cards_are_not_events(tmp_path):
    rows = [(2, K1 + 500, "yellow-card", True)]
    out = ME.load_match_events(path=_write_espn(tmp_path, rows))
    assert out.height == 0
    C.check_schema(out, C.MATCH_EVENTS_SCHEMA)


def test_event_triggers(events):
    trig = ME.event_triggers(events)
    C.check_schema(trig, C.TRIGGER_SCHEMA)
    assert trig.get_column("kind").to_list() == ["goal", "goal", "var", "red_card"]
    assert trig.get_column("trigger_ts_s").to_list() == [K1 + 1200, K1 + 2400, K1 + 2520, K1 + 3000]
    assert set(trig.get_column("kind").to_list()) <= set(C.TRIGGER_KINDS)


# ---------------------------------------------------------------- coverage


def test_covered_matches(covered):
    C.check_schema(covered, {"match_key": pl.Utf8})
    assert covered.get_column("match_key").to_list() == [M1]


# ---------------------------------------------------------------- as-of state


def test_goal_visible_before_var_counts_in_score(events, covered):
    # 1-1 visible at K1+2450 for the home YES token -> goal_diff 0.
    row = _state(events, covered, [_query("c_home:YES", K1 + 2450, M1, "home", "YES")])[0]
    assert row["goal_diff"] == 0
    assert row["secs_since_goal"] == 50.0
    assert row["secs_since_var"] is None
    assert row["events_null_reason"] is None


def test_var_overturn_visible_after_review(events, covered):
    row = _state(events, covered, [_query("c_home:YES", K1 + 2600, M1, "home", "YES")])[0]
    assert row["goal_diff"] == 1
    assert row["secs_since_var"] == 80.0
    assert row["secs_since_red"] is None


def test_goal_not_visible_at_its_own_instant(events, covered):
    at = _state(events, covered, [_query("c_home:YES", K1 + 1200, M1, "home", "YES")])[0]
    after = _state(events, covered, [_query("c_home:YES", K1 + 1201, M1, "home", "YES")])[0]
    assert at["goal_diff"] == 0
    assert at["secs_since_goal"] is None
    assert after["goal_diff"] == 1
    assert after["secs_since_goal"] == 1.0


def test_red_card_visible_after_its_instant(events, covered):
    row = _state(events, covered, [_query("c_away:NO", K1 + 3100, M1, "away", "NO")])[0]
    assert row["secs_since_red"] == 100.0
    assert row["secs_since_var"] == 580.0


@pytest.mark.parametrize(
    "leg, symbol, ts, want",
    [
        ("home", "YES", K1 + 2600, 1),    # home-away = +1
        ("home", "NO", K1 + 2600, -1),    # away-home
        ("away", "YES", K1 + 2600, -1),   # away-home
        ("away", "NO", K1 + 2600, 1),     # home-away
        ("draw", "YES", K1 + 2600, -1),   # -abs
        ("draw", "NO", K1 + 2600, 1),     # +abs
    ],
)
def test_goal_diff_from_token_side(events, covered, leg, symbol, ts, want):
    row = _state(events, covered, [_query(f"c:{symbol}", ts, M1, leg, symbol)])[0]
    assert row["goal_diff"] == want


def test_draw_leg_with_two_goal_lead(tmp_path, covered):
    rows = [(2, K1 + 100, "goal", True), (3, K1 + 200, "goal", True)]
    ev = ME.load_match_events(path=_write_espn(tmp_path, rows))
    got = _state(
        ev,
        covered,
        [_query("c:YES", K1 + 300, M1, "draw", "YES"), _query("c:NO", K1 + 300, M1, "draw", "NO")],
    )
    assert [g["goal_diff"] for g in got] == [-2, 2]


def test_uncovered_match_is_no_events(events, covered):
    rows = [_query("c2_home:YES", S.K2 + 100, M2, "home", "YES")]
    row = _state(events, covered, rows)[0]
    assert row["events_null_reason"] == "no_events"
    assert row["goal_diff"] is None
    assert row["secs_since_goal"] is None


def test_no_event_yet_on_covered_match_is_zero_not_null_reason(events, covered):
    row = _state(events, covered, [_query("c_draw:YES", K1 + 10, M1, "draw", "YES")])[0]
    assert row["events_null_reason"] is None
    assert row["goal_diff"] == 0
    assert row["secs_since_goal"] is None


def test_output_follows_query_order(events, covered):
    rows = [
        _query("c_home:YES", K1 + 2600, M1, "home", "YES"),
        _query("c_home:YES", K1 + 1000, M1, "home", "YES"),
        _query("c_away:NO", K1 + 2450, M1, "away", "NO"),
    ]
    out = ME.events_state_asof(_queries(rows), events, covered)
    C.check_schema(out, ME.EVENTS_STATE_SCHEMA)
    assert out.get_column("ts_s").to_list() == [K1 + 2600, K1 + 1000, K1 + 2450]
    assert out.get_column("goal_diff").to_list() == [1, 0, 0]


def test_unknown_leg_rejected(events, covered):
    with pytest.raises(ValueError, match="leg"):
        ME.events_state_asof(_queries([_query("c:YES", K1, M1, "middle", "YES")]), events, covered)


def test_scales_to_many_queries(events, covered):
    n = 200_000
    rows = {
        "token_key": ["c_home:YES"] * n,
        "ts_s": [K1 + (i % 9000) for i in range(n)],
        "match_key": [M1] * n,
        "leg": ["home"] * n,
        "token_symbol": ["YES"] * n,
    }
    out = ME.events_state_asof(pl.DataFrame(rows), events, covered)
    assert out.height == n
    assert out.get_column("goal_diff").null_count() == 0


