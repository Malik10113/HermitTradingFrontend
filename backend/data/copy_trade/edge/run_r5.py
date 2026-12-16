"""R5 driver: event table, market picture and walk-forward distortion checks (roadmap §4).

One facade over the merged edge modules.  Nothing here re-implements a layer:

* ``events.build_events_month`` + ``events.match_placebos`` build the tagged taker-BUY table of a month;
* ``market_picture.build_picture_month`` builds PICTURE rows (event x delay) for the kept events;
* ``distortion.fit_distortion`` / ``predict_gap`` / ``calibration_report`` run a monthly walk-forward;
* ``run_skill.get_or_record_reveal`` records the holdout reveal (one per month and variant).

Rules
-----
* **Reveal before outcomes.** For each month the reveal is recorded before ``events_fn`` (the only
  reader of settlements) runs for that month.  Re-runs of the same variant append nothing.
* **Kept rows.** Only events with ``is_skilled`` or ``is_placebo`` enter the picture and the
  walk-forward; counts of all / skilled / placebo / unmatched rows are recorded per month.
* **Walk-forward.** Months are processed in ascending order.  Month ``m`` (not the first) is
  predicted by a fit on the joined picture rows of the *earlier* months of this run only; the
  predicted month never enters its own training frame.  A fold without training or prediction rows
  is recorded with a status and no numbers are invented.
* **Checks only.** Outputs are calibration and gap-curve checks.  No trading verdict is produced.
* Deterministic: no wall clock inside the driver (``now_utc`` is passed in), seeds only from ``contracts``.
  Missing values stay null; nothing is interpolated.

Layout under ``out_root``
-------------------------
``events/<month>.parquet``, ``picture/<month>.parquet``, ``distortion/<month>.parquet`` (months after the
first), ``calibration.json``, ``gap_curve.json``, ``manifest.json``, ``note.md``.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import Any, Callable, Sequence

import polars as pl

from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import distortion as D
from backend.data.copy_trade.edge import events as EV
from backend.data.copy_trade.edge import market_picture as MP
from backend.data.copy_trade.edge import run_skill as R
from backend.data.copy_trade.edge.io import atomic_write_parquet
from backend.data.copy_trade.research.io import atomic_write_json_indent, sha256_file

BUILDER_VERSION = "edge.run_r5.v1"
DEFAULT_VARIANT = "r5_picture"

# v4 variants and the input variant each one is registered on (docs/edge/R5_registration.json).
_V4_INPUT = {"r5_gmodel_bfdr": "r4_skill_v4_gmodel"}
DEFAULT_REGISTRATION = Path("docs/edge/R5_registration.json")
DEFAULT_OUT_ROOT = Path("var/edge/r5")
DELAY_LABELS: tuple[str, ...] = tuple(str(d) for d in C.PICTURE_DELAYS_S) + (C.PICTURE_KICKOFF_LABEL,)
GROUPS = ("skilled", "placebo")

EventsFn = Callable[[str, pl.DataFrame], pl.DataFrame]
PictureFn = Callable[..., pl.DataFrame]
FitFn = Callable[[pl.DataFrame], Any]
PredictFn = Callable[[Any, pl.DataFrame], pl.DataFrame]
CalibrationFn = Callable[[pl.DataFrame, pl.DataFrame], dict[str, Any]]


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _validate_months(months: Sequence[str]) -> list[str]:
    if not months:
        raise ValueError("months must not be empty")
    out: list[str] = []
    for m in months:
        R._check_month(m)
        if m in C.EXCLUDED_MONTHS:
            raise ValueError(f"month {m} is excluded (unsettled) and is never read")
        out.append(m)
    if len(set(out)) != len(out):
        raise ValueError(f"duplicate months: {out}")
    return sorted(out)


def _write_parquet(frame: pl.DataFrame, path: Path) -> None:
    atomic_write_parquet(frame, path)


def _jsonable(obj: Any) -> Any:
    return json.loads(json.dumps(obj, sort_keys=True, default=str, allow_nan=False))


def _joined(picture: pl.DataFrame, events: pl.DataFrame) -> pl.DataFrame:
    """PICTURE rows with the event columns the distortion model needs (left join on event_id)."""

    if events["event_id"].is_duplicated().any():
        raise ValueError("events frame has duplicate event_id")
    side = events.select("event_id", "own_edge_shrunk", "p_skilled", "size_usd", "phase", "y")
    return picture.join(side, on="event_id", how="left")


def _read(path: Path) -> pl.DataFrame:
    return pl.read_parquet(path)


def _mean(frame: pl.DataFrame, col: str) -> float | None:
    if frame.height == 0:
        return None
    value = frame[col].mean()
    return None if value is None else float(value)


def _gap_curve(rows: pl.DataFrame) -> dict[str, dict[str, dict[str, Any]]]:
    """Per delay label and group: rows with both a prediction and a realised gap; means and n."""

    out: dict[str, dict[str, dict[str, Any]]] = {}
    for label in DELAY_LABELS:
        entry: dict[str, dict[str, Any]] = {}
        for group in GROUPS:
            sub = rows.filter(
                (pl.col("delay_label") == label)
                & (pl.col("group") == group)
                & pl.col("pred_gap_mean").is_not_null()
                & pl.col("gap_left").is_not_null()
            )
            entry[group] = {
                "n": sub.height,
                "mean_predicted": _mean(sub, "pred_gap_mean"),
                "mean_realised": _mean(sub, "gap_left"),
            }
        out[label] = entry
    return out


# ---------------------------------------------------------------------------
# pass 1: one month at a time
# ---------------------------------------------------------------------------


def _build_month(
    month: str,
    *,
    skill_v2: pl.DataFrame,
    reg: str,
    variant: str,
    lag_s: int,
    max_events: int | None,
    ledger_path: Path | None,
    now_utc: str,
    out: Path,
    events_fn: EventsFn,
    picture_fn: PictureFn,
) -> dict[str, Any]:
    reveal = R.get_or_record_reveal(
        R.UNIVERSE, reg, month, variant=variant, ledger_path=ledger_path, now_utc=now_utc
    )
    events = C.conform(events_fn(month, skill_v2), C.SKILL_EVENT_SCHEMA)
    n_all = events.height
    if max_events is not None and n_all > max_events:
        # deterministic hash cap: event_id is a sha256 prefix, so the smallest ids form a fixed subset
        events = events.sort("event_id").head(max_events)
    tagged = EV.match_placebos(events, seed=C.SEED)
    kept = tagged.filter(pl.col("is_skilled").fill_null(False) | pl.col("is_placebo").fill_null(False))
    counts = {
        "all": n_all,
        "after_cap": events.height,
        "skilled": tagged.filter(pl.col("is_skilled").fill_null(False)).height,
        "placebo": tagged.filter(pl.col("is_placebo").fill_null(False)).height,
        "unmatched": tagged.height - kept.height,
        "kept": kept.height,
    }

    picture = C.conform(picture_fn(kept, month, lag_s=lag_s), C.PICTURE_SCHEMA)
    _write_parquet(kept, out / "events" / f"{month}.parquet")
    _write_parquet(picture, out / "picture" / f"{month}.parquet")
    return {
        "month": month,
        "reveal": asdict(reveal),
        "counts": counts,
        "picture_rows": picture.height,
        "capped": events.height < n_all,
        "events_digest": C.frame_digest(kept),
        "picture_digest": C.frame_digest(picture),
    }


# ---------------------------------------------------------------------------
# pass 2: walk-forward
# ---------------------------------------------------------------------------


def _walk_forward(
    months: list[str],
    *,
    out: Path,
    fit_fn: FitFn,
    predict_fn: PredictFn,
    calibration_fn: CalibrationFn,
    outputs: dict[str, str],
) -> dict[str, Any]:
    fits: dict[str, Any] = {}
    pred_parts: list[pl.DataFrame] = []
    picture_parts: list[pl.DataFrame] = []
    curve_parts: list[pl.DataFrame] = []
    per_month_cal: dict[str, dict[str, Any]] = {}
    per_month_pred: dict[str, tuple[pl.DataFrame, pl.DataFrame]] = {}

    fits[months[0]] = {"status": "first_month_no_training"}
    for i, m in enumerate(months[1:], start=1):
        earlier = months[:i]
        picture_m = _read(out / "picture" / f"{m}.parquet")
        events_m = _read(out / "events" / f"{m}.parquet")
        train = pl.concat(
            [_joined(_read(out / "picture" / f"{p}.parquet"), _read(out / "events" / f"{p}.parquet")) for p in earlier]
        )
        # Rows whose match has no ESPN coverage have no moment type (n_news_events unknown);
        # they are excluded from the distortion fit and prediction and counted, never guessed.
        n_train_no_moment = int(train.filter(pl.col("moment_type").is_null()).height) if "moment_type" in train.columns else 0
        if "moment_type" in train.columns:
            train = train.filter(pl.col("moment_type").is_not_null())
        if train.height == 0:
            fits[m] = {"status": "no_training_rows", "train_months": earlier}
            continue
        test_rows = _joined(picture_m, events_m)
        n_pred_no_moment = int(test_rows.filter(pl.col("moment_type").is_null()).height) if "moment_type" in test_rows.columns else 0
        if "moment_type" in test_rows.columns:
            test_rows = test_rows.filter(pl.col("moment_type").is_not_null())
        if test_rows.height == 0:
            fits[m] = {"status": "no_predicted_rows", "train_months": earlier}
            continue
        fit = fit_fn(train)
        pred = C.conform(predict_fn(fit, test_rows), C.DISTORTION_SCHEMA)
        dist_path = out / "distortion" / f"{m}.parquet"
        _write_parquet(pred, dist_path)
        outputs[f"distortion/{m}.parquet"] = sha256_file(dist_path)
        fits[m] = _jsonable(
            {
                "status": "fitted",
                "train_months": earlier,
                "kappa_s": dict(fit.kappa_s),
                "gamma": fit.gamma,
                "rho_s": fit.rho_s,
                "sigma": fit.sigma,
                "prior_sd": fit.prior_sd,
                "beta": fit.beta,
                "kappa_at_edge": list(fit.kappa_at_edge),
                "n_train": fit.n_train,
                "n_train_rows": train.height,
                "n_predict_rows": test_rows.height,
                "n_train_rows_no_moment_type": n_train_no_moment,
                "n_predict_rows_no_moment_type": n_pred_no_moment,
            }
        )
        pred_parts.append(pred)
        picture_parts.append(picture_m)
        per_month_pred[m] = (pred, picture_m)
        kind = events_m.select("event_id", pl.when(pl.col("is_skilled")).then(pl.lit("skilled")).otherwise(pl.lit("placebo")).alias("group"))
        curve_parts.append(
            pred.select("event_id", "delay_label", "pred_gap_mean")
            .join(picture_m.select("event_id", "delay_label", "gap_left"), on=["event_id", "delay_label"], how="inner")
            .join(kind, on="event_id", how="left")
        )

    if pred_parts:
        pred_all = pl.concat(pred_parts)
        picture_all = pl.concat(picture_parts)
        calibration: dict[str, Any] = {
            "status": "evaluated",
            "pooled": calibration_fn(pred_all, picture_all),
            "by_month": {},
        }
        for m, (pred, picture_m) in per_month_pred.items():
            per_month_cal[m] = calibration_fn(pred, picture_m)
        calibration["by_month"] = per_month_cal
        curve_rows = pl.concat(curve_parts)
    else:
        calibration = {"status": "no_predictions", "pooled": None, "by_month": {}}
        curve_rows = pl.DataFrame(
            schema={"event_id": pl.Utf8, "delay_label": pl.Utf8, "pred_gap_mean": pl.Float64,
                    "gap_left": pl.Float64, "group": pl.Utf8}
        )

    cal_path = out / "calibration.json"
    atomic_write_json_indent(cal_path, _jsonable(calibration))
    outputs["calibration.json"] = sha256_file(cal_path)

    curve = {"delay_labels": list(DELAY_LABELS), "by_delay": _gap_curve(curve_rows)}
    curve_path = out / "gap_curve.json"
    atomic_write_json_indent(curve_path, _jsonable(curve))
    outputs["gap_curve.json"] = sha256_file(curve_path)
    return {"fits": fits, "calibration": calibration, "gap_curve": curve}


# ---------------------------------------------------------------------------
# note
# ---------------------------------------------------------------------------


def _fmt(value: Any) -> str:
    if value is None:
        return "not available"
    if isinstance(value, float):
        return f"{value:.6g}"
    return str(value)


def _render_note(manifest: dict[str, Any], calibration: dict[str, Any], curve: dict[str, Any]) -> str:
    lines = [
        f"# R5 driver note — variant `{manifest['variant']}`",
        "",
        f"- Registration hash: `{manifest['registration_hash']}`",
        f"- Lag: {manifest['lag_s']} s; months: {', '.join(manifest['months'])}",
        f"- Code: `{manifest['code']['sha']}` (dirty: {manifest['code']['dirty']})",
        f"- Layer version: `{manifest['layer_version']}`",
        f"- Selection: `{manifest['selection']}`" + (f" (bfdr_q {manifest['bfdr_q']})" if manifest["bfdr_q"] is not None else ""),
        "",
        "## Event counts per month",
        "",
        "| month | all | after cap | skilled | placebo | unmatched | kept | picture rows |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for m in manifest["months"]:
        rec = manifest["per_month"][m]
        c = rec["counts"]
        lines.append(
            f"| {m} | {c['all']} | {c['after_cap']} | {c['skilled']} | {c['placebo']} | "
            f"{c['unmatched']} | {c['kept']} | {rec['picture_rows']} |"
        )
    lines += ["", "## Walk-forward fits", ""]
    for m, fit in manifest["fits"].items():
        if fit.get("status") != "fitted":
            lines.append(f"- {m}: {fit.get('status')}")
            continue
        lines.append(
            f"- {m}: train {', '.join(fit['train_months'])}; n_train {_fmt(fit['n_train'])} "
            f"(rows {fit['n_train_rows']}); gamma {_fmt(fit['gamma'])}; rho_s {_fmt(fit['rho_s'])}; "
            f"sigma {_fmt(fit['sigma'])}; prior_sd {_fmt(fit['prior_sd'])}; beta {_fmt(fit.get('beta'))}; "
            f"kappa_s {json.dumps(fit['kappa_s'], sort_keys=True)}; kappa at grid max {fit.get('kappa_at_edge', [])}"
        )
    lines += ["", "## Realised vs predicted gap by delay (skilled / placebo)", "",
              "| delay | group | n | mean predicted | mean realised |", "|---|---|---|---|---|"]
    for label in curve["delay_labels"]:
        for group in GROUPS:
            g = curve["by_delay"][label][group]
            lines.append(f"| {label} | {group} | {g['n']} | {_fmt(g['mean_predicted'])} | {_fmt(g['mean_realised'])} |")
    lines += ["", "## Calibration checks (verbatim from calibration.json)", "", "```json",
              json.dumps(calibration, sort_keys=True, indent=2), "```", "",
              "Checks only: this note reports calibration and the realised-vs-predicted gap curve. "
              "It is not a trading verdict and evaluates no strategy.", ""]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# driver
# ---------------------------------------------------------------------------


def run_r5(
    *,
    skill_v2_path: Path | str,
    registration_path: Path | str = DEFAULT_REGISTRATION,
    out_root: Path | str = DEFAULT_OUT_ROOT,
    ledger_path: Path | None = None,
    variant: str = DEFAULT_VARIANT,
    lag_s: int = C.ESPN_OBSERVATION_LAG_S,
    months: Sequence[str] = C.TEST_MONTHS,
    max_events_per_month: int | None = None,
    selection: str = "floor",
    now_utc: str,
    events_fn: EventsFn | None = None,
    picture_fn: PictureFn | None = None,
    fit_fn: FitFn | None = None,
    predict_fn: PredictFn | None = None,
    calibration_fn: CalibrationFn | None = None,
) -> dict[str, Any]:
    """Build the R5 event table and picture per month, run the walk-forward and the checks.

    ``selection`` (``floor`` or ``bfdr``, see ``C.SKILL_SELECTIONS``) is passed to the default
    ``events.build_events_month`` as the skilled-flag rule; ``bfdr`` uses ``C.SKILL_BFDR_Q``.
    An injected ``events_fn(month, skill_v2)`` is used as given, so it owns its own selection.
    ``picture_fn(kept, month, lag_s=...)``, ``fit_fn``, ``predict_fn`` and ``calibration_fn`` default to
    the merged module functions; keyword injection is for tests.
    ``now_utc`` (ISO-8601 with offset or ``Z``) is required because a new reveal record needs a timestamp.
    Returns the manifest dict (also written as ``out_root/manifest.json``).
    """

    if max_events_per_month is not None and max_events_per_month < 1:
        raise ValueError("max_events_per_month must be >= 1")
    if selection not in C.SKILL_SELECTIONS:
        raise ValueError(f"selection must be one of {C.SKILL_SELECTIONS}: {selection!r}")
    if not isinstance(lag_s, int) or lag_s < 0:
        raise ValueError(f"lag_s must be a non-negative int: {lag_s!r}")
    if not variant:
        raise ValueError("variant must be a non-empty string")
    skill_path = Path(skill_v2_path)
    if not skill_path.is_file():
        raise FileNotFoundError(f"skill_v2 file not found: {skill_path}")
    if variant in _V4_INPUT:
        # Provenance check before any reveal or ledger write: a v4 variant must read its registered input.
        if selection != "bfdr":
            raise ValueError(f"variant {variant!r} requires selection 'bfdr', found {selection!r}")
        expected_input = _V4_INPUT[variant]
        input_manifest = skill_path.parent / "manifest.json"
        if not input_manifest.is_file():
            raise ValueError(
                f"input provenance not available: variant {variant!r} expects input variant "
                f"{expected_input!r}; no manifest.json beside {skill_path}"
            )
        found_input = json.loads(input_manifest.read_text(encoding="utf-8")).get("variant")
        if found_input != expected_input:
            raise ValueError(
                f"input variant mismatch for {variant!r}: expected {expected_input!r}, found {found_input!r} "
                f"in {input_manifest}"
            )
    month_list = _validate_months(months)
    generated = R._z(now_utc, "now_utc")
    spec = R._load_registration(registration_path)
    reg = R.registration_hash(registration_path)
    out = Path(out_root)

    skill_v2 = C.conform(pl.read_parquet(skill_path), C.SKILL_V2_SCHEMA)
    ev_fn: EventsFn = (
        events_fn
        if events_fn is not None
        else (lambda month, skill: EV.build_events_month(month, skill, selection=selection, q=C.SKILL_BFDR_Q))
    )
    pic_fn: PictureFn = picture_fn if picture_fn is not None else MP.build_picture_month
    fit: FitFn = fit_fn if fit_fn is not None else D.fit_distortion
    pred: PredictFn = predict_fn if predict_fn is not None else D.predict_gap
    cal: CalibrationFn = calibration_fn if calibration_fn is not None else D.calibration_report

    outputs: dict[str, str] = {}
    per_month: dict[str, Any] = {}
    reveals: dict[str, Any] = {}
    for m in month_list:
        rec = _build_month(
            m,
            skill_v2=skill_v2,
            reg=reg,
            variant=variant,
            lag_s=lag_s,
            max_events=max_events_per_month,
            ledger_path=ledger_path,
            now_utc=generated,
            out=out,
            events_fn=ev_fn,
            picture_fn=pic_fn,
        )
        per_month[m] = rec
        reveals[m] = rec["reveal"]
        outputs[f"events/{m}.parquet"] = sha256_file(out / "events" / f"{m}.parquet")
        outputs[f"picture/{m}.parquet"] = sha256_file(out / "picture" / f"{m}.parquet")

    walk = _walk_forward(
        month_list, out=out, fit_fn=fit, predict_fn=pred, calibration_fn=cal, outputs=outputs
    )

    sha, dirty = R._code_state()
    layer_params: dict[str, Any] = {
        "variant": variant,
        "lag_s": lag_s,
        "months": month_list,
        "max_events_per_month": max_events_per_month,
        "delays_s": list(C.PICTURE_DELAYS_S),
        "kickoff_label": C.PICTURE_KICKOFF_LABEL,
        "seed": C.SEED,
        "moment_types": list(C.MOMENT_TYPES),
    }
    # floor keeps the pre-v4 params, so existing floor runs keep their layer hash.
    if selection != "floor":
        layer_params["selection"] = selection
        layer_params["bfdr_q"] = C.SKILL_BFDR_Q
    layer_version = C.layer_version(
        "r5",
        builder_version=BUILDER_VERSION,
        inputs={"skill_v2": sha256_file(skill_path), "registration": reg},
        params=layer_params,
    )
    manifest = _jsonable(
        {
            "builder_version": BUILDER_VERSION,
            "contracts_version": C.CONTRACTS_VERSION,
            "layer": "r5",
            "layer_version": layer_version,
            "generated_utc": generated,
            "universe": R.UNIVERSE,
            "variant": variant,
            "registration_hash": reg,
            "registration": spec,
            "lag_s": lag_s,
            "months": month_list,
            "max_events_per_month": max_events_per_month,
            "selection": selection,
            "bfdr_q": C.SKILL_BFDR_Q if selection == "bfdr" else None,
            "contracts_v4_version": C.CONTRACTS_V4_VERSION,
            "reveals": reveals,
            "code": {"sha": sha, "dirty": dirty},
            "data_versions": {"skill_v2_sha256": sha256_file(skill_path)},
            "per_month": per_month,
            "fits": walk["fits"],
            "calibration_status": walk["calibration"]["status"],
            "outputs": outputs,
        }
    )
    atomic_write_json_indent(out / "manifest.json", manifest)
    (out / "note.md").write_text(_render_note(manifest, walk["calibration"], walk["gap_curve"]), encoding="utf-8")
    return manifest
