#!/usr/bin/env python
"""Build the top-trader factor artifacts under ``var/factors``.

The default run splits every football fill into its maker and taker wallet
events, snapshots the 18 causal factors at point-in-time checkpoints across the
tape, fits the walk-forward panel regression and writes:

* ``var/factors/trader_tape_events.parquet``
* ``var/factors/trader_factor_panel.parquet``
* ``var/factors/trader_model_fit.json``

``--as-of`` replaces the default snapshot grid with a single checkpoint; the
default grid covers the whole tape and always includes the latest knowable
resolution.  Nothing is fetched from the network and no source dataset is
modified.
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.config import ensure_dirs  # noqa: E402
from backend.data.factors import (  # noqa: E402
    DEFAULT_MIN_NOTIONAL_USD,
    DEFAULT_MIN_RESOLVED_MARKETS,
    DEFAULT_SHRINKAGE_LAMBDA,
    DEFAULT_TOP_K,
    build_factor_artifacts,
)
from backend.data.factors.regression import TARGET_CHOICES  # noqa: E402


def _iso_as_of(value: str) -> str:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"expected ISO-8601 UTC, got {value!r}"
        ) from exc
    if parsed.tzinfo is None:
        raise argparse.ArgumentTypeError(
            "as-of must be timezone-aware UTC (for example 2026-06-01T00:00:00Z)"
        )
    return value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--as-of",
        type=_iso_as_of,
        default=None,
        help="build at this single ISO-8601 checkpoint instead of the default grid",
    )
    parser.add_argument(
        "--top-k",
        type=int,
        default=DEFAULT_TOP_K,
        help=f"ranked cohort size (default {DEFAULT_TOP_K})",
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
        help=f"Empirical-Bayes pseudo-count (default {DEFAULT_SHRINKAGE_LAMBDA})",
    )
    parser.add_argument(
        "--target",
        choices=TARGET_CHOICES,
        default="composite",
        help="forward target the panel is fitted against (default composite)",
    )
    parser.add_argument(
        "--l2-alpha",
        type=float,
        default=10.0,
        help="ridge strength on the factor block (default 10.0)",
    )
    parser.add_argument(
        "--l1-ratio",
        type=float,
        default=0.0,
        help="elastic-net L1 share in [0, 1] (default 0.0, ridge)",
    )
    args = parser.parse_args(argv)

    if args.top_k < 0:
        parser.error("--top-k must be >= 0")
    if args.min_resolved_markets < 0:
        parser.error("--min-resolved-markets must be >= 0")
    if args.min_notional_usd < 0:
        parser.error("--min-notional-usd must be >= 0")
    if args.shrinkage_lambda < 0:
        parser.error("--shrinkage-lambda must be >= 0")
    if args.l2_alpha < 0:
        parser.error("--l2-alpha must be >= 0")
    if not 0.0 <= args.l1_ratio <= 1.0:
        parser.error("--l1-ratio must lie in [0, 1]")

    ensure_dirs()
    result = build_factor_artifacts(
        snapshots=[args.as_of] if args.as_of else None,
        top_k=args.top_k,
        min_resolved_markets=args.min_resolved_markets,
        min_notional_usd=args.min_notional_usd,
        shrinkage_lambda=args.shrinkage_lambda,
        target=args.target,
        l2_alpha=args.l2_alpha,
        l1_ratio=args.l1_ratio,
    )
    print(f"events_path={result['events_path']}")
    print(f"panel_path={result['panel_path']}")
    print(f"model_fit_path={result['model_fit_path']}")
    print(
        f"snapshots={result['snapshot_count']} traders={result['trader_count']} "
        f"observations={result['observation_count']}"
    )
    train = result["train_metrics"]
    holdout = result["holdout_metrics"]
    print(
        f"train_obs={train.get('n_obs')} train_r2={train.get('r2')} "
        f"holdout_obs={holdout.get('n_obs')} holdout_r2={holdout.get('r2')}"
    )
    print(f"data_version={result['data_version']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
