from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from backend import config
from backend.data import settlement


def test_indexes_published_yes_and_no_values(dataset):
    result = settlement.build_settlement()
    assert result["rows"] >= 2
    row = settlement.get_settlement("cond-home")
    assert row is not None
    assert row.yes_settlement == 1.0
    assert row.no_settlement == 0.0
    assert row.source == "polymarket_markets"
    # markets.parquet says closed with updated_at, so a timestamp is available
    assert row.settled_ts_utc is not None
    assert row.settled_ts_utc.isoformat() == "2024-10-20T09:00:00+00:00"


def test_missing_settlement_returns_none(dataset):
    settlement.build_settlement()
    assert settlement.get_settlement("cond-draw") is None


def test_never_infers_a_complement(dataset):
    settlement.build_settlement()
    row = settlement.get_settlement("cond-only-yes")
    assert row is not None
    assert row.yes_settlement == 1.0
    assert row.no_settlement is None
    assert row.value_for(0) == 1.0
    assert row.value_for(1) is None


def test_open_market_has_no_settled_timestamp(dataset):
    settlement.build_settlement()
    # cond-only-yes has no markets.parquet row at all
    row = settlement.get_settlement("cond-only-yes")
    assert row is not None
    assert row.settled_ts_utc is None


def test_settlement_version_is_recorded(dataset):
    result = settlement.build_settlement()
    assert result["settlement_version"].startswith("sha256:")
    assert settlement.settlement_version() == result["settlement_version"]
    assert settlement.load_settlement()


# ---------------------------------------------------------------------------
# Coverage reporting
#
# The shared ``dataset`` fixture writes a results table without the ``closed``
# flag that ``coverage`` audits, so these tests build their own small source
# tree: one closed-and-settled market and one still-open market whose results
# rows carry a null settlement value.  Everything is synthetic and stays in
# ``tmp_path``.
# ---------------------------------------------------------------------------


def _coverage_results_table(rows: list[dict]) -> pa.Table:
    return pa.Table.from_pylist(
        rows,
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
    )


def _coverage_markets_table(rows: list[dict]) -> pa.Table:
    return pa.Table.from_pylist(
        rows,
        schema=pa.schema(
            [
                pa.field("id", pa.string()),
                pa.field("condition_id", pa.string()),
                pa.field("closed", pa.int8()),
                pa.field("updated_at", pa.timestamp("us", tz="UTC")),
            ]
        ),
    )


def _result_row(
    market_id: str,
    selection_index: int,
    settlement_value: float | None,
    *,
    closed: bool,
) -> dict:
    return {
        "market_id": market_id,
        "selection_index": selection_index,
        "settlement_value": settlement_value,
        "closed": closed,
        "market_type": "moneyline",
        "league": "epl",
        "event_date": date(2024, 10, 19),
        "home_name": "Aaa FC",
        "away_name": "Bbb FC",
        "end_date": datetime(2024, 10, 19, 16, 30, tzinfo=timezone.utc),
    }


@pytest.fixture()
def coverage_fixture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> SimpleNamespace:
    root = tmp_path / "data"
    var = tmp_path / "var"
    results = root / "results/polymarket_markets.parquet"
    markets = root / "polymarket/sii/markets.parquet"
    settlement_path = var / "settlement/settlement.parquet"

    results.parent.mkdir(parents=True, exist_ok=True)
    markets.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(
        _coverage_results_table(
            [
                _result_row("cond-closed", 0, 1.0, closed=True),
                _result_row("cond-closed", 1, 0.0, closed=True),
                _result_row("cond-open", 0, None, closed=False),
                _result_row("cond-open", 1, None, closed=False),
            ]
        ),
        results,
    )
    pq.write_table(
        _coverage_markets_table(
            [
                {
                    "id": "1",
                    "condition_id": "cond-closed",
                    "closed": 1,
                    "updated_at": datetime(2024, 10, 20, 9, 0, tzinfo=timezone.utc),
                },
                {
                    "id": "2",
                    "condition_id": "cond-open",
                    "closed": 0,
                    "updated_at": None,
                },
            ]
        ),
        markets,
    )

    monkeypatch.setattr(config, "POLYMARKET_MARKETS", results)
    monkeypatch.setattr(config, "MARKETS", markets)
    monkeypatch.setattr(config, "SETTLEMENT_PATH", settlement_path)
    return SimpleNamespace(results=results, markets=markets, settlement=settlement_path)


def test_open_market_present_in_results_is_null(coverage_fixture):
    settlement.build_settlement()
    # the open market is indexed, not dropped: its outcome is simply unknown
    row = settlement.get_settlement("cond-open")
    assert row is not None
    assert row.yes_settlement is None
    assert row.no_settlement is None
    assert row.settled_ts_utc is None
    assert settlement.unsettled_condition_ids() == ["cond-open"]


def test_coverage_reports_no_closed_but_unsettled(coverage_fixture):
    settlement.build_settlement()
    report = settlement.coverage()
    assert report["n_conditions"] == 2
    assert report["n_settled"] == 1
    assert report["n_unsettled"] == 1
    assert report["n_closed_but_unsettled"] == 0
    assert report["n_settled_ts_null"] == 0
    assert report["data_version"].startswith("sha256:")
    assert report["data_version"] == settlement.settlement_version()


def test_half_published_condition_is_unsettled_and_flagged(coverage_fixture):
    # A closed condition with only the YES side published cannot value the NO
    # token, so it must stay unsettled and surface as closed-but-unsettled.
    table = pq.read_table(coverage_fixture.results)
    extra = pa.Table.from_pylist(
        [_result_row("cond-half", 0, 1.0, closed=True)],
        schema=table.schema,
    )
    pq.write_table(pa.concat_tables([table, extra]), coverage_fixture.results)

    settlement.build_settlement()
    assert settlement.unsettled_condition_ids() == ["cond-half", "cond-open"]
    report = settlement.coverage()
    assert report["n_conditions"] == 3
    assert report["n_settled"] == 1
    assert report["n_unsettled"] == 2
    assert report["n_closed_but_unsettled"] == 1
