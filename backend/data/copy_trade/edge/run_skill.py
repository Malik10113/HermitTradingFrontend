"""Skill run and R2 reveal driver (G2P): one facade over the merged edge modules.

Composes ``pipeline`` (base partitions, edge rows, power), ``skill`` (lots, bidirectional share,
monthly skilled set), ``skill_flow`` (skilled buys), ``baselines`` (copy-all decisions),
``evaluate`` (T0 and the manifest), ``ledger`` (append-only reveal record) and ``harness``
(cluster bootstrap).  No merged module is edited here; nothing re-implements a layer.

Rules
-----
* **Reveal before outcomes.** Every test month present in the base layer is revealed by
  ``get_or_record_reveal`` before any settlement is read.  A reveal is one ledger line per
  (universe, registration hash, month); a re-run returns the first record and appends nothing.
* **Outcome guard.** Every outcome-dependent read goes through ``pipeline.edge_rows_month``, which
  raises ``PermissionError`` for a test or excluded month unless a reveal with that split is passed.
* **Excluded months** (``C.EXCLUDED_MONTHS``, unsettled) are never read; the skill set is built
  only over the remaining months.
* **Stop rule (G2).** If no wallet is skilled in any test month, ``outcome`` is ``no_skilled_set``.
  The R2 evaluation still runs: with no copy-all decisions its T0 is ``not_available``.
* **R2 evaluation.** Copy-all decisions are the first skilled taker BUY per token, pooled over the
  test months in ascending order (a token is acted on once).  Only T0 has inputs here.  T1 has no
  matched-random pairs and T2 has no baselines or log-loss, so ``evaluate`` reports them as
  ``not_available``.  ``n_test_matches`` comes from ``pipeline.power_check``.
* **Skilled-set summary** per test month: skilled wallets, and the match-clustered mean
  ``follower_edge`` of skilled versus other lots (``harness.cluster_bootstrap``).

Layout under ``out_dir``
------------------------
``skill/<ver16>/``  lots.parquet, skill.parquet, skilled_buys.parquet, manifest.json
``r2/``             R2_manifest.json, R2_note.md, r2_summary.json

Deterministic: no wall clock (``now_utc`` is passed in), seeds only from ``contracts``.
"""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence

import polars as pl

from backend.data.copy_trade.edge import baselines as B
from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import evaluate as E
from backend.data.copy_trade.edge import harness as H
from backend.data.copy_trade.edge import ledger as L
from backend.data.copy_trade.edge import pipeline as P
from backend.data.copy_trade.edge import skill as K
from backend.data.copy_trade.edge import skill_flow as SF
from backend.data.copy_trade.research.io import atomic_write_json_indent, sha256_file
from backend.data.factors.preregistration import preregistration_hash

BUILDER_VERSION = "edge.run_skill.v1"
UNIVERSE = "polymarket_football_moneyline_big4"
REVEAL_VARIANT = "r2_skill"
FEE_REGIME = (
    "fee_regime.historical_sports_rate(exec_ts_s, league); per-share fee = rate * a * (1 - a)"
)
COMPACT_SCHEMA: dict[str, pl.DataType] = {
    "wallet": pl.Utf8,
    "condition_id": pl.Utf8,
    "token_symbol": pl.Utf8,
    "side": pl.Utf8,
    "usd": pl.Float64,
    "ts_s": pl.Int64,
    "month": pl.Utf8,
}
COPY_MATCHED_SCHEMA: dict[str, pl.DataType] = {
    "token_key": pl.Utf8,
    "match_key": pl.Utf8,
    "edge_settle_model": pl.Float64,
    "edge_settle_random": pl.Float64,
}

_MONTH_RE = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")
_REPO_ROOT = Path(__file__).resolve().parents[4]


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------


def _check_month(month: str) -> str:
    if not isinstance(month, str) or _MONTH_RE.match(month) is None:
        raise ValueError(f"month must be 'YYYY-MM': {month!r}")
    return month


def _start_s(month: str) -> int:
    _check_month(month)
    return int(datetime(int(month[:4]), int(month[5:7]), 1, tzinfo=timezone.utc).timestamp())


def _utc(value: str, name: str) -> datetime:
    """Parse an ISO-8601 timestamp that carries an offset or 'Z'; naive values are rejected."""

    if not isinstance(value, str):
        raise ValueError(f"{name} must be an ISO-8601 string: {value!r}")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{name} is not ISO-8601: {value!r}") from exc
    if parsed.tzinfo is None:
        raise ValueError(f"{name} must be timezone-aware UTC: {value!r}")
    return parsed.astimezone(timezone.utc)


def _z(value: str, name: str) -> str:
    """UTC ISO-8601 with a trailing 'Z' (the form ``evaluate.build_manifest`` requires)."""

    return _utc(value, name).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _in(col: str, values: Sequence[str]) -> pl.Expr:
    """``is_in`` that is well-typed for an empty list (matches nothing)."""

    return pl.col(col).is_in(list(values)) if values else pl.lit(False)


def _month_expr() -> pl.Expr:
    """UTC ``YYYY-MM`` of ``ts_s``."""

    return pl.from_epoch(pl.col("ts_s"), time_unit="s").dt.strftime("%Y-%m")


def _write_parquet(frame: pl.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    frame.write_parquet(tmp, compression="zstd", statistics=False)
    tmp.replace(path)


def _jsonable(obj: Any) -> Any:
    return json.loads(json.dumps(obj, sort_keys=True, default=str, allow_nan=False))


def _code_state() -> tuple[str, bool]:
    """HEAD sha and whether any file (untracked included) differs from it.

    Raises ``RuntimeError`` when git cannot answer: a reveal is never recorded without a code sha.
    """

    try:
        sha = subprocess.run(
            ["git", "-C", str(_REPO_ROOT), "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=30, check=True,
        ).stdout.strip()
        status = subprocess.run(
            ["git", "-C", str(_REPO_ROOT), "status", "--porcelain"],
            capture_output=True, text=True, timeout=30, check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"cannot record a reveal: git unavailable for the code sha ({exc})") from exc
    return sha, bool(status.strip())


def _load_registration(path: Path | str) -> dict[str, Any]:
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"registration file not found: {p}")
    spec = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(spec, dict):
        raise ValueError(f"registration must be a JSON object: {p}")
    return spec


# ---------------------------------------------------------------------------
# registration and reveal
# ---------------------------------------------------------------------------


def registration_hash(path: Path | str) -> str:
    """``sha256:`` + ``preregistration_hash`` of the registration JSON object at ``path``.

    ``preregistration_hash`` accepts a plain dict (canonical sorted-key JSON), so it is used as is;
    the ``sha256:`` prefix matches every other version string in the programme.
    """

    return "sha256:" + preregistration_hash(_load_registration(path))


def get_or_record_reveal(
    universe: str,
    reg_hash: str,
    month: str,
    *,
    variant: str,
    ledger_path: Path | None = None,
    now_utc: str,
) -> C.RevealRecord:
    """The reveal for (universe, reg_hash, split=month, variant), or a new one appended to the ledger.

    The lookup keys on the variant as well, so a new variant on the same registration and month
    records its own reveal (and counts as a further variant).  A re-run of the same variant finds
    the existing record and writes nothing.  ``now_utc`` is supplied by the caller and is used only
    when a new record is written.
    """

    _check_month(month)
    for record in L.read_ledger(ledger_path):
        if (
            record.universe == universe
            and record.registration_hash == reg_hash
            and record.split == month
            and record.variant == variant
        ):
            return record
    sha, dirty = _code_state()
    return L.record_reveal(
        universe,
        reg_hash,
        month,
        variant=variant,
        code_sha=sha,
        code_dirty=dirty,
        now_utc=now_utc,
        path=ledger_path,
    )


# ---------------------------------------------------------------------------
# lots and compact fills
# ---------------------------------------------------------------------------


def build_lots(
    base_dir: Path | str,
    months: Iterable[str],
    *,
    reveals: dict[str, C.RevealRecord],
    delay_s: int = C.DELAY_PRIMARY_S,
) -> pl.DataFrame:
    """LOTS_SCHEMA over ``months`` (one month of spine at a time).

    Per month: taker-BUY lots (``skill.wallet_lots``); decisions = unique (token_key, match_key,
    ts_s) of those lots; edge rows at ``ts + delay_s`` through ``pipeline.edge_rows_month``, which
    needs ``reveals[month]`` for a test month; then ``skill.attach_follower_edge``.  Months in
    ``C.EXCLUDED_MONTHS`` are skipped.  A test month without a reveal raises ``PermissionError``.
    """

    base = Path(base_dir)
    manifest = P._read_manifest(base)
    tokens = P._read_table(base / "tokens.parquet", C.TOKENS_SCHEMA)
    parts: list[pl.DataFrame] = []
    for month in sorted({_check_month(m) for m in months}):
        if month in C.EXCLUDED_MONTHS:
            continue
        spine_m = P._read_partition(base, manifest, month)
        lots_m = K.wallet_lots(spine_m, tokens)
        del spine_m
        if lots_m.is_empty():
            continue
        decisions = lots_m.select("token_key", "match_key", "ts_s").unique(
            subset=["token_key", "match_key", "ts_s"], keep="first", maintain_order=True
        )
        edges = P.edge_rows_month(base, month, decisions, delay_s=delay_s, reveal=reveals.get(month))
        parts.append(K.attach_follower_edge(lots_m, edges))
    if not parts:
        return C.empty_frame(C.LOTS_SCHEMA)
    return C.conform(pl.concat(parts), C.LOTS_SCHEMA)


def compact_fills(base_dir: Path | str, months: Iterable[str]) -> pl.DataFrame:
    """Fills compacted per (wallet, condition_id, token_symbol, side, month), usd summed.

    ``ts_s`` is the first second of the month.  ``skill.bidir_shares`` filters ``ts_s < start``, so
    at every month start the compact frame yields the same shares as the full spine (equal up to
    float summation order).  Reads one partition at a time.
    """

    base = Path(base_dir)
    manifest = P._read_manifest(base)
    parts: list[pl.DataFrame] = []
    for month in sorted({_check_month(m) for m in months}):
        part = P._read_partition(base, manifest, month)
        agg = (
            part.group_by(["wallet", "condition_id", "token_symbol", "side", "month"])
            .agg(pl.col("usd").sum().alias("usd"))
            .with_columns(pl.lit(_start_s(month), dtype=pl.Int64).alias("ts_s"))
        )
        parts.append(agg.select(list(COMPACT_SCHEMA)))
    if not parts:
        return C.empty_frame(COMPACT_SCHEMA)
    out = pl.concat(parts)
    return out.sort(list(COMPACT_SCHEMA), nulls_last=True)


# ---------------------------------------------------------------------------
# summaries
# ---------------------------------------------------------------------------


def _skill_counts(skill: pl.DataFrame, months: Sequence[str]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for month in months:
        sub = skill.filter(pl.col("month") == month)
        cut = sub["bidir_cut"].to_list()
        out[month] = {
            "wallets_evaluated": sub.height,
            "eligible": sub.filter(~pl.col("excluded_bidir") & (pl.col("n_lots") >= 2)).height,
            "skilled": sub.filter(pl.col("skilled")).height,
            "excluded_bidir": sub.filter(pl.col("excluded_bidir")).height,
            "cut": float(cut[0]) if cut else None,
        }
    return out


def _month_summary(month: str, lots: pl.DataFrame, skill: pl.DataFrame) -> dict[str, Any]:
    """Skilled-set size and match-clustered mean follower_edge of skilled versus other lots."""

    skilled_wallets = skill.filter((pl.col("month") == month) & pl.col("skilled"))["wallet"].to_list()
    lots_m = lots.filter(_month_expr() == month).filter(pl.col("follower_edge").is_not_null())
    skilled_lots = lots_m.filter(_in("wallet", skilled_wallets))
    other_lots = lots_m.filter(~_in("wallet", skilled_wallets))
    return {
        "month": month,
        "n_skilled": len(skilled_wallets),
        "skilled_lots": skilled_lots.height,
        "other_lots": other_lots.height,
        "skilled_follower_edge": asdict(H.cluster_bootstrap(skilled_lots, "follower_edge", cluster_col="match_key")),
        "other_follower_edge": asdict(H.cluster_bootstrap(other_lots, "follower_edge", cluster_col="match_key")),
    }


def _copy_all_edges(
    base: Path, skilled_buys: pl.DataFrame, test_months: Sequence[str], reveals: dict[str, C.RevealRecord]
) -> pl.DataFrame:
    """Edge rows of copy-all decisions: first skilled taker BUY per token, pooled over test months."""

    seen: set[str] = set()
    parts: list[pl.DataFrame] = []
    for month in test_months:
        buys_m = skilled_buys.filter(pl.col("month") == month)
        dec = B.copy_all_decisions(buys_m).filter(~pl.col("token_key").is_in(sorted(seen)))
        seen.update(dec["token_key"].to_list())
        if dec.height:
            parts.append(P.edge_rows_month(base, month, dec, delay_s=C.DELAY_PRIMARY_S, reveal=reveals[month]))
    if not parts:
        return C.empty_frame(C.EDGE_ROW_SCHEMA)
    return pl.concat(parts)


def _exec_mix(acted: pl.DataFrame) -> dict[str, int]:
    counts = {s: 0 for s in C.EXEC_SOURCES}
    if acted.height:
        for source, n in acted.group_by("exec_source").agg(pl.len().alias("n")).iter_rows():
            if source in counts:
                counts[source] = int(n)
    return counts


# ---------------------------------------------------------------------------
# driver
# ---------------------------------------------------------------------------


def run_skill(
    base_dir: Path | str,
    out_dir: Path | str,
    *,
    registration_path: Path | str,
    ledger_path: Path | None = None,
    now_utc: str,
) -> dict[str, Any]:
    """Build lots, skill set and skilled buys; run R2 on the test months; write all artifacts.

    Returns the summary dict (also written as ``out_dir/r2/r2_summary.json``).
    """

    base = Path(base_dir)
    out = Path(out_dir)
    generated = _z(now_utc, "now_utc")
    manifest = P._read_manifest(base)
    spec = _load_registration(registration_path)
    reg = registration_hash(registration_path)

    data_months = sorted(manifest["months"])
    months = [m for m in data_months if m not in C.EXCLUDED_MONTHS]
    test_present = [m for m in C.TEST_MONTHS if m in months]

    reveals: dict[str, C.RevealRecord] = {
        m: get_or_record_reveal(UNIVERSE, reg, m, variant=REVEAL_VARIANT, ledger_path=ledger_path, now_utc=now_utc)
        for m in test_present
    }

    lots = build_lots(base, months, reveals=reveals, delay_s=C.DELAY_PRIMARY_S)
    fills = compact_fills(base, months)
    skill = K.build_skill(lots, fills, months=months)
    skill_parts = [
        SF.skilled_buys(P._read_partition(base, manifest, m), skill) for m in months
    ]
    skilled_buys = (
        pl.concat(skill_parts) if skill_parts else C.empty_frame(C.SKILLED_BUYS_SCHEMA)
    )

    base_version = str(manifest["version"])
    skill_version = C.layer_version(
        "skill",
        builder_version=BUILDER_VERSION,
        inputs={"base": base_version, "registration": reg},
        params={
            "delay_s": C.DELAY_PRIMARY_S,
            "months": months,
            "skill_builder": K.BUILDER_VERSION,
            "skill_flow_builder": SF.BUILDER_VERSION,
            "seed": C.SEED,
            "bidir_cut_grid": list(C.BIDIR_CUT_GRID),
        },
    )
    ver16 = skill_version[7:23]
    skill_dir = out / "skill" / ver16
    _write_parquet(lots, skill_dir / "lots.parquet")
    _write_parquet(skill, skill_dir / "skill.parquet")
    _write_parquet(skilled_buys, skill_dir / "skilled_buys.parquet")
    skill_manifest = {
        "layer": "skill",
        "version": skill_version,
        "builder_version": BUILDER_VERSION,
        "contracts_version": C.CONTRACTS_VERSION,
        "base_version": base_version,
        "registration_hash": reg,
        "months": months,
        "excluded_months": [m for m in data_months if m in C.EXCLUDED_MONTHS],
        "test_months_revealed": test_present,
        "rows": {"lots": lots.height, "skill": skill.height, "skilled_buys": skilled_buys.height},
        "counts": _skill_counts(skill, months),
        "outputs": {
            name: sha256_file(skill_dir / name) for name in ("lots.parquet", "skill.parquet", "skilled_buys.parquet")
        },
    }
    atomic_write_json_indent(skill_dir / "manifest.json", _jsonable(skill_manifest))

    # ---- R2 evaluation on the test months ----
    any_skilled = any(
        skill.filter((pl.col("month") == m) & pl.col("skilled")).height > 0 for m in test_present
    )
    outcome = "evaluated" if any_skilled else "no_skilled_set"
    acted = _copy_all_edges(base, skilled_buys, test_present, reveals)
    matched = C.empty_frame(COPY_MATCHED_SCHEMA)
    n_test_matches = int(P.power_check(base)["n_test_matches"])
    results = E.evaluate_registration(
        acted,
        matched=matched,
        baselines={},
        logloss={},
        n_test_matches=n_test_matches,
        registration_hash=reg,
    )
    exec_mix = _exec_mix(acted)
    month_summaries = [_month_summary(m, lots, skill) for m in test_present]
    first_reveal = reveals[test_present[0]] if test_present else None
    layer_versions = {"base": base_version, "skill": skill_version}
    r2_manifest = E.build_manifest(
        registration=spec,
        layer_versions=layer_versions,
        results=results,
        exec_mix=exec_mix,
        extra={
            "generated_utc": generated,
            "data_versions": {**manifest["inputs"], "base_layer": base_version},
            "fee_regime": FEE_REGIME,
            "ledger_reveal": first_reveal,
            "reveals": {m: asdict(r) for m, r in reveals.items()},
            "outcome": outcome,
            "copy_all_decisions": acted.height,
            "test_months": test_present,
        },
    )
    r2_dir = out / "r2"
    atomic_write_json_indent(r2_dir / "R2_manifest.json", r2_manifest)
    (r2_dir / "R2_note.md").write_text(E.render_note(r2_manifest), encoding="utf-8")

    summary = _jsonable(
        {
            "outcome": outcome,
            "registration_hash": reg,
            "universe": UNIVERSE,
            "generated_utc": generated,
            "layer_version": skill_version,
            "base_version": base_version,
            "months": months,
            "test_months": test_present,
            "excluded_months": [m for m in data_months if m in C.EXCLUDED_MONTHS],
            "reveals": {m: asdict(r) for m, r in reveals.items()},
            "skill_counts": skill_manifest["counts"],
            "per_month": month_summaries,
            "n_test_matches": n_test_matches,
            "copy_all_decisions": acted.height,
            "exec_mix": exec_mix,
            "verdicts": [
                {"test": r.test, "verdict": r.verdict, "n_matches": r.n_matches,
                 "n_decisions": r.n_decisions, "ci": asdict(r.ci) if r.ci is not None else None}
                for r in results
            ],
            "paths": {
                "skill_dir": str(skill_dir),
                "r2_manifest": str(r2_dir / "R2_manifest.json"),
                "r2_note": str(r2_dir / "R2_note.md"),
                "r2_summary": str(r2_dir / "r2_summary.json"),
            },
            "builder_version": BUILDER_VERSION,
        }
    )
    atomic_write_json_indent(r2_dir / "r2_summary.json", summary)
    return summary
