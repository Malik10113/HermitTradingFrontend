"""The seven semantic contracts, each asserted against hand-derived values.

One test per rule, calling the production symbol directly.  The inputs and the
expected outputs both live in :mod:`tests.data.factor_contracts`; this module
only drives the pipeline and diffs the result, so a rule that regresses shows
the input row, the expected value and the actual value in one readable error.

``EXPECTED`` is hand-derived from the contract text (``AGENTS.md`` sections 4-8
and the factor module docstrings), never read off the implementation: editing a
rule to match a new ``EXPECTED`` is the failure this module exists to catch.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import polars as pl
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from backend import config
from backend.data import settlement
from backend.data.factors import leaderboards as leaderboards_module
from backend.data.factors import returns as returns_module
from backend.data.factors import store as store_module
from backend.data.factors import tape as tape_module
from backend.data.factors import targets as targets_module
from backend.data.factors.tape import extract_wallet_events_to_parquet
from tests.data import factor_contracts as contracts


EXPECTED = contracts.EXPECTED


def _by_wallet(rows: list[dict]) -> dict[str, dict]:
    return {row["wallet"]: row for row in rows}


# ---------------------------------------------------------------------------
# Contract 1 -- a sell larger than the inventory cannot create a short
# ---------------------------------------------------------------------------


def test_clamp_refuses_a_naked_short() -> None:
    expected = EXPECTED["clamp"]
    rows = contracts.clamp_rows()

    flows = returns_module._clamped_flows(rows)
    actual = {
        "effective_tokens": flows["_effective_tokens"].to_list(),
        "effective_cost": flows["_effective_cost"].to_list(),
    }
    assert actual == {
        "effective_tokens": pytest.approx(expected["effective_tokens"]),
        "effective_cost": pytest.approx(expected["effective_cost"]),
    }, "BUY 100 for 60 then SELL 300 for 90: only 100 tokens may move"

    settled = returns_module._condition_pnl(flows)
    assert settled["pnl_usd"].to_list() == pytest.approx([expected["pnl_usd"]])

    monthly = returns_module.wallet_month_returns(rows)
    assert monthly["pnl_usd"].to_list() == pytest.approx([expected["pnl_usd"]])
    assert monthly["notional_usd"].to_list() == pytest.approx(
        [expected["notional_usd"]]
    )

    # The tape copy prices the same clamp per fill and must land on the same
    # total: -60 on the buy, +30 on the matched third of the sell.
    tape_flows = tape_module._clamped_token_flows(rows)
    assert tape_flows["_token_pnl_usd"].to_list() == pytest.approx(
        expected["token_pnl_usd"]
    )

    inventory = _by_wallet(tape_module.wallet_inventory_completeness(rows).to_dicts())
    assert inventory["0xclamp"]["naked_tokens"] == pytest.approx(
        expected["inventory_naked_tokens"]
    )
    assert inventory["0xclamp"]["naked_notional_usd"] == pytest.approx(
        expected["inventory_naked_notional_usd"]
    )
    assert inventory["0xclamp"]["naked_share"] == pytest.approx(
        expected["inventory_naked_share"]
    )
    assert inventory["0xclamp"]["n_no_buy_pairs"] == expected[
        "inventory_n_no_buy_pairs"
    ]
    assert inventory["0xclamp"]["n_both_legs_naked_pairs"] == expected[
        "inventory_n_both_legs_naked_pairs"
    ]


# ---------------------------------------------------------------------------
# Contract 2 -- resolution is the latest of four lower bounds
# ---------------------------------------------------------------------------


def test_resolution_is_the_latest_lower_bound() -> None:
    expected = EXPECTED["resolution"]
    tape, lifecycle, markets = contracts.postponed_resolution_frames()

    resolved = dict(
        tape_module._resolution_times(tape, lifecycle, markets)
        .select("condition_id", "resolved_ts")
        .iter_rows()
    )
    assert resolved == {
        "cond-floored": expected["cond-floored"],
        "cond-postponed-api": expected["cond-postponed-api"],
        "cond-postponed-store": expected["cond-postponed-store"],
        "cond-later-end": expected["cond-later-end"],
        "cond-early-market": expected["cond-early-market"],
        "cond-last-trade": expected["cond-last-trade"],
    }

    # The cutoffs those instants create: the floored legs are already knowable
    # at both cutoffs, the postponed fixture is not.
    assert expected["store_includes"] <= EXPECTED["as_of"]["store_cutoff"]
    assert expected["store_excludes"] > EXPECTED["as_of"]["store_cutoff"]
    assert expected["api_includes"] <= EXPECTED["as_of"]["api_cutoff"]
    assert expected["api_excludes"] > EXPECTED["as_of"]["api_cutoff"]
    assert expected["api_also_excludes"] > EXPECTED["as_of"]["api_cutoff"]


# ---------------------------------------------------------------------------
# Contract 3 -- half a settlement is not a settlement
# ---------------------------------------------------------------------------


def _coverage_tables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> SimpleNamespace:
    results_rows, markets_rows = contracts.settlement_source_rows()
    results = tmp_path / "results/polymarket_markets.parquet"
    markets = tmp_path / "polymarket/sii/markets.parquet"
    settlement_path = tmp_path / "var/settlement/settlement.parquet"
    results.parent.mkdir(parents=True, exist_ok=True)
    markets.parent.mkdir(parents=True, exist_ok=True)

    pq.write_table(
        pa.Table.from_pylist(
            results_rows,
            schema=pa.schema(
                [
                    pa.field("market_id", pa.string()),
                    pa.field("selection_index", pa.int64()),
                    pa.field("settlement_value", pa.float64()),
                    pa.field("closed", pa.bool_()),
                    pa.field("market_type", pa.string()),
                    pa.field("league", pa.string()),
                    pa.field("event_date", pa.date32()),
                    pa.field("home_name", pa.string()),
                    pa.field("away_name", pa.string()),
                    pa.field("end_date", pa.timestamp("us", tz="UTC")),
                ]
            ),
        ),
        results,
    )
    pq.write_table(
        pa.Table.from_pylist(
            markets_rows,
            schema=pa.schema(
                [
                    pa.field("id", pa.string()),
                    pa.field("condition_id", pa.string()),
                    pa.field("closed", pa.int8()),
                    pa.field("updated_at", pa.timestamp("us", tz="UTC")),
                ]
            ),
        ),
        markets,
    )
    monkeypatch.setattr(config, "POLYMARKET_MARKETS", results)
    monkeypatch.setattr(config, "MARKETS", markets)
    monkeypatch.setattr(config, "SETTLEMENT_PATH", settlement_path)
    return SimpleNamespace(results=results, markets=markets, settlement=settlement_path)


def test_half_published_settlement_is_unsettled(tmp_path, monkeypatch) -> None:
    expected = EXPECTED["settlement"]
    events, settlement_map, resolution = contracts.half_published_settlement_rows()

    joined = tape_module._join_settlement_league_resolution(
        events,
        settlement_map=settlement_map,
        league_map=pl.DataFrame(
            schema={"condition_id": pl.Utf8, "league": pl.Utf8}
        ),
        resolution=resolution,
    )
    known = dict(
        joined.select("condition_id", "settlement_known").iter_rows()
    )
    assert known == expected["settlement_known"]

    half = joined.filter(pl.col("condition_id") == "cond-half").row(0, named=True)
    # The unpublished NO value is null, never the complement of YES.
    assert half["yes_settlement"] == expected["half_yes_settlement"]
    assert half["no_settlement"] is expected["half_no_settlement"]

    _coverage_tables(tmp_path, monkeypatch)
    report = settlement.coverage()
    assert report["n_conditions"] == expected["n_conditions"]
    assert report["n_settled"] == expected["n_settled"]
    assert report["n_unsettled"] == expected["n_unsettled"]
    assert report["n_closed_but_unsettled"] == expected["n_closed_but_unsettled"]
    assert (
        settlement.unsettled_condition_ids() == expected["unsettled_condition_ids"]
    )


# ---------------------------------------------------------------------------
# Contract 4 -- no sell flow has no naked magnitude
# ---------------------------------------------------------------------------


def test_no_sell_window_has_no_naked_magnitude() -> None:
    expected = EXPECTED["window"]

    metrics = targets_module._window_metrics(
        contracts.no_sell_window_events(),
        expected["snapshot_ts"],
        expected["window_end"],
    )
    for key, value in expected["no_sell"].items():
        assert metrics[key] == value, (
            "two BUYs and no sell: "
            f"{key} must be {value!r}, not {metrics[key]!r}"
        )

    # A window that did sell -- and matched all of it -- reports 0.0, not null.
    matched = targets_module._window_metrics(
        contracts.matched_sell_window_events(),
        expected["snapshot_ts"],
        expected["window_end"],
    )
    for key, value in expected["matched_sell"].items():
        assert matched[key] == value, (
            "a covered sell: "
            f"{key} must be {value!r}, not {matched[key]!r}"
        )


# ---------------------------------------------------------------------------
# Contract 5 -- the as-of cut is causal on both checkpoints and outcomes
# ---------------------------------------------------------------------------


def test_as_of_cut_is_causal(tmp_path, monkeypatch, wallet_factor_fixture) -> None:
    expected = EXPECTED["as_of"]
    lifecycle = contracts.with_postponed_end(
        pl.read_parquet(wallet_factor_fixture.lifecycle),
        contracts.POSTPONED_MATCH_KEY,
        contracts.utc(contracts.POSTPONED_RESOLVED_TS),
    )
    lifecycle_path = tmp_path / "lifecycle.parquet"
    lifecycle.write_parquet(lifecycle_path)
    monkeypatch.setattr(config, "LIFECYCLE_PATH", lifecycle_path)

    events_path = tmp_path / "events.parquet"
    extract_wallet_events_to_parquet(
        events_path,
        tape_path=config.FOOTBALL_TAPE,
        lifecycle_path=lifecycle_path,
        settlement_path=config.SETTLEMENT_PATH,
        markets_path=config.MARKETS,
        results_path=config.POLYMARKET_MARKETS,
    )
    events = pl.read_parquet(events_path)

    full = dict(
        events.select("condition_id", "resolved_ts").unique().iter_rows()
    )
    assert full["cond-bun-home"] == expected["postponed_store_ts"], (
        "the postponed Bun fixture must resolve at the observed end, "
        "not at `event_date + 1 day`"
    )

    _fit, observations, moments = store_module._fit_from_events(
        events,
        target="composite",
        top_k=store_module.DEFAULT_TOP_K,
        min_resolved_markets=store_module.DEFAULT_MIN_RESOLVED_MARKETS,
        min_notional_usd=store_module.DEFAULT_MIN_NOTIONAL_USD,
        shrinkage_lambda=store_module.DEFAULT_SHRINKAGE_LAMBDA,
        l2_alpha=10.0,
        l1_ratio=0.0,
        as_of_ts=expected["store_cutoff"],
    )
    assert moments, "the causal fit must keep at least one checkpoint"
    assert all(int(moment.timestamp()) <= expected["store_cutoff"] for moment in moments)
    assert observations.height > 0
    assert observations["resolved_ts"].max() <= expected["store_cutoff"], (
        "an outcome resolved after the cutoff must never enter the panel"
    )
    assert observations["resolved_ts"].min() <= expected["floored_ts"], (
        "the floored legs resolve before the cutoff and must stay in the panel"
    )
    # The two boundary facts the API cutoff rests on.
    assert expected["store_excludes_postponed"] is True
    assert expected["api_excludes_next_day_floor"] is True

    # ``_as_of_or_last`` never invents a cutoff: the explicit value wins, and
    # otherwise the latest known event is the cut.
    probe = pl.DataFrame({"timestamp": [contracts.T0, contracts.T0 + 300]})
    explicit = contracts.utc(contracts.API_AS_OF_TS)
    assert store_module._as_of_or_last(probe, explicit) == explicit
    assert store_module._as_of_or_last(probe, None) == contracts.utc(contracts.T0 + 300)
    assert store_module._as_of_or_last(probe, contracts.utc(contracts.T0)) == (
        contracts.utc(contracts.T0)
    )


# ---------------------------------------------------------------------------
# Contract 6 -- inventory completeness never guesses a cause
# ---------------------------------------------------------------------------


def test_inventory_completeness_never_guesses_a_cause() -> None:
    expected = EXPECTED["inventory"]
    table = tape_module.wallet_inventory_completeness(contracts.inventory_events())
    rows = _by_wallet(table.to_dicts())

    assert table.get_column("cause").unique().to_list() == ["unknown"]
    for wallet, values in expected.items():
        for key, value in values.items():
            assert rows[wallet][key] == pytest.approx(value), (
                f"{wallet}.{key}: expected {value!r}, got {rows[wallet][key]!r}"
            )


# ---------------------------------------------------------------------------
# Contract 7 -- the leaderboard's named markets file owns the instant
# ---------------------------------------------------------------------------


def test_leaderboard_named_file_owns_the_resolution(wallet_factor_fixture, tmp_path) -> None:
    expected = EXPECTED["leaderboard"]
    named = Path(wallet_factor_fixture.markets)
    frame = pl.read_parquet(named).with_columns(
        pl.when(pl.col("condition_id") == expected["condition_id"])
        .then(
            pl.lit(
                contracts.shifted_markets_end(), dtype=pl.read_parquet(named).schema[
                    "end_date"
                ]
            )
        )
        .otherwise(pl.col("end_date"))
        .alias("end_date")
    )
    shifted = tmp_path / "markets_shifted_end_date.parquet"
    frame.write_parquet(shifted)

    def resolved_ts(markets_path: Path) -> list[int]:
        events, _first, _last = leaderboards_module._compact_events(
            markets_path=markets_path
        )
        return (
            events.filter(pl.col("condition_id") == expected["condition_id"])
            .get_column("resolved_ts")
            .unique()
            .sort()
            .to_list()
        )

    assert resolved_ts(named) == [expected["floored_ts"]]
    assert resolved_ts(shifted) == [expected["shifted_ts"]]
    # A named file that is not the cache's markets file stands the event cache
    # down rather than reuse rows derived from the other table.
    assert (
        leaderboards_module._event_cache_path(
            tape_path=None,
            lifecycle_path=None,
            settlement_path=None,
            results_path=None,
            markets_path=shifted,
        )
        is expected["named_file_gate"]
    )
