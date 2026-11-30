"""FastAPI routes for the v1 API surface."""

from __future__ import annotations

import asyncio
import json
import secrets
import shutil
import uuid
from datetime import datetime, timezone
from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from backend.api import services
from backend.api.errors import ApiError, bad_request, not_found
from backend.config import RUNS_DIR, SETTINGS, code_version, nautilus_version
from backend.data.versions import run_data_version
from backend.engine.artifacts import parquet_rows, read_artifact, read_json_artifact
from backend.jobs import state
from backend.jobs.queue import QUEUE
from backend.rules.schema import (
    EvaluationConfig,
    ExecutionConfig,
    RiskConfig,
    RunConfig,
    StrategySection,
    run_hash,
    split_hash,
    strategy_hash,
)

router = APIRouter(prefix="/api")


def token_authorized(authorization: str | None) -> bool:
    """Whether a request may proceed; true when no token is configured."""
    expected = SETTINGS.app_token
    if not expected:
        return True
    supplied = ""
    if authorization:
        scheme, _, value = authorization.partition(" ")
        if scheme.lower() == "bearer":
            supplied = value.strip()
    return bool(supplied) and secrets.compare_digest(supplied, expected)


def require_token(authorization: str | None = Header(default=None)) -> None:
    """Require ``Authorization: Bearer <HTF_APP_TOKEN>`` when a token is set.

    Optional by design: the app is tailnet-only, and the token adds a second
    lock for hosts whose tailnet includes devices the owner does not control.
    Every ``/api`` route, including health, is protected; static assets are
    served outside this router and stay public so the app can boot.
    """
    if not token_authorized(authorization):
        raise ApiError(401, "unauthorized", "missing or invalid bearer token", {"scheme": "Bearer"})


router.dependencies = [Depends(require_token)]


class PreviewRequest(BaseModel):
    instrument_id: str
    bar_type: str = "1m"
    start: str | None = Field(default=None, alias="from")
    end: str | None = Field(default=None, alias="to")
    indicators: list[dict[str, Any]] = Field(default_factory=list)

    model_config = {"populate_by_name": True}


class PreflightRequest(BaseModel):
    instrument_id: str
    bar_type: str = "1m"
    start: str | None = Field(default=None, alias="from")
    end: str | None = Field(default=None, alias="to")
    execution: ExecutionConfig = Field(default_factory=ExecutionConfig)
    risk: RiskConfig | None = None
    indicators: list[dict[str, Any]] | None = None
    warmup_bars: int | None = None

    model_config = {"populate_by_name": True}


class PresetRequest(BaseModel):
    name: str
    config: dict[str, Any]


class SaveStrategyRequest(BaseModel):
    name: str
    config: StrategySection


class RunRequest(RunConfig):
    preset_id: str | None = None


class ExperimentAxis(BaseModel):
    path: str
    values: list[Any]


class ExperimentRequest(BaseModel):
    name: str
    base: RunConfig
    axes: list[ExperimentAxis]

    model_config = {"extra": "forbid"}


def _terminal(status: str) -> bool:
    return status in ("complete", "failed", "cancelled", "orphaned")


def _iso_from_ns(ts_ns: Any) -> str | None:
    """ISO-8601 UTC for a nanosecond timestamp, or None when it is absent."""
    if ts_ns is None:
        return None
    try:
        value = int(ts_ns)
    except (TypeError, ValueError):
        return None
    return datetime.fromtimestamp(value / 1e9, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def _mapping(value: Any) -> dict[str, Any] | None:
    """Read a JSON string or mapping artifact field without inventing values."""
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


def _entry_context(
    signals: list[dict[str, Any]], trade: dict[str, Any], direction: str | None
) -> dict[str, Any] | None:
    """Signal/indicator snapshot for the nearest matching entry signal.

    The match is exact: same instrument, same entry action, signal timestamp at
    or before the fill. If the signals artifact has no such row the context is
    null; a context is never built from a later signal or another instrument.
    """
    if direction not in ("long", "short"):
        return None
    action = "long_entry" if direction == "long" else "short_entry"
    instrument_id = str(trade.get("instrument_id") or "")
    entry_ns = trade.get("entry_ts_ns")
    if entry_ns is None:
        return None
    try:
        entry_ns = int(entry_ns)
    except (TypeError, ValueError):
        return None

    best: dict[str, Any] | None = None
    for row in signals:
        if str(row.get("action") or "") != action:
            continue
        if str(row.get("instrument_id") or "") != instrument_id:
            continue
        ts = row.get("ts_ns")
        if ts is None:
            continue
        try:
            ts = int(ts)
        except (TypeError, ValueError):
            continue
        if ts > entry_ns:
            continue
        if best is None or ts > int(best["ts_ns"]):
            best = {**row, "ts_ns": ts}
    if best is None:
        return None

    context: dict[str, Any] = {
        "signal_ts": _iso_from_ns(best["ts_ns"]),
        "ts_ns": best["ts_ns"],
        "action": action,
        "condition": action,
    }
    for key in ("reference_price", "phase", "signal_id"):
        if best.get(key) is not None:
            context[key] = best[key]
    indicators = _mapping(best.get("indicator_values"))
    if indicators:
        context["indicator_values"] = indicators
    truths = _mapping(best.get("condition_truths"))
    if truths:
        context["condition_truths"] = truths
    return context


def _trade_rows(run_id: str) -> list[dict[str, Any]]:
    rows = parquet_rows(run_id, "trades.parquet", 100_000)
    signals = parquet_rows(run_id, "signals.parquet", 100_000)
    out = []
    for i, t in enumerate(rows):
        raw_side = str(t.get("side") or "")
        direction = raw_side if raw_side in ("long", "short") else None
        intent = str(t.get("intent") or "") or (
            f"open_{direction}" if direction is not None else ""
        )
        held_to_settlement = t.get("exit_reason") == "settlement"
        out.append(
            {
                **t,
                "trade_id": f"T-{i + 1:04d}",
                # The artifact's side is the intent direction (long/short). Keep
                # it as `direction` and expose the actual entry order side too;
                # overwriting one with the other loses the trade's meaning.
                "direction": direction,
                "side": "BUY",
                "order_side": "BUY",
                # Settlement is not a SELL order: no closing side is invented.
                "close_side": None if held_to_settlement else "SELL",
                "intent": intent or None,
                "contracts": t.get("quantity"),
                "held_to_settlement": held_to_settlement,
                "phase": t.get("entry_phase"),
                "entry_context": _entry_context(signals, t, direction),
            }
        )
    return out


def _trade_position_windows(trades: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Position windows derived from the trades artifact, one per closed lot."""
    out = []
    for i, trade in enumerate(trades):
        reason = trade.get("exit_reason")
        settlement = reason == "settlement"
        out.append(
            {
                "position_id": f"P-{i + 1:04d}",
                "entry_ts": trade.get("entry_ts"),
                "exit_ts": trade.get("exit_ts"),
                "instrument_id": trade.get("instrument_id"),
                "token": trade.get("token"),
                "side": trade.get("direction"),
                "intent": trade.get("intent"),
                "quantity": trade.get("quantity"),
                "entry_price": trade.get("entry_price"),
                "exit_price": trade.get("exit_price"),
                "settlement": settlement,
                "exit_reason": reason,
                "status": "settled" if settlement else "closed",
                "entry_execution_source": trade.get("entry_execution_source"),
                "entry_fallback_reason": trade.get("entry_fallback_reason"),
                "exit_execution_source": trade.get("exit_execution_source"),
                "exit_fallback_reason": trade.get("exit_fallback_reason"),
            }
        )
    return out


def _open_position_windows(run_id: str) -> list[dict[str, Any]]:
    """Lots still unsettled in the positions artifact, with no invented exit."""
    rows = parquet_rows(run_id, "positions.parquet", 100_000)
    out = []
    for i, row in enumerate(rows):
        if str(row.get("status") or "") != "unsettled":
            continue
        side = row.get("side") if row.get("side") in ("long", "short") else None
        out.append(
            {
                "position_id": f"O-{i + 1:04d}",
                "entry_ts": row.get("entry_ts"),
                "exit_ts": None,
                "instrument_id": row.get("instrument_id"),
                "token": row.get("token"),
                "side": side,
                "intent": row.get("intent") or (f"open_{side}" if side else None),
                "quantity": row.get("quantity"),
                "entry_price": row.get("entry_price"),
                "exit_price": None,
                "settlement": False,
                "exit_reason": None,
                "status": "open",
                "entry_execution_source": row.get("entry_execution_source"),
                "entry_fallback_reason": row.get("entry_fallback_reason"),
                "exit_execution_source": None,
                "exit_fallback_reason": None,
            }
        )
    return out


def _signal_rows(run_id: str) -> list[dict[str, Any]]:
    rows = parquet_rows(run_id, "signals.parquet", 100_000)
    out = []
    for s in rows:
        action = str(s.get("action", "signal"))
        ts_ns = s.get("ts_ns")
        ts = _iso_from_ns(ts_ns)
        out.append(
            {
                **s,
                "ts": ts,
                "kind": "signal",
                "side": "BUY" if action.endswith("entry") else "SELL",
                "reason": action,
            }
        )
    return out


def _run_payload(run: dict[str, Any], include_summary: bool = True, detail: bool = False) -> dict[str, Any]:
    run_id = run["run_id"]
    manifest = read_json_artifact(run_id, "manifest.json") if include_summary else None
    summary = read_json_artifact(run_id, "summary.json") if include_summary else None
    config = run.get("config") or {}
    split = (config.get("evaluation") or {}).get("split")
    holdout = None
    if split:
        try:
            sh = split_hash(RunConfig.model_validate(config))
            holdout = state.holdout_summary(
                (config.get("strategy") or {}).get("instrument_id", ""),
                run["strategy_hash"],
                sh or "",
            )
            holdout["split"] = split
            holdout["revealed"] = (run.get("holdout_reveals") or 0) > 0
        except Exception:  # noqa: BLE001
            holdout = None
    status = run["status"]
    orphaned = False
    current = run_data_version()
    if status == "complete" and run.get("data_version") and run["data_version"] != current:
        orphaned = True
    if orphaned:
        status = "orphaned"
    payload = {
        "run_id": run_id,
        "status": status,
        "created_at": run.get("created_at"),
        "updated_at": run.get("updated_at"),
        "config": config,
        "strategy_hash": run.get("strategy_hash"),
        "run_hash": run.get("run_hash"),
        "data_version": run.get("data_version"),
        "requested_profile": run.get("requested_profile"),
        "effective_profile": run.get("effective_profile"),
        "fallback_reason": run.get("fallback_reason"),
        "fallback_rate": run.get("fallback_rate"),
        "error": run.get("error"),
        "holdout": holdout,
        "experiment_id": run.get("experiment_id"),
        "variant": run.get("variant"),
    }
    if include_summary:
        # Out-of-sample metrics stay hidden until an explicit reveal. Overall
        # metrics would leak the test window, so an unrevealed split reports
        # the in-sample slice only.
        if summary and split and not (holdout or {}).get("revealed"):
            in_sample = summary.get("in_sample")
            if in_sample is not None:
                summary = {**in_sample, "in_sample": in_sample, "out_of_sample": None, "oos_hidden": True}
                payload["metrics_scope"] = "in_sample"
            else:
                summary = {**summary, "oos_hidden": True}
                payload["metrics_scope"] = "in_sample"
        elif summary:
            payload["metrics_scope"] = "all"
        payload["summary"] = summary
        payload["manifest"] = manifest
        payload["metrics"] = summary
        # The definitions travel with the numbers: gross is after spread, before
        # fees; net subtracts the separate fee line. A client must not infer it.
        payload["metric_semantics"] = services.METRIC_SEMANTICS
        payload["phase_breakdown"] = (manifest or {}).get("phase_breakdown") if manifest else None
        payload["warnings"] = (manifest or {}).get("warnings") if manifest else None
        payload["quality"] = (manifest or {}).get("quality") if manifest else None
        payload["artifacts"] = [
            {"name": n, "sha256": h}
            for n, h in ((manifest or {}).get("artifacts") or {}).items()
        ]
        if detail:
            payload["execution"] = (manifest or {}).get("execution")
            payload["lifecycle_version"] = (manifest or {}).get("lifecycle_version")
            payload["diagnostics"] = read_json_artifact(run_id, "diagnostics.json")
            costs = parquet_rows(run_id, "costs.parquet", 1)
            payload["costs"] = costs[0] if costs else None
            if payload["costs"] is not None:
                payload["costs"]["requested_profile"] = (manifest or {}).get("execution", {}).get("requested")
                payload["costs"]["effective_profile"] = (manifest or {}).get("execution", {}).get("effective")
                payload["costs"]["fallback_reason"] = (manifest or {}).get("execution", {}).get("fallback_reason")
            payload["equity"] = parquet_rows(run_id, "equity.parquet", 100_000)
            payload["trades"] = _trade_rows(run_id)
            payload["positions"] = _trade_position_windows(payload["trades"])
            payload["open_positions"] = _open_position_windows(run_id)
            payload["signals"] = _signal_rows(run_id)
            phases = payload.get("phase_breakdown") or {}
            payload["phases"] = [
                {
                    "phase": phase,
                    "trades": metrics.get("trade_count"),
                    "pnl_usd": metrics.get("net_pnl_usd"),
                    "return_pct": metrics.get("return_pct"),
                }
                for phase, metrics in phases.items()
            ]
    return payload


# --------------------------------------------------------------------- meta


@router.get("/health")
def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "code_version": code_version(),
        "nautilus_version": nautilus_version(),
        "data_version": run_data_version(),
    }


@router.get("/meta")
def meta() -> dict[str, Any]:
    base = services.meta()
    base["datasets"] = [
        {
            "name": "polymarket_epl_tape",
            "kind": "raw",
            "path": "polymarket/epl/epl_moneyline_tape.parquet",
        },
        {
            "name": "polymarket_football_tape",
            "kind": "raw",
            "path": "polymarket/football/football_moneyline_tape.parquet",
        },
        {
            "name": "polymarket_sii_markets",
            "kind": "raw",
            "path": "polymarket/sii/markets.parquet",
        },
        {
            "name": "polymarket_results_markets",
            "kind": "raw",
            "path": "results/polymarket_markets.parquet",
        },
        {
            "name": "polymarket_events",
            "kind": "raw",
            "path": "results/polymarket_events.parquet",
        },
        {
            "name": "espn_match_lifecycle",
            "kind": "derived",
            "path": "var/lifecycle/match_lifecycle.parquet",
        },
        {
            "name": "settlement",
            "kind": "derived",
            "path": "var/settlement/settlement.parquet",
        },
    ]
    # Coverage is reported per instrument by the preflight; no global window is
    # claimed here because it cannot be computed without scanning every book.
    base["book_profile"] = {
        "default_effective": "conservative",
        "coverage_source": "POST /api/execution/preflight",
        "global_coverage_window": None,
    }
    return base


# --------------------------------------------------------------- instruments


@router.get("/instruments")
def instruments(
    q: str | None = None,
    league: str | None = None,
    venue: str | None = None,
    event_date: str | None = Query(default=None, alias="date"),
    start: str | None = Query(default=None, alias="from"),
    end: str | None = Query(default=None, alias="to"),
    limit: int = Query(default=50, ge=1, le=5000),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    return services.list_instruments(
        q,
        league,
        limit,
        offset,
        venue=venue,
        event_date=event_date,
        start=start,
        end=end,
    )


@router.get("/instruments/{instrument_id}")
def instrument(instrument_id: str) -> dict[str, Any]:
    out = services.get_instrument(instrument_id)
    out["lifecycle"] = services.lifecycle(instrument_id)
    out["settlement"] = services.settlement_for(instrument_id)
    return out


@router.get("/instruments/{instrument_id}/quality")
def instrument_quality(
    instrument_id: str,
    start: str | None = Query(default=None, alias="from"),
    end: str | None = Query(default=None, alias="to"),
) -> dict[str, Any]:
    return services.quality(instrument_id, start, end)


@router.get("/search")
def search(
    q: str = Query(min_length=1),
    league: str | None = None,
    venue: str | None = None,
    event_date: str | None = Query(default=None, alias="date"),
    start: str | None = Query(default=None, alias="from"),
    end: str | None = Query(default=None, alias="to"),
    limit: int = Query(default=25, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    """Server-side search with the same filters as ``/api/instruments``.

    ``total`` is the true match count so a palette can say "25 of 340" without
    mistaking the page for the whole inventory.
    """
    out = services.list_instruments(
        q,
        league,
        limit,
        offset,
        venue=venue,
        event_date=event_date,
        start=start,
        end=end,
    )
    return {
        "query": q,
        "items": out["items"],
        "instruments": out["items"],
        "total": out["total"],
        "limit": limit,
        "offset": offset,
    }


# ----------------------------------------------------------------------- bars


@router.get("/bars")
def bars(
    instrument_id: str,
    bar_type: str = "1m",
    start: str | None = Query(default=None, alias="from"),
    end: str | None = Query(default=None, alias="to"),
    limit: int = Query(default=20_000, ge=1, le=100_000),
) -> dict[str, Any]:
    return services.bars(instrument_id, bar_type, start, end, limit)


# ----------------------------------------------------------------- indicators


@router.get("/indicators")
def indicators() -> dict[str, Any]:
    return services.indicator_registry()


@router.post("/indicators/preview")
def indicator_preview(req: PreviewRequest) -> dict[str, Any]:
    return services.indicator_preview(req.model_dump(by_alias=True))


# ------------------------------------------------------------------ execution


@router.post("/execution/preflight")
def execution_preflight(req: PreflightRequest) -> dict[str, Any]:
    return services.preflight(req.model_dump(by_alias=True))


# ----------------------------------------------------------------- strategies


@router.get("/strategies")
def strategies() -> dict[str, Any]:
    from backend.strategies.builtins import catalogue

    return {"builtins": catalogue(), "saved": state.list_strategies()}


@router.post("/strategies", status_code=201)
def save_strategy(req: SaveStrategyRequest) -> dict[str, Any]:
    sid = "str_" + uuid.uuid4().hex[:12]
    state.save_strategy(sid, req.name, req.config.model_dump(mode="json", exclude_none=True))
    return {"id": sid, "name": req.name}


# -------------------------------------------------------------------- presets


@router.get("/presets")
def presets() -> dict[str, Any]:
    items = state.list_presets()
    return {"items": items, "presets": items}


@router.post("/presets", status_code=201)
def create_preset(req: PresetRequest) -> dict[str, Any]:
    pid = "pre_" + uuid.uuid4().hex[:12]
    state.create_preset(pid, req.name, req.config)
    return {"id": pid, "name": req.name}


@router.delete("/presets/{preset_id}", status_code=204)
def delete_preset(preset_id: str) -> None:
    if not state.delete_preset(preset_id):
        raise not_found("preset", preset_id)


# --------------------------------------------------------------------- factors


@router.get("/factors/top-traders")
def factor_top_traders(
    as_of: str | None = None,
    metric: str = "shrunk_roi",
    top_k: int = Query(default=50, ge=1, le=200),
    min_resolved_markets: int = Query(default=20, ge=0),
    min_notional_usd: float = Query(default=1000.0, ge=0.0),
    shrinkage_lambda: float = Query(default=30.0, ge=0.0),
    league: str | None = None,
    include_maker: bool = True,
    include_taker: bool = True,
) -> dict[str, Any]:
    """Point-in-time top-trader leaderboard for the factor model."""
    return services.factor_top_traders(
        as_of=as_of,
        metric=metric,
        top_k=top_k,
        min_resolved_markets=min_resolved_markets,
        min_notional_usd=min_notional_usd,
        shrinkage_lambda=shrinkage_lambda,
        league=league,
        include_maker=include_maker,
        include_taker=include_taker,
    )


@router.get("/factors/top-traders/monthly")
def factor_top_traders_monthly(
    metric: str = "shrunk_roi",
    top_k: int | None = Query(default=None, ge=1, le=50),
    min_resolved_markets: int | None = Query(default=None, ge=0),
    min_notional_usd: float | None = Query(default=None, ge=0.0),
    shrinkage_lambda: float | None = Query(default=None, ge=0.0),
    active_only: bool = Query(default=False),
    cohort: str = Query(default="all"),
) -> dict[str, Any]:
    """Cumulative top-50 at every month end from the start of the tape."""
    return services.factor_top_traders_monthly(
        metric=metric,
        top_k=top_k,
        min_resolved_markets=min_resolved_markets,
        min_notional_usd=min_notional_usd,
        shrinkage_lambda=shrinkage_lambda,
        active_only=active_only,
        cohort=cohort,
    )


@router.get("/factors/traders/{wallet}")
def factor_trader_profile(
    wallet: str,
    as_of: str | None = None,
    metric: str = "shrunk_roi",
) -> dict[str, Any]:
    """One wallet's 18-factor breakdown, league split and recent markets."""
    return services.factor_trader_profile(wallet, as_of=as_of, metric=metric)


@router.get("/factors/model")
def factor_model(
    as_of: str | None = None,
    target: str = "composite",
) -> dict[str, Any]:
    """Stored walk-forward fit: metrics, 18 coefficients and fixed effects."""
    return services.factor_model_summary(as_of=as_of, target=target)


@router.get("/factors/consensus")
def factor_consensus(
    as_of: str | None = None,
    league: str | None = None,
    condition_id: str | None = None,
    limit: int = Query(default=50, ge=1, le=500),
) -> dict[str, Any]:
    """Weighted smart-money consensus for the listed markets."""
    return services.factor_market_consensus(
        as_of=as_of,
        league=league,
        condition_id=condition_id,
        limit=limit,
    )


# ------------------------------------------------------------------- backtests


def _prepare(req: RunRequest) -> dict[str, Any]:
    """Expand quick authoring and validate everything before a job exists.

    Every rejection here is a 422 with a stable code and the offending field,
    never a 500: a bad parameter name, an unknown indicator or a range with no
    bars is a request error, not a server fault.
    """
    from backend.engine.runner import prepare_run

    strategy = req.strategy
    if strategy.builtin_id and not any(
        (strategy.long_entry, strategy.long_exit, strategy.short_entry, strategy.short_exit)
    ):
        from backend.strategies.builtins import build as build_builtin

        try:
            rules = build_builtin(
                strategy.builtin_id,
                strategy.instrument_id,
                strategy.bar_type,
                strategy.builtin_params,
            )
        except (ValueError, KeyError, TypeError) as exc:
            raise bad_request(
                "bad_builtin_params",
                f"built-in {strategy.builtin_id!r} rejected: {exc}",
                {"path": "strategy.builtin_params", "builtin_id": strategy.builtin_id},
            ) from exc
        if strategy.direction:
            rules["direction"] = strategy.direction
        try:
            strategy = StrategySection.model_validate(rules)
        except Exception as exc:  # noqa: BLE001 - the catalogue itself is wrong
            raise bad_request(
                "bad_builtin_params",
                f"built-in {strategy.builtin_id!r} produced an invalid rule set: {exc}",
                {"path": "strategy.builtin_params", "builtin_id": strategy.builtin_id},
            ) from exc
    config = RunConfig(
        strategy=strategy,
        execution=req.execution,
        risk=req.risk,
        evaluation=req.evaluation,
    )
    try:
        return prepare_run(config)
    except ApiError:
        raise
    except ValueError as exc:
        raise bad_request(
            "run_rejected",
            str(exc),
            {
                "path": "strategy",
                "instrument_id": config.strategy.instrument_id,
                "bar_type": config.strategy.bar_type,
            },
        ) from exc


@router.post("/backtests", status_code=202)
def create_backtest(req: RunRequest) -> dict[str, Any]:
    prepared = _prepare(req)
    run_id = "run_" + uuid.uuid4().hex[:16]
    state.create_run(
        run_id,
        prepared["config"],
        prepared["strategy_hash"],
        prepared["run_hash"],
        prepared["data_version"],
        prepared["requested_profile"],
        prepared["effective_profile"],
        prepared.get("fallback_reason"),
        experiment_id=prepared.get("experiment_id"),
    )
    state.append_event(run_id, "info", "queued")
    QUEUE.submit(run_id)
    return {
        "run_id": run_id,
        "status": "queued",
        "run_hash": prepared["run_hash"],
        "strategy_hash": prepared["strategy_hash"],
        "requested_profile": prepared["requested_profile"],
        "effective_profile": prepared["effective_profile"],
        "fallback_reason": prepared.get("fallback_reason"),
    }


@router.get("/backtests")
def list_backtests(
    status: str | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    """Run history with an optional server-side status filter.

    ``orphaned`` follows the display rule: a complete run whose data version is
    no longer current. ``total`` counts every matching run, not the page.
    """
    if status is not None and status not in state.RUN_STATUSES:
        raise bad_request(
            "bad_status",
            f"status {status!r} is not a run status",
            {"field": "status", "value": status, "allowed": list(state.RUN_STATUSES)},
        )
    current = run_data_version()
    runs = state.list_runs(limit=limit, offset=offset, status=status, data_version=current)
    total = state.count_runs(status=status, data_version=current)
    items = [_run_payload(r, include_summary=True, detail=False) for r in runs]
    return {
        "items": items,
        "runs": items,
        "total": total,
        "status": status,
        "limit": limit,
        "offset": offset,
    }


@router.get("/backtests/{run_id}")
def get_backtest(run_id: str) -> dict[str, Any]:
    run = state.get_run(run_id)
    if run is None:
        raise not_found("run", run_id)
    return _run_payload(run, detail=True)


@router.get("/backtests/{run_id}/events")
async def run_events(run_id: str) -> StreamingResponse:
    """Server-sent status and log frames for one run.

    Two frames are emitted per status transition: a named ``status`` event for
    listeners that add an event listener, and a default-message ``data:`` frame
    so a plain ``EventSource.onmessage`` handler sees it too.  The stream ends
    with an ``end`` event on a terminal status, including when the run already
    finished before the client connected, so a fast run cannot lose it.
    """
    if state.get_run(run_id) is None:
        raise not_found("run", run_id)

    async def stream():
        last = 0
        last_status = None
        idle = 0.0
        while True:
            current = state.get_run(run_id)
            status = current["status"] if current else "failed"
            evs = state.events(run_id, after=last)
            for e in evs:
                last = max(last, int(e["id"]))
                yield f"id: {e['id']}\nevent: log\ndata: {json.dumps(e, sort_keys=True)}\n\n"
            if status != last_status:
                last_status = status
                payload = json.dumps({"status": status}, sort_keys=True)
                yield f"event: status\ndata: {payload}\n\n"
                # Default-message frame so a plain EventSource.onmessage sees it.
                yield f"data: {payload}\n\n"
            if _terminal(status):
                yield f"event: end\ndata: {json.dumps({'status': status}, sort_keys=True)}\n\n"
                return
            await asyncio.sleep(0.5)
            idle += 0.5
            if idle >= 15:
                idle = 0.0
                yield ": keep-alive\n\n"

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/backtests/{run_id}/artifacts/{name}")
def artifact(
    run_id: str,
    name: str,
    format: str | None = Query(default=None),
    limit: int = Query(default=5000, ge=1, le=100_000),
):
    # The raw artifact must honour the holdout gate too: an unrevealed split
    # reports the in-sample slice only, exactly like ``GET /api/backtests/{id}``.
    if name == "summary.json":
        run = state.get_run(run_id)
        if run is not None:
            config = run.get("config") or {}
            split = (config.get("evaluation") or {}).get("split")
            if split and (run.get("holdout_reveals") or 0) == 0:
                summary = read_json_artifact(run_id, "summary.json")
                if isinstance(summary, dict):
                    in_sample = summary.get("in_sample")
                    if in_sample is not None:
                        summary = {
                            **in_sample,
                            "in_sample": in_sample,
                            "out_of_sample": None,
                            "oos_hidden": True,
                        }
                    else:
                        summary = {**summary, "oos_hidden": True}
                    return JSONResponse(summary)
    path = read_artifact(run_id, name)
    if path is None:
        raise not_found("artifact", f"{run_id}/{name}")
    if format == "json" and name.endswith(".parquet"):
        return {"run_id": run_id, "name": name, "rows": parquet_rows(run_id, name, limit)}
    return FileResponse(path)


@router.post("/backtests/{run_id}/reveal-holdout")
def reveal_holdout(run_id: str) -> dict[str, Any]:
    run = state.get_run(run_id)
    if run is None:
        raise not_found("run", run_id)
    if run["status"] != "complete":
        raise bad_request("not_complete", "only a completed run can reveal out-of-sample results", {"status": run["status"]})
    config = run.get("config") or {}
    split = (config.get("evaluation") or {}).get("split")
    if not split:
        raise bad_request("no_split", "this run has no train/test split")
    sh = split_hash(RunConfig.model_validate(config))
    universe = (config.get("strategy") or {}).get("instrument_id", "")
    result = state.record_reveal(universe, run["strategy_hash"], sh or "", run_id)
    result["revealed"] = True
    return result


@router.delete("/backtests/{run_id}", status_code=204)
def delete_backtest(run_id: str) -> None:
    run = state.get_run(run_id)
    if run is None:
        raise not_found("run", run_id)
    # Stop the worker before removing its state, so it cannot keep writing into
    # a run directory that is about to disappear.
    if run["status"] in ("queued", "running"):
        QUEUE.cancel(run_id)
    state.delete_run(run_id)
    shutil.rmtree(RUNS_DIR / run_id, ignore_errors=True)


@router.get("/runs/compare")
def compare(ids: str = Query(min_length=1)) -> dict[str, Any]:
    run_ids = [x for x in ids.split(",") if x]
    if not 2 <= len(run_ids) <= 3:
        raise bad_request("bad_compare", "compare requires 2 or 3 run ids")
    out = []
    for run_id in run_ids:
        run = state.get_run(run_id)
        if run is None:
            raise not_found("run", run_id)
        payload = _run_payload(run)
        eq = parquet_rows(run_id, "equity.parquet", 100_000)
        base = None
        norm = []
        for point in eq:
            v = point.get("equity_usd")
            if v is None:
                continue
            if base is None and v:
                base = v
            norm.append({"ts": point.get("ts"), "equity_index": (v / base * 100.0) if base else None})
        payload["equity_index"] = norm
        out.append(payload)
    return {"runs": out, "base": 100.0}


class PortfolioOptimizeRequest(BaseModel):
    run_ids: list[str]
    method: Literal[
        "equal",
        "inverse_volatility",
        "risk_parity",
        "exponential",
        "shrunk_mean_variance",
        "three_stage",
    ] = "three_stage"
    max_weight: float = Field(default=0.35, gt=0.0, le=1.0)
    vol_window: int = Field(default=20, ge=2, le=365)
    min_periods: int = Field(default=5, ge=2, le=365)
    correlation_penalty: float = Field(default=0.5, ge=0.0, le=2.0)
    max_pair_correlation: float = Field(default=0.95, gt=-1.0, le=1.0)
    kelly_fraction: float = Field(default=0.25, gt=0.0, le=1.0)
    lcb_z: float = Field(default=1.0, ge=0.0, le=5.0)
    bankroll_usd: float = Field(default=1000.0, gt=0.0)

    model_config = {"extra": "forbid"}


@router.post("/portfolio/optimize")
def portfolio_optimize(req: PortfolioOptimizeRequest) -> dict[str, Any]:
    return services.portfolio_optimize(req.model_dump())


# ---------------------------------------------------------------- experiments


@router.get("/experiments")
def experiments() -> dict[str, Any]:
    items = state.list_experiments()
    return {"items": items, "experiments": items}


def _axis_combos(axes: list[Any]) -> list[dict[str, Any]]:
    """Cartesian product of the sweep axes, in declaration order.

    Accepts the request's Pydantic axis objects and the stored JSON dicts.
    """
    combos: list[dict[str, Any]] = [{}]
    for axis in axes:
        if isinstance(axis, dict):
            path, values = axis["path"], axis["values"]
        else:
            path, values = axis.path, axis.values
        nxt: list[dict[str, Any]] = []
        for combo in combos:
            for value in values:
                nxt.append({**combo, path: value})
        combos = nxt
    return combos


def _set_path(obj: Any, path: str, value: Any) -> None:
    parts = path.split(".")
    cur = obj
    for part in parts[:-1]:
        if isinstance(cur, list):
            cur = cur[int(part)]
        else:
            cur = cur[part]
    last = parts[-1]
    if isinstance(cur, list):
        cur[int(last)] = value
    else:
        cur[last] = value


@router.post("/experiments", status_code=202)
def create_experiment(req: ExperimentRequest) -> dict[str, Any]:
    if not 1 <= len(req.axes) <= 2:
        raise bad_request("bad_grid", "one or two axes are supported")
    combos = _axis_combos(req.axes)
    if not 1 <= len(combos) <= SETTINGS.hard_max_grid_runs:
        raise bad_request("grid_too_large", f"grid has {len(combos)} variants; hard cap is {SETTINGS.hard_max_grid_runs}")
    if len(combos) > SETTINGS.max_grid_runs:
        raise bad_request("grid_too_large", f"grid has {len(combos)} variants; default cap is {SETTINGS.max_grid_runs}")
    # Validate and prepare every variant before writing any row or submitting a
    # job: one bad variant must leave the experiment atomically uncreated.
    prepared_variants: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for combo in combos:
        data = req.base.model_dump(mode="json", exclude_none=True)
        try:
            for path, value in combo.items():
                _set_path(data, path, value)
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise bad_request(
                "bad_axis_path",
                f"grid path {next(iter(combo))!r} does not exist in the base config",
                {"variant": combo, "error": str(exc)},
            ) from exc
        try:
            prepared = _prepare(RunRequest.model_validate(data))
        except Exception as exc:  # noqa: BLE001
            raise bad_request("bad_variant", str(exc), {"variant": combo}) from exc
        prepared_variants.append((combo, prepared))
    experiment_id = "exp_" + uuid.uuid4().hex[:12]
    experiment_config = req.model_dump(mode="json")
    # Keep the combo order beside the axes so a reader can recover each child's
    # variant values without re-deriving them from the resolved rule tree.
    experiment_config["variants"] = combos
    state.create_experiment(experiment_id, req.name, experiment_config, len(combos))
    created = []
    for combo, prepared in prepared_variants:
        run_id = "run_" + uuid.uuid4().hex[:16]
        state.create_run(
            run_id,
            prepared["config"],
            prepared["strategy_hash"],
            prepared["run_hash"],
            prepared["data_version"],
            prepared["requested_profile"],
            prepared["effective_profile"],
            prepared.get("fallback_reason"),
            experiment_id=experiment_id,
            variant=combo,
        )
        created.append(run_id)
        QUEUE.submit(run_id)
    state.update_experiment(experiment_id, status="running")
    return {"experiment_id": experiment_id, "run_ids": created, "total": len(created)}


@router.get("/experiments/{experiment_id}")
def get_experiment(experiment_id: str) -> dict[str, Any]:
    exp = state.get_experiment(experiment_id)
    if exp is None:
        raise not_found("experiment", experiment_id)
    children = exp.get("runs") or []
    config = exp.get("config") or {}
    axes = config.get("axes") or []
    try:
        combos = config.get("variants") or (_axis_combos(axes) if axes else [])
    except (AttributeError, KeyError, TypeError):
        combos = []
    # Experiments created before the per-run variant record only have the axis
    # order; children are created in combo order, so backfill by index.
    for index, child in enumerate(children):
        if not child.get("variant") and index < len(combos):
            child["variant"] = combos[index]
    exp["runs"] = [
        _run_payload(r, include_summary=True, detail=False) if r.get("run_id") else r
        for r in children
    ]
    done = len([r for r in children if _terminal(r["status"])])
    exp["completed"] = done
    if done == len(children) and children:
        if all(r["status"] == "complete" for r in children):
            exp["status"] = "complete"
        elif exp.get("status") == "cancelled" or all(r["status"] == "cancelled" for r in children):
            exp["status"] = "cancelled"
        else:
            exp["status"] = "failed"
    return exp


@router.post("/experiments/{experiment_id}/cancel")
def cancel_experiment(experiment_id: str) -> dict[str, Any]:
    exp = state.get_experiment(experiment_id)
    if exp is None:
        raise not_found("experiment", experiment_id)
    cancelled = []
    pending = []
    for child in exp.get("runs") or []:
        if _terminal(child["status"]):
            continue
        # Mark every child first: stopping a running worker releases a queue
        # slot, and a still-queued sibling must not be able to claim it.
        if QUEUE.request_cancel(child["run_id"]):
            pending.append(child["run_id"])
        cancelled.append(child["run_id"])
    for run_id in pending:
        QUEUE.stop(run_id)
    state.bump_experiment(experiment_id)
    # bump_experiment derives complete/failed from the children; a cancelled
    # parent stays cancelled even if some children had already completed.
    state.update_experiment(experiment_id, status="cancelled")
    after = state.get_experiment(experiment_id) or {}
    return {
        "experiment_id": experiment_id,
        "cancelled": cancelled,
        "completed": after.get("completed"),
        "total": after.get("total"),
        "status": after.get("status"),
    }


@router.get("/cache/stats")
def cache_stats() -> dict[str, Any]:
    from backend.engine.signals import cache_stats as signal_stats
    from backend.indicators.cache import cache_stats as stats

    indicator = stats()
    signal = signal_stats()
    # Flat keys stay the indicator cache's stats for backward compatibility;
    # the per-cache blocks are additive.
    return {**indicator, "indicator": indicator, "signal": signal}
