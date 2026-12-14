"""Evaluator (atom C4): T0/T1/T2 tests, MDE power rule, ledger reveal record, manifest, note.

Signatures are frozen; see ``contracts.py``.  Deterministic: the only randomness is the seeded
cluster bootstrap in ``harness``.  Nothing here reads the wall clock; the caller passes
``generated_utc`` in ``extra``.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence

import polars as pl

from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import harness as H

BUILDER_VERSION = "edge.evaluate.v1"

DISCLAIMER = (
    "Historical simulation only; not a claim that any strategy is or will be profitable. "
    "Net figures are under the stated execution profile."
)

# evaluate.py -> edge -> copy_trade -> data -> backend -> repository root
_REPO_ROOT = Path(__file__).resolve().parents[4]
_CONSUMED_EXTRA = ("generated_utc", "data_versions", "fee_regime", "ledger_reveal")


def _code_provenance() -> dict[str, Any]:
    """HEAD sha and whether tracked files differ from it.

    Untracked files are ignored (``--untracked-files=no``) so build artefacts such as
    ``__pycache__`` do not mark the code dirty.  If git cannot answer, sha and dirty are None.
    """

    try:
        sha = subprocess.run(
            ["git", "-C", str(_REPO_ROOT), "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=30, check=True,
        ).stdout.strip()
        status = subprocess.run(
            ["git", "-C", str(_REPO_ROOT), "status", "--porcelain", "--untracked-files=no"],
            capture_output=True, text=True, timeout=30, check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        return {"sha": None, "dirty": None, "error": f"git unavailable: {exc}"}
    return {"sha": sha, "dirty": bool(status.strip())}


# ---------------------------------------------------------------------------
# Test helpers
# ---------------------------------------------------------------------------


def _require_columns(frame: pl.DataFrame, names: Sequence[str], label: str) -> None:
    missing = [c for c in names if c not in frame.columns]
    if missing:
        raise KeyError(f"{label} is missing columns: {missing}")


def _clean(frame: pl.DataFrame, *, keys: Sequence[str], values: Sequence[str]) -> tuple[pl.DataFrame, int]:
    """Keep rows with non-null keys and finite values; when a ``weight`` column exists, keep rows
    whose weight is finite and > 0.  Returns (kept, number dropped)."""

    expr = pl.lit(True)
    for key in keys:
        expr = expr & pl.col(key).is_not_null()
    for value in values:
        expr = expr & pl.col(value).cast(pl.Float64).is_finite()
    if "weight" in frame.columns:
        weight = pl.col("weight").cast(pl.Float64)
        expr = expr & weight.is_finite() & (weight > 0.0)
    kept = frame.filter(expr)
    return kept, frame.height - kept.height


def _per_match_mean(frame: pl.DataFrame, value: str = "edge_settle") -> pl.DataFrame:
    """One row per match: the weight-weighted mean of ``value`` (weight 1 when absent)."""

    weight = pl.col("weight").cast(pl.Float64) if "weight" in frame.columns else pl.lit(1.0, dtype=pl.Float64)
    return (
        frame.select(pl.col("match_key"), pl.col(value).cast(pl.Float64).alias("_v"), weight.alias("_w"))
        .group_by("match_key")
        .agg(((pl.col("_v") * pl.col("_w")).sum() / pl.col("_w").sum()).alias("mean"))
    )


def _t0(frame: pl.DataFrame, value_col: str) -> tuple[C.CI, bool]:
    """``harness.t0_test`` on ``value_col`` clustered by match_key.

    ``t0_test`` takes no weight, so a frame with a ``weight`` column goes through
    ``cluster_bootstrap`` with the same pass rule (mean > 0 and lower bound > 0).
    """

    if "weight" not in frame.columns:
        out = H.t0_test(frame, value_col)
        return out["ci"], bool(out["passed"])
    ci = H.cluster_bootstrap(frame, value_col, cluster_col="match_key", weight_col="weight")
    passed = ci.mean is not None and ci.mean > 0 and ci.lo is not None and ci.lo > 0
    return ci, bool(passed)


# ---------------------------------------------------------------------------
# §2.2 tests and §2.3 power rule
# ---------------------------------------------------------------------------


def evaluate_registration(acted: pl.DataFrame, *, matched: pl.DataFrame, baselines: dict[str, pl.DataFrame], logloss: dict[str, float], n_test_matches: int, registration_hash: str) -> list[C.EvalResult]:
    """Apply §2.2 tests and the §2.3 power rule; returns T0, T1, T2a per baseline, T2b.

    * ``acted``: EDGE rows of acted decisions (``match_key``, ``edge_settle``; ``weight`` optional).
    * ``matched``: ``match_key, token_key, edge_settle_model, edge_settle_random``, one row per
      acted decision paired with its matched random entry.
    * ``baselines``: name -> EDGE rows of that baseline's acted decisions on the test months.
    * ``logloss``: ``{"q", "market", "n", "per_match"}``; ``per_match`` (optional) has
      ``match_key, ll_q, ll_market`` per match.

    Power first: if ``n_test_matches`` gives an MDE above the registered effect size, every test
    is ``underpowered``; the numbers are still computed and reported in ``details``.
    """

    if isinstance(n_test_matches, bool) or not isinstance(n_test_matches, int) or n_test_matches < 0:
        raise ValueError(f"n_test_matches must be a non-negative int: {n_test_matches!r}")
    pv = H.power_verdict(n_test_matches)
    underpowered = bool(pv["underpowered"])
    power = dict(pv)
    mde_value = pv["mde"]
    results: list[C.EvalResult] = []

    def emit(test: str, would_be: str, *, n_matches: int, n_decisions: int, ci: C.CI | None, details: dict[str, Any]) -> None:
        results.append(
            C.EvalResult(
                test=test,
                verdict="underpowered" if underpowered else would_be,
                n_matches=int(n_matches),
                n_decisions=int(n_decisions),
                ci=ci,
                mde=mde_value,
                registration_hash=registration_hash,
                details={
                    **details,
                    "power": power,
                    "underpowered_report_only": underpowered,
                    "would_be_verdict": would_be,
                },
            )
        )

    # T0: mean edge_settle of acted decisions, clustered by match.
    _require_columns(acted, ["match_key", "edge_settle"], "acted")
    acted_kept, acted_dropped = _clean(acted, keys=["match_key"], values=["edge_settle"])
    if acted_kept.height == 0:
        emit("T0", "not_available", n_matches=0, n_decisions=0, ci=None,
             details={"input_rows": acted.height, "dropped_null_rows": acted_dropped,
                      "reason": "no acted decision with a settled edge"})
    else:
        ci, passed = _t0(acted_kept, "edge_settle")
        emit("T0", "pass" if passed else "fail", n_matches=ci.n_clusters, n_decisions=ci.n_rows, ci=ci,
             details={"input_rows": acted.height, "dropped_null_rows": acted_dropped,
                      "rule": "mean > 0 and bootstrap lower bound > 0"})

    # T1: (model edge - matched random entry), same rule.
    _require_columns(matched, ["match_key", "token_key", "edge_settle_model", "edge_settle_random"], "matched")
    matched_kept, matched_dropped = _clean(
        matched, keys=["match_key", "token_key"], values=["edge_settle_model", "edge_settle_random"]
    )
    if matched_kept.height == 0:
        emit("T1", "not_available", n_matches=0, n_decisions=0, ci=None,
             details={"input_rows": matched.height, "dropped_null_rows": matched_dropped,
                      "reason": "no matched pair with both edges settled"})
    else:
        diff = matched_kept.with_columns(
            (pl.col("edge_settle_model").cast(pl.Float64) - pl.col("edge_settle_random").cast(pl.Float64)).alias("edge_diff")
        )
        ci, passed = _t0(diff, "edge_diff")
        emit("T1", "pass" if passed else "fail", n_matches=ci.n_clusters, n_decisions=ci.n_rows, ci=ci,
             details={"input_rows": matched.height, "dropped_null_rows": matched_dropped,
                      "rule": "mean(model - matched random) > 0 and bootstrap lower bound > 0"})

    # T2a: per baseline, per-match mean model edge minus per-match mean baseline edge.
    for name in sorted(baselines):
        test = f"T2a:{name}"
        base_frame = baselines[name]
        _require_columns(base_frame, ["match_key", "edge_settle"], f"baseline {name}")
        base_kept, base_dropped = _clean(base_frame, keys=["match_key"], values=["edge_settle"])
        common = {"baseline_input_rows": base_frame.height, "baseline_dropped_rows": base_dropped,
                  "model_dropped_null_rows": acted_dropped}
        if base_kept.height == 0:
            emit(test, "no_skilled_set", n_matches=0, n_decisions=0, ci=None,
                 details={**common, "reason": "baseline has no decisions (skilled set empty on the test months)"})
            continue
        if acted_kept.height == 0:
            emit(test, "not_available", n_matches=0, n_decisions=0, ci=None,
                 details={**common, "reason": "no acted decision with a settled edge"})
            continue
        model_pm = _per_match_mean(acted_kept)
        base_pm = _per_match_mean(base_kept).rename({"mean": "mean_base"})
        pairs = (
            model_pm.join(base_pm, on="match_key", how="inner")
            .select("match_key", (pl.col("mean") - pl.col("mean_base")).alias("diff"))
        )
        paired_keys = pairs.select("match_key")
        model_rows = acted_kept.join(paired_keys, on="match_key", how="semi").height
        base_rows = base_kept.join(paired_keys, on="match_key", how="semi").height
        details = {
            **common,
            "paired_matches": pairs.height,
            "model_only_matches": model_pm.height - pairs.height,
            "baseline_only_matches": base_pm.height - pairs.height,
            "paired_model_rows": model_rows,
            "paired_baseline_rows": base_rows,
            "pairing": "per-match weighted mean edge_settle; model minus baseline; matches present in both only",
            "rule": "mean > 0 and bootstrap lower bound > 0",
        }
        if pairs.height == 0:
            emit(test, "not_available", n_matches=0, n_decisions=0, ci=None,
                 details={**details, "reason": "no match present in both model and baseline"})
            continue
        ci, passed = _t0(pairs, "diff")
        emit(test, "pass" if passed else "fail", n_matches=ci.n_clusters, n_decisions=model_rows, ci=ci,
             details=details)

    # T2b: out-of-sample log-loss of q below the market's; with per-match detail, the match-cluster
    # bootstrap CI of (ll_q - ll_market) must also lie entirely below zero.
    ll = dict(logloss or {})
    q_raw, market_raw = ll.get("q"), ll.get("market")
    per_match = ll.get("per_match")
    n_dec = int(ll["n"]) if ll.get("n") is not None else 0
    if q_raw is None or market_raw is None:
        emit("T2b", "not_available", n_matches=n_test_matches, n_decisions=n_dec, ci=None,
             details={"reason": "log-loss of q or of the market price is missing"})
    else:
        q_val, market_val = float(q_raw), float(market_raw)
        q_below = q_val < market_val
        base_details = {"ll_q": q_val, "ll_market": market_val, "n_provided": ll.get("n") is not None}
        if per_match is None:
            emit("T2b", "pass" if q_below else "fail", n_matches=n_test_matches, n_decisions=n_dec, ci=None,
                 details={**base_details, "ci_computed": False,
                          "rule": "q < market only (per_match not provided)"})
        else:
            _require_columns(per_match, ["match_key", "ll_q", "ll_market"], "logloss per_match")
            pm = per_match.select(
                "match_key",
                (pl.col("ll_q").cast(pl.Float64) - pl.col("ll_market").cast(pl.Float64)).alias("d"),
            )
            pm_kept, pm_dropped = _clean(pm, keys=["match_key"], values=["d"])
            ci = H.cluster_bootstrap(pm_kept, "d", cluster_col="match_key")
            details = {**base_details, "ci_computed": True, "per_match_dropped_rows": pm_dropped,
                       "rule": "q < market and match-cluster CI upper bound < 0"}
            if ci.lo is None or ci.hi is None:
                emit("T2b", "not_available", n_matches=ci.n_clusters, n_decisions=n_dec, ci=ci,
                     details={**details, "reason": "fewer than two matches for the log-loss CI"})
            else:
                passed = q_below and ci.hi < 0.0
                emit("T2b", "pass" if passed else "fail", n_matches=ci.n_clusters, n_decisions=n_dec, ci=ci,
                     details=details)
    return results


# ---------------------------------------------------------------------------
# §5 manifest
# ---------------------------------------------------------------------------


def _plain(obj: Any, name: str) -> Any:
    """JSON round-trip (sorted keys, no NaN); raises ValueError naming ``name``."""

    try:
        return json.loads(json.dumps(obj, sort_keys=True, allow_nan=False))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} is not JSON-serialisable: {exc}") from exc


def _check_utc(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.endswith("Z"):
        raise ValueError(f"{name} must be a UTC ISO-8601 string ending in 'Z': {value!r}")
    try:
        parsed = datetime.fromisoformat(value[:-1])
    except ValueError as exc:
        raise ValueError(f"{name} is not ISO-8601: {value!r}") from exc
    if parsed.tzinfo is not None:
        raise ValueError(f"{name} must not carry an offset before 'Z': {value!r}")
    return value


def _registration_hash(registration: dict[str, Any], results: Sequence[C.EvalResult]) -> str:
    hashes = {r.registration_hash for r in results}
    if len(hashes) > 1:
        raise ValueError(f"results carry different registration hashes: {sorted(hashes)}")
    declared = registration.get("registration_hash")
    if hashes:
        value = next(iter(hashes))
        if declared is not None and declared != value:
            raise ValueError(f"registration_hash {declared!r} disagrees with results {value!r}")
        return value
    if declared is not None:
        return str(declared)
    return "sha256:" + hashlib.sha256(C.canonical_json(registration).encode("utf-8")).hexdigest()


def _execution(exec_mix: dict[str, int]) -> dict[str, Any]:
    mix = dict(exec_mix)
    unknown = sorted(set(mix) - set(C.EXEC_SOURCES))
    if unknown:
        raise ValueError(f"exec_mix has unknown exec sources: {unknown}")
    missing = [s for s in C.EXEC_SOURCES if s not in mix]
    if missing:
        raise ValueError(f"exec_mix must count every exec source; missing {missing}")
    for source in C.EXEC_SOURCES:
        value = mix[source]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"exec_mix[{source!r}] must be a non-negative int: {value!r}")
    counts = {s: int(mix[s]) for s in C.EXEC_SOURCES}
    total = sum(counts.values())
    filled = total - counts["unfilled"]
    fallback = counts["conservative_fallback"]
    return {
        "exec_source_counts": counts,
        "total_decisions": total,
        "filled": filled,
        "conservative_fallback": fallback,
        # conservative_fallback / (total filled); None when nothing filled
        "fallback_rate": (fallback / filled) if filled > 0 else None,
    }


def _power(results: Sequence[C.EvalResult]) -> dict[str, Any]:
    mdes = {r.mde for r in results if r.mde is not None}
    if len(mdes) > 1:
        raise ValueError(f"results disagree on the MDE: {sorted(mdes)}")
    mde = next(iter(mdes)) if mdes else None
    effect = C.EFFECT_SIZE_PER_SHARE
    return {
        "mde": mde,
        "effect": effect,
        "underpowered": mde is None or mde > effect,
    }


def _result_dict(result: C.EvalResult) -> dict[str, Any]:
    if result.verdict not in C.VERDICTS:
        raise ValueError(f"unknown verdict {result.verdict!r} for {result.test}")
    return {
        "test": result.test,
        "verdict": result.verdict,
        "n_matches": result.n_matches,
        "n_decisions": result.n_decisions,
        "ci": dataclasses.asdict(result.ci) if result.ci is not None else None,
        "mde": result.mde,
        "registration_hash": result.registration_hash,
        "details": result.details,
    }


def _reveal_dict(record: Any) -> dict[str, Any] | None:
    if record is None:
        return None
    if dataclasses.is_dataclass(record) and not isinstance(record, type):
        return dataclasses.asdict(record)
    if isinstance(record, dict):
        return dict(record)
    raise TypeError(f"ledger_reveal must be a RevealRecord, dict or None: {type(record).__name__}")


def build_manifest(*, registration: dict[str, Any], layer_versions: dict[str, str], results: list[C.EvalResult], exec_mix: dict[str, int], extra: dict[str, Any]) -> dict[str, Any]:
    """§5 manifest: registration hash, layer versions, code sha + dirty, fee regime, exec_source mix
    and fallback rate, book coverage window, MDE, verdicts and the ledger reveal record.

    ``extra`` must carry ``generated_utc`` (the only timestamp; the caller supplies it),
    ``data_versions`` (dict), ``fee_regime`` (description) and optionally ``ledger_reveal``
    (``RevealRecord`` or None).  Any other key is kept under ``extra``.
    """

    results = list(results)
    for result in results:
        if not isinstance(result, C.EvalResult):
            raise TypeError(f"results must be EvalResult: {type(result).__name__}")
    for key in ("generated_utc", "data_versions", "fee_regime"):
        if key not in extra:
            raise KeyError(f"extra must carry {key!r}")
    if not isinstance(extra["data_versions"], dict):
        raise ValueError("extra['data_versions'] must be a dict of dataset name to version")
    reg = _plain(registration, "registration")
    layers = _plain(layer_versions, "layer_versions")
    if not all(isinstance(v, str) for v in layers.values()):
        raise ValueError("layer_versions must map layer names to version strings")
    manifest = {
        "builder_version": BUILDER_VERSION,
        "contracts_version": C.CONTRACTS_VERSION,
        "generated_utc": _check_utc(extra["generated_utc"], "generated_utc"),
        "registration_hash": _registration_hash(reg, results),
        "registration": reg,
        "layer_versions": layers,
        "data_versions": _plain(extra["data_versions"], "data_versions"),
        "code": _plain(_code_provenance(), "code"),
        "fee_regime": _plain(extra["fee_regime"], "fee_regime"),
        "execution": _execution(exec_mix),
        "book_coverage": {
            "start_utc": C.BOOK_COVERAGE[0],
            "end_utc": C.BOOK_COVERAGE[1],
            "staleness_s": C.BOOK_STALENESS_S,
        },
        "power": _power(results),
        "verdicts": [_result_dict(r) for r in results],
        "verdict_counts": {v: sum(1 for r in results if r.verdict == v) for v in C.VERDICTS},
        "ledger_reveal": _reveal_dict(extra.get("ledger_reveal")),
        "extra": {k: v for k, v in extra.items() if k not in _CONSUMED_EXTRA},
    }
    return _plain(manifest, "manifest")


# ---------------------------------------------------------------------------
# Markdown note: every number is read from the manifest.
# ---------------------------------------------------------------------------


def _fmt(value: Any) -> str:
    if value is None:
        return "not available"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return f"{value:.4f}"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, dict):
        return ", ".join(f"{k} {_fmt(v)}" for k, v in sorted(value.items()))
    if isinstance(value, (list, tuple)):
        return ", ".join(_fmt(v) for v in value)
    return str(value)


def _cell(value: Any) -> str:
    return _fmt(value).replace("|", "\\|")


def _table(headers: Sequence[str], rows: Sequence[Sequence[Any]]) -> list[str]:
    out = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    out += ["| " + " | ".join(_cell(c) for c in row) + " |" for row in rows]
    return out + [""]


def render_note(manifest: dict[str, Any]) -> str:
    """Markdown note whose every number is read from the manifest (4 dp for floats)."""

    m = manifest
    lines: list[str] = ["# Copy-trade edge evaluation note", "", f"> {DISCLAIMER}", ""]

    lines += ["## Identity", ""]
    lines += _table(
        ["Field", "Value"],
        [
            ["Generated (UTC)", m["generated_utc"]],
            ["Builder", m["builder_version"]],
            ["Contracts", m["contracts_version"]],
            ["Registration hash", m["registration_hash"]],
            ["Code SHA", m["code"]["sha"]],
            ["Code dirty (tracked files)", m["code"]["dirty"]],
            ["Fee regime", m["fee_regime"]],
        ],
    )

    power = m["power"]
    lines += ["## Power", ""]
    lines += _table(
        ["Quantity", "Value"],
        [
            ["MDE per share", power["mde"]],
            ["Registered effect per share", power["effect"]],
            ["Status", "underpowered: no test month revealed" if power["underpowered"] else "powered"],
        ],
    )

    lines += ["## Verdicts", ""]
    verdict_rows = []
    for r in m["verdicts"]:
        ci = r["ci"] or {}
        would_be = r["details"].get("would_be_verdict") if r["details"].get("underpowered_report_only") else None
        verdict_rows.append([
            r["test"],
            f"**{r['verdict']}**",
            r["n_matches"],
            r["n_decisions"],
            ci.get("mean"),
            ci.get("lo"),
            ci.get("hi"),
            would_be if would_be is not None else "-",
        ])
    lines += _table(
        ["Test", "Verdict", "Matches", "Decisions", "Mean", "CI low", "CI high", "Would be if powered"],
        verdict_rows,
    )
    counts = m["verdict_counts"]
    lines += ["Verdict counts: " + ", ".join(f"{v} {counts[v]}" for v in sorted(counts)), ""]

    lines += ["### Test details", ""]
    for r in m["verdicts"]:
        lines.append(f"- **{r['test']}**")
        for key in sorted(r["details"]):
            if key in ("underpowered_report_only", "would_be_verdict"):
                continue
            lines.append(f"  - {key}: {_fmt(r['details'][key])}")
    lines.append("")

    execution = m["execution"]
    cov = m["book_coverage"]
    lines += ["## Execution", ""]
    lines += _table(
        ["Exec source", "Decisions"],
        [[s, execution["exec_source_counts"][s]] for s in sorted(execution["exec_source_counts"])]
        + [["Total decisions", execution["total_decisions"]],
           ["Filled", execution["filled"]],
           ["Conservative fallback", execution["conservative_fallback"]],
           ["Fallback rate (conservative fallback / filled)", execution["fallback_rate"]]],
    )
    lines += _table(
        ["Book coverage", "Value"],
        [["Start (UTC)", cov["start_utc"]], ["End (UTC)", cov["end_utc"]],
         ["Staleness limit (s)", cov["staleness_s"]]],
    )

    lines += ["## Holdout ledger", ""]
    reveal = m["ledger_reveal"]
    if reveal is None:
        lines += ["No reveal recorded for this run.", ""]
    else:
        lines += _table(
            ["Field", "Value"],
            [
                ["Universe", reveal["universe"]],
                ["Split", reveal["split"]],
                ["Reveal index", reveal["reveal_index"]],
                ["Warning", reveal["warning"] if reveal["warning"] is not None else "none"],
                ["Variant", reveal["variant"]],
                ["Recorded (UTC)", reveal["ts_utc"]],
                ["Code SHA", reveal["code_sha"]],
                ["Code dirty", reveal["code_dirty"]],
            ],
        )

    lines += ["## Layer and data versions", ""]
    lines += [f"- {name}: `{value}`" for name, value in sorted(m["layer_versions"].items())]
    lines += [f"- {name}: `{value}`" for name, value in sorted(m["data_versions"].items())]
    lines += ["", "Rendered from the manifest only; no value is computed here.", ""]
    return "\n".join(lines)
