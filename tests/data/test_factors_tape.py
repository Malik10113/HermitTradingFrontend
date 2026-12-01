"""Tests for the causal wallet tape and point-in-time trader ranking.

Every assertion uses the checked-in synthetic ``wallet_factor_fixture``: no
network, no sibling repository, no clock.  The expected values are computed
from the fixture's explicit fills, lifecycle and settlement rows.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import polars as pl
import pytest
from polars.testing import assert_frame_equal

from backend.data.factors import (
    RANKING_METRICS,
    extract_wallet_events,
    rank_top_traders_as_of,
)
from backend.data.factors import tape as tape_module
from backend.data.factors.compute import (
    compute_trader_factors_as_of,
    prepare_event_frame,
)
from backend.data.factors.tape import extract_wallet_events_to_parquet


def utc(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(timezone.utc)


# Shrunk ROI at the end of the fixture: alpha has the only large realised
# edge; the rest of the field is close to the population mean.
ROI_ORDER = ["0xalpha", "0xecho", "0xcharlie", "0xfoxtrot", "0xbravo", "0xdelta"]


def by_wallet(rows: list[dict]) -> dict[str, dict]:
    return {row["wallet"]: row for row in rows}


def approx(actual: float, expected: float, tolerance: float = 1e-6) -> bool:
    return abs(actual - expected) <= tolerance


def event_for(events: pl.DataFrame, **filters) -> dict:
    frame = events
    for column, value in filters.items():
        frame = frame.filter(pl.col(column) == value)
    assert frame.height == 1, f"expected exactly one event for {filters}, got {frame.height}"
    return frame.row(0, named=True)


# ---------------------------------------------------------------------------
# Exploding a fill into maker and taker events
# ---------------------------------------------------------------------------


def test_fill_explodes_into_opposite_maker_and_taker_events(wallet_factor_fixture) -> None:
    ds = wallet_factor_fixture
    events = extract_wallet_events()

    # 21 tape fills -> 42 wallet events, never 21 (the maker side is a wallet
    # too) and never 63 (the EPL tape is contained in the football tape).
    assert events.height == len(ds.fills) * 2 == 42
    assert set(events.get_column("role").unique().to_list()) == {"maker", "taker"}

    per_fill = events.group_by(["transaction_hash", "log_index"]).agg(
        pl.len().alias("events"), pl.col("role").n_unique().alias("roles")
    )
    assert per_fill.height == len(ds.fills)
    assert per_fill.get_column("events").unique().to_list() == [2]
    assert per_fill.get_column("roles").unique().to_list() == [2]

    # First fill: alpha takes YES at 0.55 for 4000 USD, bravo makes it.
    first = "tx-epl-ars-che-2025-03-01-0"
    taker = event_for(events, transaction_hash=first, role="taker")
    maker = event_for(events, transaction_hash=first, role="maker")
    assert taker["wallet"] == "0xalpha"
    assert taker["side"] == "BUY"
    assert taker["token_symbol"] == "YES"
    assert approx(taker["exec_price"], 0.55)
    assert approx(taker["signed_tokens"], 4000.0 / 0.55, 1e-4)
    assert approx(taker["cost_usd"], 4000.0)
    assert maker["wallet"] == "0xbravo"
    assert maker["side"] == "SELL"
    assert maker["token_symbol"] == "YES"
    assert approx(maker["exec_price"], 0.55)
    assert approx(maker["signed_tokens"], -4000.0 / 0.55, 1e-4)
    assert approx(maker["cost_usd"], -4000.0)


def test_no_token_exec_price_and_no_does_not_close_yes(wallet_factor_fixture) -> None:
    events = extract_wallet_events()

    # Delta takes NO at price_yes 0.66: the NO token costs 0.34, and the maker
    # (echo) sells that same NO token.
    no_taker = events.filter(
        (pl.col("wallet") == "0xdelta")
        & (pl.col("condition_id") == "cond-epl-home")
        & (pl.col("role") == "taker")
    ).row(0, named=True)
    assert no_taker["token_symbol"] == "NO"
    assert no_taker["side"] == "BUY"
    assert approx(no_taker["exec_price"], 1.0 - 0.66)
    assert approx(no_taker["signed_tokens"], 900.0 / 0.34, 1e-4)

    no_maker = events.filter(
        (pl.col("wallet") == "0xecho")
        & (pl.col("condition_id") == "cond-epl-home")
        & (pl.col("role") == "maker")
    ).row(0, named=True)
    assert no_maker["token_symbol"] == "NO"
    assert no_maker["side"] == "SELL"
    assert no_maker["signed_tokens"] < 0

    # Delta also bought YES in the same condition as maker.  Holding both
    # tokens is not a hedge that cancels out: the token books stay separate.
    delta = events.filter(
        (pl.col("wallet") == "0xdelta") & (pl.col("condition_id") == "cond-epl-home")
    )
    assert set(delta.get_column("token_symbol").unique().to_list()) == {"YES", "NO"}
    totals = delta.group_by("token_symbol").agg(pl.col("signed_tokens").sum())
    yes_total = totals.filter(pl.col("token_symbol") == "YES").get_column("signed_tokens")[0]
    no_total = totals.filter(pl.col("token_symbol") == "NO").get_column("signed_tokens")[0]
    assert yes_total > 0 and no_total > 0
    assert approx(no_total, 900.0 / 0.34, 1e-4)


# ---------------------------------------------------------------------------
# Lifecycle, closing price, markouts
# ---------------------------------------------------------------------------


def test_lifecycle_phase_and_clv_against_last_trade_before_kickoff(
    wallet_factor_fixture,
) -> None:
    events = extract_wallet_events()

    alpha = event_for(
        events,
        wallet="0xalpha",
        condition_id="cond-epl-home",
        role="taker",
    )
    assert alpha["phase"] == "pre_match"
    # 1440 minutes before kickoff, observed not nominal.
    assert alpha["time_to_kickoff_s"] == 1440 * 60
    assert approx(alpha["close_price_yes"], 0.58)
    assert approx(alpha["clv"], 0.58 - 0.55)

    bravo = event_for(
        events,
        wallet="0xbravo",
        condition_id="cond-epl-home",
        role="maker",
    )
    assert bravo["phase"] == "pre_match"
    assert approx(bravo["clv"], 0.55 - 0.58)

    # Charlie sells 30 minutes in: in_play, after kickoff, so no CLV.
    charlie = event_for(
        events,
        wallet="0xcharlie",
        condition_id="cond-epl-home",
        role="taker",
    )
    assert charlie["phase"] == "in_play"
    assert charlie["time_to_kickoff_s"] == -30 * 60
    assert charlie["clv"] is None

    # The closing reference is the last printed YES price at or before
    # kickoff, not the first and not an average.
    cond_home = events.filter(pl.col("condition_id") == "cond-epl-home")
    assert cond_home.get_column("close_price_yes").unique().to_list() == [0.58]


def test_missing_lifecycle_row_is_unknown(wallet_factor_fixture) -> None:
    ds = wallet_factor_fixture
    lifecycle = pl.read_parquet(ds.lifecycle).filter(
        pl.col("match_key") != "fl1-lyo-mon-2025-03-09"
    )
    events = extract_wallet_events(lifecycle_path=lifecycle)

    missing = events.filter(pl.col("match_key") == "fl1-lyo-mon-2025-03-09")
    assert missing.height == 4  # two fills, maker and taker each
    assert set(missing.get_column("phase").unique().to_list()) == {"unknown"}
    assert missing.get_column("time_to_kickoff_s").null_count() == missing.height
    # No nominal match duration is substituted anywhere.
    assert missing.get_column("actual_kickoff_utc").null_count() == missing.height
    assert missing.get_column("actual_end_utc").null_count() == missing.height


def test_forward_markouts_use_only_real_trades_inside_the_window(
    wallet_factor_fixture,
) -> None:
    events = extract_wallet_events()

    # The only two fills with another print in the next hour are the 30' and
    # 75' fills of cond-epl-home (YES 0.61 -> 0.66).
    with_1h = events.filter(pl.col("markout_1h").is_not_null())
    assert with_1h.height == 2
    assert approx(
        float(with_1h.get_column("markout_1h").abs().sum()), 0.10, 1e-9
    )
    assert set(round(value, 6) for value in with_1h.get_column("markout_1h").to_list()) == {
        -0.05,
        0.05,
    }

    # Every other fill has no print within an hour: null, never interpolated.
    without_1h = events.filter(pl.col("markout_1h").is_null())
    assert without_1h.height == 40
    assert without_1h.get_column("price_yes_1h").null_count() == 40

    # A 6h window does find the next print after the -180' fill.
    bravo = events.filter(
        (pl.col("wallet") == "0xbravo")
        & (pl.col("condition_id") == "cond-epl-home")
        & (pl.col("phase") == "pre_match")
    ).sort("timestamp")
    assert approx(bravo.get_column("price_yes_6h")[1], 0.66)
    assert approx(bravo.get_column("markout_6h")[1], 0.66 - 0.58)


# ---------------------------------------------------------------------------
# Point-in-time ranking
# ---------------------------------------------------------------------------


def test_ranking_is_strictly_point_in_time(wallet_factor_fixture) -> None:
    events = extract_wallet_events()
    early = rank_top_traders_as_of(
        "2025-03-02T00:00:00Z",
        events,
        min_resolved_markets=1,
        min_notional_usd=0.0,
    )
    early_rows = by_wallet(early)

    # At this moment only the two 2025-03-01 matches have ended.  Nothing
    # later may be counted as resolved, even though the tape and the
    # settlement table already contain the future.
    assert all(row["resolved_markets_count"] <= 2 for row in early)
    alpha = early_rows["0xalpha"]
    assert alpha["resolved_markets_count"] == 2
    assert alpha["total_fills_count"] == 4
    # cond-epl-home won (+3272.73); cond-bun-home only had naked YES sells,
    # which are clamped away rather than turned into a short profit.
    assert approx(alpha["net_pnl_usd"], 4000.0 / 0.55 - 4000.0, 1e-4)

    late = rank_top_traders_as_of(
        "2025-03-15T00:00:00Z",
        events,
        min_resolved_markets=1,
        min_notional_usd=0.0,
    )
    late_rows = by_wallet(late)
    # The future changed the answer: more resolved markets and more PnL.
    assert late_rows["0xalpha"]["resolved_markets_count"] == 5
    assert late_rows["0xalpha"]["net_pnl_usd"] > alpha["net_pnl_usd"]

    # Trades executed after as_of are absent, not merely marked unresolved.
    assert alpha["last_trade_ts_utc"] <= "2025-03-02T00:00:00Z"
    assert late_rows["0xalpha"]["last_trade_ts_utc"] > "2025-03-02T00:00:00Z"


def test_ranking_metric_toggle_and_shrinkage(wallet_factor_fixture) -> None:
    full = "2025-03-15T00:00:00Z"
    kwargs = {"min_resolved_markets": 1, "min_notional_usd": 0.0}

    roi = rank_top_traders_as_of(full, metric="shrunk_roi", **kwargs)
    pnl = rank_top_traders_as_of(full, metric="net_pnl_usd", **kwargs)
    clv = rank_top_traders_as_of(full, metric="shrunk_clv", **kwargs)

    assert ROI_ORDER == [row["wallet"] for row in roi]
    assert [row["wallet"] for row in pnl] == [
        "0xalpha",
        "0xcharlie",
        "0xecho",
        "0xfoxtrot",
        "0xdelta",
        "0xbravo",
    ]
    # CLV orders the crowd differently from realised PnL: echo's 6h-region
    # buys are the best timed, bravo/charlie's sells were early.
    assert [row["wallet"] for row in clv] == [
        "0xecho",
        "0xalpha",
        "0xdelta",
        "0xfoxtrot",
        "0xbravo",
        "0xcharlie",
    ]
    assert [row["rank"] for row in roi] == [1, 2, 3, 4, 5, 6]

    # Deterministic tie-breaking / ordering on repeated calls.
    assert rank_top_traders_as_of(full, metric="shrunk_roi", **kwargs) == roi

    with pytest.raises(ValueError):
        rank_top_traders_as_of(full, metric="not_a_metric", **kwargs)


def test_shrinkage_pulls_a_one_market_outlier_towards_the_prior(
    wallet_factor_fixture,
) -> None:
    ranked = rank_top_traders_as_of(
        "2025-03-15T00:00:00Z",
        league="lal",
        metric="shrunk_roi",
        min_resolved_markets=1,
        min_notional_usd=0.0,
        shrinkage_lambda=30.0,
    )
    rows = by_wallet(ranked)
    alpha = rows["0xalpha"]
    assert alpha["resolved_markets_count"] == 1
    assert approx(alpha["raw_roi"], (6000.0 / 0.52 - 6000.0) / 6000.0, 1e-4)
    # One market is shrunk hard towards the population, far below its raw ROI.
    assert alpha["shrunk_roi"] < alpha["raw_roi"] / 2.0
    distance_after = abs(alpha["shrunk_roi"] - alpha["population_mean_roi"])
    distance_before = abs(alpha["raw_roi"] - alpha["population_mean_roi"])
    assert distance_after < distance_before


def test_eligibility_floors_filter_but_do_not_drop_from_a_lower_floor(
    wallet_factor_fixture,
) -> None:
    full = "2025-03-15T00:00:00Z"
    # The fixture has at most five resolved markets per wallet, so the default
    # floor is empty rather than silently relaxed.
    assert rank_top_traders_as_of(full) == []

    ranked = rank_top_traders_as_of(
        full, min_resolved_markets=5, min_notional_usd=0.0
    )
    assert {row["wallet"] for row in ranked} == {
        "0xalpha",
        "0xbravo",
        "0xcharlie",
        "0xdelta",
        "0xecho",
    }
    assert all(row["resolved_markets_count"] >= 5 for row in ranked)

    # Role filters change the sample explicitly.
    makers_only = rank_top_traders_as_of(
        full,
        min_resolved_markets=1,
        min_notional_usd=0.0,
        include_taker=False,
    )
    assert makers_only
    assert all(row["maker_share"] == 1.0 for row in makers_only)

    # League filter keeps one league's conditions only.
    epl_only = rank_top_traders_as_of(
        full,
        league="epl",
        min_resolved_markets=1,
        min_notional_usd=0.0,
    )
    assert epl_only


def test_empty_tape_keeps_the_event_contract(wallet_factor_fixture) -> None:
    ds = wallet_factor_fixture
    empty = pl.read_parquet(ds.tape).head(0)
    events = extract_wallet_events(tape_path=empty)
    assert events.height == 0
    assert "clv" in events.columns
    assert events.schema["phase"] == pl.Utf8
    assert rank_top_traders_as_of("2025-03-15T00:00:00Z", events) == []


# ---------------------------------------------------------------------------
# Streaming extraction
# ---------------------------------------------------------------------------


def test_streaming_writer_matches_the_eager_extraction(
    wallet_factor_fixture, tmp_path: Path
) -> None:
    eager = extract_wallet_events()
    destination = tmp_path / "events.parquet"

    written = extract_wallet_events_to_parquet(destination, chunk_rows=7)

    assert written == destination
    streamed = pl.read_parquet(destination)
    assert streamed.columns == eager.columns
    # Chunks of 7 fills force three batches over the 21-fill fixture; the
    # external sort still reproduces the eager row order exactly.
    assert_frame_equal(streamed, eager)


def test_streaming_writer_takes_the_in_memory_frame_path(
    wallet_factor_fixture, tmp_path: Path
) -> None:
    ds = wallet_factor_fixture
    frame = pl.read_parquet(ds.tape)
    eager = extract_wallet_events(tape_path=frame)

    destination = tmp_path / "events.parquet"
    extract_wallet_events_to_parquet(destination, tape_path=frame, chunk_rows=3)

    assert_frame_equal(pl.read_parquet(destination), eager)


def test_streaming_writer_never_reads_the_whole_tape(
    wallet_factor_fixture, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ds = wallet_factor_fixture
    calls: list[str] = []
    real_read_parquet = pl.read_parquet

    def forbidden(*args, **kwargs):
        calls.append("forbidden")
        raise AssertionError("the streaming writer must not use the eager path")

    def guarded_read(source, *args, **kwargs):
        if Path(source) == Path(ds.tape):
            calls.append(str(source))
            raise AssertionError(
                "the full tape must never be read into a Polars frame"
            )
        return real_read_parquet(source, *args, **kwargs)

    # A path source must not fall back to a full-table tape read or to the
    # eager extractor: either one is the 9.3 GB blow-up this atom removes.  The
    # small lifecycle/settlement/markets tables may still be read eagerly.
    monkeypatch.setattr(tape_module, "extract_wallet_events", forbidden)
    monkeypatch.setattr(pl, "read_parquet", guarded_read)

    destination = tmp_path / "events.parquet"
    extract_wallet_events_to_parquet(destination, chunk_rows=5)

    assert calls == []
    rows = pl.scan_parquet(destination).select(pl.len()).collect().item()
    assert rows == len(wallet_factor_fixture.fills) * 2 == 42


def test_streaming_writer_writes_the_empty_contract_for_an_empty_tape(
    wallet_factor_fixture, tmp_path: Path
) -> None:
    ds = wallet_factor_fixture
    empty_tape = tmp_path / "empty_tape.parquet"
    pl.read_parquet(ds.tape).head(0).write_parquet(empty_tape)

    destination = tmp_path / "events.parquet"
    extract_wallet_events_to_parquet(
        destination, tape_path=empty_tape, chunk_rows=4
    )

    empty = pl.read_parquet(destination)
    assert empty.height == 0
    assert empty.schema == pl.DataFrame(
        schema=tape_module._empty_event_schema()
    ).schema


def test_streaming_writer_rejects_a_non_positive_chunk(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        extract_wallet_events_to_parquet(tmp_path / "events.parquet", chunk_rows=0)


# ---------------------------------------------------------------------------
# One-pass ranking and prepared flow context
# ---------------------------------------------------------------------------

SNAPSHOT_MOMENTS = [
    utc("2025-02-28T00:00:00Z"),
    utc("2025-03-01T16:00:00Z"),
    utc("2025-03-02T00:00:00Z"),
    utc("2025-03-09T00:00:00Z"),
    utc("2025-03-15T00:00:00Z"),
]


def assert_rankings_match(
    actual: list[dict], expected: list[dict], tolerance: float = 1e-9
) -> None:
    assert len(actual) == len(expected)
    for got, want in zip(actual, expected):
        assert set(got) == set(want)
        for key, expected_value in want.items():
            actual_value = got[key]
            if isinstance(expected_value, float):
                assert actual_value == pytest.approx(
                    expected_value, rel=tolerance, abs=1e-12
                ), key
            else:
                assert actual_value == expected_value, key


def test_rank_top_traders_many_as_of_matches_every_single_snapshot(
    wallet_factor_fixture,
) -> None:
    events = extract_wallet_events()
    variants = [
        {},
        {"league": "epl"},
        {"include_taker": False},
        {"top_k": 0},
        {"top_k": 2},
        {"metric": "net_pnl_usd"},
        {"metric": "shrunk_clv"},
    ]
    for kwargs in variants:
        many = tape_module.rank_top_traders_many_as_of(
            events,
            SNAPSHOT_MOMENTS,
            min_resolved_markets=1,
            min_notional_usd=0.0,
            **kwargs,
        )
        assert len(many) == len(SNAPSHOT_MOMENTS)
        for moment, rows in zip(SNAPSHOT_MOMENTS, many):
            single = rank_top_traders_as_of(
                moment,
                events,
                min_resolved_markets=1,
                min_notional_usd=0.0,
                **kwargs,
            )
            assert_rankings_match(rows, single)


def test_rank_table_tail_orders_shrinks_and_slices() -> None:
    stamp = [datetime(2025, 3, 1, tzinfo=timezone.utc)] * 3
    table = pl.DataFrame(
        {
            "wallet": ["0xa", "0xb", "0xc"],
            "total_fills_count": [10, 20, 5],
            "all_notional_usd": [100.0, 200.0, 50.0],
            "maker_share": [0.5, 0.25, 1.0],
            "first_trade_ts_utc": pl.Series(
                stamp, dtype=pl.Datetime("us", "UTC")
            ),
            "last_trade_ts_utc": pl.Series(
                stamp, dtype=pl.Datetime("us", "UTC")
            ),
            "total_notional_usd": [100.0, 200.0, 50.0],
            "net_pnl_usd": [10.0, -5.0, 5.0],
            "_wins": [1, 0, 1],
            "resolved_markets_count": [2, 4, 1],
            "_clv_weighted": [0.02, 0.01, 0.0],
            "_clv_notional": [100.0, 200.0, 50.0],
            "clv_trades_count": [3, 5, 1],
        }
    )
    ranked = tape_module._rank_table(
        table,
        metric="shrunk_roi",
        top_k=2,
        min_resolved_markets=1,
        min_notional_usd=0.0,
        shrinkage_lambda=30.0,
    )
    assert [row["wallet"] for row in ranked] == ["0xa", "0xc"]
    assert [row["rank"] for row in ranked] == [1, 2]
    # Volume-weighted population mean ROI: (10 - 5 + 5) / 350.
    prior = 10.0 / 350.0
    assert ranked[0]["population_mean_roi"] == pytest.approx(prior)
    assert ranked[0]["shrunk_roi"] == pytest.approx(
        (2 / 32) * 0.1 + (30 / 32) * prior
    )


def test_prepare_event_frame_path_matches_the_frame(wallet_factor_fixture) -> None:
    events = extract_wallet_events()
    from_frame = prepare_event_frame(events)

    destination = Path(wallet_factor_fixture.var) / "prepared_events.parquet"
    extract_wallet_events_to_parquet(destination)
    from_path = prepare_event_frame(destination)

    for column in (
        "_previous_price",
        "_future_flow",
        "_trailing_net_flow",
        "_trailing_abs_flow",
    ):
        assert column in from_frame.columns
    assert_frame_equal(
        from_frame,
        from_path,
        check_exact=False,
        rel_tol=1e-9,
        abs_tol=1e-12,
    )


def test_compute_with_prepared_frame_matches_raw_events(
    wallet_factor_fixture,
) -> None:
    events = extract_wallet_events()
    prepared = prepare_event_frame(events)

    for moment in SNAPSHOT_MOMENTS:
        raw = compute_trader_factors_as_of(
            moment, events, shrinkage_lambda=30.0
        )
        fast = compute_trader_factors_as_of(
            moment,
            events,
            shrinkage_lambda=30.0,
            prepared=prepared,
        )
        assert_frame_equal(
            raw,
            fast,
            check_exact=False,
            rel_tol=1e-9,
            abs_tol=1e-12,
        )


def test_prepare_event_frame_subset_matches_the_whole_frame(
    wallet_factor_fixture,
) -> None:
    """The chunked, panel-only read must reproduce the whole-frame context."""
    destination = Path(wallet_factor_fixture.var) / "subset_events.parquet"
    extract_wallet_events_to_parquet(destination)
    events = extract_wallet_events()
    wallets = sorted(set(events.get_column("wallet").to_list()))

    keys = ["wallet", "condition_id", "token_symbol", "timestamp"]
    context = [
        "_event_order",
        "_previous_price",
        "_future_flow",
        "_trailing_net_flow",
        "_trailing_abs_flow",
    ]
    whole = prepare_event_frame(destination).select(keys + context)
    subset = prepare_event_frame(destination, wallets=wallets).select(keys + context)
    assert_frame_equal(
        subset,
        whole,
        check_row_order=False,
        check_exact=False,
        rel_tol=1e-9,
        abs_tol=1e-12,
    )

    # A narrower request keeps only those rows, with the same context values.
    one = prepare_event_frame(destination, wallets=[wallets[0]])
    assert set(one.get_column("wallet").unique().to_list()) == {wallets[0]}
    expected = whole.filter(pl.col("wallet") == wallets[0])
    assert_frame_equal(
        one.select(keys + context),
        expected,
        check_row_order=False,
        check_exact=False,
        rel_tol=1e-9,
        abs_tol=1e-12,
    )
