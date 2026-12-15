#!/usr/bin/env python
"""Run the registered R3 procedure: play and edge models, baselines, evaluation, reveal, feedback.

Writes ``<out>/r3/<grid>/<model>/`` (acted edge rows, baselines, matched pairs, log-loss,
``R3_manifest.json``, ``R3_note.md``), ``<out>/r3/feedback.md`` and ``<out>/r3/summary.json``.
Each test month is revealed once in the holdout ledger (``--ledger``, default
``var/edge/holdout_ledger.jsonl``); a re-run reuses the first record and appends nothing.

Do not run this on real data without the owner's go-ahead: it reveals test months.

Exit status 2 with a message naming the missing input or dataset.
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.data.copy_trade.edge import attribution as A  # noqa: E402
from backend.data.copy_trade.edge import run_models as R  # noqa: E402


def _parse_variants(text: str) -> tuple[str, ...]:
    variants = tuple(v.strip() for v in text.split(",") if v.strip())
    unknown = [v for v in variants if v not in R.GRID_VARIANTS]
    if not variants or unknown:
        raise argparse.ArgumentTypeError(f"--variants must be drawn from {','.join(R.GRID_VARIANTS)}: {text!r}")
    return variants


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the registered R3 edge procedure.")
    parser.add_argument("--base", type=Path, default=Path("var/edge"), help="base layer directory")
    parser.add_argument("--features-root", type=Path, default=Path("var/edge/features"), help="feature table root")
    parser.add_argument("--skill-dir", type=Path, required=True, help="directory with skilled_buys.parquet")
    parser.add_argument("--registration", type=Path, required=True, help="R3 registration JSON")
    parser.add_argument("--out", type=Path, default=Path("var/edge"), help="output root (writes <out>/r3/)")
    parser.add_argument("--ledger", type=Path, default=None, help="holdout ledger path (default: var/edge/holdout_ledger.jsonl)")
    parser.add_argument("--variants", type=_parse_variants, default=R.GRID_VARIANTS, help="comma-separated grid variants")
    parser.add_argument("--train-rate", type=float, default=1.0, help="deterministic training subsample rate in (0, 1]")
    parser.add_argument(
        "--max-train-rows",
        type=int,
        default=None,
        help="memory bound: per-fold deterministic subsample rate min(train_rate, N / eligible rows)",
    )
    args = parser.parse_args(argv)

    for label, path in (("base layer manifest", args.base / "manifest.json"), ("registration", args.registration)):
        if not Path(path).is_file():
            print(f"edge_r3: {label} missing: {path}", file=sys.stderr)
            return 2
    if not (args.skill_dir / "skilled_buys.parquet").is_file():
        print(f"edge_r3: skilled buys missing: {args.skill_dir / 'skilled_buys.parquet'}", file=sys.stderr)
        return 2

    feat_dirs: dict[str, Path] = {}
    for variant in args.variants:
        resolved = R.resolve_feature_dir(args.features_root, variant)
        if resolved is not None:
            feat_dirs[variant] = resolved

    try:
        copied = A.load_copied_trades()
    except (FileNotFoundError, ValueError) as exc:
        print(f"edge_r3: copied-trade rows unavailable: {exc}", file=sys.stderr)
        return 2

    now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        summary = R.run_r3(
            base_dir=args.base,
            feat_dirs=feat_dirs,
            skill_dir=args.skill_dir,
            registration_path=args.registration,
            out_dir=args.out,
            ledger_path=args.ledger,
            now_utc=now_utc,
            variants=args.variants,
            train_rate=args.train_rate,
            max_train_rows=args.max_train_rows,
            copied_trades=copied,
        )
    except (FileNotFoundError, KeyError, ValueError) as exc:
        print(f"edge_r3: {exc}", file=sys.stderr)
        return 2
    print(
        f"edge_r3: {len(summary['verdicts'])} verdict rows; primary grid {summary['primary_grid']}; "
        f"summary {args.out / 'r3' / 'summary.json'}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
