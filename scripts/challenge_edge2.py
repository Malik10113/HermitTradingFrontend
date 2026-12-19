#!/usr/bin/env python3
"""edge2 expanding-window study CLI (read-only inputs; writes only under ``--out-root``).

Loads the kickoff-month inputs, runs every variant with ``expanding.run_expanding`` and writes
``monthly.parquet``, ``pooled.parquet``, ``calibration.parquet``, ``skips.parquet``,
``summary.md`` and ``manifest.json`` into ``<out-root>/<key>/`` (``<12-hex key>``, plus ``-dirty`` when
the git tree is dirty). The key hashes the argv-derived parameters, the input fingerprints, the edge2
code version, and the git HEAD sha and dirty flag (see ``run_key``). Refuses months outside
2024-08..2025-12 before any input is read. No holdout reveal is made.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import polars as pl  # noqa: E402

from backend import config  # noqa: E402
from backend.data.challenge.edge2 import common, expanding  # noqa: E402
from backend.data.challenge.edge2 import clv, halftime, inplay, outside, poisson, surprise, weighting  # noqa: E402
from backend.data.challenge.edge2 import conditional, consensus, flow, maker, sentiment  # noqa: E402
from backend.data.challenge.edge2.calibrate import FACTORIES  # noqa: E402
from backend.data.challenge.edge2.contracts import HORIZONS_MIN, VERSION, MethodSpec  # noqa: E402
from backend.data.challenge.edge2.inputs import build_inputs, last_build_stats  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MONTHS = "2024-10..2025-12"
CAL_SUBSET = ("identity", "logistic")  # calibrators for outside_close, inplay_markout, poisson_cv
OUTSIDE_SOURCES = ("pinnacle", "betfair_exchange")
REVEAL_STATEMENT = "2025 kickoff months only; no holdout reveal"
_MONTH = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
_OUTPUTS = ("monthly", "pooled", "calibration", "skips")


def parse_months(text: str) -> list[str]:
    """``A..B`` (inclusive, YYYY-MM) or a comma-separated list of YYYY-MM."""
    text = text.strip()
    if ".." in text:
        start, _, end = text.partition("..")
        for m in (start, end):
            if not _MONTH.match(m):
                raise argparse.ArgumentTypeError(f"bad month {m!r}; expected YYYY-MM")
        y, mo = (int(x) for x in start.split("-"))
        y2, mo2 = (int(x) for x in end.split("-"))
        out: list[str] = []
        while (y, mo) <= (y2, mo2):
            out.append(f"{y:04d}-{mo:02d}")
            y, mo = (y + 1, 1) if mo == 12 else (y, mo + 1)
        return out
    months = [m.strip() for m in text.split(",") if m.strip()]
    for m in months:
        if not _MONTH.match(m):
            raise argparse.ArgumentTypeError(f"bad month {m!r}; expected YYYY-MM")
    return months


def _names(text: str) -> list[str]:
    return [x.strip() for x in text.split(",") if x.strip()]


def _horizons(text: str) -> list[int]:
    out = []
    for x in _names(text):
        try:
            out.append(int(x))
        except ValueError as exc:
            raise argparse.ArgumentTypeError(f"bad horizon {x!r}") from exc
    return out


def build_variants(calibrators: Sequence[str], horizons: Sequence[int],
                   sources: Sequence[str]) -> list[tuple[MethodSpec, dict[str, Any]]]:
    """Every variant of the study as (MethodSpec, cfg); cfg["variant"] is the unique label.

    ``clv_pooled`` runs for every calibrator; ``outside_close`` and ``poisson_cv`` for the
    identity/logistic pair among the requested calibrators; ``inplay_markout`` for every horizon
    with that pair."""
    for cal in calibrators:
        if cal not in FACTORIES:
            raise ValueError(f"edge2: unknown calibrator {cal!r}; expected one of {sorted(FACTORIES)}")
    for h in horizons:
        if h not in HORIZONS_MIN:
            raise ValueError(f"edge2: horizon {h} not in {list(HORIZONS_MIN)}")
    pair = [c for c in CAL_SUBSET if c in calibrators]
    out: list[tuple[MethodSpec, dict[str, Any]]] = []

    def add(spec: MethodSpec, label: str, **cfg: Any) -> None:
        out.append((spec, {**cfg, "variant": label}))

    add(weighting.METHODS[0], "settle_match")
    add(weighting.METHODS[1], "settle_fill")
    for cal in calibrators:
        add(clv.METHOD, f"clv_pooled:{cal}", calibrator=FACTORIES[cal])
    for src in sources:
        for cal in pair:
            add(outside.METHOD, f"outside_close:{src}:{cal}", outside_source=src,
                calibrator=FACTORIES[cal])
    for h in horizons:
        for cal in pair:
            add(inplay.METHOD, f"inplay_markout:{h}m:{cal}", horizon_min=h, calibrator=FACTORIES[cal])
    add(surprise.METHOD, surprise.METHOD.name)
    for cal in pair:
        add(poisson.METHOD, f"poisson_cv:{cal}", calibrator=FACTORIES[cal])
    add(halftime.METHOD, halftime.METHOD.name)
    # research rounds 1-2 (model-free conditional tests, consensus selection, maker side)
    for spec in conditional.METHODS:
        add(spec, f"r1:{spec.name}")
    for spec in consensus.METHODS:
        add(spec, f"r2:{spec.name}")
    for spec in maker.METHODS:
        add(spec, f"r2:{spec.name}", needs_maker_entries=True)
    for spec in flow.METHODS:
        add(spec, f"r3:{spec.name}")
    for spec in sentiment.METHODS:
        add(spec, f"r4:{spec.name}")

    labels = [cfg["variant"] for _, cfg in out]
    dup = sorted({x for x in labels if labels.count(x) > 1})
    if dup:
        raise ValueError(f"edge2: duplicate variant labels: {dup}")
    return out


def _fingerprint(path: Path | None) -> dict[str, Any] | None:
    if path is None:
        return None
    st = os.stat(path)
    return {"path": str(path), "size": int(st.st_size), "mtime_ns": int(st.st_mtime_ns)}


def _git(*args: str) -> str | None:
    try:
        res = subprocess.run(["git", "-C", str(REPO_ROOT), *args], capture_output=True, text=True,
                             timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return res.stdout.strip() if res.returncode == 0 else None


def _git_state() -> dict[str, Any]:
    sha = _git("rev-parse", "HEAD")
    status = _git("status", "--porcelain")
    return {"sha": sha, "dirty": None if status is None else bool(status)}


def run_key(params: dict[str, Any], fingerprints: dict[str, Any], code_version: str,
            git_sha: str | None, git_dirty: bool | None) -> str:
    """Output-directory key: 12 hex chars of SHA-256 over the parameters, input fingerprints, code
    version, git HEAD sha and dirty flag. A dirty tree appends ``-dirty``, so edits to the code
    never reuse a directory written by a clean run of another commit."""
    payload = json.dumps({
        "params": params, "inputs": fingerprints, "code_version": code_version,
        "git": {"sha": git_sha, "dirty": git_dirty},
    }, sort_keys=True, separators=(",", ":"))
    key = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]
    return f"{key}-dirty" if git_dirty else key


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _atomic_write(path: Path, payload: bytes | None = None, frame: pl.DataFrame | None = None) -> None:
    """Write through a temp file in the same directory, then ``os.replace``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    os.close(fd)
    try:
        if frame is not None:
            frame.write_parquet(tmp)
        else:
            Path(tmp).write_bytes(payload or b"")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _num(x: Any, fmt: str = ".4f") -> str:
    if x is None or not math.isfinite(float(x)):
        return "not available"
    return format(float(x), fmt)


def _summary(pooled: pl.DataFrame, skips: pl.DataFrame, calibration: pl.DataFrame,
             test_months: list[str], loaded: list[str], variants: list[str]) -> str:
    lines = [
        "# edge2 expanding-window summary",
        "",
        f"- Version: `{VERSION}`",
        f"- Months loaded: {', '.join(loaded) if loaded else 'none'}",
        f"- Test months: {', '.join(test_months) if test_months else 'none'}",
        f"- {REVEAL_STATEMENT}; holdout reveals: 0",
        f"- Variants: {len(variants)}; pooled cells: {pooled.height}; "
        f"eligible cells: {int(pooled['eligible'].sum()) if pooled.height else 0}; "
        f"skips: {skips.height}; calibration rows: {calibration.height}",
        "",
        "## Counts per variant",
        "",
        "| variant | cells | eligible | BH flags | stable | skips |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for v in variants:
        sub = pooled.filter(pl.col("variant") == v)
        lines.append(
            f"| {v} | {sub.height} | {int(sub['eligible'].sum())} | {int(sub['bh_flag'].sum())} "
            f"| {int(sub['stable'].sum())} | {skips.filter(pl.col('variant') == v).height} |")
    lines += ["", "## Cells with a BH flag or a stable pattern", ""]
    flagged = pooled.filter(pl.col("bh_flag") | pl.col("stable"))
    if flagged.height == 0:
        lines.append("None.")
    else:
        lines += [
            "| variant | method | estimand | price_band | timing | n_matches | edge | se | "
            "p_value | bh_flag | stable |",
            "|---|---|---|---|---|---:|---:|---:|---:|---|---|",
        ]
        for r in flagged.to_dicts():
            lines.append(
                f"| {r['variant']} | {r['method']} | {r['estimand']} | {r['price_band']} | "
                f"{r['timing']} | {r['n_matches']} | {_num(r['edge'])} | {_num(r['se'])} | "
                f"{_num(r['p_value'])} | {str(r['bh_flag']).lower()} | {str(r['stable']).lower()} |")
    lines += ["", "Edges are per share, net of the 1x fee, from the buyer's side; "
              "historical simulation output only.", ""]
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--months", default=DEFAULT_MONTHS, type=parse_months,
                        help=f"kickoff months, 'A..B' or comma list (default {DEFAULT_MONTHS})")
    parser.add_argument("--tape", type=Path,
                        default=Path(config.VAR_DIR) / "factors/trader_tape_events.parquet")
    parser.add_argument("--lifecycle", type=Path, default=Path(config.LIFECYCLE_PATH))
    parser.add_argument("--events", type=Path, default=Path(config.VAR_DIR) / "edge2/events_2025.parquet")
    parser.add_argument("--outside", type=Path,
                        default=Path(config.VAR_DIR) / "external/football_data/outside.parquet")
    parser.add_argument("--outside-history", type=Path,
                        default=Path(config.VAR_DIR) / "external/football_data/outside_history.parquet")
    parser.add_argument("--clock", type=Path,
                        default=Path(config.VAR_DIR) / "external/polymarket_clock/clock.parquet",
                        help="API clock artifact (tx_fingerprint -> api_ts); omitted when missing")
    parser.add_argument("--min-train", type=int, default=3)
    parser.add_argument("--out-root", type=Path, default=Path(config.VAR_DIR) / "challenge/edge2")
    parser.add_argument("--calibrators", type=_names, default=_names("identity,logistic,beta,spline"))
    parser.add_argument("--horizons", type=_horizons, default=_horizons("2,5,10"))
    args = parser.parse_args(list(argv) if argv is not None else None)

    try:
        months = common.check_months(args.months)
        variants = build_variants(args.calibrators, args.horizons, OUTSIDE_SOURCES)
    except ValueError as exc:
        print(f"challenge_edge2: {exc}", file=sys.stderr)
        return 2
    if args.min_train < 1:
        print("challenge_edge2: --min-train must be >= 1", file=sys.stderr)
        return 2

    optional = {"events": args.events, "outside": args.outside,
                "outside_history": args.outside_history, "clock": args.clock}
    omitted = [name for name, p in optional.items() if not p.exists()]
    present = {name: (p if p.exists() else None) for name, p in optional.items()}

    try:
        inputs = build_inputs(
            args.tape, months, lifecycle_path=args.lifecycle, events_path=present["events"],
            outside_path=present["outside"], outside_history_path=present["outside_history"],
            clock_path=present["clock"],
        )
    except FileNotFoundError as exc:
        print(f"challenge_edge2: {exc}", file=sys.stderr)
        return 2
    input_stats = dict(last_build_stats())

    if any(cfg.get("needs_maker_entries") for _, cfg in variants):
        maker_inputs = build_inputs(
            args.tape, months, lifecycle_path=args.lifecycle, events_path=present["events"],
            outside_path=present["outside"], outside_history_path=present["outside_history"],
            clock_path=present["clock"], role="maker",
        )
        input_stats["maker_entries"] = maker_inputs.entries.height
        for _, cfg in variants:
            if cfg.get("needs_maker_entries"):
                cfg["maker_entries"] = maker_inputs.entries

    results = expanding.run_expanding(inputs, variants, min_train=args.min_train)

    loaded = common.check_months(inputs.months())
    test_months = loaded[args.min_train:]
    labels = [cfg["variant"] for _, cfg in variants]
    fingerprints = {
        "tape": _fingerprint(args.tape), "lifecycle": _fingerprint(args.lifecycle),
        "events": _fingerprint(present["events"]), "outside": _fingerprint(present["outside"]),
        "outside_history": _fingerprint(present["outside_history"]),
        "clock": _fingerprint(present["clock"]),
    }
    params = {
        "months": months, "min_train": args.min_train, "calibrators": args.calibrators,
        "horizons": args.horizons, "outside_sources": list(OUTSIDE_SOURCES),
        "variants": labels,
        "paths": {"tape": str(args.tape), "lifecycle": str(args.lifecycle),
                  "events": str(args.events), "outside": str(args.outside),
                  "outside_history": str(args.outside_history), "clock": str(args.clock)},
    }
    git = _git_state()
    key = run_key(params, fingerprints, VERSION, git["sha"], git["dirty"])
    out_dir = Path(args.out_root) / key
    out_dir.mkdir(parents=True, exist_ok=True)

    frames = {
        "monthly": results["monthly"], "pooled": results["pooled"],
        "calibration": results["calibration"], "skips": results["skips"],
    }
    outputs: dict[str, dict[str, Any]] = {}
    for name in _OUTPUTS:
        path = out_dir / f"{name}.parquet"
        _atomic_write(path, frame=frames[name])
        outputs[f"{name}.parquet"] = {"sha256": _sha256(path), "rows": frames[name].height}

    summary_path = out_dir / "summary.md"
    _atomic_write(summary_path, payload=_summary(
        results["pooled"], results["skips"], results["calibration"], test_months, loaded,
        labels).encode("utf-8"))
    outputs["summary.md"] = {"sha256": _sha256(summary_path), "rows": None}

    manifest = {
        "edge2_version": VERSION,
        "argv": list(argv) if argv is not None else sys.argv[1:],
        "params": params,
        "git": git,
        "inputs": fingerprints,
        "omitted_optional_inputs": omitted,
        "input_stats": input_stats,
        "months_requested": months,
        "months_loaded": loaded,
        "test_months": test_months,
        "outputs": outputs,
        "reveals": 0,
        "statement": REVEAL_STATEMENT,
    }
    _atomic_write(out_dir / "manifest.json",
                  payload=(json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode("utf-8"))
    print(json.dumps({"out_dir": str(out_dir), "key": key, "outputs": {
        k: v["rows"] for k, v in outputs.items()}}, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
