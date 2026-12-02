"""The shared parquet writer: zstd-3 by default, codec override, atomicity.

Every file is written under ``tmp_path``; nothing here reads the sibling
repository, ``var/`` or the network.  The zstd size gate is opt-in behind
``HTF_SLOW`` because it builds a three-million-row frame.
"""

from __future__ import annotations

import os
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from backend.data._parquet import read_metadata, write_table


def _small_table() -> pa.Table:
    return pa.table(
        {
            "instrument_id": pa.array(["a-YES.POLYMARKET", "b-NO.POLYMARKET"]),
            "ts_event": pa.array([1_700_000_000_000_000_000, 1_700_000_060_000_000_000]),
            "close": pa.array([0.42, 0.57]),
        }
    )


def _column_codec(path: Path, column: int = 0) -> str:
    return pq.ParquetFile(path).metadata.row_group(0).column(column).compression


def test_default_write_uses_zstd(tmp_path: Path) -> None:
    path = write_table(_small_table(), tmp_path / "default.parquet")

    assert _column_codec(path) == "ZSTD"
    assert _column_codec(path, column=1) == "ZSTD"


def test_round_trip_preserves_values(tmp_path: Path) -> None:
    table = _small_table()
    path = write_table(table, tmp_path / "roundtrip.parquet")

    assert pq.read_table(path).equals(table)


def test_explicit_snappy_override(tmp_path: Path) -> None:
    table = _small_table()
    path = write_table(table, tmp_path / "snappy.parquet", compression="snappy")

    assert _column_codec(path) == "SNAPPY"
    assert pq.read_table(path).equals(table)


def test_schema_metadata_survives_atomic_write(tmp_path: Path) -> None:
    target = tmp_path / "meta" / "artifact.parquet"
    write_table(
        _small_table(),
        target,
        {"data_version": "abc123", "builder_version": "bars-v7"},
    )

    assert read_metadata(target)["data_version"] == "abc123"
    assert read_metadata(target)["builder_version"] == "bars-v7"
    # The atomic temp file is replaced, never left behind.
    assert [p.name for p in target.parent.iterdir()] == [target.name]


def _realistic_frame(*, instruments: int = 500, rows: int = 3_000_000) -> pa.Table:
    """A pinned, 29-column tape-shaped frame (three million rows).

    Shapes the real writer sees: contiguous per-instrument minutes, a random
    walk on the 0.01 price grid, low-cardinality text and a handful of hash
    columns.  A hex-heavy eight-column frame is not representative and does
    not reproduce the measured zstd saving.
    """
    rng = np.random.default_rng(20260101)
    minutes = rows // instruments
    n = instruments * minutes
    instrument = np.repeat(np.arange(instruments), minutes)
    minute = np.tile(np.arange(minutes), instruments)
    ts = (
        1_700_000_000_000_000_000
        + instrument.astype(np.int64) * 86_400_000_000_000
        + minute.astype(np.int64) * 60_000_000_000
    )

    steps = rng.choice([-0.01, 0.0, 0.0, 0.01], size=n).astype(np.float64)
    close = np.round(np.clip(0.5 + np.cumsum(steps), 0.01, 0.99), 2)
    open_ = np.round(np.concatenate([close[:1], close[:-1]]), 2)
    jitter = np.round(rng.random(n) * 0.01, 2)
    high = np.round(np.minimum(0.99, np.maximum(open_, close) + jitter), 2)
    low = np.round(np.maximum(0.01, np.minimum(open_, close) - jitter), 2)

    match_keys = [
        f"epl-t{i:03d}-u{i:03d}-2025-03-{1 + i % 28:02d}" for i in range(instruments)
    ]
    conditions = [f"cond-{i:05d}" for i in range(instruments)]
    identifiers = [f"{key}-HOME-YES.POLYMARKET" for key in match_keys]
    dates = [f"2025-03-{1 + i % 28:02d}" for i in range(instruments)]
    wallets = np.array([f"0x{c:040x}" for c in range(1500)])
    hashes = np.array([f"{c:064x}" for c in range(200_000)])

    return pa.table(
        {
            "instrument_id": pa.array(np.array(identifiers)[instrument]),
            "bar_type": pa.array(
                np.where(
                    rng.random(n) < 0.9,
                    "epl-m0001-HOME-YES.POLYMARKET-1-MINUTE-LAST-EXTERNAL",
                    "epl-m0001-HOME-YES.POLYMARKET-5-MINUTE-LAST-INTERNAL"
                    "@1-MINUTE-LAST-EXTERNAL",
                )
            ),
            "ts_event": pa.array(ts),
            "ts_init": pa.array(ts + 1_000_000),
            "open": pa.array(open_),
            "high": pa.array(high),
            "low": pa.array(low),
            "close": pa.array(close),
            "volume": pa.array(np.round(rng.lognormal(4, 1.2, n), 2)),
            "trade_count": pa.array(rng.integers(1, 40, n)),
            "source": pa.array(["polymarket_epl_tape"] * n),
            "data_version": pa.array(
                ["9f2c1b7ad4e3560c8b1a4f7d2e5c9a0b3d6f8e1c4a7b0d2e5f8a1c3b6d9e0f2a"] * n
            ),
            "condition_id": pa.array(np.array(conditions)[instrument]),
            "match_key": pa.array(np.array(match_keys)[instrument]),
            "leg": pa.array(np.array(["home", "draw", "away"])[rng.choice(3, n, p=[0.5, 0.2, 0.3])]),
            "league": pa.array(
                np.array(["epl", "lal", "bun", "fl1"])[rng.choice(4, n, p=[0.5, 0.2, 0.2, 0.1])]
            ),
            "price_yes": pa.array(close),
            "usd_amount": pa.array(np.round(rng.lognormal(3.5, 1.5, n), 4)),
            "token_amount": pa.array(np.round(rng.lognormal(4.0, 1.5, n), 6)),
            "side_yes": pa.array(rng.choice([-1, 1], n).astype(np.int8)),
            "maker": pa.array(wallets[rng.choice(1500, n)]),
            "taker": pa.array(wallets[rng.choice(1500, n)]),
            "maker_direction": pa.array(np.array(["BUY", "SELL"])[rng.choice(2, n)]),
            "taker_direction": pa.array(np.array(["BUY", "SELL"])[rng.choice(2, n)]),
            "nonusdc_side": pa.array(np.array(["YES", "NO"])[rng.choice(2, n, p=[0.6, 0.4])]),
            "signed_usd": pa.array(np.round(rng.normal(0, 500, n), 2)),
            "log_index": pa.array(rng.integers(0, 60, n)),
            "transaction_hash": pa.array(hashes[rng.choice(200_000, n)]),
            "event_date": pa.array(np.array(dates)[instrument]),
        }
    )


@pytest.mark.skipif(
    not os.environ.get("HTF_SLOW"),
    reason="3M-row compression measurement; set HTF_SLOW=1 to run",
)
def test_zstd_size_gate_on_realistic_frame(tmp_path: Path) -> None:
    table = _realistic_frame()

    assert table.num_rows >= 3_000_000
    assert len(table.column_names) == 29

    snappy_path = write_table(table, tmp_path / "snappy.parquet", compression="snappy")
    zstd_path = write_table(table, tmp_path / "zstd.parquet")

    snappy_size = snappy_path.stat().st_size
    zstd_size = zstd_path.stat().st_size
    assert zstd_size <= 0.75 * snappy_size, (zstd_size, snappy_size)
    # The saving may not cost fidelity: the zstd file reads back identically.
    assert pq.read_table(zstd_path).equals(pq.read_table(snappy_path))
