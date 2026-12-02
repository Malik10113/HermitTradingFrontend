"""Tests for the causal wallet tape and point-in-time trader ranking.

Every assertion uses the checked-in synthetic ``wallet_factor_fixture``: no
network, no sibling repository, no clock.  The expected values are computed
from the fixture's explicit fills, lifecycle and settlement rows.
"""

from __future__ import annotations

import json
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
from backend.data.factors.tape import (
    extract_wallet_events_to_parquet,
    wallet_inventory_completeness,
)
from tests.data.conftest import tx_hash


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
    first = tx_hash("epl-ars-che-2025-03-01", 0)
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
    assert events.schema["settlement_known"] == pl.Boolean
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
    physical = pl.read_parquet(destination)
    # The artefact is the pruned cache contract, not the logical frame.
    assert physical.columns == list(tape_module._CACHE_COLUMNS)
    assert "timestamp_utc" not in physical.columns
    assert "transaction_hash" not in physical.columns
    assert physical.schema["tx_fingerprint"] == pl.UInt64
    assert physical.schema["log_index"] == pl.Int32
    assert physical.schema["wallet"] == pl.Utf8
    # Valid fixture hashes: the sort key is real, not a column of nulls.
    assert physical.get_column("tx_fingerprint").null_count() == 0
    # Chunks of 7 fills force three batches over the 21-fill fixture; the
    # external sort still reproduces the eager row order exactly, and the
    # normalising read restores the logical contract on top of it.
    streamed = tape_module.read_event_cache(destination)
    assert streamed.columns == [
        column for column in eager.columns if column != "transaction_hash"
    ] + ["tx_fingerprint"]
    assert_frame_equal(
        streamed.drop("tx_fingerprint"), eager.drop("transaction_hash")
    )
    expected = eager.select(
        tape_module._fingerprint_expr().alias("tx_fingerprint")
    )
    assert physical.get_column("tx_fingerprint").equals(
        expected.get_column("tx_fingerprint")
    )
    assert streamed.get_column("timestamp_utc").equals(
        eager.get_column("timestamp_utc")
    )


def test_streaming_writer_takes_the_in_memory_frame_path(
    wallet_factor_fixture, tmp_path: Path
) -> None:
    ds = wallet_factor_fixture
    frame = pl.read_parquet(ds.tape)
    eager = extract_wallet_events(tape_path=frame)

    destination = tmp_path / "events.parquet"
    extract_wallet_events_to_parquet(destination, tape_path=frame, chunk_rows=3)

    normalised = tape_module.read_event_cache(destination)
    assert_frame_equal(
        normalised.drop("tx_fingerprint"), eager.drop("transaction_hash")
    )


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


def test_written_cache_carries_exactly_the_pruned_contract(
    wallet_factor_fixture, tmp_path: Path
) -> None:
    """The artefact is ``_CACHE_COLUMNS``; the normaliser restores the logical one."""
    destination = tmp_path / "events.parquet"
    extract_wallet_events_to_parquet(destination, chunk_rows=6)

    physical = pl.read_parquet(destination)
    assert tuple(physical.columns) == tape_module._CACHE_COLUMNS
    assert "timestamp_utc" not in physical.columns
    assert "transaction_hash" not in physical.columns
    assert "tx_fingerprint" in physical.columns
    assert physical.schema["tx_fingerprint"] == pl.UInt64
    assert physical.schema["log_index"] == pl.Int32

    restored = tape_module.read_event_cache(destination)
    schema = tape_module._empty_event_schema()
    for column in tape_module._EVENT_COLUMNS:
        if column == "transaction_hash":
            assert column not in restored.columns
            continue
        assert restored.schema[column] == schema[column], column
    # The one derived column is exactly the eager path's conversion.
    assert restored.get_column("timestamp_utc").equals(
        pl.from_epoch(restored.get_column("timestamp"), time_unit="s")
        .dt.replace_time_zone("UTC")
    )


def test_normalise_event_frame_keeps_a_prepared_frame_encoded(
    wallet_factor_fixture,
) -> None:
    """The normaliser derives ``timestamp_utc`` and changes nothing else.

    A prepared frame is already Categorical-encoded; casting it back to the
    contract's Utf8 would double its string memory for every library caller.
    """
    prepared = prepare_event_frame(extract_wallet_events())
    encoded = [
        column
        for column in ("wallet", "condition_id", "match_key", "league", "leg")
        if column in prepared.columns
    ]
    for column in encoded:
        assert prepared.schema[column] == pl.Categorical, column
    before = prepared.schema

    normalised = tape_module.normalise_event_frame(prepared)

    for column in encoded:
        assert normalised.schema[column] == pl.Categorical, column
    for column in prepared.columns:
        assert normalised.schema[column] == before[column], column
    # The derived column is the only one added, and no value moves.
    assert set(normalised.columns) - set(prepared.columns) == {"timestamp_utc"}
    assert set(prepared.columns) <= set(normalised.columns)
    assert_frame_equal(
        normalised.select(prepared.columns), prepared, check_row_order=True
    )


def test_eager_small_tape_write_dictionary_encodes_the_wallet() -> None:
    """``wallet`` is dictionary-encoded on disk by the pyarrow writer."""
    import pyarrow.parquet as pq
    import tempfile

    schema = tape_module._empty_event_schema()
    rows = [{column: None for column in schema} for _ in range(2)]
    rows[0].update(wallet="0xa", transaction_hash="0x" + "a" * 64, timestamp=1)
    rows[1].update(wallet="0xb", transaction_hash="0x" + "b" * 64, timestamp=2)
    destination = Path(tempfile.mkdtemp()) / "events.parquet"

    tape_module._write_events_frame(pl.DataFrame(rows, schema=schema), destination)

    metadata = pq.ParquetFile(destination).metadata
    ordinal = list(tape_module._CACHE_COLUMNS).index("wallet")
    encodings = metadata.row_group(0).column(ordinal).encodings
    assert any("DICTIONARY" in encoding for encoding in encodings)


def test_fingerprint_sort_reproduces_the_transaction_hash_sort() -> None:
    """``tx_fingerprint`` orders rows exactly like the 66-char hash it replaces."""
    hashes = [
        "0x" + f"{value:016x}" + "0" * 48
        for value in (7, 3, 11, 1, 9, 5, 2, 8)
    ]
    frame = pl.DataFrame(
        {
            "condition_id": ["cond-a"] * 4 + ["cond-b"] * 4,
            "timestamp": [10, 10, 10, 11, 10, 10, 11, 11],
            "log_index": [0, 0, 1, 0, 0, 0, 0, 1],
            "role": ["maker", "taker", "maker", "taker"] * 2,
            "wallet": ["0xa", "0xb", "0xc", "0xd"] * 2,
            "transaction_hash": hashes,
        }
    )

    by_hash = frame.sort(
        ["condition_id", "timestamp", "log_index", "transaction_hash", "role", "wallet"]
    )
    by_fingerprint = frame.with_columns(tape_module._fingerprint_expr()).sort(
        list(tape_module._EVENT_SORT_COLUMNS)
    )

    # Order equality, not set equality: the columns are compared row for row.
    assert_frame_equal(
        by_fingerprint.drop("tx_fingerprint"), by_hash
    )


def test_fixture_hashes_fingerprint_and_order_like_the_tape(
    wallet_factor_fixture,
) -> None:
    """The fixture must exercise the sort key, not tie on null fingerprints.

    A placeholder hash parses to a null ``tx_fingerprint`` (``strict=False``),
    which makes every sort-key comparison tie and lets a broken ordering pass.
    """
    events = extract_wallet_events()
    hashes = events.get_column("transaction_hash")
    assert hashes.null_count() == 0
    for value in hashes.unique().to_list():
        assert isinstance(value, str)
        assert len(value) == 66, value
        assert value.startswith("0x"), value
        assert value[2:] == value[2:].lower(), value
        assert set(value[2:]) <= set("0123456789abcdef"), value

    fingerprinted = events.with_columns(tape_module._fingerprint_expr())
    assert fingerprinted.get_column("tx_fingerprint").null_count() == 0

    # Sorting by the fingerprint is the same row order as sorting by the hash.
    sort_columns = list(tape_module._EVENT_SORT_COLUMNS)
    by_fingerprint = fingerprinted.sort(sort_columns).drop("tx_fingerprint")
    by_hash = fingerprinted.sort(
        [
            "transaction_hash" if column == "tx_fingerprint" else column
            for column in sort_columns
        ]
    ).drop("tx_fingerprint")
    assert_frame_equal(by_fingerprint, by_hash)


def test_streamed_cache_pins_the_wallet_encoding_and_column_types(
    wallet_factor_fixture, tmp_path: Path
) -> None:
    """The production path is DuckDB ``COPY``: pin what it actually writes."""
    import pyarrow.parquet as pq

    destination = tmp_path / "events.parquet"
    extract_wallet_events_to_parquet(destination)

    parquet = pq.ParquetFile(destination)
    metadata = parquet.metadata
    assert metadata.num_row_groups >= 1
    names = [
        metadata.schema.column(index).name
        for index in range(metadata.num_columns)
    ]
    # The pruned contract, not the logical one.
    assert "wallet" in names
    assert "tx_fingerprint" in names
    assert "timestamp_utc" not in names
    assert "transaction_hash" not in names

    wallet_index = names.index("wallet")
    wallet_encodings = {
        encoding
        for group in range(metadata.num_row_groups)
        for encoding in metadata.row_group(group).column(wallet_index).encodings
    }
    assert any("DICTIONARY" in encoding for encoding in wallet_encodings), (
        wallet_encodings
    )

    def physical_type(column: str) -> str:
        return metadata.schema.column(names.index(column)).physical_type

    assert physical_type("log_index") == "INT32"
    assert physical_type("tx_fingerprint") == "INT64"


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
        schema=tape_module._empty_cache_schema()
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


# ---------------------------------------------------------------------------
# Settlement knowledge, resolution basis and inventory completeness
# ---------------------------------------------------------------------------


def test_resolution_time_is_not_settlement_knowledge(wallet_factor_fixture) -> None:
    """A knowable moment is not a published value: the flag says which one it is."""
    ds = wallet_factor_fixture
    settled = extract_wallet_events()
    # Every fixture condition has a genuine result, so the flag is true and the
    # resolution time is still emitted.
    assert settled.get_column("settlement_known").all()
    assert settled.get_column("resolved_ts").null_count() == 0
    assert settled.get_column("yes_settlement").null_count() == 0

    # Upstream withholds the value while the condition still resolves: the
    # resolution time survives, the settlement stays null, and the flag is the
    # only thing that says so.  Nothing is imputed.
    unresolved = pl.read_parquet(ds.results).with_columns(
        pl.lit(None, dtype=pl.Float64).alias("settlement_value")
    )
    empty_settlement = pl.read_parquet(ds.settlement).head(0)
    events = extract_wallet_events(
        settlement_path=empty_settlement, results_path=unresolved
    )

    assert events.height == len(ds.fills) * 2
    assert events.get_column("resolved_ts").null_count() == 0
    assert events.get_column("yes_settlement").null_count() == events.height
    assert events.get_column("token_settlement").null_count() == events.height
    assert events.get_column("settlement_known").null_count() == 0
    assert not events.get_column("settlement_known").any()


def test_postponed_fixture_resolves_no_earlier_than_its_market_end_date(
    wallet_factor_fixture,
) -> None:
    """A stale ``event_date`` must not let a rescheduled market resolve early."""
    ds = wallet_factor_fixture
    condition = "cond-epl-home"
    # The market itself says 2026-10-21; the tape's ``event_date`` is stale
    # (2026-09-16), exactly the shape of the three real postponed fixtures.
    postponed_end = datetime(2026, 10, 21, 19, 0, tzinfo=timezone.utc)
    markets = pl.read_parquet(ds.markets).with_columns(
        pl.when(pl.col("condition_id") == condition)
        .then(pl.lit(postponed_end))
        .otherwise(pl.col("end_date"))
        .alias("end_date")
    )
    tape = pl.read_parquet(ds.tape).with_columns(
        pl.when(pl.col("condition_id") == condition)
        .then(pl.lit(datetime(2026, 9, 16).date()))
        .otherwise(pl.col("event_date"))
        .alias("event_date")
    )

    events = extract_wallet_events(tape_path=tape, markets_path=markets)
    row = events.filter(pl.col("condition_id") == condition).row(0, named=True)

    end_epoch = int(postponed_end.timestamp())
    assert row["resolved_ts"] >= end_epoch
    assert row["resolved_ts"] == end_epoch
    assert row["resolved_ts_utc"] == postponed_end
    # The stale event date plus one day (2026-09-17) is not the basis any more.
    stale_fallback = int(datetime(2026, 9, 17, tzinfo=timezone.utc).timestamp())
    assert row["resolved_ts"] > stale_fallback
    # Settlement knowledge is independent of the resolution time.
    assert row["settlement_known"] is True


def test_market_end_date_is_the_resolution_basis(wallet_factor_fixture) -> None:
    """A market ``end_date`` later than every other bound is the resolution basis."""
    ds = wallet_factor_fixture
    condition = "cond-epl-home"
    # Kickoff 15:00 + 115' observed end is 16:55 and ``event_date + 1 day`` is
    # 2025-03-02T00:00, so a market end later than both still bounds the clock.
    late_end = datetime(2025, 3, 2, 3, 0, tzinfo=timezone.utc)
    markets = pl.read_parquet(ds.markets).with_columns(
        pl.when(pl.col("condition_id") == condition)
        .then(pl.lit(late_end))
        .otherwise(pl.col("end_date"))
        .alias("end_date")
    )
    events = extract_wallet_events(markets_path=markets)
    row = events.filter(pl.col("condition_id") == condition).row(0, named=True)
    assert row["resolved_ts_utc"] == late_end
    assert row["resolved_ts_utc"] > utc("2025-03-02T00:00:00Z")


def test_earlier_market_end_date_never_pulls_resolution_forward(
    wallet_factor_fixture,
) -> None:
    """``end_date`` is a lower bound, never a preference over the day-after floor.

    198 upstream conditions carry no lifecycle row and their ``end_date`` sits
    *before* the resolution basis the earlier rule used, so treating
    ``end_date`` as the basis moved ``resolved_ts`` earlier than the data
    supports.  Both shapes are pinned here.
    """
    ds = wallet_factor_fixture
    condition = "cond-epl-home"
    early_end = datetime(2025, 3, 1, 12, 0, tzinfo=timezone.utc)
    markets = pl.read_parquet(ds.markets).with_columns(
        pl.when(pl.col("condition_id") == condition)
        .then(pl.lit(early_end))
        .otherwise(pl.col("end_date"))
        .alias("end_date")
    )

    # Observed end 16:55 is itself earlier than the day-after floor
    # (2025-03-02T00:00), so the floor wins; the earlier 12:00 ``end_date``
    # still cannot pull the instant forward.
    events = extract_wallet_events(markets_path=markets)
    row = events.filter(pl.col("condition_id") == condition).row(0, named=True)
    assert row["resolved_ts_utc"] == utc("2025-03-02T00:00:00Z")
    assert row["resolved_ts_utc"] > utc("2025-03-01T16:55:00Z")
    assert row["resolved_ts_utc"] > early_end

    # No lifecycle row for that match: the fallback (2025-03-02T00:00) wins,
    # because the earlier ``end_date`` cannot pull it forward either.
    lifecycle = pl.read_parquet(ds.lifecycle).filter(
        pl.col("match_key") != "epl-ars-che-2025-03-01"
    )
    no_lifecycle = extract_wallet_events(lifecycle_path=lifecycle, markets_path=markets)
    row = no_lifecycle.filter(pl.col("condition_id") == condition).row(0, named=True)
    assert row["actual_end_utc"] is None
    assert row["resolved_ts_utc"] == utc("2025-03-02T00:00:00Z")
    assert row["resolved_ts_utc"] > early_end


def test_missing_market_end_date_never_resolves_before_the_day_after(
    wallet_factor_fixture,
) -> None:
    """A coarse lifecycle end cannot resolve a market before the day-after floor.

    The observed end (16:55) sits *before* ``event_date + 1 day``; when the
    market row carries no ``end_date`` the earlier rule resolved at the observed
    end.  The floor applies over both terms, so the instant is the day after the
    event date even though that is later than anything the lifecycle observed.
    """
    ds = wallet_factor_fixture
    condition = "cond-epl-home"
    markets = pl.read_parquet(ds.markets).with_columns(
        pl.when(pl.col("condition_id") == condition)
        .then(pl.lit(None, dtype=pl.Datetime("us", "UTC")))
        .otherwise(pl.col("end_date"))
        .alias("end_date")
    )

    events = extract_wallet_events(markets_path=markets)
    row = events.filter(pl.col("condition_id") == condition).row(0, named=True)

    assert row["actual_end_utc"] == utc("2025-03-01T16:55:00Z")
    assert row["actual_end_utc"] < utc("2025-03-02T00:00:00Z")
    assert row["resolved_ts_utc"] == utc("2025-03-02T00:00:00Z")


def test_null_observed_end_still_resolves_at_the_day_after(
    wallet_factor_fixture,
) -> None:
    """With no observed end and no market end the day-after floor is the basis."""
    ds = wallet_factor_fixture
    condition = "cond-epl-home"
    key = "epl-ars-che-2025-03-01"
    lifecycle = pl.read_parquet(ds.lifecycle).with_columns(
        pl.when(pl.col("match_key") == key)
        .then(pl.lit(None, dtype=pl.Datetime("us", "UTC")))
        .otherwise(pl.col("actual_end_utc"))
        .alias("actual_end_utc")
    )
    markets = pl.read_parquet(ds.markets).with_columns(
        pl.when(pl.col("condition_id") == condition)
        .then(pl.lit(None, dtype=pl.Datetime("us", "UTC")))
        .otherwise(pl.col("end_date"))
        .alias("end_date")
    )

    events = extract_wallet_events(lifecycle_path=lifecycle, markets_path=markets)
    row = events.filter(pl.col("condition_id") == condition).row(0, named=True)

    assert row["actual_end_utc"] is None
    assert row["resolved_ts_utc"] == utc("2025-03-02T00:00:00Z")


def test_no_end_term_resolves_at_the_last_trade(wallet_factor_fixture) -> None:
    """When every end term is null the last fill still bounds the instant."""
    ds = wallet_factor_fixture
    condition = "cond-epl-home"
    key = "epl-ars-che-2025-03-01"
    lifecycle = pl.read_parquet(ds.lifecycle).with_columns(
        pl.when(pl.col("match_key") == key)
        .then(pl.lit(None, dtype=pl.Datetime("us", "UTC")))
        .otherwise(pl.col("actual_end_utc"))
        .alias("actual_end_utc")
    )
    markets = pl.read_parquet(ds.markets).with_columns(
        pl.when(pl.col("condition_id") == condition)
        .then(pl.lit(None, dtype=pl.Datetime("us", "UTC")))
        .otherwise(pl.col("end_date"))
        .alias("end_date")
    )
    tape = pl.read_parquet(ds.tape).with_columns(
        pl.when(pl.col("condition_id") == condition)
        .then(pl.lit(None, dtype=pl.Date))
        .otherwise(pl.col("event_date"))
        .alias("event_date")
    )

    events = extract_wallet_events(
        tape_path=tape, lifecycle_path=lifecycle, markets_path=markets
    )
    row = events.filter(pl.col("condition_id") == condition).row(0, named=True)

    assert row["event_date"] is None
    assert row["resolved_ts_utc"] == utc("2025-03-01T16:15:00Z")
    assert row["resolved_ts_utc"] > utc("2025-03-01T15:00:00Z")


def test_rescheduled_market_end_date_later_than_the_floor_is_the_basis(
    wallet_factor_fixture,
) -> None:
    """A postponed fixture resolves at its ``end_date``, after the day-after floor."""
    ds = wallet_factor_fixture
    condition = "cond-epl-draw"
    rescheduled_end = datetime(2026, 10, 22, 19, 0, tzinfo=timezone.utc)
    floor = utc("2026-09-08T00:00:00Z")
    markets = pl.read_parquet(ds.markets).with_columns(
        pl.when(pl.col("condition_id") == condition)
        .then(pl.lit(rescheduled_end))
        .otherwise(pl.col("end_date"))
        .alias("end_date")
    )
    tape = pl.read_parquet(ds.tape).with_columns(
        pl.when(pl.col("condition_id") == condition)
        .then(pl.lit(datetime(2026, 9, 7).date()))
        .otherwise(pl.col("event_date"))
        .alias("event_date")
    )

    events = extract_wallet_events(tape_path=tape, markets_path=markets)
    row = events.filter(pl.col("condition_id") == condition).row(0, named=True)

    assert row["resolved_ts_utc"] == rescheduled_end
    assert row["resolved_ts_utc"] > floor


def test_half_published_settlement_is_not_known(wallet_factor_fixture) -> None:
    """``settlement_known`` needs both published sides, as ``coverage`` counts them."""
    ds = wallet_factor_fixture
    results = pl.read_parquet(ds.results)
    yes_only = results.filter(pl.col("selection_index") == 0)
    no_only = results.filter(pl.col("selection_index") == 1)
    # The stored index keeps the absent side null, exactly as the builder does.
    no_side_missing = pl.read_parquet(ds.settlement).with_columns(
        pl.lit(None, dtype=pl.Float64).alias("no_settlement")
    )
    yes_side_missing = pl.read_parquet(ds.settlement).with_columns(
        pl.lit(None, dtype=pl.Float64).alias("yes_settlement")
    )

    # YES only: the value survives, the flag does not claim a settled market.
    events = extract_wallet_events(
        settlement_path=no_side_missing, results_path=yes_only
    )
    assert events.get_column("settlement_known").null_count() == 0
    assert not events.get_column("settlement_known").any()
    assert events.get_column("yes_settlement").null_count() == 0

    # NO only: the unchanged derivation still pins YES to ``1 - NO`` and the
    # flag stays false, because half a market is not a settlement.
    events = extract_wallet_events(
        settlement_path=yes_side_missing, results_path=no_only
    )
    assert not events.get_column("settlement_known").any()
    no_legs = pl.read_parquet(ds.results).filter(pl.col("selection_index") == 1)
    published = dict(
        zip(
            no_legs.get_column("market_id").to_list(),
            no_legs.get_column("settlement_value").to_list(),
        )
    )
    for row in events.select("condition_id", "yes_settlement").unique().to_dicts():
        assert row["yes_settlement"] == pytest.approx(
            1.0 - published[row["condition_id"]]
        )

    # Both sides published: every fixture condition is settled.
    assert extract_wallet_events().get_column("settlement_known").all()


def test_wallet_inventory_completeness_flags_naked_sells(
    wallet_factor_fixture,
) -> None:
    ds = wallet_factor_fixture
    events = extract_wallet_events()
    table = wallet_inventory_completeness(events)

    assert table.columns == [
        "wallet",
        "buy_tokens",
        "sell_tokens",
        "naked_tokens",
        "naked_notional_usd",
        "n_no_buy_pairs",
        "n_both_legs_naked_pairs",
        "naked_share",
        "cause",
    ]
    assert table.height == len(ds.wallets)
    assert table.get_column("wallet").to_list() == sorted(ds.wallets)
    # Nothing in the tape identifies a conversion, so the cause is never guessed.
    assert table.get_column("cause").unique().to_list() == ["unknown"]

    rows = by_wallet(table.to_dicts())

    # A pure seller: every token sold is absent from its on-tape inventory.
    charlie = rows["0xcharlie"]
    assert approx(charlie["naked_tokens"], charlie["sell_tokens"], 1e-4)
    assert charlie["naked_notional_usd"] > 0.0
    assert charlie["naked_share"] == 1.0
    assert charlie["n_no_buy_pairs"] >= 1
    assert charlie["n_both_legs_naked_pairs"] >= 1

    # A partly covered wallet: some tokens are on the tape, some are not.
    alpha = rows["0xalpha"]
    assert 0.0 < alpha["naked_share"] < 1.0
    assert alpha["naked_tokens"] < alpha["sell_tokens"]
    assert alpha["n_no_buy_pairs"] >= 1

    # A fully covered slice: the fixture's alpha buys 1400 USD of cond-fl1-home
    # YES and only later sells 1100 USD of the same token, so nothing is naked.
    covered = wallet_inventory_completeness(
        events.filter(
            (pl.col("wallet") == "0xalpha")
            & (pl.col("condition_id") == "cond-fl1-home")
        )
    )
    assert covered.height == 1
    matched = covered.row(0, named=True)
    assert matched["naked_tokens"] == 0.0
    assert matched["naked_notional_usd"] == 0.0
    assert matched["naked_share"] == 0.0
    assert matched["n_no_buy_pairs"] == 0
    assert matched["n_both_legs_naked_pairs"] == 0
    assert matched["cause"] == "unknown"
    # No hidden buys were invented: the buy leg is the fixture's own notional.
    assert approx(matched["buy_tokens"], 1400.0 / 0.62, 1e-4)
    assert approx(matched["sell_tokens"], 1100.0 / 0.64, 1e-4)

    # A wallet with buys but no sells has no share at all, rather than zero.
    buys_only = wallet_inventory_completeness(
        events.filter(
            (pl.col("wallet") == "0xalpha")
            & (pl.col("condition_id") == "cond-epl-home")
        )
    ).row(0, named=True)
    assert buys_only["sell_tokens"] == 0.0
    assert buys_only["naked_tokens"] == 0.0
    assert buys_only["naked_share"] is None


def test_wallet_inventory_completeness_keeps_an_empty_contract() -> None:
    empty = pl.DataFrame(schema=tape_module._empty_event_schema())
    table = wallet_inventory_completeness(empty)
    assert table.height == 0
    assert table.schema == {
        "wallet": pl.Utf8,
        "buy_tokens": pl.Float64,
        "sell_tokens": pl.Float64,
        "naked_tokens": pl.Float64,
        "naked_notional_usd": pl.Float64,
        "n_no_buy_pairs": pl.Int64,
        "n_both_legs_naked_pairs": pl.Int64,
        "naked_share": pl.Float64,
        "cause": pl.Utf8,
    }


def test_event_cache_gate_rebuilds_when_the_markets_fingerprint_changes(
    wallet_factor_fixture, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A markets edit moves ``factor_data_version``, so the cache is rebuilt.

    ``resolved_ts`` reads ``config.MARKETS.end_date``; the on-disk event cache
    keys its reuse decision on ``factor_data_version`` (stored in the sidecar),
    so the markets input must invalidate a cache built from other markets.

    The markets table is a shared session input, so the edit goes to a private
    copy and the configuration is pointed at it.
    """
    from backend import config
    from backend.data.factors import store as store_module
    from backend.data.versions import factor_data_version

    cache = Path(config.TRADER_TAPE_EVENTS_PATH)
    store_module._ensure_events_cache()
    baseline = factor_data_version()

    calls: list[int] = []
    real_extract = store_module.extract_wallet_events_to_parquet

    def counting(*args, **kwargs):
        calls.append(1)
        return real_extract(*args, **kwargs)

    monkeypatch.setattr(store_module, "extract_wallet_events_to_parquet", counting)

    # Unchanged markets: the gate accepts the cache without re-extracting.
    store_module._ensure_events_cache()
    assert calls == []

    # A markets edit that only moves the published end_date later.
    markets = tmp_path / "markets_end_date_later.parquet"
    later = pl.read_parquet(config.MARKETS).with_columns(
        (pl.col("end_date") + pl.duration(days=1)).alias("end_date")
    )
    later.write_parquet(markets)
    monkeypatch.setattr(config, "MARKETS", markets)
    edited = factor_data_version()
    assert edited != baseline

    store_module._ensure_events_cache()
    assert calls
    payload = json.loads(store_module._events_meta_path(cache).read_text())
    assert payload["data_version"] == edited

