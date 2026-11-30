#!/usr/bin/env python
"""Build the cumulative month-end top-trader leaderboards under ``var/factors``.

For every month from the month the football tape starts in through the month of
its last fill, the builder ranks the top traders using every fill and every
resolved market from the start of the tape through that month end.  The output
is ``var/factors/trader_monthly_leaderboards.json`` with all three frozen
metrics (`shrunk_roi`, `net_pnl_usd`, `shrunk_clv`).

The extraction never writes to the sibling data tree; DuckDB spill files live
under ``var/cache/monthly_leaderboards`` and are removed with the temporary
event parquet.  Nothing is fetched from the network.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import config  # noqa: E402
from backend.config import ensure_dirs  # noqa: E402
from backend.data.factors import (  # noqa: E402
    DEFAULT_MIN_NOTIONAL_USD,
    DEFAULT_MIN_RESOLVED_MARKETS,
    DEFAULT_SHRINKAGE_LAMBDA,
    DEFAULT_TOP_K,
    build_monthly_leaderboards,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--top-k",
        type=int,
        default=DEFAULT_TOP_K,
        help=f"rows stored per month and metric (default {DEFAULT_TOP_K})",
    )
    parser.add_argument(
        "--min-resolved-markets",
        type=int,
        default=DEFAULT_MIN_RESOLVED_MARKETS,
        help=f"eligibility floor (default {DEFAULT_MIN_RESOLVED_MARKETS})",
    )
    parser.add_argument(
        "--min-notional-usd",
        type=float,
        default=DEFAULT_MIN_NOTIONAL_USD,
        help=f"eligibility floor (default {DEFAULT_MIN_NOTIONAL_USD})",
    )
    parser.add_argument(
        "--shrinkage-lambda",
        type=float,
        default=DEFAULT_SHRINKAGE_LAMBDA,
        help=f"empirical-Bayes pseudo-count (default {DEFAULT_SHRINKAGE_LAMBDA})",
    )
    args = parser.parse_args(argv)

    if args.top_k < 1:
        parser.error("--top-k must be >= 1")
    if args.min_resolved_markets < 0:
        parser.error("--min-resolved-markets must be >= 0")
    if args.min_notional_usd < 0:
        parser.error("--min-notional-usd must be >= 0")
    if args.shrinkage_lambda < 0:
        parser.error("--shrinkage-lambda must be >= 0")

    ensure_dirs()
    payload = build_monthly_leaderboards(
        top_k=args.top_k,
        min_resolved_markets=args.min_resolved_markets,
        min_notional_usd=args.min_notional_usd,
        shrinkage_lambda=args.shrinkage_lambda,
        write=True,
    )
    months = payload["months"]
    print(f"artifact={config.TRADER_MONTHLY_LEADERBOARDS_PATH}")
    print(f"data_version={payload['data_version']}")
    print(
        f"months={len(months)} "
        f"window={payload['window_start_utc']}..{payload['window_end_utc']}"
    )
    for metric, label in (
        ("shrunk_roi", "shrunk_roi"),
        ("net_pnl_usd", "net_pnl_usd"),
        ("shrunk_clv", "shrunk_clv"),
    ):
        counts = [len(month["leaderboards"][metric]) for month in months]
        print(f"{label}: rows_per_month={counts}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
