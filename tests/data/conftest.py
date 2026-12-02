"""Synthetic, offline fixtures for the data layer.

Each test gets its own ``tmp_path`` ``var/`` directory and the configuration
paths are monkeypatched so nothing reads or writes the real sibling repository.
The wallet-level inputs are written once per session and shared read-only (the
data version hashes their mtimes), while every test keeps a private ``var/``.
All timestamps are UTC.
"""

from __future__ import annotations

import copy
import gzip
import hashlib
import json
import shutil
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from backend import config


def utc(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(timezone.utc)


def tx_hash(*parts: object) -> str:
    """A valid Polymarket-shaped transaction hash for the fixture rows.

    Real hashes are ``0x`` + 64 lowercase hex digits, and
    ``tape._fingerprint_expr`` reads the top 64 bits of exactly that shape; a
    placeholder like ``"tx1"`` yields a null fingerprint, so every fixture sort
    would tie on nulls and never exercise the cache's ordering key.  SHA-256
    over the given parts is deterministic -- no randomness, no clock -- and
    differs per row.
    """
    seed = ":".join(str(part) for part in parts)
    return "0x" + hashlib.sha256(seed.encode()).hexdigest()


def _write(path: Path, table: pa.Table) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(table, path)
    return path


def _tape_table(rows: list[dict]) -> pa.Table:
    schema = pa.schema(
        [
            pa.field("condition_id", pa.string()),
            pa.field("timestamp", pa.int64()),
            pa.field("log_index", pa.int64()),
            pa.field("transaction_hash", pa.string()),
            pa.field("price_yes", pa.float64()),
            pa.field("usd_amount", pa.float64()),
            pa.field("token_amount", pa.float64()),
            pa.field("match_key", pa.string()),
            pa.field("leg", pa.string()),
            pa.field("side_yes", pa.int8()),
        ]
    )
    return pa.Table.from_pylist(rows, schema=schema)


def _markets_table(rows: list[dict]) -> pa.Table:
    schema = pa.schema(
        [
            pa.field("id", pa.string()),
            pa.field("slug", pa.string()),
            pa.field("condition_id", pa.string()),
            pa.field("token1", pa.string()),
            pa.field("token2", pa.string()),
            pa.field("answer1", pa.string()),
            pa.field("answer2", pa.string()),
            pa.field("event_slug", pa.string()),
            pa.field("question", pa.string()),
            pa.field("end_date", pa.timestamp("us", tz="UTC")),
            pa.field("closed", pa.int8()),
            pa.field("updated_at", pa.timestamp("us", tz="UTC")),
        ]
    )
    return pa.Table.from_pylist(rows, schema=schema)


def _results_table(rows: list[dict]) -> pa.Table:
    schema = pa.schema(
        [
            pa.field("market_id", pa.string()),
            pa.field("selection_index", pa.int64()),
            pa.field("settlement_value", pa.float64()),
            pa.field("market_type", pa.string()),
            pa.field("league", pa.string()),
            pa.field("event_date", pa.date32()),
            pa.field("home_name", pa.string()),
            pa.field("away_name", pa.string()),
            pa.field("end_date", pa.timestamp("us", tz="UTC")),
        ]
    )
    return pa.Table.from_pylist(rows, schema=schema)


def _events_table(rows: list[dict]) -> pa.Table:
    schema = pa.schema(
        [
            pa.field("match_key", pa.string()),
            pa.field("league", pa.string()),
            pa.field("event_date", pa.date32()),
            pa.field("home_name", pa.string()),
            pa.field("away_name", pa.string()),
        ]
    )
    return pa.Table.from_pylist(rows, schema=schema)


def _fixture_map_table(rows: list[dict]) -> pa.Table:
    schema = pa.schema(
        [
            pa.field("match_key", pa.string()),
            pa.field("league", pa.string()),
            pa.field("match_id", pa.string()),
            pa.field("espn_event_id", pa.string()),
            pa.field("orientation", pa.string()),
            pa.field("kickoff_utc", pa.timestamp("us", tz="UTC")),
            pa.field("result_kickoff_utc", pa.timestamp("us", tz="UTC")),
            pa.field("result_date", pa.date32()),
        ]
    )
    return pa.Table.from_pylist(rows, schema=schema)


@dataclass
class Dataset:
    root: Path
    var: Path
    tape: Path
    football_tape: Path
    markets: Path
    results: Path
    events: Path
    fixture_map: Path
    summary_dir: Path

    # Instrument ids for the two synthetic conditions.
    yes_id: str
    no_id: str
    draw_yes_id: str
    tape_only_id: str
    mismatch_id: str


@pytest.fixture()
def dataset(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Dataset:
    root = tmp_path / "data"
    var = tmp_path / "var"
    tape = root / "polymarket/epl/epl_moneyline_tape.parquet"
    football_tape = root / "polymarket/football/football_moneyline_tape.parquet"
    markets = root / "polymarket/sii/markets.parquet"
    results = root / "results/polymarket_markets.parquet"
    events = root / "results/polymarket_events.parquet"
    fixture_map = root / "events/fixture_map.parquet"
    summary_dir = root / "events/espn/summary"

    # condition 1 (home leg): three active minutes out of four
    home_rows = [
        dict(
            condition_id="cond-home",
            timestamp=100 * 60 + 5,
            log_index=0,
            transaction_hash=tx_hash("dataset", 1),
            price_yes=0.40,
            usd_amount=10.0,
            token_amount=25.0,
            match_key="epl-aaa-bbb-2024-10-19",
            leg="home",
            side_yes=1,
        ),
        dict(
            condition_id="cond-home",
            timestamp=100 * 60 + 15,
            log_index=1,
            transaction_hash=tx_hash("dataset", 2),
            price_yes=0.42,
            usd_amount=5.0,
            token_amount=12.0,
            match_key="epl-aaa-bbb-2024-10-19",
            leg="home",
            side_yes=1,
        ),
        dict(
            condition_id="cond-home",
            timestamp=101 * 60 + 1,
            log_index=0,
            transaction_hash=tx_hash("dataset", 3),
            price_yes=0.38,
            usd_amount=7.0,
            token_amount=18.0,
            match_key="epl-aaa-bbb-2024-10-19",
            leg="home",
            side_yes=-1,
        ),
        dict(
            condition_id="cond-home",
            timestamp=103 * 60 + 10,
            log_index=0,
            transaction_hash=tx_hash("dataset", 4),
            price_yes=0.41,
            usd_amount=3.0,
            token_amount=7.0,
            match_key="epl-aaa-bbb-2024-10-19",
            leg="home",
            side_yes=1,
        ),
    ]
    draw_rows = [
        dict(
            condition_id="cond-draw",
            timestamp=200 * 60,
            log_index=0,
            transaction_hash=tx_hash("dataset", 5),
            price_yes=0.55,
            usd_amount=4.0,
            token_amount=8.0,
            match_key="epl-ccc-ddd-2024-10-20",
            leg="draw",
            side_yes=1,
        )
    ]
    tape_only_rows = [
        dict(
            condition_id="cond-tape-only",
            timestamp=300 * 60,
            log_index=0,
            transaction_hash=tx_hash("dataset", 6),
            price_yes=0.50,
            usd_amount=1.0,
            token_amount=2.0,
            match_key="epl-eee-fff-2024-10-21",
            leg="home",
            side_yes=1,
        )
    ]
    mismatch_rows = [
        dict(
            condition_id="cond-mismatch",
            timestamp=400 * 60,
            log_index=0,
            transaction_hash=tx_hash("dataset", 7),
            price_yes=0.60,
            usd_amount=1.0,
            token_amount=2.0,
            match_key="epl-ggg-hhh-2024-10-22",
            leg="home",
            side_yes=1,
        )
    ]
    _write(tape, _tape_table(home_rows + draw_rows + tape_only_rows + mismatch_rows))
    # The football tape repeats the EPL conditions verbatim, exactly as the real
    # tapes overlap: the index must count each condition from one chosen tape.
    _write(football_tape, _tape_table(home_rows))

    market_rows = [
        dict(
            id="1",
            slug="epl-aaa-bbb-2024-10-19-aaa",
            condition_id="cond-home",
            token1="token-yes-home",
            token2="token-no-home",
            answer1="Yes",
            answer2="No",
            event_slug="epl-aaa-bbb-2024-10-19",
            question="Will Aaa FC win on 2024-10-19?",
            end_date=utc("2024-10-19T16:30:00Z"),
            closed=1,
            updated_at=utc("2024-10-20T09:00:00Z"),
        ),
        # duplicate row for the same condition: the smaller id must win
        dict(
            id="9",
            slug="epl-aaa-bbb-2024-10-19-aaa",
            condition_id="cond-home",
            token1="token-yes-home-dup",
            token2="token-no-home-dup",
            answer1="Yes",
            answer2="No",
            event_slug="epl-aaa-bbb-2024-10-19",
            question="duplicate row",
            end_date=utc("2024-10-19T16:30:00Z"),
            closed=1,
            updated_at=utc("2024-10-20T09:00:00Z"),
        ),
        dict(
            id="2",
            slug="epl-ccc-ddd-2024-10-20-draw",
            condition_id="cond-draw",
            token1="token-yes-draw",
            token2="token-no-draw",
            answer1="Yes",
            answer2="No",
            event_slug="epl-ccc-ddd-2024-10-20",
            question="Will Aaa FC vs. Bbb FC end in a draw?",
            end_date=utc("2024-10-20T16:30:00Z"),
            closed=0,
            updated_at=None,
        ),
        # market without tape rows: excluded by the tape join
        dict(
            id="3",
            slug="epl-iii-jjj-2024-10-23-iii",
            condition_id="cond-market-only",
            token1="token-yes-market",
            token2="token-no-market",
            answer1="Yes",
            answer2="No",
            event_slug="epl-iii-jjj-2024-10-23",
            question="No tape",
            end_date=utc("2024-10-23T16:30:00Z"),
            closed=0,
            updated_at=None,
        ),
        # tape condition whose event is not a moneyline market: excluded
        dict(
            id="4",
            slug="epl-ggg-hhh-2024-10-22-more-markets-home",
            condition_id="cond-mismatch",
            token1="token-yes-mismatch",
            token2="token-no-mismatch",
            answer1="Yes",
            answer2="No",
            event_slug="epl-ggg-hhh-2024-10-22-more-markets",
            question="Not a moneyline leg",
            end_date=utc("2024-10-22T16:30:00Z"),
            closed=0,
            updated_at=None,
        ),
    ]
    _write(markets, _markets_table(market_rows))

    result_rows = [
        dict(
            market_id="cond-home",
            selection_index=0,
            settlement_value=1.0,
            market_type="moneyline",
            league="epl",
            event_date=datetime(2024, 10, 19).date(),
            home_name="Aaa FC",
            away_name="Bbb FC",
            end_date=utc("2024-10-19T16:30:00Z"),
        ),
        dict(
            market_id="cond-home",
            selection_index=1,
            settlement_value=0.0,
            market_type="moneyline",
            league="epl",
            event_date=datetime(2024, 10, 19).date(),
            home_name="Aaa FC",
            away_name="Bbb FC",
            end_date=utc("2024-10-19T16:30:00Z"),
        ),
        # one-sided publication: the NO value must stay unknown
        dict(
            market_id="cond-only-yes",
            selection_index=0,
            settlement_value=1.0,
            market_type="moneyline",
            league="epl",
            event_date=datetime(2024, 10, 24).date(),
            home_name="Only",
            away_name="Yes",
            end_date=utc("2024-10-24T16:30:00Z"),
        ),
    ]
    _write(results, _results_table(result_rows))

    event_rows = [
        dict(
            match_key="epl-aaa-bbb-2024-10-19",
            league="epl",
            event_date=datetime(2024, 10, 19).date(),
            home_name="Aaa FC",
            away_name="Bbb FC",
        ),
        dict(
            match_key="epl-ccc-ddd-2024-10-20",
            league="epl",
            event_date=datetime(2024, 10, 20).date(),
            home_name="Ccc FC",
            away_name="Ddd FC",
        ),
    ]
    _write(events, _events_table(event_rows))

    fixture_rows = [
        dict(
            match_key="epl-aaa-bbb-2024-10-19",
            league="epl",
            match_id="m1",
            espn_event_id="111",
            orientation="normal",
            kickoff_utc=utc("2024-10-19T14:00:00Z"),
            result_kickoff_utc=utc("2024-10-19T14:00:00Z"),
            result_date=datetime(2024, 10, 19).date(),
        ),
        dict(
            match_key="epl-incomplete-2024-10-21",
            league="epl",
            match_id="m2",
            espn_event_id="222",
            orientation="normal",
            kickoff_utc=utc("2024-10-21T14:00:00Z"),
            result_kickoff_utc=utc("2024-10-21T14:00:00Z"),
            result_date=datetime(2024, 10, 21).date(),
        ),
        dict(
            match_key="epl-missing-2024-10-22",
            league="epl",
            match_id="m3",
            espn_event_id="333",
            orientation="normal",
            kickoff_utc=utc("2024-10-22T14:00:00Z"),
            result_kickoff_utc=utc("2024-10-22T14:00:00Z"),
            result_date=datetime(2024, 10, 22).date(),
        ),
    ]
    _write(fixture_map, _fixture_map_table(fixture_rows))

    summary_dir.mkdir(parents=True, exist_ok=True)
    with gzip.open(summary_dir / "epl_111.json.gz", "wt", encoding="utf-8") as handle:
        json.dump(
            {
                "keyEvents": [
                    {
                        "type": {"type": "kickoff"},
                        "wallclock": "2024-10-19T14:00:00Z",
                    },
                    {
                        "type": {"type": "goal"},
                        "wallclock": "2024-10-19T14:31:00Z",
                    },
                    {
                        "type": {"type": "end-regular-time"},
                        "wallclock": "2024-10-19T15:50:00Z",
                    },
                ]
            },
            handle,
        )
    # incomplete: kickoff only, no end-regular-time
    with gzip.open(summary_dir / "epl_222.json.gz", "wt", encoding="utf-8") as handle:
        json.dump(
            {
                "keyEvents": [
                    {"type": {"type": "kickoff"}, "wallclock": "2024-10-21T14:05:00Z"}
                ]
            },
            handle,
        )

    monkeypatch.setattr(config, "DATA_ROOT", root)
    monkeypatch.setattr(config, "VAR_DIR", var)
    monkeypatch.setattr(config, "EPL_TAPE", tape)
    monkeypatch.setattr(config, "FOOTBALL_TAPE", football_tape)
    monkeypatch.setattr(config, "MARKETS", markets)
    monkeypatch.setattr(config, "POLYMARKET_MARKETS", results)
    monkeypatch.setattr(config, "POLYMARKET_EVENTS", events)
    monkeypatch.setattr(config, "FIXTURE_MAP", fixture_map)
    monkeypatch.setattr(config, "ESPN_SUMMARY_DIR", summary_dir)
    monkeypatch.setattr(config, "BARS_DIR", var / "bars")
    monkeypatch.setattr(config, "CATALOG_DIR", var / "catalog")
    monkeypatch.setattr(config, "LIFECYCLE_PATH", var / "lifecycle/match_lifecycle.parquet")
    monkeypatch.setattr(config, "SETTLEMENT_PATH", var / "settlement/settlement.parquet")
    monkeypatch.setattr(config, "INDEX_PATH", var / "instruments/instruments.parquet")
    monkeypatch.setattr(config, "DATA_VERSIONS_PATH", var / "data_versions.json")
    # Generated state and read-only siblings must never resolve to the real
    # checkout, even when a test forgets to set them itself.
    monkeypatch.setattr(config, "MATCH_EVENTS", root / "events/match_events.parquet")
    monkeypatch.setattr(config, "BOOKS_DIR", root / "cache/orderbooks_compact")
    monkeypatch.setattr(config, "RUNS_DIR", var / "runs")
    monkeypatch.setattr(config, "APP_DB", var / "app.db")
    monkeypatch.setattr(config, "SIGNAL_CACHE_DIR", var / "cache/signals")
    monkeypatch.setattr(config, "LOGS_DIR", var / "logs")

    return Dataset(
        root=root,
        var=var,
        tape=tape,
        football_tape=football_tape,
        markets=markets,
        results=results,
        events=events,
        fixture_map=fixture_map,
        summary_dir=summary_dir,
        yes_id="epl-aaa-bbb-2024-10-19-aaa-YES.POLYMARKET",
        no_id="epl-aaa-bbb-2024-10-19-aaa-NO.POLYMARKET",
        draw_yes_id="epl-ccc-ddd-2024-10-20-draw-YES.POLYMARKET",
        tape_only_id="epl-eee-fff-2024-10-21-eee-YES.POLYMARKET",
        mismatch_id="epl-ggg-hhh-2024-10-22-more-markets-home-YES.POLYMARKET",
    )


# ---------------------------------------------------------------------------
# Wallet-level factor fixtures
#
# The factor model reads maker and taker from every fill and explodes it into
# two wallet events, so its tape carries wallet columns the bar tests do not
# need.  ``_tape_table`` above stays untouched: adding columns there would
# break every existing fixture for no gain.  This second generator writes its
# own football tape plus the results, lifecycle and settlement it joins to.
# ---------------------------------------------------------------------------

WALLET_FACTOR_LEAGUES: tuple[str, ...] = ("epl", "lal", "bun", "fl1")

# Six wallets, eight conditions across four leagues, both pre-match and
# in-play fills.  Every wallet trades at least two leagues so shrinkage has
# something to shrink towards.
WALLET_FACTOR_WALLETS: tuple[str, ...] = (
    "0xalpha",
    "0xbravo",
    "0xcharlie",
    "0xdelta",
    "0xecho",
    "0xfoxtrot",
)


def _wallet_tape_table(rows: list[dict]) -> pa.Table:
    schema = pa.schema(
        [
            pa.field("condition_id", pa.string()),
            pa.field("timestamp", pa.int64()),
            pa.field("log_index", pa.int64()),
            pa.field("transaction_hash", pa.string()),
            pa.field("price_yes", pa.float64()),
            pa.field("usd_amount", pa.float64()),
            pa.field("token_amount", pa.float64()),
            pa.field("match_key", pa.string()),
            pa.field("leg", pa.string()),
            pa.field("side_yes", pa.int8()),
            # Wallet side of the fill.  One tape row is one match between a
            # maker and a taker; ``signed_usd`` is positive when the named
            # wallet buys the named token and negative when it sells it.
            pa.field("maker", pa.string()),
            pa.field("taker", pa.string()),
            pa.field("maker_direction", pa.string()),
            pa.field("taker_direction", pa.string()),
            pa.field("nonusdc_side", pa.string()),
            pa.field("signed_usd", pa.float64()),
            pa.field("event_date", pa.date32()),
        ]
    )
    return pa.Table.from_pylist(rows, schema=schema)


def _wallet_fill(
    *,
    match: dict,
    minute_offset: int,
    maker: str,
    taker: str,
    taker_direction: str,
    token: str,
    usd_amount: float,
    price_yes: float,
    log_index: int,
) -> dict:
    """One tape row with every derived field computed once, not guessed."""
    token_price = price_yes if token == "YES" else 1.0 - price_yes
    if token_price <= 0.0:
        raise ValueError("token price must be positive")
    # ``side_yes`` is the YES-normalised direction the bar builder uses:
    # buying NO is selling YES at the same price.
    token_sign = 1 if token == "YES" else -1
    direction_sign = 1 if taker_direction == "BUY" else -1
    return {
        "condition_id": match["condition_id"],
        "timestamp": int(
            (match["kickoff"] + timedelta(minutes=minute_offset)).timestamp()
        ),
        "log_index": log_index,
        "transaction_hash": tx_hash(match["match_key"], log_index),
        "price_yes": price_yes,
        "usd_amount": usd_amount,
        "token_amount": round(usd_amount / token_price, 6),
        "match_key": match["match_key"],
        "leg": match["leg"],
        "side_yes": token_sign * direction_sign,
        "maker": maker,
        "taker": taker,
        "maker_direction": "SELL" if taker_direction == "BUY" else "BUY",
        "taker_direction": taker_direction,
        "nonusdc_side": token,
        "signed_usd": round(direction_sign * usd_amount, 6),
        "event_date": match["event_date"],
    }


@dataclass
class WalletFactorDataset:
    root: Path
    var: Path
    tape: Path
    results: Path
    lifecycle: Path
    settlement: Path
    markets: Path
    wallets: tuple[str, ...]
    matches: list[dict]
    fills: list[dict]


def _write_wallet_factor_dataset(root: Path, var: Path) -> WalletFactorDataset:
    """Write the wallet-level inputs once, under ``root`` and ``var``.

    Every price, timestamp and settlement value is written here explicitly;
    nothing is random and nothing reaches the network or the sibling repo.  The
    caller owns ``root``/``var`` and decides their lifetime: the session fixture
    below writes them once per session and every test points its configuration
    at them instead of copying the inputs, because the data version hashes the
    input ``(path, size, mtime_ns)`` and a per-test copy would go stale.
    """
    tape = root / "polymarket/football/football_moneyline_tape.parquet"
    epl_tape = root / "polymarket/epl/epl_moneyline_tape.parquet"
    results = root / "results/polymarket_markets.parquet"
    markets = root / "polymarket/sii/markets.parquet"
    lifecycle = var / "lifecycle/match_lifecycle.parquet"
    settlement = var / "settlement/settlement.parquet"

    def _utc(text: str) -> datetime:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))

    matches: list[dict] = [
        {
            "match_key": "epl-ars-che-2025-03-01",
            "league": "epl",
            "leg": "home",
            "condition_id": "cond-epl-home",
            "slug": "epl-ars-che-2025-03-01-ars",
            "home_name": "Arsenal",
            "away_name": "Chelsea",
            "kickoff": _utc("2025-03-01T15:00:00Z"),
            "event_date": date(2025, 3, 1),
            "home_won": 1,
        },
        {
            "match_key": "epl-liv-mci-2025-03-08",
            "league": "epl",
            "leg": "draw",
            "condition_id": "cond-epl-draw",
            "slug": "epl-liv-mci-2025-03-08-draw",
            "home_name": "Liverpool",
            "away_name": "Man City",
            "kickoff": _utc("2025-03-08T17:30:00Z"),
            "event_date": date(2025, 3, 8),
            "home_won": 0,
        },
        {
            "match_key": "lal-rma-bar-2025-03-02",
            "league": "lal",
            "leg": "home",
            "condition_id": "cond-lal-home",
            "slug": "lal-rma-bar-2025-03-02-rma",
            "home_name": "Real Madrid",
            "away_name": "Barcelona",
            "kickoff": _utc("2025-03-02T20:00:00Z"),
            "event_date": date(2025, 3, 2),
            "home_won": 1,
        },
        {
            "match_key": "lal-atm-sev-2025-03-09",
            "league": "lal",
            "leg": "away",
            "condition_id": "cond-lal-away",
            "slug": "lal-atm-sev-2025-03-09-sev",
            "home_name": "Atletico",
            "away_name": "Sevilla",
            "kickoff": _utc("2025-03-09T18:30:00Z"),
            "event_date": date(2025, 3, 9),
            "home_won": 0,
        },
        {
            "match_key": "bun-bay-bvb-2025-03-01",
            "league": "bun",
            "leg": "home",
            "condition_id": "cond-bun-home",
            "slug": "bun-bay-bvb-2025-03-01-bay",
            "home_name": "Bayern",
            "away_name": "Dortmund",
            "kickoff": _utc("2025-03-01T17:30:00Z"),
            "event_date": date(2025, 3, 1),
            "home_won": 1,
        },
        {
            "match_key": "bun-lev-rbl-2025-03-08",
            "league": "bun",
            "leg": "draw",
            "condition_id": "cond-bun-draw",
            "slug": "bun-lev-rbl-2025-03-08-draw",
            "home_name": "Leverkusen",
            "away_name": "RB Leipzig",
            "kickoff": _utc("2025-03-08T14:30:00Z"),
            "event_date": date(2025, 3, 8),
            "home_won": 1,
        },
        {
            "match_key": "fl1-psg-om-2025-03-02",
            "league": "fl1",
            "leg": "home",
            "condition_id": "cond-fl1-home",
            "slug": "fl1-psg-om-2025-03-02-psg",
            "home_name": "Paris SG",
            "away_name": "Marseille",
            "kickoff": _utc("2025-03-02T19:45:00Z"),
            "event_date": date(2025, 3, 2),
            "home_won": 1,
        },
        {
            "match_key": "fl1-lyo-mon-2025-03-09",
            "league": "fl1",
            "leg": "away",
            "condition_id": "cond-fl1-away",
            "slug": "fl1-lyo-mon-2025-03-09-mon",
            "home_name": "Lyon",
            "away_name": "Monaco",
            "kickoff": _utc("2025-03-09T16:00:00Z"),
            "event_date": date(2025, 3, 9),
            "home_won": 0,
        },
    ]

    # (match index, minutes relative to kickoff, taker, maker, taker BUY/SELL,
    #  YES/NO token, USD notional, YES price).  Negative offsets are pre-match.
    fills: list[dict] = []
    specs = [
        (0, -1440, "0xalpha", "0xbravo", "BUY", "YES", 4000.0, 0.55, 0),
        (0, -180, "0xbravo", "0xcharlie", "BUY", "YES", 2500.0, 0.58, 1),
        (0, 30, "0xcharlie", "0xdelta", "SELL", "YES", 1500.0, 0.61, 2),
        (0, 75, "0xdelta", "0xecho", "BUY", "NO", 900.0, 0.66, 3),
        (1, -720, "0xecho", "0xfoxtrot", "BUY", "YES", 1200.0, 0.44, 0),
        (1, 15, "0xfoxtrot", "0xalpha", "SELL", "YES", 800.0, 0.41, 1),
        (2, -2880, "0xalpha", "0xcharlie", "BUY", "YES", 6000.0, 0.52, 0),
        (2, -240, "0xcharlie", "0xbravo", "BUY", "YES", 3000.0, 0.56, 1),
        (2, 60, "0xbravo", "0xdelta", "BUY", "NO", 1100.0, 0.63, 2),
        (3, -360, "0xdelta", "0xecho", "BUY", "YES", 1800.0, 0.38, 0),
        (3, 20, "0xecho", "0xfoxtrot", "SELL", "YES", 700.0, 0.35, 1),
        (4, -1080, "0xfoxtrot", "0xalpha", "BUY", "YES", 2200.0, 0.61, 0),
        (4, -60, "0xalpha", "0xbravo", "SELL", "YES", 1300.0, 0.66, 1),
        (4, 45, "0xbravo", "0xcharlie", "BUY", "NO", 1600.0, 0.72, 2),
        (5, -480, "0xcharlie", "0xdelta", "BUY", "YES", 1000.0, 0.47, 0),
        (5, 50, "0xdelta", "0xecho", "BUY", "YES", 950.0, 0.52, 1),
        (6, -1500, "0xecho", "0xfoxtrot", "BUY", "YES", 3500.0, 0.57, 0),
        (6, -90, "0xfoxtrot", "0xalpha", "SELL", "YES", 1400.0, 0.62, 1),
        (6, 25, "0xalpha", "0xbravo", "SELL", "YES", 1100.0, 0.64, 2),
        (7, -600, "0xbravo", "0xcharlie", "BUY", "YES", 1700.0, 0.33, 0),
        (7, 70, "0xcharlie", "0xdelta", "BUY", "YES", 1250.0, 0.30, 1),
    ]
    for match_index, offset, taker, maker, direction, token, usd, price, log_index in specs:
        fills.append(
            _wallet_fill(
                match=matches[match_index],
                minute_offset=offset,
                maker=maker,
                taker=taker,
                taker_direction=direction,
                token=token,
                usd_amount=usd,
                price_yes=price,
                log_index=log_index,
            )
        )

    _write(tape, _wallet_tape_table(fills))
    # The EPL tape is a separate file in the real tree; an empty table with
    # the same schema keeps every path inside tmp and version-stable.
    _write(epl_tape, _wallet_tape_table([]))

    market_rows = []
    result_rows = []
    lifecycle_rows = []
    settlement_rows = []
    for match in matches:
        yes_settlement = 1.0 if match["home_won"] else 0.0
        market_rows.append(
            {
                "id": match["condition_id"],
                "slug": match["slug"],
                "condition_id": match["condition_id"],
                "token1": f"{match['slug']}-YES",
                "token2": f"{match['slug']}-NO",
                "answer1": "Yes",
                "answer2": "No",
                "event_slug": match["match_key"],
                "question": f"{match['home_name']} vs {match['away_name']}",
                "end_date": match["kickoff"] + timedelta(hours=2),
                "closed": 1,
                "updated_at": match["kickoff"] + timedelta(days=1),
            }
        )
        for selection_index, value in ((0, yes_settlement), (1, 1.0 - yes_settlement)):
            result_rows.append(
                {
                    "market_id": match["condition_id"],
                    "selection_index": selection_index,
                    "settlement_value": value,
                    "market_type": "moneyline",
                    "league": match["league"],
                    "event_date": match["event_date"],
                    "home_name": match["home_name"],
                    "away_name": match["away_name"],
                    "end_date": match["kickoff"] + timedelta(hours=2),
                }
            )
        lifecycle_rows.append(
            {
                "match_key": match["match_key"],
                "actual_kickoff_utc": match["kickoff"],
                "actual_end_utc": match["kickoff"] + timedelta(minutes=115),
                "source": "espn_keyevents",
                "precision": "observed",
                "lifecycle_version": "synthetic-wallet-fixture",
            }
        )
        settlement_rows.append(
            {
                "condition_id": match["condition_id"],
                "yes_settlement": yes_settlement,
                "no_settlement": 1.0 - yes_settlement,
                "settled_ts_utc": match["kickoff"] + timedelta(hours=2),
                "source": "polymarket_results_synthetic",
            }
        )

    _write(markets, _markets_table(market_rows))
    _write(results, _results_table(result_rows))
    _write(
        lifecycle,
        pa.Table.from_pylist(
            lifecycle_rows,
            schema=pa.schema(
                [
                    pa.field("match_key", pa.string(), nullable=False),
                    pa.field("actual_kickoff_utc", pa.timestamp("us", tz="UTC"), nullable=False),
                    pa.field("actual_end_utc", pa.timestamp("us", tz="UTC"), nullable=False),
                    pa.field("source", pa.string(), nullable=False),
                    pa.field("precision", pa.string(), nullable=False),
                    pa.field("lifecycle_version", pa.string(), nullable=False),
                ]
            ),
        ),
    )
    _write(
        settlement,
        pa.Table.from_pylist(
            settlement_rows,
            schema=pa.schema(
                [
                    pa.field("condition_id", pa.string(), nullable=False),
                    pa.field("yes_settlement", pa.float64()),
                    pa.field("no_settlement", pa.float64()),
                    pa.field("settled_ts_utc", pa.timestamp("us", tz="UTC")),
                    pa.field("source", pa.string(), nullable=False),
                ]
            ),
        ),
    )

    return WalletFactorDataset(
        root=root,
        var=var,
        tape=tape,
        results=results,
        lifecycle=lifecycle,
        settlement=settlement,
        markets=markets,
        wallets=WALLET_FACTOR_WALLETS,
        matches=matches,
        fills=fills,
    )


def _patch_wallet_config(patch, dataset: WalletFactorDataset) -> None:
    """Point every configuration path at ``dataset``.

    ``patch`` is a :class:`pytest.MonkeyPatch` or a ``MonkeyPatch.context()``
    manager, so the same mapping serves a test (automatic undo) and a session
    fixture (cannot use the ``monkeypatch`` fixture itself).
    """
    root = dataset.root
    var = dataset.var
    patch.setattr(config, "DATA_ROOT", root)
    patch.setattr(config, "VAR_DIR", var)
    patch.setattr(config, "FOOTBALL_TAPE", dataset.tape)
    # The EPL tape is a separate file in the real tree; an empty table with the
    # same schema keeps every path inside the fixture and version-stable.
    patch.setattr(config, "EPL_TAPE", root / "polymarket/epl/epl_moneyline_tape.parquet")
    patch.setattr(config, "MARKETS", dataset.markets)
    patch.setattr(config, "MARKETS_RESULTS", dataset.results)
    patch.setattr(config, "POLYMARKET_MARKETS", dataset.results)
    patch.setattr(config, "POLYMARKET_EVENTS", root / "results/polymarket_events.parquet")
    patch.setattr(config, "FIXTURE_MAP", root / "events/fixture_map.parquet")
    patch.setattr(config, "MATCH_EVENTS", root / "events/match_events.parquet")
    patch.setattr(config, "BOOKS_DIR", root / "cache/orderbooks_compact")
    patch.setattr(config, "LIFECYCLE_PATH", dataset.lifecycle)
    patch.setattr(config, "SETTLEMENT_PATH", dataset.settlement)
    patch.setattr(config, "INDEX_PATH", var / "instruments/instruments.parquet")
    patch.setattr(config, "BARS_DIR", var / "bars")
    patch.setattr(config, "CATALOG_DIR", var / "catalog")
    patch.setattr(config, "FACTORS_DIR", var / "factors")
    patch.setattr(
        config, "TRADER_TAPE_EVENTS_PATH", var / "factors/trader_tape_events.parquet"
    )
    patch.setattr(
        config, "TRADER_FACTOR_PANEL_PATH", var / "factors/trader_factor_panel.parquet"
    )
    patch.setattr(
        config, "TRADER_MODEL_FIT_PATH", var / "factors/trader_model_fit.json"
    )
    patch.setattr(
        config,
        "TRADER_MONTHLY_LEADERBOARDS_PATH",
        var / "factors/trader_monthly_leaderboards.json",
    )
    patch.setattr(config, "DATA_VERSIONS_PATH", var / "data_versions.json")
    patch.setattr(config, "RUNS_DIR", var / "runs")
    patch.setattr(config, "APP_DB", var / "app.db")
    patch.setattr(config, "SIGNAL_CACHE_DIR", var / "cache/signals")
    patch.setattr(config, "LOGS_DIR", var / "logs")


#: The default parameters of the factor build, shared by the session build and
#: every ``_build()`` helper so one memo key covers them all.
WALLET_FACTOR_BUILD_PARAMS: dict[str, object] = {
    "min_resolved_markets": 1,
    "min_notional_usd": 0.0,
    "target": "composite",
    "l2_alpha": 10.0,
    "l1_ratio": 0.0,
}

#: The default parameters of the monthly-leaderboard build.
WALLET_LEADERBOARD_BUILD_PARAMS: dict[str, object] = {
    "min_resolved_markets": 1,
    "min_notional_usd": 0.0,
    "top_k": 50,
    "write": True,
}

#: Payload keys that name a file the builder writes, and the config attribute
#: that resolves the same file under the current ``var/``.
_FACTOR_PATH_ATTRS: dict[str, str] = {
    "events_path": "TRADER_TAPE_EVENTS_PATH",
    "panel_path": "TRADER_FACTOR_PANEL_PATH",
    "model_fit_path": "TRADER_MODEL_FIT_PATH",
}

_FACTOR_FILES: tuple[str, ...] = tuple(_FACTOR_PATH_ATTRS.values())
_LEADERBOARD_FILES: tuple[str, ...] = ("TRADER_MONTHLY_LEADERBOARDS_PATH",)


@dataclass
class WalletFactorArtifacts:
    """The session's wallet inputs plus the artifacts built from them once."""

    dataset: WalletFactorDataset
    factor: dict
    leaderboards: dict
    leaderboards_path: Path


def _canonical_params(params: dict) -> str:
    return json.dumps(
        {
            key: str(value) if isinstance(value, Path) else value
            for key, value in params.items()
        },
        sort_keys=True,
    )


#: Completed builds, keyed by builder name, canonical parameters and the input
#: data version.  A hit returns the stored payload and re-materialises its files
#: under the requesting test's ``var/`` instead of rebuilding them.
_WALLET_BUILDS: dict[str, dict] = {}

#: The memo key each session build actually used, per builder name.
#:
#: A default per-test build must produce the *same* key, otherwise the session's
#: expensive build is repeated once per worker.  The pin test compares against
#: this record instead of inferring it from the memo contents, which an earlier
#: test on the worker may already have populated.
_SESSION_BUILD_KEYS: dict[str, str] = {}

#: Immutable copy of every memoised build's artifacts, one directory per key.
#:
#: A build writes into whichever ``var/`` was current, and that caller may
#: rewrite or delete those files afterwards (several tests deliberately corrupt
#: the artifact to exercise the stale/schema gates).  Recording the caller's
#: paths as the memo source made the *first* caller on a worker the one whose
#: mutated file every later test received; serially the first caller happened to
#: be a test that left its artifact alone, which hid the defect.  Snapshotting
#: each build into the session store keeps the memo's bytes out of reach of the
#: test that produced them.
_MEMO_STORE: Path | None = None


def _build_key(name: str, params: dict) -> str:
    from backend.data.versions import factor_data_version

    return f"{name}|{factor_data_version()}|{_canonical_params(params)}"


def _events_meta_path(path: Path) -> Path:
    return Path(path).with_name(Path(path).name.replace(".parquet", ".meta.json"))


def _copy_files(sources: dict[str, Path]) -> dict[str, Path]:
    """Copy every ``attr -> source`` file to that attribute's current path."""
    destinations: dict[str, Path] = {}
    for attr, source in sources.items():
        destination = Path(getattr(config, attr))
        destination.parent.mkdir(parents=True, exist_ok=True)
        if Path(source).resolve() == destination.resolve():
            # Already materialised here (a build repeated inside one test).
            destinations[attr] = destination
            continue
        shutil.copy2(source, destination)
        destinations[attr] = destination
        if attr == "TRADER_TAPE_EVENTS_PATH":
            meta = _events_meta_path(source)
            if meta.exists():
                shutil.copy2(meta, _events_meta_path(destination))
    return destinations


def _materialise(entry: dict) -> dict | None:
    """Copy a memoised build's files here; ``None`` when a source has vanished."""
    sources = entry["files"]
    if any(not Path(source).exists() for source in sources.values()):
        return None
    destinations = _copy_files(sources)
    payload = copy.deepcopy(entry["payload"])
    for key, attr in _FACTOR_PATH_ATTRS.items():
        if key in payload and attr in destinations:
            payload[key] = str(destinations[attr])
    return payload


def _stash(name: str, key: str, sources: dict[str, Path]) -> dict[str, Path]:
    """Snapshot a build's outputs into the session's memo store.

    Returns the ``attr -> stored path`` map the memo should serve from.  Without
    a store (a ``reuse_or_build`` call outside the session fixture) the caller's
    paths are returned unchanged, preserving the original behaviour.
    """
    if _MEMO_STORE is None or not sources:
        return sources
    target = _MEMO_STORE / f"{name}-{hashlib.sha256(key.encode()).hexdigest()[:16]}"
    target.mkdir(parents=True, exist_ok=True)
    stored: dict[str, Path] = {}
    for attr, source in sources.items():
        destination = target / Path(source).name
        shutil.copy2(source, destination)
        stored[attr] = destination
        if attr == "TRADER_TAPE_EVENTS_PATH":
            meta = _events_meta_path(source)
            if meta.exists():
                shutil.copy2(meta, _events_meta_path(destination))
    return stored


def reuse_or_build(name: str, builder, params: dict, files: tuple[str, ...]) -> dict:
    """Run ``builder`` once per (parameters, data version) and reuse its output.

    The first call is a real build, exactly as before; later calls with the same
    parameters and the same input data version copy the stored artifacts into
    the caller's ``var/`` and return the stored payload.  A different data
    version (a test that rewrote an input) or a vanished artifact source misses
    the memo and rebuilds, so the version gate keeps its meaning.

    The stored copy is the snapshot taken right after the build, never the
    builder's own ``var/`` file, so a test that corrupts its artifact (a stale
    ``data_version``, a bumped-down ``schema_version``) cannot change what the
    next memo hit receives.
    """
    key = _build_key(name, params)
    entry = _WALLET_BUILDS.get(key)
    if entry is not None:
        payload = _materialise(entry)
        if payload is not None:
            return payload
    payload = builder(**params)
    written = (
        {}
        if params.get("write") is False
        else {attr: Path(getattr(config, attr)) for attr in files}
    )
    _WALLET_BUILDS[key] = {
        "payload": copy.deepcopy(payload),
        "files": _stash(name, key, written),
    }
    return payload


def materialize_factor_artifacts(payload: dict) -> None:
    """Materialise a stored factor build under the current configuration."""
    _copy_files(
        {
            attr: Path(payload[key])
            for key, attr in _FACTOR_PATH_ATTRS.items()
            if key in payload
        }
    )


def materialize_monthly_leaderboards(source: Path) -> None:
    """Materialise the stored monthly leaderboards under the current config."""
    _copy_files({"TRADER_MONTHLY_LEADERBOARDS_PATH": Path(source)})


@pytest.fixture(scope="session")
def wallet_factor_artifacts(tmp_path_factory) -> WalletFactorArtifacts:
    """Write the wallet inputs once and build both artifacts once.

    Session fixtures cannot use the ``monkeypatch`` fixture, so the build runs
    inside a ``pytest.MonkeyPatch.context()`` and the inputs stay on disk for
    the whole session: they are the one copy every test's configuration points
    at, which keeps the stored ``data_version`` valid.
    """
    from backend.data.factors import build_factor_artifacts, build_monthly_leaderboards

    global _MEMO_STORE

    base = tmp_path_factory.mktemp("wallet_session")
    dataset = _write_wallet_factor_dataset(base / "wallet_data", base / "wallet_var")
    store = base / "wallet_memo"
    store.mkdir(parents=True, exist_ok=True)
    _MEMO_STORE = store
    with pytest.MonkeyPatch.context() as patch:
        _patch_wallet_config(patch, dataset)
        _SESSION_BUILD_KEYS["factor"] = _build_key(
            "factor", dict(WALLET_FACTOR_BUILD_PARAMS)
        )
        _SESSION_BUILD_KEYS["leaderboards"] = _build_key(
            "leaderboards", dict(WALLET_LEADERBOARD_BUILD_PARAMS)
        )
        factor = reuse_or_build(
            "factor",
            build_factor_artifacts,
            dict(WALLET_FACTOR_BUILD_PARAMS),
            _FACTOR_FILES,
        )
        leaderboards = reuse_or_build(
            "leaderboards",
            build_monthly_leaderboards,
            dict(WALLET_LEADERBOARD_BUILD_PARAMS),
            _LEADERBOARD_FILES,
        )
        leaderboards_path = Path(config.TRADER_MONTHLY_LEADERBOARDS_PATH)
    return WalletFactorArtifacts(
        dataset=dataset,
        factor=factor,
        leaderboards=leaderboards,
        leaderboards_path=leaderboards_path,
    )


@pytest.fixture()
def wallet_factor_fixture(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    wallet_factor_artifacts: WalletFactorArtifacts,
) -> WalletFactorDataset:
    """A private ``var/`` over the session's wallet inputs.

    The session's *source* inputs (tapes, markets, results) stay shared: the
    data version hashes their mtimes, so a per-test copy would go stale.  The
    generated inputs the session build wrote under its own ``var/`` -- the
    lifecycle and settlement artifacts -- are hashed relative to ``VAR_DIR``,
    so this fixture copies them into the test's ``var/`` under the same relative
    layout (``shutil.copy2`` keeps the mtime) and points the configuration at
    the copies.  That makes ``factor_data_version()`` -- and therefore the memo
    key -- identical to the session build's; without the copy the same file
    hashes as an absolute path and every worker's first build is repeated.
    """
    var = tmp_path / "wallet_var"
    var.mkdir(parents=True, exist_ok=True)
    source = wallet_factor_artifacts.dataset
    lifecycle = var / "lifecycle/match_lifecycle.parquet"
    settlement = var / "settlement/settlement.parquet"
    generated = (
        (source.lifecycle, lifecycle),
        (source.settlement, settlement),
    )
    for original, local in generated:
        local.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(original, local)
    dataset = replace(source, var=var, lifecycle=lifecycle, settlement=settlement)
    _patch_wallet_config(monkeypatch, dataset)
    return dataset
