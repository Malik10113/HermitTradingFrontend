"""Cohort A membership by the pre-registered decision windows.

Pre-registration V2 (docs/COPY_TRADE_FEASIBILITY_PREREGISTRATION_V2_2026-12-03.md)
defines Cohort A as ``memberships.consistency_primary``: one frozen wallet list
per decision month ``m``.  That list may only tag fills inside the window
``model.decision_windows([...])[m]``, so a wallet's list is never applied to a
fill that happened before it was frozen, nor to a fill outside its outcome
months.

A fill is Cohort A iff its wallet is in the list of some decision month ``m``
whose window contains the fill timestamp.  A fill inside two overlapping
windows is tagged once.

All timestamps are UTC epoch seconds.  A null wallet or timestamp is never
tagged; nothing is filled in.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

import polars as pl

from backend.data.copy_trade import model

PRIMARY_VARIANT = "consistency_primary"


def load_cohort_a_memberships(path: Path) -> dict[str, frozenset[str]]:
    """``decision month -> lowercased wallets`` from ``consistency_primary``.

    Raises ``ValueError`` when the block is missing, malformed, or lists no
    wallet at all.  Other variants in the artifact are ignored.
    """

    document = json.loads(path.read_text(encoding="utf-8"))
    memberships = document.get("memberships") if isinstance(document, dict) else None
    if not isinstance(memberships, dict) or not memberships:
        raise ValueError(f"membership artifact has no 'memberships' block: {path}")
    primary = memberships.get(PRIMARY_VARIANT)
    if not isinstance(primary, dict) or not primary:
        raise ValueError(
            f"membership artifact has no memberships.{PRIMARY_VARIANT} block: {path}"
        )
    by_month: dict[str, frozenset[str]] = {}
    for month, wallets in primary.items():
        if not isinstance(wallets, list):
            raise ValueError(
                f"memberships.{PRIMARY_VARIANT} must map month -> list of wallets"
            )
        by_month[str(month)] = frozenset(str(wallet).lower() for wallet in wallets)
    if not any(by_month.values()):
        raise ValueError(f"memberships.{PRIMARY_VARIANT} lists no Cohort A wallet")
    return dict(sorted(by_month.items()))


def cohort_a_wallets(memberships: Mapping[str, frozenset[str]]) -> frozenset[str]:
    """Union of every decision month's list.

    Use only to pre-filter a frame to candidate wallets; the row decision is
    always :func:`cohort_a_mask`, which applies the windows.
    """

    return frozenset().union(*memberships.values()) if memberships else frozenset()


def cohort_a_mask(
    frame: pl.DataFrame,
    memberships: Mapping[str, frozenset[str]],
    *,
    wallet_column: str = "wallet",
    timestamp_column: str = "timestamp",
) -> pl.Series:
    """Boolean mask over ``frame`` rows: Cohort A under the decision windows.

    The timestamp column must hold integer UTC epoch seconds (an all-null
    column is allowed and tags nothing).  Any other dtype, such as Datetime,
    float or string, raises ``ValueError``: a cast would misread it silently.
    """

    if timestamp_column not in frame.columns:
        raise ValueError(f"cohort frame has no '{timestamp_column}' column")
    timestamp_dtype = frame.schema[timestamp_column]
    if not (timestamp_dtype.is_integer() or timestamp_dtype == pl.Null):
        raise ValueError(
            f"'{timestamp_column}' must be integer epoch seconds, got {timestamp_dtype}"
        )

    windows = model.decision_windows(sorted(memberships))
    pairs = [
        (month, wallet, windows[month][0], windows[month][1])
        for month in sorted(memberships)
        for wallet in sorted(memberships[month])
    ]
    membership = pl.DataFrame(
        pairs,
        schema={
            "month": pl.String,
            "wallet": pl.String,
            "start": pl.Int64,
            "end": pl.Int64,
        },
        orient="row",
    )
    rows = (
        frame.with_row_index("_row")
        .select(
            pl.col("_row").cast(pl.Int64),
            pl.col(wallet_column).cast(pl.String).str.to_lowercase().alias("wallet"),
            pl.col(timestamp_column).cast(pl.Int64).alias("ts"),
        )
        .join(membership.drop("month"), on="wallet", how="inner")
        .filter((pl.col("ts") >= pl.col("start")) & (pl.col("ts") < pl.col("end")))
    )
    hits = rows.get_column("_row").unique()
    flags = pl.Series("cohort_a", [False] * frame.height, dtype=pl.Boolean)
    return flags.scatter(hits, True)
