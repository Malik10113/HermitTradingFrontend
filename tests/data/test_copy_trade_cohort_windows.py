"""Cohort A is tagged by the pre-registered decision windows, in every runner's
shared helper.  Fixtures are inline; no network, no var/ data."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import polars as pl
import pytest

from backend.data.copy_trade import cohort_windows

WALLET = "0xaaaa000000000000000000000000000000000001"
OTHER = "0xbbbb000000000000000000000000000000000002"


def _epoch(year: int, month: int, day: int, hour: int = 0) -> int:
    return int(datetime(year, month, day, hour, tzinfo=timezone.utc).timestamp())


def _panel(rows: list[tuple[str, int | None]]) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "wallet": [wallet for wallet, _ in rows],
            "timestamp": [ts for _, ts in rows],
        },
        schema={"wallet": pl.String, "timestamp": pl.Int64},
    )


def _memberships(primary: dict[str, list[str]]) -> dict[str, frozenset[str]]:
    return {
        month: frozenset(wallet.lower() for wallet in wallets)
        for month, wallets in primary.items()
    }


def test_wallet_listed_only_for_2025_05_is_tagged_in_the_gap_override_window():
    memberships = _memberships({"2025-05": [WALLET]})
    # 2025-05 window: [2025-06-08, 2025-10-01) because the gap override names
    # 2025-08 and 2025-09 as the outcome months.  decision_windows() spans the
    # whole interval, so a July fill lies inside it and is tagged.
    panel = _panel(
        [
            (WALLET, _epoch(2025, 5, 15)),  # before the decision window
            (WALLET, _epoch(2025, 6, 7)),  # just before the window opens
            (WALLET, _epoch(2025, 7, 15)),  # inside the window (gap month)
            (WALLET, _epoch(2025, 8, 15)),  # inside the window
            (WALLET, _epoch(2025, 9, 20)),  # inside the window
            (WALLET, _epoch(2025, 10, 2)),  # after the last outcome month
        ]
    )

    mask = cohort_windows.cohort_a_mask(panel, memberships)

    assert mask.to_list() == [False, False, True, True, True, False]


def test_wallet_in_another_variant_only_is_never_tagged(tmp_path: Path):
    path = tmp_path / "membership.json"
    path.write_text(
        json.dumps(
            {
                "memberships": {
                    "consistency_primary": {"2025-05": [OTHER]},
                    "consistency_k10": {"2025-05": [WALLET]},
                }
            }
        ),
        encoding="utf-8",
    )
    memberships = cohort_windows.load_cohort_a_memberships(path)
    panel = _panel([(WALLET, _epoch(2025, 8, 15)), (OTHER, _epoch(2025, 8, 15))])

    mask = cohort_windows.cohort_a_mask(panel, memberships)

    assert mask.to_list() == [False, True]


def test_fill_inside_two_overlapping_windows_is_tagged_once():
    # 2025-04 window: [2025-05-08, 2025-07-01); 2025-05 window: [2025-06-08,
    # 2025-10-01).  A June fill lies in both and is one Cohort A row.
    memberships = _memberships({"2025-04": [WALLET], "2025-05": [WALLET]})
    panel = _panel([(WALLET, _epoch(2025, 6, 20)), (WALLET, _epoch(2025, 5, 1))])

    mask = cohort_windows.cohort_a_mask(panel, memberships)

    assert mask.to_list() == [True, False]
    assert mask.dtype == pl.Boolean


def test_null_timestamp_or_wallet_is_never_tagged():
    memberships = _memberships({"2025-05": [WALLET]})
    panel = pl.DataFrame(
        {"wallet": [WALLET, None], "timestamp": [None, _epoch(2025, 8, 15)]},
        schema={"wallet": pl.String, "timestamp": pl.Int64},
    )

    assert cohort_windows.cohort_a_mask(panel, memberships).to_list() == [
        False,
        False,
    ]


def test_wallet_matching_is_case_insensitive():
    memberships = _memberships({"2025-05": [WALLET]})
    panel = _panel([(WALLET.upper().replace("0X", "0x"), _epoch(2025, 8, 15))])

    assert cohort_windows.cohort_a_mask(panel, memberships).to_list() == [True]


def test_loader_reads_primary_only_and_lowercases(tmp_path: Path):
    path = tmp_path / "membership.json"
    path.write_text(
        json.dumps(
            {"memberships": {"consistency_primary": {"2025-05": [WALLET.upper()]}}}
        ),
        encoding="utf-8",
    )

    loaded = cohort_windows.load_cohort_a_memberships(path)

    assert loaded == {"2025-05": frozenset({WALLET})}


@pytest.mark.parametrize(
    "document",
    [
        {},
        {"memberships": {}},
        {"memberships": {"consistency_k10": {"2025-05": [WALLET]}}},
        {"memberships": {"consistency_primary": {}}},
        {"memberships": {"consistency_primary": {"2025-05": []}}},
    ],
)
def test_loader_rejects_missing_or_empty_primary(tmp_path: Path, document):
    path = tmp_path / "membership.json"
    path.write_text(json.dumps(document), encoding="utf-8")

    with pytest.raises(ValueError):
        cohort_windows.load_cohort_a_memberships(path)


@pytest.mark.parametrize(
    "timestamps, dtype",
    [
        ([datetime(2025, 5, 15, tzinfo=timezone.utc)], pl.Datetime("us", "UTC")),
        ([1747267200.0], pl.Float64),
        (["2025-05-15T00:00:00Z"], pl.String),
    ],
)
def test_non_integer_timestamp_dtype_is_refused(timestamps, dtype):
    # A Datetime/float/string column must not be cast to Int64 and misread.
    memberships = _memberships({"2025-05": [WALLET]})
    panel = pl.DataFrame(
        {"wallet": [WALLET], "timestamp": timestamps},
        schema={"wallet": pl.String, "timestamp": dtype},
    )

    with pytest.raises(ValueError, match="integer epoch seconds"):
        cohort_windows.cohort_a_mask(panel, memberships)


def test_integer_epoch_timestamp_of_any_integer_width_is_accepted():
    memberships = _memberships({"2025-05": [WALLET]})
    panel = pl.DataFrame(
        {"wallet": [WALLET, WALLET], "timestamp": [_epoch(2025, 5, 15), _epoch(2025, 8, 15)]},
        schema={"wallet": pl.String, "timestamp": pl.Int32},
    )

    # The 2025-05 list tags the gap-override window (2025-08), not May itself,
    # as test_wallet_listed_only_for_2025_05_... pins.
    assert cohort_windows.cohort_a_mask(panel, memberships).to_list() == [False, True]


def test_all_null_timestamp_column_tags_nothing_and_is_not_refused():
    memberships = _memberships({"2025-05": [WALLET]})
    panel = pl.DataFrame({"wallet": [WALLET], "timestamp": [None]})

    assert cohort_windows.cohort_a_mask(panel, memberships).to_list() == [False]
