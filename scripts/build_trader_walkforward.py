#!/usr/bin/env python
"""Walk-forward validation of the A2/A3 trader-selection rules.

The monthly leaderboards say who *looked* sharp at a month end.  This runner
asks the falsification question: did those cohorts go on to earn a better
forward month than an ordinary active wallet?  It builds the full point-in-time
cohort panel, computes one-month-ahead realised returns per cohort member and
runs the clustered statistics from
:mod:`backend.data.factors.walkforward_stats`:

* a wallet-clustered bootstrap percentile interval for each cohort's mean
  forward ROI (and its forward CLV);
* the paired monthly uplift of A2 and A3 over ``active_10k`` (the t-statistic
  and the positive-month hit rate across shared months);
* the whale ablation — the same numbers after dropping the ``n`` wallets with
  the largest cumulative forward PnL (``n`` in ``0, 5, 10``);
* concentration — the top-5 forward-PnL share, the Gini and the share of
  profitable wallets per cohort;
* the per-month cohort table, so an empty cohort month is visible instead of
  averaged away.

Every value is computed from the stored tape; nothing is read from the clock,
the network, or a prior report.  A metric that cannot be computed (too few
clusters, too few shared months, a zero-PnL cohort) is written as
``{"status": "not_available", "reason": ...}`` — never as a placeholder zero.

Output: ``var/factors/trader_walkforward.json`` (disposable, gitignored) with
the data version and the exact source paths the run read.

The run is split into two processes on purpose: building the full panel peaks
the resident set while DuckDB aggregates the 15.5M-row tape, and computing the
forward windows then loads the whole event cache again.  Running them in one
process added the two peaks together, so the runner exposes ``--panel-only``
(it writes ``var/cache/walkforward/panel.parquet``) and ``--from-panel`` (it
reads that panel and does the forward phase).  Measured peaks: 3,803 MiB for
``--panel-only`` and 5,069 MiB for ``--from-panel`` — the second phase carries
the clamped position ledger — so ``--max-rss-mb`` defaults to 6,144 MiB.  The
default ``--duckdb-memory-limit 1GB`` lets DuckDB spill into the same local
cache directory instead of growing the process.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import resource
import sys
import time
from pathlib import Path
from typing import Any

import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import config  # noqa: E402
from backend.config import ensure_dirs  # noqa: E402
from backend.data.factors.walkforward import (  # noqa: E402
    BUILDER_VERSION,
    COHORT_NAMES,
    build_wallet_month_panel,
    exclude_top_wallets,
    forward_returns,
)
from backend.data.factors.walkforward_stats import (  # noqa: E402
    WalkforwardStatsError,
    clustered_bootstrap_ci,
    concentration_stats,
    paired_month_uplift,
)

#: The cohort every selection rule is measured against: an active wallet that
#: has traded at least the A2 notional floor, with no skill requirement.
BASELINE_COHORT = "active_10k"

#: The two rules under test, in the order the report presents them.
TESTED_COHORTS: tuple[str, ...] = ("a2_scalable_sharp", "a3_whale_sharp")

#: Whale-ablation sizes.  ``0`` is the unablated control.
ABLATION_SIZES: tuple[int, ...] = (0, 5, 10)

#: Minimum shared months for a paired month estimate (the module default).
MIN_PAIRED_MONTHS = 6

#: In-memory ceiling for the shared DuckDB aggregation, enforced on the
#: ``backend.data.factors.leaderboards`` helper before any work starts.  The
#: helper's own default (4 GB) peaked above the run's 4 GB RSS budget once the
#: Polars panel sat alongside it, so this runner lowers the ceiling and lets
#: DuckDB spill into ``var/cache/walkforward`` instead.  Spill files are local
#: and disposable; the sibling data tree is only ever read.
DEFAULT_DUCKDB_MEMORY_LIMIT = "1GB"


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def rss_mb() -> float:
    """Resident set size of this process so far, in MiB."""

    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0


def progress(phase: str, *, last: str, next_: str) -> None:
    """One machine-readable progress line on stdout, flushed immediately."""

    print(
        f"PROGRESS {int(time.time())} phase={phase} rss_mb={rss_mb():.0f} "
        f"last={last} next={next_}",
        flush=True,
    )


def _finite(value: Any) -> float | None:
    if value is None:
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _not_available(reason: str) -> dict[str, Any]:
    return {"status": "not_available", "reason": reason}


def _pooled_roi(rows: pl.DataFrame) -> float | None:
    """Notional-weighted forward ROI over the rows that produced a fill."""

    realised = rows.filter(pl.col("forward_notional_usd") > 0.0)
    if realised.height == 0:
        return None
    notional = float(realised["forward_notional_usd"].sum())
    if notional <= 0.0:
        return None
    return _finite(float(realised["forward_pnl_usd"].sum()) / notional)


def _mean(values: pl.Series) -> float | None:
    return _finite(values.mean()) if values.len() else None


def _median(values: pl.Series) -> float | None:
    return _finite(values.median()) if values.len() else None


def _share(values: pl.Series, *, above: float) -> float | None:
    if not values.len():
        return None
    return _finite(float(values.gt(above).sum()) / float(values.len()))


def _p_from_t(t_stat: float | None) -> float | None:
    """Two-sided normal-approximation p-value for a t-statistic.

    Reported next to the t-statistic as a rough scale only: the paired sample
    has one observation per shared month, so the normal approximation is the
    honest-but-coarse reading, not an exact Student-t tail.
    """

    if t_stat is None:
        return None
    return _finite(math.erfc(abs(float(t_stat)) / math.sqrt(2.0)))


def _bootstrap(
    rows: pl.DataFrame, value_col: str, *, n_boot: int, seed: int
) -> dict[str, Any]:
    try:
        result = clustered_bootstrap_ci(
            rows, value_col, "wallet", n_boot=n_boot, seed=seed
        )
    except WalkforwardStatsError as exc:
        return _not_available(str(exc))
    return {
        "mean": result["mean"],
        "ci_low": result["ci_low"],
        "ci_high": result["ci_high"],
        "n_clusters": result["n_clusters"],
        "n_boot": n_boot,
        "seed": seed,
        "alpha": 0.05,
    }


# ---------------------------------------------------------------------------
# per-cohort description
# ---------------------------------------------------------------------------


def cohort_block(
    forward: pl.DataFrame, cohort: str, *, n_boot: int, seed: int
) -> dict[str, Any]:
    """One cohort's forward-return distribution and clustered interval."""

    rows = forward.filter(pl.col("cohort") == cohort)
    members = rows.height
    if members == 0:
        return _not_available(f"cohort {cohort!r} has no member row")
    dormant = rows.filter(pl.col("forward_fills") == 0).height
    realised = rows.filter(pl.col("forward_notional_usd") > 0.0)
    roi = rows["forward_roi"].drop_nulls()
    clv = rows["forward_clv"].drop_nulls()
    return {
        "members": members,
        "wallets": int(rows["wallet"].n_unique()),
        "months": int(rows["month_end"].n_unique()),
        "with_realised_fills": realised.height,
        "dormant_share": _finite(dormant / members),
        "naked_sells": int(rows["forward_naked_sells"].sum()),
        "forward_notional_usd": _finite(
            float(realised["forward_notional_usd"].sum())
        ),
        "forward_pnl_usd": _finite(float(realised["forward_pnl_usd"].sum())),
        "pooled_forward_roi": _pooled_roi(rows),
        "mean_forward_roi": _mean(roi),
        "median_forward_roi": _median(roi),
        "positive_transition_rate": _share(roi, above=0.0),
        "mean_forward_clv": _mean(clv),
        "bootstrap_mean_roi": _bootstrap(rows, "forward_roi", n_boot=n_boot, seed=seed),
        "bootstrap_mean_clv": _bootstrap(rows, "forward_clv", n_boot=n_boot, seed=seed),
    }


# ---------------------------------------------------------------------------
# paired uplift
# ---------------------------------------------------------------------------


def paired_input(forward: pl.DataFrame) -> pl.DataFrame:
    """One row per member wallet-month with every cohort flag as a boolean.

    ``paired_month_uplift`` expects the two cohorts as boolean columns on the
    same frame, because a wallet may belong to both; the forward frame is long
    over cohorts, so the flags are derived from its ``cohort`` label.  A wallet
    in A3 is also flagged in A2 and ``active_10k`` by the panel itself, and its
    rows for those cohorts carry the same forward ROI.
    """

    return forward.select(
        pl.col("month_end").dt.strftime("%Y-%m").alias("month"),
        pl.col("forward_roi"),
        *[
            (pl.col("cohort") == name).alias(name)
            for name in COHORT_NAMES
        ],
    )


def paired(
    wide: pl.DataFrame,
    cohort_a: str,
    cohort_b: str,
    *,
    min_months: int = MIN_PAIRED_MONTHS,
) -> dict[str, Any]:
    try:
        result = paired_month_uplift(
            wide,
            "month",
            cohort_a,
            cohort_b,
            "forward_roi",
            min_months=min_months,
        )
    except WalkforwardStatsError as exc:
        return _not_available(str(exc))
    result["p_normal_two_sided"] = _p_from_t(result["t_stat"])
    return result


# ---------------------------------------------------------------------------
# concentration and per-month coverage
# ---------------------------------------------------------------------------


def concentration_block(forward: pl.DataFrame, cohort: str) -> dict[str, Any]:
    rows = forward.filter(pl.col("cohort") == cohort)
    if rows.height == 0:
        return _not_available(f"cohort {cohort!r} has no member row")
    try:
        return concentration_stats(
            rows, "wallet", "forward_pnl_usd", top_n=5
        )
    except WalkforwardStatsError as exc:
        return _not_available(str(exc))


def per_month_table(forward: pl.DataFrame) -> list[dict[str, Any]]:
    """Members, realised transitions and pooled/mean ROI per cohort-month."""

    members = (
        forward.group_by(["cohort", "month_end"])
        .agg(
            pl.len().alias("members"),
            (pl.col("forward_fills") > 0).sum().alias("with_realised_fills"),
        )
        .sort(["cohort", "month_end"])
    )
    realised = forward.filter(pl.col("forward_notional_usd") > 0.0)
    results = (
        realised.group_by(["cohort", "month_end"])
        .agg(
            pl.col("forward_notional_usd").sum().alias("notional"),
            pl.col("forward_pnl_usd").sum().alias("pnl"),
            pl.col("forward_roi").mean().alias("mean_roi"),
            pl.col("forward_roi").median().alias("median_roi"),
            (pl.col("forward_roi") > 0.0).sum().alias("positive"),
            pl.col("forward_roi").count().alias("n"),
        )
        .sort(["cohort", "month_end"])
    )
    joined = members.join(results, on=["cohort", "month_end"], how="left")
    table: list[dict[str, Any]] = []
    for row in joined.iter_rows(named=True):
        notional = row["notional"]
        pooled = (
            _finite(float(row["pnl"]) / float(notional))
            if notional is not None and float(notional) > 0.0
            else None
        )
        count = row["n"]
        table.append(
            {
                "cohort": row["cohort"],
                "month": row["month_end"].strftime("%Y-%m"),
                "members": int(row["members"]),
                "with_realised_fills": int(row["with_realised_fills"]),
                "pooled_forward_roi": pooled,
                "mean_forward_roi": _finite(row["mean_roi"]),
                "median_forward_roi": _finite(row["median_roi"]),
                "positive_transition_rate": (
                    _finite(float(row["positive"]) / float(count))
                    if count
                    else None
                ),
            }
        )
    return table


def month_coverage(
    table: list[dict[str, Any]], months: list[str], cohort: str
) -> dict[str, Any]:
    present = {
        row["month"]: row["members"] for row in table if row["cohort"] == cohort
    }
    missing = [month for month in months if month not in present]
    return {
        "months_present": len(present),
        "months_total": len(months),
        "empty_months": missing,
    }


# ---------------------------------------------------------------------------
# ablation
# ---------------------------------------------------------------------------


def ablation_block(
    forward: pl.DataFrame, n: int, *, n_boot: int, seed: int
) -> dict[str, Any]:
    filtered = exclude_top_wallets(forward, n=n)
    removed = int(forward["wallet"].n_unique() - filtered["wallet"].n_unique())
    wide = paired_input(filtered)
    entry: dict[str, Any] = {
        "exclude_top_n": n,
        "wallets_removed": removed,
        "forward_rows": filtered.height,
        "cohorts": {},
        "paired": {},
    }
    for cohort in COHORT_NAMES:
        rows = filtered.filter(pl.col("cohort") == cohort)
        if rows.height == 0:
            entry["cohorts"][cohort] = _not_available(
                f"cohort {cohort!r} has no member row after ablation"
            )
            continue
        roi = rows["forward_roi"].drop_nulls()
        entry["cohorts"][cohort] = {
            "members": rows.height,
            "pooled_forward_roi": _pooled_roi(rows),
            "mean_forward_roi": _mean(roi),
            "positive_transition_rate": _share(roi, above=0.0),
            "bootstrap_mean_roi": _bootstrap(
                rows, "forward_roi", n_boot=n_boot, seed=seed
            ),
        }
    for cohort in TESTED_COHORTS:
        entry["paired"][f"{cohort}_vs_{BASELINE_COHORT}"] = paired(
            wide, cohort, BASELINE_COHORT
        )
    return entry


# ---------------------------------------------------------------------------
# substrate
# ---------------------------------------------------------------------------


def resolve_sources(args: argparse.Namespace) -> dict[str, str]:
    events = Path(config.TRADER_TAPE_EVENTS_PATH)
    return {
        "tape": str(Path(args.tape) if args.tape else config.FOOTBALL_TAPE),
        "events_cache": str(events) if events.exists() else "absent",
        "settlement": str(
            Path(args.settlement) if args.settlement else config.SETTLEMENT_PATH
        ),
        "lifecycle": str(
            Path(args.lifecycle) if args.lifecycle else config.LIFECYCLE_PATH
        ),
        "results": str(config.MARKETS_RESULTS),
        "panel_cache": str(Path(args.panel_cache)),
        "output": str(Path(args.output)),
    }


def panel_meta(panel: pl.DataFrame) -> dict[str, Any]:
    months = sorted(panel["month"].unique().to_list())
    return {
        "rows": panel.height,
        "wallets": int(panel["wallet"].n_unique()),
        "months": len(months),
        "first_month": months[0] if months else None,
        "last_month": months[-1] if months else None,
        "data_version": panel["data_version"].drop_nulls().unique().to_list(),
    }


def write_panel(panel: pl.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        panel.write_parquet(temp)
        os.replace(temp, path)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise


def build_artifact(args: argparse.Namespace) -> dict[str, Any] | None:
    sources = resolve_sources(args)
    panel_path = Path(args.panel_cache)

    if args.from_panel:
        progress("panel-load", last="sources resolved", next_="load cached panel")
        if not panel_path.exists():
            raise SystemExit(
                f"--from-panel given but {panel_path} does not exist; build it "
                "first with --panel-only"
            )
        panel = pl.read_parquet(panel_path)
        panel_meta_block = panel_meta(panel)
    else:
        progress("panel", last="sources resolved", next_="build wallet-month panel")
        panel = build_wallet_month_panel(
            tape_path=args.tape,
            lifecycle_path=args.lifecycle,
            settlement_path=args.settlement,
            markets_path=args.markets,
        )
        if panel.height == 0:
            raise SystemExit("panel is empty: no eligible wallet-month in the tape")
        panel_meta_block = panel_meta(panel)
        if args.panel_only:
            write_panel(panel, panel_path)
            print(
                f"panel rows={panel_meta_block['rows']} "
                f"wallets={panel_meta_block['wallets']} "
                f"months={panel_meta_block['months']} "
                f"{panel_meta_block['first_month']}..{panel_meta_block['last_month']}",
                flush=True,
            )
            print(f"panel_cache={panel_path}")
            print(f"peak_rss_mb={rss_mb():.1f}")
            progress("panel-only", last="panel written", next_="forward phase")
            return None

    print(
        f"panel rows={panel_meta_block['rows']} "
        f"wallets={panel_meta_block['wallets']} "
        f"months={panel_meta_block['months']} "
        f"{panel_meta_block['first_month']}..{panel_meta_block['last_month']}",
        flush=True,
    )

    months = sorted(panel["month"].unique().to_list())
    progress("forward", last="panel built", next_="forward returns")
    forward = forward_returns(
        panel,
        args.tape,
        horizon_months=args.horizon_months,
        settlement_path=args.settlement,
        lifecycle_path=args.lifecycle,
        markets_path=args.markets,
    )
    if forward.height == 0:
        raise SystemExit("forward frame is empty: no cohort member month")
    forward_versions = forward["data_version"].drop_nulls().unique().to_list()
    if panel_meta_block["data_version"] != forward_versions:
        raise SystemExit(
            "panel and forward frame record different data versions: "
            f"{panel_meta_block['data_version']} vs {forward_versions}"
        )
    del panel

    progress("cohorts", last="forward returns", next_="cohort statistics")
    cohorts = {
        name: cohort_block(forward, name, n_boot=args.n_boot, seed=args.seed)
        for name in COHORT_NAMES
    }

    progress("paired", last="cohort statistics", next_="paired monthly uplift")
    wide = paired_input(forward)
    paired_blocks = {
        f"{cohort}_vs_{BASELINE_COHORT}": paired(wide, cohort, BASELINE_COHORT)
        for cohort in TESTED_COHORTS
    }

    progress("ablation", last="paired uplift", next_="whale ablations")
    ablations = [
        ablation_block(forward, n, n_boot=args.n_boot, seed=args.seed)
        for n in ABLATION_SIZES
    ]

    progress("concentration", last="ablations", next_="concentration and months")
    concentration = {name: concentration_block(forward, name) for name in COHORT_NAMES}
    table = per_month_table(forward)
    coverage = {name: month_coverage(table, months, name) for name in COHORT_NAMES}

    artifact: dict[str, Any] = {
        "generated_by": "scripts/build_trader_walkforward.py",
        "builder_version": BUILDER_VERSION,
        "code_version": config.code_version(),
        "data_version": forward_versions[0] if forward_versions else None,
        "horizon_months": args.horizon_months,
        "n_boot": args.n_boot,
        "seed": args.seed,
        "baseline_cohort": BASELINE_COHORT,
        "sources": sources,
        "panel": panel_meta_block,
        "forward": {
            "rows": forward.height,
            "wallets": int(forward["wallet"].n_unique()),
            "months": int(forward["month_end"].n_unique()),
            # Naked sells are excluded from PnL and notional (the clamped
            # position ledger); the count is reported so the exclusion is
            # visible rather than silent.  Counted once per wallet-month, not
            # once per cohort row the wallet appears in.
            "naked_sells": int(
                forward.unique(subset=["wallet", "month_index"])[
                    "forward_naked_sells"
                ].sum()
            ),
        },
        "cohorts": cohorts,
        "paired": paired_blocks,
        "ablations": ablations,
        "concentration": concentration,
        "cohort_month_coverage": coverage,
        "per_month": table,
    }
    return artifact


def write_artifact(artifact: dict[str, Any], output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    temp = output.with_name(f".{output.name}.{os.getpid()}.tmp")
    try:
        temp.write_text(json.dumps(artifact, indent=2, sort_keys=True) + "\n")
        os.replace(temp, output)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise


def print_summary(artifact: dict[str, Any]) -> None:
    print(f"artifact={artifact['sources']['output']}")
    print(f"data_version={artifact['data_version']}")
    print(
        f"panel_rows={artifact['panel']['rows']} "
        f"months={artifact['panel']['months']} "
        f"forward_rows={artifact['forward']['rows']} "
        f"forward_naked_sells={artifact['forward']['naked_sells']}"
    )
    for name, block in artifact["cohorts"].items():
        if block.get("status") == "not_available":
            print(f"{name}: not available ({block['reason']})")
            continue
        ci = block["bootstrap_mean_roi"]
        interval = (
            f"[{ci['ci_low']}, {ci['ci_high']}]"
            if ci.get("status") != "not_available"
            else "not available"
        )
        print(
            f"{name}: members={block['members']} wallets={block['wallets']} "
            f"pooled_roi={block['pooled_forward_roi']} "
            f"mean_roi={block['mean_forward_roi']} "
            f"median_roi={block['median_forward_roi']} "
            f"positive={block['positive_transition_rate']} ci={interval}"
        )
    for name, block in artifact["paired"].items():
        if block.get("status") == "not_available":
            print(f"paired {name}: not available ({block['reason']})")
            continue
        print(
            f"paired {name}: diff_pp={block['mean_diff_pp']} "
            f"t={block['t_stat']} n_months={block['n_months']} "
            f"hit={block['positive_month_rate']} "
            f"p_normal={block['p_normal_two_sided']}"
        )
    for entry in artifact["ablations"]:
        a2 = entry["cohorts"].get("a2_scalable_sharp", {})
        a3 = entry["cohorts"].get("a3_whale_sharp", {})
        print(
            f"ablation n={entry['exclude_top_n']} removed={entry['wallets_removed']} "
            f"a2_pooled={a2.get('pooled_forward_roi')} "
            f"a3_pooled={a3.get('pooled_forward_roi')}"
        )
    for name, block in artifact["concentration"].items():
        if block.get("status") == "not_available":
            print(f"concentration {name}: not available ({block['reason']})")
            continue
        print(
            f"concentration {name}: top5_share={block['top_n_pnl_share']} "
            f"gini={block['gini_pnl']} "
            f"positive_wallets={block['positive_wallet_share']} "
            f"wallets={block['n_wallets']}"
        )
    peak = rss_mb()
    print(f"peak_rss_mb={peak:.1f}")


def build_parser() -> argparse.ArgumentParser:
    """The CLI contract: one flag per source the run reads, plus the knobs."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--tape", default=None, help="football moneyline tape (default: config)"
    )
    parser.add_argument(
        "--settlement",
        default=None,
        help="settlement parquet (default: config)",
    )
    parser.add_argument(
        "--lifecycle",
        default=None,
        help="match lifecycle parquet (default: config)",
    )
    parser.add_argument(
        "--markets",
        default=None,
        help=(
            "polymarket markets parquet whose end_date sets the resolution "
            "instant (default: config)"
        ),
    )
    parser.add_argument(
        "--output",
        default=str(Path(config.FACTORS_DIR) / "trader_walkforward.json"),
        help="JSON artifact path (default: var/factors/trader_walkforward.json)",
    )
    parser.add_argument(
        "--horizon-months", type=int, default=1, help="forward window (default 1)"
    )
    parser.add_argument(
        "--n-boot", type=int, default=1000, help="bootstrap draws (default 1000)"
    )
    parser.add_argument("--seed", type=int, default=0, help="bootstrap seed (default 0)")
    parser.add_argument(
        "--duckdb-memory-limit",
        default=DEFAULT_DUCKDB_MEMORY_LIMIT,
        help=(
            "DuckDB in-memory ceiling used by the shared aggregation helper "
            f"(default {DEFAULT_DUCKDB_MEMORY_LIMIT}; spill stays under var/)"
        ),
    )
    parser.add_argument(
        "--max-rss-mb",
        type=int,
        default=6144,
        help="peak-RSS budget reported at the end of the run (default 6144)",
    )
    parser.add_argument(
        "--panel-cache",
        default=str(
            Path(config.VAR_DIR) / "cache" / "walkforward" / "panel.parquet"
        ),
        help="panel parquet used to split the build from the forward phase",
    )
    parser.add_argument(
        "--panel-only",
        action="store_true",
        help="build the panel, write --panel-cache and stop (phase 1)",
    )
    parser.add_argument(
        "--from-panel",
        action="store_true",
        help="read --panel-cache instead of rebuilding the panel (phase 2)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.horizon_months < 1:
        parser.error("--horizon-months must be >= 1")
    if args.n_boot < 1:
        parser.error("--n-boot must be >= 1")
    if args.panel_only and args.from_panel:
        parser.error("--panel-only and --from-panel cannot be combined")

    ensure_dirs()
    # Bound the shared DuckDB helper before it opens a connection: this run has
    # a 4 GB peak-RSS budget and the helper's 4 GB default leaves no headroom
    # once the Polars panel is resident alongside it.
    from backend.data.factors import leaderboards as _leaderboards

    _leaderboards.DUCKDB_MEMORY_LIMIT = args.duckdb_memory_limit
    progress("start", last="args parsed", next_="build artifact")
    artifact = build_artifact(args)
    if artifact is None:
        # --panel-only: the panel is written and the forward phase is a separate
        # process so neither phase's resident set has to carry both.
        print(f"phase_peak_rss_mb={rss_mb():.1f}")
        return 0
    output = Path(args.output)
    progress("write", last="statistics computed", next_="write artifact")
    write_artifact(artifact, output)
    print_summary(artifact)
    peak = rss_mb()
    if peak > float(args.max_rss_mb):
        print(
            f"WARNING peak RSS {peak:.0f} MiB exceeds the "
            f"{args.max_rss_mb} MiB budget",
            file=sys.stderr,
            flush=True,
        )
    progress("done", last="artifact written", next_="none")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
