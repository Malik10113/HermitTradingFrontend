"""F1-S skeleton checks for edge v2 (roadmap 2026-12-15, DESIGN_V2 §1-§3).

Checks the frozen names, schemas and version, that every stub imports, and that the
synthetic fixtures are deterministic and carry the planted structure.  No behaviour
of the stubs is tested (they raise NotImplementedError until their waves land).
"""

from __future__ import annotations

import importlib
import inspect

import polars as pl
import pytest
from polars.testing import assert_frame_equal

from backend.data.copy_trade.edge import contracts as C
from tests.data import edge_v2_fixtures as F

NEW_MODULES = [
    "skill_bayes", "fair_value", "events", "market_picture", "distortion", "response",
    "fixed_instant", "latency",
]

STUB_SYMBOLS = {
    "skill_bayes": ["TwoGroupFit", "lot_units", "fit_two_group", "wash_mask", "price_sensitivity", "build_skill_v2"],
    "fair_value": ["outcome_probs", "fit_rates", "play_remaining_s", "roll_forward", "fair_token_price"],
    "events": ["build_events_month", "match_placebos"],
    "market_picture": ["moment_type", "build_picture_month"],
    "distortion": ["DistortionFit", "fit_distortion", "predict_gap", "calibration_report"],
    "response": ["cost_at", "calibrate_theta", "decide", "simulate_actions"],
    "fixed_instant": ["instants_for_match", "build_fixed_instant_month"],
    "latency": ["market_jump_lags", "summarise_lags"],
    "book": ["book_micro_asof", "snapshot_gaps"],
    "spine": ["match_leg_prices_asof"],
    "attribution": ["ledger_rows"],
}

SCHEMA_COLUMNS = {
    "SKILL_V2_SCHEMA": [
        "month", "wallet", "n_lots", "n_matches", "own_edge_mean", "own_edge_se", "own_edge_shrunk",
        "p_skilled", "maker_share", "wash_share",
    ],
    "SKILL_PI_SCHEMA": [
        "month", "n_wallets", "n_units", "pi_mean", "pi_lo90", "pi_hi90", "mu", "near_zero", "tau",
        "fit_converged", "fit_iter",
    ],
    "SKILL_EVENT_SCHEMA": [
        "event_id", "month", "wallet", "token_key", "match_key", "league", "t0_s", "entry_price",
        "size_usd", "p_skilled", "own_edge_shrunk", "is_skilled", "is_placebo", "phase",
        "secs_to_kickoff", "goal_diff", "price_band", "y",
    ],
    "PICTURE_SCHEMA": [
        "event_id", "delay_label", "delay_s", "t_s", "price_before", "price_at", "price_source",
        "book_age_s", "fair_before", "fair_at", "clock_drift", "news_jump", "footprint", "residual",
        "gap_left", "fair_gap", "spread", "ask_depth_usd", "ofi", "micro_minus_mid", "intensity_ratio",
        "moment_type", "n_news_events",
    ],
    "DISTORTION_SCHEMA": [
        "event_id", "delay_label", "pred_gap_mean", "pred_gap_lo90", "pred_gap_hi90", "pit", "absorption",
        "moment_type",
    ],
    "RESPONSE_SCHEMA": [
        "event_id", "token_key", "match_key", "fold", "is_placebo", "action", "delay_s", "decision_stat",
        "theta", "acted", "fill_price", "fee", "cost", "exec_source", "fresh", "filled", "exit_price",
        "realised_edge", "fill_frac",
    ],
    "ATTRIB_LEDGER_SCHEMA": [
        "event_id", "wallet", "p_skilled", "moment_type", "phase", "delay_s", "price_band", "own_edge",
        "absorbed", "clock_news", "spread_impact", "fee", "realised_edge",
    ],
    "FIXED_INSTANT_SCHEMA": [
        "token_key", "match_key", "league", "month", "instant", "t_s", "ask", "mid", "book_age_s",
        "exec_source", "fee", "y", "edge_settle", "null_reason",
    ],
    "FRESHNESS_SCHEMA": [
        "month", "league", "phase", "n_tokens", "n_snapshots", "gap_median_s", "gap_p90_s", "gap_p99_s",
        "share_gap_gt_60", "share_time_fresh",
    ],
    "LATENCY_SCHEMA": [
        "source", "league", "match_key", "event_kind", "wallclock_s", "received_s", "market_jump_s",
        "lag_s", "method",
    ],
}


def _is_polars_dtype(t: object) -> bool:
    return isinstance(t, pl.DataType) or (inspect.isclass(t) and issubclass(t, pl.DataType))


@pytest.mark.parametrize("name", NEW_MODULES)
def test_new_modules_import(name):
    importlib.import_module(f"backend.data.copy_trade.edge.{name}")


@pytest.mark.parametrize("module", sorted(STUB_SYMBOLS))
def test_stub_symbols_exist(module):
    mod = importlib.import_module(f"backend.data.copy_trade.edge.{module}")
    for symbol in STUB_SYMBOLS[module]:
        assert hasattr(mod, symbol), f"{module}.{symbol} missing"


def test_schemas_are_polars_dtype_dicts_in_design_order():
    for name, columns in SCHEMA_COLUMNS.items():
        schema = getattr(C, name)
        assert isinstance(schema, dict), name
        assert all(_is_polars_dtype(t) for t in schema.values()), name
        assert list(schema) == columns, name


def test_schema_dtypes_spot_check():
    assert C.SKILL_V2_SCHEMA["n_lots"] == pl.Int64
    assert C.SKILL_PI_SCHEMA["near_zero"] == pl.Boolean
    assert C.SKILL_EVENT_SCHEMA["is_placebo"] == pl.Boolean
    assert C.PICTURE_SCHEMA["delay_label"] == pl.Utf8
    assert C.PICTURE_SCHEMA["gap_left"] == pl.Float64
    assert C.LATENCY_SCHEMA["received_s"] == pl.Int64


def test_contracts_version_unchanged_and_v2_added():
    assert C.CONTRACTS_VERSION == "edge.contracts.v1"
    assert C.CONTRACTS_V2_VERSION == "edge.contracts.v2"


def test_registered_constants_match_design():
    assert C.P_SKILLED_FLOOR == 0.5
    assert C.PI_NEAR_ZERO_UPPER == 0.01
    assert C.PICTURE_DELAYS_S == (1, 5, 15, 30, 60, 300, 900)
    assert C.RESPONSE_DELAYS_S == (1, 5, 15, 30, 60)
    assert C.MAKER_WAIT_S == 300
    assert C.FRESH_BOOK_S == 60
    assert C.MOMENT_TYPES == ("quiet", "news", "crowd")
    assert C.FIXED_INSTANTS == ("ko_minus_1h", "kickoff", "ko_plus_15m", "half_time")


def test_lots_fixture_has_lots_schema_and_is_deterministic():
    a = F.synthetic_lots(pi=0.2, mu=0.1, n_wallets=50, lots_per_wallet=6, seed=7)
    b = F.synthetic_lots(pi=0.2, mu=0.1, n_wallets=50, lots_per_wallet=6, seed=7)
    assert_frame_equal(a, b)
    assert list(a.columns) == [*C.LOTS_SCHEMA, "fee", "planted_skilled"]
    assert a["fee"].unique().to_list() == [0.0]
    assert a["planted_skilled"].dtype == pl.Boolean
    assert a["ts_s"].min() >= 1767225600 and a["resolved_ts_s"].max() < 1767225600 + 31 * 86400
    per_match = a.group_by("match_key").len()["len"]
    assert per_match.min() >= 1 and per_match.max() <= 3


def test_lots_fixture_planted_share_close_to_pi():
    pi = 0.3
    lots = F.synthetic_lots(pi=pi, mu=0.1, n_wallets=2000, lots_per_wallet=4, seed=20261215)
    share = lots.group_by("wallet").agg(pl.col("planted_skilled").first())["planted_skilled"].mean()
    assert abs(share - pi) < 0.05


def test_lots_fixture_planted_edge_close_to_mu():
    lots = F.synthetic_lots(pi=1.0, mu=0.1, n_wallets=2000, lots_per_wallet=4, seed=3)
    assert abs(lots["edge"].mean() - 0.1) < 0.02


def test_picture_fixture_is_deterministic_and_shaped():
    kappa = {"quiet": 60.0, "news": 30.0, "crowd": 120.0}
    a = F.synthetic_picture(kappa_s=kappa, gamma=1e-5, rho_s=120.0, n_events=200, seed=11)
    b = F.synthetic_picture(kappa_s=kappa, gamma=1e-5, rho_s=120.0, n_events=200, seed=11)
    assert_frame_equal(a, b)
    assert a.columns == [
        "event_id", "delay_s", "moment_type", "own_edge_shrunk", "size_usd",
        "price_before", "price_at", "gap_left", "y",
    ]
    assert a.height == 200 * len(C.PICTURE_DELAYS_S)
    assert set(a["delay_s"].unique().to_list()) == set(C.PICTURE_DELAYS_S)


def test_picture_fixture_absorption_recovered_in_mean():
    # No ripple: the mean price move at 900 s is the mean true edge (A ~ 1), at 1 s it is A(1) of it.
    kappa = {"quiet": 60.0, "news": 60.0, "crowd": 60.0}
    pic = F.synthetic_picture(kappa_s=kappa, gamma=0.0, rho_s=120.0, n_events=2000, seed=5)
    move = pic.with_columns((pl.col("price_at") - pl.col("price_before")).alias("move"))
    at_900 = move.filter(pl.col("delay_s") == 900)
    own_mean = at_900["own_edge_shrunk"].mean()
    assert abs(at_900["move"].mean() - own_mean) < 0.005
    at_1 = move.filter(pl.col("delay_s") == 1)
    expected_1 = (1 - pow(2.718281828459045, -1 / 60.0)) * own_mean
    assert abs(at_1["move"].mean() - expected_1) < 0.002


def test_book_state_expr_quiet_rule():
    import polars as pl

    from backend.data.copy_trade.edge import book

    f = pl.DataFrame(
        {
            "ts_s": [100, 100, 100, 100, 100, 30000],
            "book_ts_s": [None, 70, 10, 10, 10, 10],
            "last_print_ts_s": [None, None, None, 5, 50, None],
        }
    )
    got = f.select(book.book_state_expr().alias("s"))["s"].to_list()
    assert got == ["none", "fresh", "quiet", "quiet", "stale", "stale"]
    assert book.book_usable("quiet") and book.book_usable("fresh")
    assert not book.book_usable("stale") and not book.book_usable(None)
