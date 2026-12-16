"""Registered R6 procedure: response policy, skilled-vs-placebo evaluation, attribution, G4.

Walk-forward over the months of an R5 output directory (``events/``, ``picture/``,
``distortion/``, one ``<month>.parquet`` each).  For each predicted month ``m``:

* costs of every (event, response delay) row are computed once per month and cached on disk
  (``<out>/cache``);
* ``theta_m`` = ``response.calibrate_theta`` of the placebo decision statistics of the months
  strictly before ``m``; no prior placebo statistic gives ``theta_m = None`` and the month takes
  no action (recorded);
* skilled and placebo events are decided separately with the same ``theta_m`` and simulated
  with ``response.simulate_actions``; the rows go to ``<out>/response/<m>.parquet``.

Verdicts use the primary rows only: ``exec_source`` in ``PRIMARY_EXEC_SOURCES`` (a fresh live book or
a quiet book, see ``book.book_state_expr``).  T0 and T3 are also reported on the fresh-only rows
(``exec_source == 'book'``) as a sensitivity block ``fresh_only`` in results.json.  Rows priced on any
other source are counted and reported apart and are never pooled into a verdict.  Outcomes of months in ``C.EXCLUDED_MONTHS`` and later
are never read: such months are skipped.  Reveals are recorded for the registered test months
before any outcome of them is read; G4 (power of the unseen months) only counts settled matches
and records no reveal.

Exchange and book reads are injected (``cost_fn`` / ``simulate_fn`` / ``bindings_fn``); without
injection the production bindings are built from the base layer at ``base_dir``.  Nothing here
reads the wall clock: ``now_utc`` is supplied by the caller and is needed only when a reveal is
written.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import re
import shutil
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import polars as pl

from backend.data.copy_trade.edge import attribution as A
from backend.data.copy_trade.edge import baselines as B
from backend.data.copy_trade.edge import book as BK
from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import evaluate as E
from backend.data.copy_trade.edge import harness as H
from backend.data.copy_trade.edge import pipeline as P
from backend.data.copy_trade.edge import response as R
from backend.data.copy_trade.edge import run_skill as RS

DRIVER_VERSION = "edge.run_r6.v1"
REGISTRATION_DEFAULT = Path("docs/edge/R6_registration.json")
OUT_DEFAULT = Path("var/edge/r6")
VARIANT_DEFAULT = "r6_response"
VARIANT_MAKER_QUEUE = "r6_maker_queue"   # registered 2026-12-16; a queue run with the default label is relabelled
# v4 variants and the input variant each one is registered on (docs/edge/R6_registration.json).
_V4_INPUT = {"r6_gmodel_bfdr": "r5_gmodel_bfdr"}
COPY_ALL_DELAY_S = 5
_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
_LAST_TEST_MONTH = max(C.TEST_MONTHS)
_DECILE_COUNT = 10
_COMPONENTS = ("own_edge", "absorbed", "clock_news", "spread_impact", "fee", "realised_edge")
_ATTR_GROUPS = ("p_decile", "moment_type", "phase", "delay_s", "price_band")
PRIMARY_EXEC_SOURCES = ("book", "book_quiet")   # verdict rows (owner 2026-12-15: quiet-book rule)
FRESH_ONLY_EXEC_SOURCES = ("book",)            # sensitivity rows: live fresh book only

AsOf = Callable[[pl.DataFrame], pl.DataFrame]


@dataclass(frozen=True)
class MonthBindings:
    """Per-month book and print lookups (production: from the base layer; tests: injected)."""

    prints: pl.DataFrame      # SPINE print columns for simulate_actions (token_key, ts_s, role, side, price, shares)
    quotes_fn: AsOf
    fills_fn: AsOf
    prints_fn: AsOf
    queue_fn: AsOf | None = None   # maker queue lookup (bid_queue_asof); required by maker_mode 'queue'


BindingsFn = Callable[[str], MonthBindings]
CostFn = Callable[[pl.DataFrame], pl.DataFrame]
# simulate_fn(decisions, month, *, events, prints, fold[, queue_fn]); queue_fn is passed only in queue mode.
SimulateFn = Callable[..., pl.DataFrame]


def production_bindings(base_dir: Path | str, *, maker_queue: bool = False) -> BindingsFn:
    """Bind book and last-print lookups to the base layer at ``base_dir`` (as ``pipeline`` does).

    ``maker_queue`` also binds the displayed-bid queue lookup (``book.bid_queue_asof``) for maker_mode 'queue'.
    """

    base = Path(base_dir)
    manifest = P._read_manifest(base)
    token_map = P._read_table(base / "token_map.parquet", BK.TOKEN_MAP_SCHEMA)
    books_dir = Path(manifest["books_dir"])

    def queue_lookup(q: pl.DataFrame) -> pl.DataFrame:
        return BK.bid_queue_asof(q, token_map=token_map, books_dir=books_dir, max_age_s=C.BOOK_QUIET_MAX_S)

    def bind(month: str) -> MonthBindings:
        prints, cov = P._window(base, manifest, month)
        return MonthBindings(
            prints=prints,
            # Quiet-book rule: snapshots up to BOOK_QUIET_MAX_S reach the state classifier; the 60 s
            # default would null every quiet snapshot before it is priced.
            quotes_fn=lambda q: BK.quotes_asof(
                q, token_map=token_map, books_dir=books_dir, max_age_s=C.BOOK_QUIET_MAX_S
            ),
            fills_fn=lambda q: BK.fills_asof(
                q, token_map=token_map, stake_usd=C.STAKE_USD, books_dir=books_dir,
                max_age_s=C.BOOK_QUIET_MAX_S,
            ),
            prints_fn=lambda q: P._last_prints(prints, cov, q),
            queue_fn=queue_lookup if maker_queue else None,
        )

    return bind


# ---------------------------------------------------------------------------
# input helpers
# ---------------------------------------------------------------------------


def _check_month(month: str) -> str:
    if not isinstance(month, str) or _MONTH_RE.match(month) is None:
        raise ValueError(f"month must be 'YYYY-MM': {month!r}")
    return month


def _unique(frame: pl.DataFrame, keys: list[str], name: str) -> None:
    if frame.select(keys).is_duplicated().any():
        raise ValueError(f"{name} has duplicate keys {keys}")


def _r5_months(r5_dir: Path) -> list[str]:
    """Months of the R5 output; events and picture must cover every month (a missing one is named).

    Distortion is per month optional: R5 makes no prediction for its first month (no training data),
    so a month without a distortion file is kept and recorded as ``months_no_prediction`` by the caller.
    A distortion month with no events or picture is an error.
    """

    found: dict[str, set[str]] = {}
    for kind in ("events", "picture", "distortion"):
        sub = r5_dir / kind
        if not sub.is_dir():
            raise FileNotFoundError(f"R5 dataset missing: {sub} (expected {kind}/<month>.parquet)")
        found[kind] = {p.stem for p in sub.glob("*.parquet") if _MONTH_RE.match(p.stem)}
    union = set().union(*found.values())
    if not union:
        raise FileNotFoundError(f"no month present under {r5_dir}")
    for kind in ("events", "picture"):
        missing = sorted(union - found[kind])
        if missing:
            raise FileNotFoundError(
                f"R5 {kind} missing for months {missing} under {r5_dir / kind} (no silent fallback)"
            )
    return sorted(union)


def _has_prediction(r5_dir: Path, month: str) -> bool:
    return (r5_dir / "distortion" / f"{month}.parquet").is_file()


def _read_month(r5_dir: Path, kind: str, month: str) -> pl.DataFrame:
    path = r5_dir / kind / f"{month}.parquet"
    if not path.is_file():
        raise FileNotFoundError(f"R5 {kind} for {month} missing: {path}")
    return pl.read_parquet(path)


def _population(events: pl.DataFrame) -> pl.DataFrame:
    """SKILL_EVENT_SCHEMA rows of every taker buy; ``pop`` is the skilled-or-placebo subset."""

    ev = C.conform(events, C.SKILL_EVENT_SCHEMA)
    _unique(ev, ["event_id"], "events")
    return ev


def _decision_population(ev: pl.DataFrame) -> pl.DataFrame:
    return ev.filter(pl.col("is_skilled").fill_null(False) | pl.col("is_placebo").fill_null(False))


def _cost_rows(pop: pl.DataFrame) -> pl.DataFrame:
    """One row per (event, response delay) with the decision time t_s = t0_s + delay_s."""

    delays = pl.DataFrame({"delay_s": list(C.RESPONSE_DELAYS_S)}, schema={"delay_s": pl.Int64})
    return (
        pop.select("event_id", "token_key", "match_key", "is_placebo", "league", "t0_s")
        .join(delays, how="cross")
        .with_columns((pl.col("t0_s") + pl.col("delay_s")).cast(pl.Int64).alias("t_s"))
        .drop("t0_s")
    )


def _pred_for(distortion: pl.DataFrame, event_ids: pl.Series) -> pl.DataFrame:
    """DISTORTION rows of the given events at the response delays only (kickoff is not a delay)."""

    labels = [str(d) for d in C.RESPONSE_DELAYS_S]
    pred = C.conform(distortion, C.DISTORTION_SCHEMA)
    return pred.filter(pl.col("event_id").is_in(event_ids.to_list()) & pl.col("delay_label").is_in(labels))


# ---------------------------------------------------------------------------
# walk-forward
# ---------------------------------------------------------------------------


def _cost_month(
    rows: pl.DataFrame, month: str, cache_dir: Path, *, cost_fn: CostFn | None, bindings_fn: BindingsFn | None
) -> pl.DataFrame:
    digest = hashlib.sha256(rows.write_csv().encode("utf-8")).hexdigest()[:16]
    mode = "injected" if cost_fn is not None else "production"
    path = cache_dir / f"costs_{month}_{mode}_{digest}.parquet"
    if path.is_file():
        return pl.read_parquet(path)
    if cost_fn is not None:
        out = cost_fn(rows)
    else:
        b = _need_bindings(bindings_fn)(month)
        out = R.cost_at(rows, fills_fn=b.fills_fn, quotes_fn=b.quotes_fn, prints_fn=b.prints_fn)
    cache_dir.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp.parquet")
    out.write_parquet(tmp)
    tmp.replace(path)
    return out


def _need_bindings(bindings_fn: BindingsFn | None) -> BindingsFn:
    if bindings_fn is None:
        raise ValueError("no cost_fn/simulate_fn injected and no base_dir for production bindings")
    return bindings_fn


def _placebo_stats(pred: pl.DataFrame, costs: pl.DataFrame) -> pl.Series:
    """decision_stat (E[gap left] - cost) of the placebo rows; theta does not enter the statistic."""

    pc = costs.filter(pl.col("is_placebo").fill_null(False))
    if pc.height == 0:
        return pl.Series("decision_stat", [], dtype=pl.Float64)
    dec = R.decide(_pred_for(pred, pc["event_id"]), pc, 0.0)
    return dec["decision_stat"]


def _calibrate(prior: list[pl.Series]) -> float | None:
    usable = [s for s in prior if s.len() > 0]
    if not usable:
        return None
    try:
        return R.calibrate_theta(pl.concat(usable))
    except ValueError:
        return None


def _decide_split(pred: pl.DataFrame, costs: pl.DataFrame, theta: float | None) -> pl.DataFrame:
    """Skilled and placebo decided separately; a None theta records no action (acted False)."""

    parts = []
    for flag in (False, True):
        c = costs.filter(pl.col("is_placebo").fill_null(False) == flag)
        if c.height == 0:
            continue
        dec = R.decide(_pred_for(pred, c["event_id"]), c, theta if theta is not None else 0.0)
        if theta is None:
            dec = dec.with_columns(pl.lit(False).alias("acted"), pl.lit(None, dtype=pl.Float64).alias("theta"))
        parts.append(dec)
    if not parts:
        return C.empty_frame(_decision_schema())
    return pl.concat(parts, how="vertical_relaxed")


def _decision_schema() -> C.Schema:
    return {
        "event_id": pl.Utf8, "token_key": pl.Utf8, "match_key": pl.Utf8, "is_placebo": pl.Boolean,
        "league": pl.Utf8, "delay_s": pl.Int64, "t_s": pl.Int64, "decision_stat": pl.Float64,
        "theta": pl.Float64, "acted": pl.Boolean, "fill_price": pl.Float64, "fee": pl.Float64,
        "cost": pl.Float64, "exec_source": pl.Utf8, "fresh": pl.Boolean,
    }


def _queue_for(bindings: MonthBindings | None, maker_mode: str) -> AsOf | None:
    """The queue lookup for simulate_actions: None in touch mode; the month's queue_fn in queue mode."""

    if maker_mode == "touch":
        return None
    if maker_mode != "queue":
        raise ValueError(f"maker_mode must be one of {C.MAKER_QUEUE_MODES}: {maker_mode!r}")
    if bindings is None or bindings.queue_fn is None:
        raise ValueError("maker_mode 'queue' needs a queue_fn on the month bindings (production: maker_queue=True)")
    return bindings.queue_fn


def _simulate_month(
    dec: pl.DataFrame, month: str, pop: pl.DataFrame, *, bindings: MonthBindings | None,
    simulate_fn: SimulateFn | None, queue_fn: AsOf | None = None,
) -> pl.DataFrame:
    if dec.height == 0:
        return C.empty_frame(C.RESPONSE_SCHEMA)
    events = pop.select("event_id", "y", "entry_price", "month")
    if simulate_fn is not None:
        prints = bindings.prints if bindings else None
        if queue_fn is None:
            return simulate_fn(dec, month, events=events, prints=prints, fold=month)
        return simulate_fn(dec, month, events=events, prints=prints, fold=month, queue_fn=queue_fn)
    assert bindings is not None
    return R.simulate_actions(
        dec, month, events=events, prints=bindings.prints, quotes_fn=bindings.quotes_fn, fold=month,
        queue_fn=queue_fn,
    )


def _resolve_bindings(
    month: str, *, cost_fn: CostFn | None, simulate_fn: SimulateFn | None, bindings_fn: BindingsFn | None,
    maker_mode: str,
) -> MonthBindings | None:
    """Month bindings for simulation; skipped only when cost and simulate are both injected in touch mode."""

    if simulate_fn is not None and cost_fn is not None and maker_mode == "touch":
        return None
    return _need_bindings(bindings_fn)(month)


def _walk_forward(
    r5_dir: Path, months: list[str], cache_dir: Path, out_dir: Path, *,
    cost_fn: CostFn | None, simulate_fn: SimulateFn | None, bindings_fn: BindingsFn | None,
    no_prediction: frozenset[str] = frozenset(), maker_mode: str = "touch",
) -> dict[str, dict[str, Any]]:
    """Run the walk-forward; returns per-month frames keyed by month.

    A month in ``no_prediction`` has no distortion file: it is read for events and picture, makes no
    decision, and contributes no placebo statistic to any later theta (its own theta is still the
    calibration of the earlier months).
    """

    per: dict[str, dict[str, Any]] = {}
    stats: dict[str, pl.Series] = {}
    for m in months:
        ev = _population(_read_month(r5_dir, "events", m))
        pop = _decision_population(ev).with_columns(pl.lit(m).alias("month"))
        ev_m = ev.with_columns(pl.lit(m).alias("month"))
        has_pred = m not in no_prediction
        dist = _read_month(r5_dir, "distortion", m) if has_pred else C.empty_frame(C.DISTORTION_SCHEMA)
        picture = _read_month(r5_dir, "picture", m)
        costs = (
            _cost_month(_cost_rows(pop), m, cache_dir, cost_fn=cost_fn, bindings_fn=bindings_fn)
            if pop.height and has_pred else C.empty_frame(_cost_schema())
        )
        stats[m] = _placebo_stats(dist, costs) if costs.height else pl.Series("decision_stat", [], dtype=pl.Float64)
        prior = [stats[p] for p in months if p < m]
        per[m] = {"ev": ev_m, "pop": pop, "dist": dist, "picture": picture, "costs": costs,
                  "theta": _calibrate(prior), "prior_n": int(sum(s.len() for s in prior)),
                  "has_prediction": has_pred}
    for m in months:
        d = per[m]
        if d["pop"].height == 0 or not d["has_prediction"]:
            resp = C.empty_frame(C.RESPONSE_SCHEMA)
        else:
            bindings = _resolve_bindings(m, cost_fn=cost_fn, simulate_fn=simulate_fn, bindings_fn=bindings_fn,
                                         maker_mode=maker_mode)
            dec = _decide_split(d["dist"], d["costs"], d["theta"])
            resp = _simulate_month(dec, m, d["pop"], bindings=bindings, simulate_fn=simulate_fn,
                                   queue_fn=_queue_for(bindings, maker_mode))
        d["response"] = resp
        out_dir.joinpath("response").mkdir(parents=True, exist_ok=True)
        resp.write_parquet(out_dir / "response" / f"{m}.parquet")
    return per


def _cost_schema() -> C.Schema:
    """Columns of the cost rows used downstream (cost_at output plus the cost_rows inputs)."""

    return {"event_id": pl.Utf8, "token_key": pl.Utf8, "match_key": pl.Utf8, "is_placebo": pl.Boolean,
            "league": pl.Utf8, "delay_s": pl.Int64, "t_s": pl.Int64, "fresh": pl.Boolean,
            "fill_price": pl.Float64, "fee": pl.Float64, "cost": pl.Float64, "exec_source": pl.Utf8}


# ---------------------------------------------------------------------------
# evaluation
# ---------------------------------------------------------------------------


def _concat_nonempty(frames: list[pl.DataFrame], schema: C.Schema) -> pl.DataFrame:
    """Vertical concat of the non-empty frames by name.

    A month without a prediction contributes an empty placeholder built from the schema, whose column
    order need not match the produced frames; only non-empty frames are concatenated.
    """

    keep = [f for f in frames if f.height]
    if not keep:
        return C.empty_frame(schema)
    return pl.concat(keep, how="vertical_relaxed")


def _ci_dict(ci: C.CI | None) -> dict[str, Any] | None:
    return None if ci is None else dataclasses.asdict(ci)


def _verdict_t(frame: pl.DataFrame, value: str, *, rule_note: str) -> tuple[str, C.CI | None, dict[str, Any]]:
    """Mean > 0 and bootstrap lower bound > 0 on ``value`` clustered by match (E._t0)."""

    kept = frame.filter(pl.col(value).is_not_null() & pl.col("match_key").is_not_null())
    if kept.height == 0:
        return "not_available", None, {"rule": rule_note, "reason": "no settled row on a verdict book"}
    ci, passed = E._t0(kept, value)
    return ("pass" if passed else "fail"), ci, {"rule": rule_note}


def _in_sources(col: str, sources: Sequence[str]) -> pl.Expr:
    """Boolean membership of ``exec_source``-style column in ``sources``; null is False."""

    return pl.col(col).is_in(list(sources)).fill_null(False)


def _entry(verdict: str, ci: C.CI | None, n_matches: int, n_dec: int, details: dict[str, Any]) -> dict[str, Any]:
    return {"verdict": verdict, "n_matches": n_matches, "n_decisions": n_dec, "ci": _ci_dict(ci), "details": details}


def _t0_t3(
    skilled: pl.DataFrame, placebo: pl.DataFrame, skilled_ids: int, *, source: str,
    extra: dict[str, Any] | None,
) -> dict[str, dict[str, Any]]:
    """T0 (skilled mean > 0) and T3 (skilled minus placebo per match) on the given acted settled holds.

    ``skilled`` and ``placebo`` are already restricted to the rows of ``source`` (primary or fresh_only).
    ``extra`` (fallback counts) is attached to T0 only.
    """

    out: dict[str, dict[str, Any]] = {}
    if skilled_ids == 0:
        out["T0"] = _entry("no_skilled_set", None, 0, 0, {"source": source, "reason": "no skilled event in test months"})
    else:
        v, ci, det = _verdict_t(skilled, "realised_edge", rule_note="mean > 0 and match-cluster bootstrap lower bound > 0")
        out["T0"] = _entry(v, ci, ci.n_clusters if ci else 0, ci.n_rows if ci else 0,
                           {**det, "source": source, **(extra or {})})

    ms = skilled.group_by("match_key").agg(pl.col("realised_edge").mean().alias("s"))
    mp = placebo.group_by("match_key").agg(pl.col("realised_edge").mean().alias("p"))
    pairs3 = ms.join(mp, on="match_key", how="inner", validate="1:1").with_columns((pl.col("s") - pl.col("p")).alias("diff"))
    if pairs3.height < 1:
        out["T3"] = _entry("not_available", None, 0, 0,
                           {"source": source, "reason": "no match with both skilled and placebo acted settled holds"})
    else:
        ci3 = H.cluster_bootstrap(pairs3, "diff", cluster_col="match_key")
        passed3 = ci3.mean is not None and ci3.mean > 0 and ci3.lo is not None and ci3.lo > 0
        out["T3"] = _entry("pass" if passed3 else "fail", ci3, ci3.n_clusters, ci3.n_rows, {
            "rule": "per-match mean(skilled) - mean(placebo), acted settled holds; match-cluster bootstrap lower bound > 0",
            "source": source,
            "mean_skilled": _mean(skilled, "realised_edge"), "mean_placebo": _mean(placebo, "realised_edge"),
            "n_placebo_rows": placebo.height, "n_skilled_rows": skilled.height,
        })
    return out


def _pairwise(a: pl.DataFrame, b: pl.DataFrame, key: str, value_a: str, value_b: str) -> pl.DataFrame:
    """Per-event (or per-match) differences of two aligned frames on ``key``; both sides non-null."""

    j = a.select(pl.col(key), pl.col(value_a).cast(pl.Float64)).join(
        b.select(pl.col(key), pl.col(value_b).cast(pl.Float64)), on=key, how="inner", validate="1:1"
    )
    return j.with_columns((pl.col(value_a) - pl.col(value_b)).alias("diff")).filter(pl.col("diff").is_not_null())


def _mean(frame: pl.DataFrame, col: str) -> float | None:
    v = frame[col].drop_nulls()
    return None if v.len() == 0 else float(v.mean())


_MAKER_EXCLUDED_SOURCES = ("maker_no_book", "maker_marketable")   # excluded from fill and adverse rates


def _maker_queue_summary(mk: pl.DataFrame) -> dict[str, Any]:
    """Maker arm in queue mode.  ``mk``: skilled maker_bid rows with y and y_minus_entry.

    Excluded rows (no_book, marketable) are counted and left out of every rate.  filled = fill_frac > 0.
    mean_realised_filled is weighted by fill_frac over live rows with a realised edge.
    """

    counts = {src: mk.filter(pl.col("exec_source") == src).height for src in C.MAKER_EXEC_SOURCES}
    excluded = mk.filter(pl.col("exec_source").is_in(list(_MAKER_EXCLUDED_SOURCES)))
    live = mk.filter(~pl.col("exec_source").is_in(list(_MAKER_EXCLUDED_SOURCES)))
    filled = live.filter(pl.col("fill_frac") > 0)
    unfilled = live.filter(pl.col("fill_frac") <= 0)
    weighted = live.filter(pl.col("fill_frac").is_not_null() & pl.col("realised_edge").is_not_null())
    wsum = float(weighted["fill_frac"].sum()) if weighted.height else 0.0
    mean_realised = (
        float((weighted["fill_frac"] * weighted["realised_edge"]).sum()) / wsum if wsum > 0 else None
    )
    adverse = (_mean(filled, "y_minus_entry") - _mean(unfilled, "y_minus_entry")) \
        if filled.height and unfilled.height else None
    return {
        "n_rows": mk.height,
        "n_excluded": excluded.height,
        "n_by_exec_source": counts,
        "fill_rate": (filled.height / live.height) if live.height else None,
        "fill_rate_def": "live rows with fill_frac > 0 / live rows (live = not excluded)",
        "mean_fill_frac": _mean(live, "fill_frac"),
        "mean_realised_filled": mean_realised,
        "mean_realised_filled_def": "sum(fill_frac * realised) / sum(fill_frac) over live rows with realised",
        "adverse_selection": adverse,
        "adverse_selection_def": "mean(y - entry | filled) - mean(y - entry | unfilled), live rows",
    }


def _evaluate(
    per: dict[str, dict[str, Any]],
    test_months: list[str],
    reg_hash: str,
    *,
    price_fn: Callable[[pl.DataFrame, str], pl.DataFrame],
    maker_mode: str = "touch",
) -> dict[str, Any]:
    ev_all = pl.concat([per[m]["ev"] for m in test_months], how="vertical_relaxed") if test_months else None
    resp = _concat_nonempty([per[m]["response"] for m in test_months], C.RESPONSE_SCHEMA) if test_months else None
    costs = _concat_nonempty([per[m]["costs"] for m in test_months], _cost_schema()) if test_months else None
    tests: dict[str, Any] = {}
    arms: dict[str, Any] = {}
    if ev_all is None or resp is None:
        return {"tests": tests, "fresh_only": {}, "arms": arms, "reg_hash": reg_hash, "note": "no test month"}

    ev_y = ev_all.select("event_id", "y", "entry_price", "is_skilled", "is_placebo", "phase", "price_band",
                         "wallet", "t0_s", "league")
    skilled_ids = ev_all.filter(pl.col("is_skilled").fill_null(False)).height
    hold = resp.filter((pl.col("action") == "take_hold") & pl.col("acted").fill_null(False))
    hold_s = hold.filter(~pl.col("is_placebo").fill_null(False))
    hold_p = hold.filter(pl.col("is_placebo").fill_null(False))
    prim_s = hold_s.filter(_in_sources("exec_source", PRIMARY_EXEC_SOURCES) & pl.col("realised_edge").is_not_null())
    prim_p = hold_p.filter(_in_sources("exec_source", PRIMARY_EXEC_SOURCES) & pl.col("realised_edge").is_not_null())
    fresh_only_s = hold_s.filter(_in_sources("exec_source", FRESH_ONLY_EXEC_SOURCES) & pl.col("realised_edge").is_not_null())
    fresh_only_p = hold_p.filter(_in_sources("exec_source", FRESH_ONLY_EXEC_SOURCES) & pl.col("realised_edge").is_not_null())

    fallback = {
        "primary_exec_sources": list(PRIMARY_EXEC_SOURCES),
        "skilled_acted_rows": hold_s.height,
        "skilled_fallback_rows": hold_s.filter(~_in_sources("exec_source", PRIMARY_EXEC_SOURCES)).height,
        "placebo_acted_rows": hold_p.height,
        "placebo_fallback_rows": hold_p.filter(~_in_sources("exec_source", PRIMARY_EXEC_SOURCES)).height,
        "skilled_quiet_rows": hold_s.filter(_in_sources("exec_source", ("book_quiet",))).height,
    }
    fallback["skilled_fallback_rate"] = (
        fallback["skilled_fallback_rows"] / hold_s.height if hold_s.height else None
    )

    def emit(name: str, verdict: str, ci: C.CI | None, n_matches: int, n_dec: int, details: dict[str, Any]) -> None:
        tests[name] = {"verdict": verdict, "n_matches": n_matches, "n_decisions": n_dec,
                       "ci": _ci_dict(ci), "details": details}

    # T0 and T3: primary verdict rows; the same two rules on the fresh-only rows are the sensitivity.
    tests.update(_t0_t3(prim_s, prim_p, skilled_ids, source="primary", extra=fallback))
    fresh_only = _t0_t3(fresh_only_s, fresh_only_p, skilled_ids, source="fresh_only", extra=None)

    # T1: skilled acted primary holds minus matched random entries (same token, phase, band; verdict books only).
    cand = (
        ev_all.filter(~pl.col("is_skilled").fill_null(False) & pl.col("entry_price").is_not_null())
        .select("token_key", "match_key", pl.col("t0_s").alias("ts_s"), "phase",
                pl.col("entry_price").alias("price"))
        .drop_nulls(["token_key", "match_key", "ts_s", "phase", "price"])
    )
    timing = costs.select("event_id", "delay_s", "t_s", "league")
    acted_t1 = (
        prim_s.select("event_id", "token_key", "match_key", "delay_s", "realised_edge", "fill_price")
        .join(timing, on=["event_id", "delay_s"], how="left", validate="1:1")
        .join(ev_y.select("event_id", "y", "phase"), on="event_id", how="left", validate="1:1")
        .with_columns(pl.col("fill_price").alias("price"))
        .drop_nulls(["t_s", "phase", "price", "y"])
    )
    t1_rows = _matched_random_realised(acted_t1, cand, per, test_months, price_fn=price_fn)
    if t1_rows.height == 0:
        emit("T1", "not_available", None, 0, 0, {"reason": "no matched random entry on a verdict book"})
    else:
        v1, ci1, det1 = _verdict_t(t1_rows, "diff", rule_note="mean(skilled - matched random) > 0 and lower bound > 0")
        emit("T1", v1, ci1, ci1.n_clusters if ci1 else 0, ci1.n_rows if ci1 else 0,
             {**det1, "matched_random_priced": True, "unmatched_acted_rows": acted_t1.height - t1_rows.height})

    # T2a: policy minus copy-all (take_hold at delay 5 s for each skilled event, verdict books only).
    copy_src = costs.filter(
        ~pl.col("is_placebo").fill_null(False) & (pl.col("delay_s") == COPY_ALL_DELAY_S)
        & _in_sources("exec_source", PRIMARY_EXEC_SOURCES)
        & pl.col("fill_price").is_not_null() & pl.col("fee").is_not_null()
    ).join(ev_y.select("event_id", "y"), on="event_id", how="left", validate="1:1")
    arm_copy = (
        copy_src.with_columns((pl.col("y") - pl.col("fill_price") - pl.col("fee")).alias("copy_realised"))
        .filter(pl.col("copy_realised").is_not_null())
        .select("event_id", "match_key", "copy_realised")
    )
    arms["copy_all_delay5"] = {"n_rows": arm_copy.height, "mean_realised": _mean(arm_copy, "copy_realised")}
    if skilled_ids == 0 or arm_copy.height == 0:
        emit("T2a:copy_all_delay5", "not_available", None, 0, 0, {"reason": "no verdict-book copy-all row at delay 5 s"})
    else:
        base = arm_copy.select("event_id", "match_key", "copy_realised")
        policy = prim_s.select("event_id", "match_key", "realised_edge")
        pairs2 = policy.join(base, on=["event_id", "match_key"], how="inner", validate="1:1").with_columns(
            (pl.col("realised_edge") - pl.col("copy_realised")).alias("diff"))
        if pairs2.height == 0:
            emit("T2a:copy_all_delay5", "not_available", None, 0, 0, {"reason": "no acted event with a copy-all row"})
        else:
            ci2 = H.cluster_bootstrap(pairs2, "diff", cluster_col="match_key")
            passed2 = ci2.mean is not None and ci2.mean > 0 and ci2.lo is not None and ci2.lo > 0
            emit("T2a:copy_all_delay5", "pass" if passed2 else "fail", ci2, ci2.n_clusters, ci2.n_rows, {
                "rule": "policy minus copy-all (delay 5 s, every skilled event) on acted events; mean > 0 and lower bound > 0",
                "copy_all_mean_realised_all_skilled": arms["copy_all_delay5"]["mean_realised"],
            })

    # Descriptive arms: take_exit and maker_bid on skilled events.
    arms["take_hold_skilled"] = {"n_primary": prim_s.height, "mean_realised": _mean(prim_s, "realised_edge"),
                                 "n_fresh_only": fresh_only_s.height,
                                 "fallback_rows": fallback["skilled_fallback_rows"]}
    ex = resp.filter((pl.col("action") == "take_exit") & pl.col("acted").fill_null(False)
                     & ~pl.col("is_placebo").fill_null(False))
    ex_f = ex.filter(pl.col("filled").fill_null(False))
    arms["take_exit_skilled"] = {
        "n_rows": ex.height, "fill_rate": (ex_f.height / ex.height) if ex.height else None,
        "mean_realised_filled": _mean(ex_f, "realised_edge"),
        "fallback_rows": ex.filter(~_in_sources("exec_source", PRIMARY_EXEC_SOURCES)).height,
    }
    mk = resp.filter((pl.col("action") == "maker_bid") & ~pl.col("is_placebo").fill_null(False)) \
        .join(ev_y.select("event_id", "y", "entry_price", "is_skilled"), on="event_id", how="left", validate="1:1") \
        .filter(pl.col("is_skilled").fill_null(False) & pl.col("y").is_not_null())
    mk = mk.with_columns((pl.col("y") - pl.col("entry_price")).alias("y_minus_entry"))
    if maker_mode == "queue":
        arms["maker_bid_skilled"] = _maker_queue_summary(mk)
    else:
        mk_f = mk.filter(pl.col("filled").fill_null(False))
        mk_u = mk.filter(~pl.col("filled").fill_null(False))
        adverse = (_mean(mk_f, "y_minus_entry") - _mean(mk_u, "y_minus_entry")) \
            if mk_f.height and mk_u.height else None
        arms["maker_bid_skilled"] = {
            "n_rows": mk.height, "fill_rate": (mk_f.height / mk.height) if mk.height else None,
            "mean_realised_filled": _mean(mk_f, "realised_edge"),
            "adverse_selection": adverse,
            "adverse_selection_def": "mean(y - entry | filled) - mean(y - entry | unfilled)",
        }

    # Realised vs predicted gap per delay (skilled events; gap_left resolved only).
    gap_rows = []
    dist_all = _concat_nonempty([per[m]["dist"] for m in test_months], C.DISTORTION_SCHEMA)
    pic_all = pl.concat([per[m]["picture"] for m in test_months], how="vertical_relaxed")
    sk = ev_y.filter(pl.col("is_skilled").fill_null(False)).select("event_id")
    gap_frame = (
        pic_all.select("event_id", "delay_label", "gap_left", "delay_s")
        .join(dist_all.select("event_id", "delay_label", "pred_gap_mean"), on=["event_id", "delay_label"],
              how="inner", validate="1:1")
        .join(sk, on="event_id", how="semi")
        .filter(pl.col("gap_left").is_not_null() & pl.col("pred_gap_mean").is_not_null())
    )
    for label in sorted(gap_frame["delay_label"].unique().to_list(), key=lambda x: int(x) if x.isdigit() else 10**9):
        g = gap_frame.filter(pl.col("delay_label") == label)
        gap_rows.append({
            "delay_label": label, "n": g.height,
            "mean_pred_gap": _mean(g, "pred_gap_mean"), "mean_realised_gap": _mean(g, "gap_left"),
            "mean_realised_minus_pred": (_mean(g, "gap_left") - _mean(g, "pred_gap_mean")) if g.height else None,
        })
    arms["gap_curve"] = gap_rows

    return {"tests": tests, "fresh_only": fresh_only, "arms": arms, "fallback": fallback, "reg_hash": reg_hash,
            "_ledger_inputs": {"ev": ev_all, "picture": pic_all, "response": resp}}


def _per_delay(
    per: dict[str, dict[str, Any]], months: list[str], test_months: list[str], *,
    cost_fn: CostFn | None, simulate_fn: SimulateFn | None, bindings_fn: BindingsFn | None,
    maker_mode: str = "touch",
) -> dict[str, Any]:
    """Fixed-delay arms: every event is decided at one response delay x only (sensitivity, not verdict).

    Same procedure as the chosen-delay policy, per arm: theta_m is calibrated on the placebo decision
    statistics at x of the months strictly before m (none gives None: no action); decisions go through
    ``R.decide`` (executable books only, one position per token); verdicts use the primary rows
    (``PRIMARY_EXEC_SOURCES``).  Responses are simulated for the test months and are not written to disk.
    ``n_acted`` counts acted settled skilled holds on primary rows; ``n_clusters`` their distinct matches.
    """

    skilled_ids = int(sum(per[m]["ev"].filter(pl.col("is_skilled").fill_null(False)).height for m in test_months))
    bind_cache: dict[str, MonthBindings | None] = {}

    def bindings_for(month: str) -> MonthBindings | None:
        # Read once per month, shared by all delay arms (production bindings are not cheap).
        if month not in bind_cache:
            bind_cache[month] = _resolve_bindings(month, cost_fn=cost_fn, simulate_fn=simulate_fn,
                                                  bindings_fn=bindings_fn, maker_mode=maker_mode)
        return bind_cache[month]

    arms: dict[str, Any] = {}
    for x in C.RESPONSE_DELAYS_S:
        costs_x: dict[str, pl.DataFrame] = {}
        stats: dict[str, pl.Series] = {}
        for m in months:
            cx = per[m]["costs"].filter(pl.col("delay_s") == x)
            costs_x[m] = cx
            stats[m] = (_placebo_stats(per[m]["dist"], cx) if cx.height
                        else pl.Series("decision_stat", [], dtype=pl.Float64))
        theta_by_month: dict[str, float | None] = {}
        resp_parts: list[pl.DataFrame] = []
        for m in months:
            theta = _calibrate([stats[p] for p in months if p < m])
            if m not in test_months:
                continue
            theta_by_month[m] = theta
            d = per[m]
            if d["pop"].height == 0 or not d["has_prediction"]:
                continue
            dec = _decide_split(d["dist"], costs_x[m], theta)
            bindings = bindings_for(m)
            resp_parts.append(_simulate_month(dec, m, d["pop"], bindings=bindings, simulate_fn=simulate_fn,
                                              queue_fn=_queue_for(bindings, maker_mode)))
        resp = (pl.concat(resp_parts, how="vertical_relaxed") if resp_parts
                else C.empty_frame(C.RESPONSE_SCHEMA))
        hold = resp.filter((pl.col("action") == "take_hold") & pl.col("acted").fill_null(False))
        hold_s = hold.filter(~pl.col("is_placebo").fill_null(False))
        hold_p = hold.filter(pl.col("is_placebo").fill_null(False))
        prim_s = hold_s.filter(_in_sources("exec_source", PRIMARY_EXEC_SOURCES) & pl.col("realised_edge").is_not_null())
        prim_p = hold_p.filter(_in_sources("exec_source", PRIMARY_EXEC_SOURCES) & pl.col("realised_edge").is_not_null())
        t = _t0_t3(prim_s, prim_p, skilled_ids, source=f"fixed_delay_{x}", extra=None)
        arms[str(x)] = {
            "delay_s": int(x), "T0": t["T0"], "T3": t["T3"],
            "n_acted": prim_s.height, "n_clusters": prim_s["match_key"].drop_nulls().n_unique(),
            "theta_by_month": theta_by_month,
        }
    return arms


def _matched_random_realised(
    acted: pl.DataFrame,
    cand: pl.DataFrame,
    per: dict[str, dict[str, Any]],
    test_months: list[str],
    *,
    price_fn: Callable[[pl.DataFrame, str], pl.DataFrame],
) -> pl.DataFrame:
    """Matched random entries priced like the response: fresh book at candidate time + the same delay.

    ``acted`` carries event_id, token_key, match_key, delay_s, t_s, phase, price, y, league,
    realised_edge.  Returns one row per matched acted event: event_id, match_key, diff =
    realised(skilled) - realised(random entry), random entries on a verdict book only
    (``PRIMARY_EXEC_SOURCES``; fallback-priced random entries are dropped, never pooled).
    """

    empty = pl.DataFrame(schema={"event_id": pl.Utf8, "match_key": pl.Utf8, "diff": pl.Float64})
    if acted.height == 0 or cand.height == 0:
        return empty
    src = acted.select("event_id", "token_key", "match_key", pl.col("t_s").alias("ts_s"), "phase", "price",
                       "delay_s", "y", "league", "realised_edge")
    matched = B.matched_random_entries(
        src.select("token_key", "match_key", "ts_s", "phase", "price"),
        cand.select("token_key", "match_key", "ts_s", "phase", "price"),
    )
    if matched.height == 0:
        return empty
    keyed = src.join(
        matched.select("token_key", pl.col("source_ts_s").alias("ts_s"), pl.col("ts_s").alias("rand_ts_s")),
        on=["token_key", "ts_s"], how="inner",
    )
    _unique(keyed, ["event_id"], "matched random join")
    rows = keyed.select(
        "event_id", "token_key", "match_key", "league", "delay_s", "y", "realised_edge",
        (pl.col("rand_ts_s") + pl.col("delay_s")).cast(pl.Int64).alias("t_s"),
    ).with_columns(pl.lit(False).alias("is_placebo"))
    month_of: dict[str, str] = {}
    for m in test_months:
        for eid in per[m]["ev"]["event_id"].to_list():
            month_of[eid] = m
    parts = []
    for m in sorted(set(month_of.get(e, "") for e in rows["event_id"].to_list())):
        if not m:
            continue
        grp = rows.filter(pl.col("event_id").is_in([e for e in rows["event_id"].to_list() if month_of.get(e) == m]))
        priced = price_fn(grp.select("event_id", "token_key", "match_key", "is_placebo", "league", "delay_s", "t_s"), m)
        parts.append(grp.join(priced.select("event_id", "delay_s", "fill_price", "fee", "exec_source"),
                              on=["event_id", "delay_s"], how="left", validate="1:1"))
    if not parts:
        return empty
    priced_all = pl.concat(parts, how="vertical_relaxed").filter(
        _in_sources("exec_source", PRIMARY_EXEC_SOURCES)
        & pl.col("fill_price").is_not_null() & pl.col("fee").is_not_null()
        & pl.col("y").is_not_null() & pl.col("realised_edge").is_not_null()
    )
    return priced_all.with_columns(
        (pl.col("realised_edge") - (pl.col("y") - pl.col("fill_price") - pl.col("fee"))).alias("diff")
    ).select("event_id", "match_key", "diff")


# ---------------------------------------------------------------------------
# attribution, fixed instants, G4
# ---------------------------------------------------------------------------


def _attribution(ev: pl.DataFrame, picture: pl.DataFrame, response: pl.DataFrame) -> tuple[pl.DataFrame, dict[str, Any]]:
    """Returns (ledger as ATTRIB_LEDGER_SCHEMA, report of component means and bootstrap CIs by group)."""

    ledger = A.ledger_rows(ev, picture, response)
    keys = ev.select("event_id", "match_key")
    enriched = ledger.join(keys, on="event_id", how="left", validate="m:1").with_columns(
        (pl.col("p_skilled") * _DECILE_COUNT).floor().clip(0, _DECILE_COUNT - 1).cast(pl.Int64).alias("p_decile")
    )
    report: dict[str, Any] = {"n_rows": enriched.height, "components": list(_COMPONENTS), "groups": {}}
    for dim in _ATTR_GROUPS:
        groups = []
        for value in sorted(enriched[dim].drop_nulls().unique().to_list()):
            g = enriched.filter(pl.col(dim) == value)
            entry: dict[str, Any] = {"value": value, "n_rows": g.height,
                                     "n_matches": g["match_key"].drop_nulls().n_unique(),
                                     "n_wallets": g["wallet"].drop_nulls().n_unique(), "components": {}}
            for comp in _COMPONENTS:
                entry["components"][comp] = {
                    "mean": _mean(g, comp),
                    "match_ci": _ci_dict(H.cluster_bootstrap(g, comp, cluster_col="match_key")),
                    "wallet_ci": _ci_dict(H.cluster_bootstrap(g, comp, cluster_col="wallet")),
                }
            groups.append(entry)
        report["groups"][dim] = groups
    return ledger, report  # ledger is the frozen ATTRIB_LEDGER_SCHEMA frame; groups use the enriched copy


def _fixed_instant(fixed_dir: Path | None, out_dir: Path) -> dict[str, Any] | None:
    if fixed_dir is None:
        return None
    src = Path(fixed_dir) / "summary.json"
    if not src.is_file():
        raise FileNotFoundError(f"fixed-instant summary missing: {src}")
    shutil.copyfile(src, out_dir / "fixed_instant_summary.json")
    return {"source": str(src), "summary": json.loads(src.read_text(encoding="utf-8"))}


def _g4(base_dir: Path | None, *, settled_fn: Callable[[], int] | None = None) -> dict[str, Any]:
    """Settled matches after the registered test months and the MDE check (C.EFFECT_SIZE_PER_SHARE)."""

    if settled_fn is not None:
        n = int(settled_fn())
        months: list[str] = []
    elif base_dir is None:
        return {"g4_verdict": "not_available", "n_unseen_settled_matches": None,
                "reason": "no base layer given; unseen settled matches cannot be counted", "power": None}
    else:
        base = Path(base_dir)
        matches = C.conform(pl.read_parquet(base / "matches.parquet"), C.MATCHES_SCHEMA)
        tokens = C.conform(pl.read_parquet(base / "tokens.parquet"), C.TOKENS_SCHEMA)
        unseen = matches.filter(pl.col("month") > _LAST_TEST_MONTH)
        settled = (
            tokens.filter(pl.col("resolved").fill_null(False))
            .select("match_key").unique()
            .join(unseen.select("match_key", "month"), on="match_key", how="inner")
        )
        n = settled.height
        months = sorted(settled["month"].unique().to_list())
    if n == 0:
        return {"g4_verdict": "not_available", "n_unseen_settled_matches": 0, "months": months,
                "reason": "no settled match after the registered test months", "power": None}
    pv = H.power_verdict(n)
    verdict = "underpowered" if pv["underpowered"] else "pass"
    return {"g4_verdict": verdict, "n_unseen_settled_matches": n, "months": months, "power": pv,
            "reveal": "none recorded: unseen months are not revealed by this driver"}


# ---------------------------------------------------------------------------
# driver
# ---------------------------------------------------------------------------


def _jsonable(obj: Any) -> Any:
    if isinstance(obj, float):
        return obj if obj == obj and obj not in (float("inf"), float("-inf")) else None
    if isinstance(obj, dict):
        return {str(k): _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_jsonable(v) for v in obj]
    return obj


def _note(results: dict[str, Any], manifest: dict[str, Any]) -> str:
    lines = [
        "# R6 response policy: numbers only", "",
        E.DISCLAIMER, "",
        f"Registration {manifest['registration_hash']}; variant {manifest['variant']}; "
        f"maker mode {manifest['maker_mode']}; "
        f"code {manifest['code']['sha']} (dirty={manifest['code']['dirty']}).", "",
        "## Tests (verdict rows: exec_source in " + ", ".join(PRIMARY_EXEC_SOURCES) + ")", "",
        "| test | verdict | matches | decisions | mean | lo | hi |", "|---|---|---|---|---|---|---|",
    ]
    for name, t in results["tests"].items():
        lines.append(_test_row(name, t))
    lines += ["", "## Sensitivity: fresh-only rows (exec_source in " + ", ".join(FRESH_ONLY_EXEC_SOURCES) + ")", "",
              "| test | verdict | matches | decisions | mean | lo | hi |", "|---|---|---|---|---|---|---|"]
    for name, t in (results.get("fresh_only") or {}).items():
        lines.append(_test_row(name, t))
    if results.get("per_delay"):
        lines += ["", "## Per fixed delay (sensitivity: every event decided at that one delay)", "",
                  "| delay_s | n_acted | n_clusters | T0 | T0 mean | T0 lo | T3 | T3 mean | T3 lo |",
                  "|---|---|---|---|---|---|---|---|---|"]
        for key, arm in results["per_delay"].items():
            c0 = arm["T0"].get("ci") or {}
            c3 = arm["T3"].get("ci") or {}
            lines.append(
                f"| {key} | {arm['n_acted']} | {arm['n_clusters']} | {arm['T0']['verdict']} | "
                f"{_fmt(c0.get('mean'))} | {_fmt(c0.get('lo'))} | {arm['T3']['verdict']} | "
                f"{_fmt(c3.get('mean'))} | {_fmt(c3.get('lo'))} |"
            )
        lines += ["", "Each row is a sensitivity arm, not a verdict; the chosen-delay policy above is the verdict.", ""]
    lines += ["", "## Thresholds theta by month", ""]
    for m, th in manifest["theta"].items():
        lines.append(f"- {m}: {_fmt(th)} (placebo statistics used: {manifest['prior_placebo_n'][m]})")
    lines += ["", "## G4 power check", "", f"- verdict: {results['g4']['g4_verdict']}",
              f"- settled matches after {_LAST_TEST_MONTH}: {results['g4'].get('n_unseen_settled_matches')}", ""]
    if results.get("fixed_instant"):
        lines += ["## Fixed instants (copied summary)", "", f"- source: {results['fixed_instant']['source']}", ""]
    return "\n".join(lines) + "\n"


def _fmt(value: Any) -> str:
    return "n/a" if value is None else f"{float(value):.4f}"


def _test_row(name: str, t: dict[str, Any]) -> str:
    ci = t.get("ci") or {}
    return (f"| {name} | {t['verdict']} | {t['n_matches']} | {t['n_decisions']} | "
            f"{_fmt(ci.get('mean'))} | {_fmt(ci.get('lo'))} | {_fmt(ci.get('hi'))} |")


def run_r6(
    *,
    r5_dir: Path | str,
    fixed_instant_dir: Path | str | None = None,
    registration_path: Path | str = REGISTRATION_DEFAULT,
    out_root: Path | str = OUT_DEFAULT,
    ledger_path: Path | str | None = None,
    variant: str = VARIANT_DEFAULT,
    now_utc: str | None = None,
    base_dir: Path | str | None = None,
    cost_fn: CostFn | None = None,
    simulate_fn: SimulateFn | None = None,
    bindings_fn: BindingsFn | None = None,
    settled_fn: Callable[[], int] | None = None,
    maker_mode: str = "touch",
) -> dict[str, Any]:
    """Run the registered R6 procedure; writes results.json, manifest.json and note.md under out_root.

    ``cost_fn(rows)`` and ``simulate_fn(decisions, month, *, events, prints, fold)`` are optional
    injections; when absent, ``bindings_fn`` (or ``production_bindings(base_dir)``) supplies the
    month's book and print lookups.  ``maker_mode`` 'touch' is the v2 maker rule; 'queue' (v3) passes
    the month's ``queue_fn`` to ``simulate_actions`` (and to ``simulate_fn`` as ``queue_fn=``).
    Returns the results dict.
    """

    if maker_mode not in C.MAKER_QUEUE_MODES:
        raise ValueError(f"maker_mode must be one of {C.MAKER_QUEUE_MODES}: {maker_mode!r}")
    if maker_mode == "queue" and bindings_fn is None and base_dir is None:
        raise ValueError("maker_mode 'queue' needs bindings_fn or base_dir (the queue lookup comes from the bindings)")
    if maker_mode == "queue" and variant == VARIANT_DEFAULT:
        variant = VARIANT_MAKER_QUEUE
    r5 = Path(r5_dir)
    if variant in _V4_INPUT:
        # Provenance check before any reveal or ledger write: a v4 variant must read its registered input.
        expected_input = _V4_INPUT[variant]
        input_manifest = r5 / "manifest.json"
        if not input_manifest.is_file():
            raise ValueError(
                f"input provenance not available: variant {variant!r} expects input variant "
                f"{expected_input!r}; no manifest.json under {r5}"
            )
        found_input = json.loads(input_manifest.read_text(encoding="utf-8")).get("variant")
        if found_input != expected_input:
            raise ValueError(
                f"input variant mismatch for {variant!r}: expected {expected_input!r}, found {found_input!r} "
                f"in {input_manifest}"
            )
    out = Path(out_root)
    reg_path = Path(registration_path)
    reg_hash = RS.registration_hash(reg_path)
    if bindings_fn is None and base_dir is not None:
        bindings_fn = production_bindings(base_dir, maker_queue=maker_mode == "queue")
    months_all = _r5_months(r5)
    skipped: dict[str, str] = {}
    months: list[str] = []
    for m in months_all:
        if m in C.EXCLUDED_MONTHS or m > _LAST_TEST_MONTH:
            skipped[m] = "unseen or unsettled month: outcomes are not read"
        elif m > C.TRAIN_MONTHS_END and m not in C.TEST_MONTHS:
            skipped[m] = "neither a registered training nor a registered test month: outcomes are not read"
        else:
            months.append(m)
    test_months = [m for m in months if m in C.TEST_MONTHS]
    if not test_months:
        raise ValueError(f"no registered test month in the R5 output {r5}: {months}")

    # Reveals first: one record per registered test month, before any outcome of it is read.
    reveals: dict[str, Any] = {}
    if test_months:
        if now_utc is None:
            raise ValueError("now_utc is required when a reveal is written")
        for m in test_months:
            reveals[m] = dataclasses.asdict(RS.get_or_record_reveal(
                RS.UNIVERSE, reg_hash, m, variant=variant,
                ledger_path=Path(ledger_path) if ledger_path is not None else None, now_utc=now_utc,
            ))

    out.mkdir(parents=True, exist_ok=True)
    cache_dir = out / "cache"
    price_fn = _cost_seam(cost_fn, bindings_fn)
    months_no_prediction = [m for m in months if not _has_prediction(r5, m)]
    per = _walk_forward(r5, months, cache_dir, out, cost_fn=cost_fn, simulate_fn=simulate_fn,
                        bindings_fn=bindings_fn, no_prediction=frozenset(months_no_prediction),
                        maker_mode=maker_mode)
    ev_out = _evaluate(per, test_months, reg_hash, price_fn=price_fn, maker_mode=maker_mode)
    per_delay = _per_delay(per, months, test_months, cost_fn=cost_fn, simulate_fn=simulate_fn,
                           bindings_fn=bindings_fn, maker_mode=maker_mode)

    inputs = ev_out.pop("_ledger_inputs")
    ledger, attribution = _attribution(
        _decision_population(inputs["ev"]), inputs["picture"], inputs["response"]
    )
    ledger.write_parquet(out / "ledger.parquet")
    (out / "attribution.json").write_text(json.dumps(_jsonable(attribution), indent=2, sort_keys=True), encoding="utf-8")

    fixed = _fixed_instant(Path(fixed_instant_dir) if fixed_instant_dir is not None else None, out)
    g4 = _g4(Path(base_dir) if base_dir is not None else None, settled_fn=settled_fn)
    theta = {m: per[m]["theta"] for m in months}
    prior_n = {m: per[m]["prior_n"] for m in months}
    results = {
        "driver": DRIVER_VERSION,
        "variant": variant,
        "registration_hash": reg_hash,
        "test_months": test_months,
        "predicted_months": months,
        "months_no_prediction": months_no_prediction,
        "skipped_months": skipped,
        "theta": theta,
        "tests": ev_out["tests"],
        "fresh_only": ev_out.get("fresh_only", {}),
        "per_delay": per_delay,
        "verdict_exec_sources": list(PRIMARY_EXEC_SOURCES),
        "fresh_only_exec_sources": list(FRESH_ONLY_EXEC_SOURCES),
        "arms": ev_out["arms"],
        "fallback": ev_out["fallback"],
        "attribution_components": list(_COMPONENTS),
        "attribution_file": "attribution.json",
        "fixed_instant": fixed,
        "g4": g4,
        "verdict_vocabulary": list(C.VERDICTS),
    }
    code_sha, code_dirty = RS._code_state()
    manifest = {
        "driver": DRIVER_VERSION,
        "variant": variant,
        "maker_mode": maker_mode,
        "registration_hash": reg_hash,
        "registration_path": str(reg_path),
        "code": {"sha": code_sha, "dirty": code_dirty},
        "generated_utc": now_utc,
        "r5_dir": str(r5),
        "fixed_instant_dir": None if fixed_instant_dir is None else str(fixed_instant_dir),
        "months": months,
        "test_months": test_months,
        "skipped_months": skipped,
        "months_no_prediction": months_no_prediction,
        "theta": theta,
        "prior_placebo_n": prior_n,
        "reveals": reveals,
        "seed": C.SEED,
        "bootstrap_n": C.BOOTSTRAP_N,
        "cost_model": "fresh book walk with fallback on last print; fee per target.fee_per_share",
        "fallback": ev_out["fallback"],
        "outputs": ["results.json", "manifest.json", "note.md", "ledger.parquet", "attribution.json",
                    "response/", "cache/"] + (["fixed_instant_summary.json"] if fixed else []),
        "disclaimer": E.DISCLAIMER,
    }
    (out / "results.json").write_text(json.dumps(_jsonable(results), indent=2, sort_keys=True), encoding="utf-8")
    (out / "manifest.json").write_text(json.dumps(_jsonable(manifest), indent=2, sort_keys=True), encoding="utf-8")
    note_manifest = {**manifest, "theta": theta, "prior_placebo_n": prior_n}
    (out / "note.md").write_text(_note({**results}, note_manifest), encoding="utf-8")
    return results


def _cost_seam(cost_fn: CostFn | None, bindings_fn: BindingsFn | None) -> Callable[[pl.DataFrame, str], pl.DataFrame]:
    """Per-month cost function used for the random-entry leg (same seam as the walk-forward)."""

    def run(rows: pl.DataFrame, month: str) -> pl.DataFrame:
        if cost_fn is not None:
            return cost_fn(rows)
        b = _need_bindings(bindings_fn)(month)
        return R.cost_at(rows, fills_fn=b.fills_fn, quotes_fn=b.quotes_fn, prints_fn=b.prints_fn)

    return run
