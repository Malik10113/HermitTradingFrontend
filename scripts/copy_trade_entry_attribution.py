#!/usr/bin/env python3
"""Trade-level entry attribution for the frozen copy-trade study.

Runs the frozen reference execution (Conservative profile, ``wallet_only`` fill
model, fixed-stake sizing, ``permanent`` position policy) over the two copy
cohorts at every pre-registered delay, then writes one deterministic artifact,
one per-trade parquet and a research note rendered from the artifact only.

The study is descriptive.  It places no order, uses no venue credential and
makes no profitability claim.  Fees are unavailable in the tape and stay
``null``; the scheduled match end is unavailable and stays ``null``.

Usage:
    uv run python scripts/copy_trade_entry_attribution.py
    uv run python scripts/copy_trade_entry_attribution.py --cohort A --delay 30
    uv run python scripts/copy_trade_entry_attribution.py --note-only
"""

from __future__ import annotations

import argparse
import bisect
import importlib.util
import json
import math
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import config
from backend.data.copy_trade import attribution, model, sltp, wallet_history
from backend.data.copy_trade.sltp_contracts import ExitSpec, SizingSpec
from backend.data.factors.preregistration import preregistration_hash
from backend.data.versions import factor_data_version

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REGISTRATION = (
    ROOT / "docs" / "copy_trade_entry_attribution_preregistration_2026-12-04.json"
)
DEFAULT_OUTPUT = ROOT / "var" / "factors" / "copy_trade_entry_attribution.json"
DEFAULT_TRADES = (
    ROOT / "var" / "factors" / "copy_trade_entry_attribution_trades.parquet"
)
DEFAULT_NOTE = ROOT / "var" / "factors" / "copy_trade_entry_attribution_note.md"
DEFAULT_EVENT_FRAME = Path(config.TRADER_TAPE_EVENTS_PATH)
DEFAULT_MEMBERSHIP = ROOT / "var" / "factors" / "walkforward_consistency.json"
DEFAULT_TAPE = Path(config.FOOTBALL_TAPE)
DEFAULT_SETTLEMENT = Path(config.SETTLEMENT_PATH)

REGISTRATION_SCHEMA = "copy_trade_entry_attribution_preregistration_v1"
ARTIFACT_SCHEMA = "copy_trade_entry_attribution_v1"
#: Pinned canonical hash of the checked-in registration document.
FROZEN_REGISTRATION_SHA256 = (
    "sha256:c8190d4a3b76670aa5da68262bd3304f64a5f746a9efbc12f2c38fc735ff3206"
)
SCHEDULED_END_REASON = "no_scheduled_end_source"
CANONICAL_EXIT_KINDS: tuple[str, ...] = (
    "settlement",
    "wallet_sell",
    "unresolved",
)
WALLET_HISTORY_BUCKET_ORDER: tuple[str, ...] = (
    "insufficient_history",
    "negative",
    "0-10pct",
    "10-25pct",
    "ge25pct",
    "unknown",
)

TRADE_COLUMNS: tuple[str, ...] = (
    "cohort",
    "delay_seconds",
    "wallet",
    "condition_id",
    "token_id",
    "signal_ts",
    "entry_ts",
    "exit_ts",
    "exit_kind",
    "shares_sold",
    "shares_settled",
    "shares_unresolved",
    "remainder_kind",
    "partial_exit",
    "wallet_leg_gross_usd",
    "settlement_leg_gross_usd",
    "decision_month",
    "league",
    "signal_price",
    "signal_cost_usd",
    "copy_entry_vwap",
    "copy_entry_raw_vwap",
    "entry_cost_usd",
    "shares",
    "holding_seconds",
    "gross_pnl_usd",
    "slippage_cost_usd",
    "net_pnl_excl_fees_usd",
    "fees_usd",
    "deterioration_bps",
    "logit_change",
    "entry_price_bucket",
    "token_volume_60m_usd",
    "signal_size_to_volume",
    "prior_buys_same_token",
    "is_addition",
    "wallet_settled_lots",
    "wallet_settlement_roi",
    "wallet_settlement_roi_shrunk",
    "wallet_brier",
    "wallet_calibration_error",
    "wallet_avg_holding_seconds",
    "wallet_sell_count",
    "wallet_sell_edge_per_share",
    "wallet_insufficient_history",
    "wallet_roi_bucket",
    "time_to_scheduled_end_s",
    "time_to_scheduled_end_reason",
    "deterioration_decile",
)

TRADE_SCHEMA: dict[str, pl.DataType] = {
    "cohort": pl.String,
    "delay_seconds": pl.Int64,
    "wallet": pl.String,
    "condition_id": pl.String,
    "token_id": pl.Int64,
    "signal_ts": pl.Int64,
    "entry_ts": pl.Int64,
    "exit_ts": pl.Int64,
    "exit_kind": pl.String,
    "shares_sold": pl.Float64,
    "shares_settled": pl.Float64,
    "shares_unresolved": pl.Float64,
    "remainder_kind": pl.String,
    "partial_exit": pl.Boolean,
    "wallet_leg_gross_usd": pl.Float64,
    "settlement_leg_gross_usd": pl.Float64,
    "decision_month": pl.String,
    "league": pl.String,
    "signal_price": pl.Float64,
    "signal_cost_usd": pl.Float64,
    "copy_entry_vwap": pl.Float64,
    "copy_entry_raw_vwap": pl.Float64,
    "entry_cost_usd": pl.Float64,
    "shares": pl.Float64,
    "holding_seconds": pl.Int64,
    "gross_pnl_usd": pl.Float64,
    "slippage_cost_usd": pl.Float64,
    "net_pnl_excl_fees_usd": pl.Float64,
    "fees_usd": pl.Float64,
    "deterioration_bps": pl.Float64,
    "logit_change": pl.Float64,
    "entry_price_bucket": pl.String,
    "token_volume_60m_usd": pl.Float64,
    "signal_size_to_volume": pl.Float64,
    "prior_buys_same_token": pl.Int64,
    "is_addition": pl.Boolean,
    "wallet_settled_lots": pl.Int64,
    "wallet_settlement_roi": pl.Float64,
    "wallet_settlement_roi_shrunk": pl.Float64,
    "wallet_brier": pl.Float64,
    "wallet_calibration_error": pl.Float64,
    "wallet_avg_holding_seconds": pl.Float64,
    "wallet_sell_count": pl.Int64,
    "wallet_sell_edge_per_share": pl.Float64,
    "wallet_insufficient_history": pl.Boolean,
    "wallet_roi_bucket": pl.String,
    "time_to_scheduled_end_s": pl.Int64,
    "time_to_scheduled_end_reason": pl.String,
    "deterioration_decile": pl.Int64,
}


def _load_sltp():
    """Load the frozen fixed-grid runner so its engine and cohort class are reused."""

    path = ROOT / "scripts" / "copy_trade_sizing_sltp.py"
    spec = importlib.util.spec_from_file_location("htf_entry_attribution_sltp", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


SLTP = _load_sltp()
BASE = SLTP.BASE

_PROFILE = model.PROFILE_TABLE["Conservative"]
_EXIT_MAP: dict[str, str] = {
    "sell": "wallet_sell",
    "wallet_sell": "wallet_sell",
    "settlement": "settlement",
    "unresolved": "unresolved",
}


# ---------------------------------------------------------------------------
# Registration
# ---------------------------------------------------------------------------


def _fail(message: str) -> None:
    raise ValueError(message)


def validate_registration(spec: Mapping[str, Any]) -> None:
    """Reject any registration that is not the frozen entry-attribution study."""

    if spec.get("schema") != REGISTRATION_SCHEMA:
        _fail(
            f"registration schema must be {REGISTRATION_SCHEMA!r}, "
            f"got {spec.get('schema')!r}"
        )
    if tuple(spec.get("delays_seconds", ())) != model.BAND_DELAYS:
        _fail("registration delay ladder changed")
    cohort_b = spec.get("cohorts", {}).get("B", {})
    if tuple(cohort_b.get("wallets", ())) != model.COHORT_B_WALLETS:
        _fail("registration Cohort B wallets changed")
    if cohort_b.get("label") != "hindsight set, not a tradeable selector":
        _fail("registration Cohort B label changed")
    execution = spec.get("execution", {})
    expected_execution = {
        "profile": "conservative",
        "fill_model": "wallet_only",
        "sizing": "fixed_stake",
        "position_policy": "permanent",
        "fees": "null",
    }
    for key, expected in expected_execution.items():
        if execution.get(key) != expected:
            _fail(f"registration execution.{key} changed")
    history = spec.get("wallet_history", {})
    if int(history.get("min_settled_lots", -1)) != 20:
        _fail("registration wallet_history.min_settled_lots changed")
    if float(history.get("shrink_lots", -1.0)) != 20.0:
        _fail("registration wallet_history.shrink_lots changed")
    if float(history.get("shrink_target", -1.0)) != 0.0:
        _fail("registration wallet_history.shrink_target changed")
    if history.get("outcome_availability") != "resolved_ts <= signal_ts":
        _fail("registration wallet outcome availability changed")
    if tuple(spec.get("entry_price_bucket_edges", ())) != attribution.PRICE_BUCKET_EDGES:
        _fail("registration entry price bucket edges changed")
    roi = spec.get("wallet_roi_buckets", {})
    if tuple(roi.get("edges", ())) != (-1.0, 0.0, 0.1, 0.25, 1_000_000_000.0):
        _fail("registration wallet ROI bucket edges changed")
    if tuple(roi.get("labels", ())) != ("negative", "0-10pct", "10-25pct", "ge25pct"):
        _fail("registration wallet ROI bucket labels changed")
    if roi.get("insufficient") != "insufficient_history":
        _fail("registration wallet ROI insufficient label changed")
    if int(spec.get("deciles", {}).get("count", -1)) != attribution.DECILE_COUNT:
        _fail("registration decile count changed")
    if spec.get("entry_features", {}).get("time_to_scheduled_end_reason") != (
        SCHEDULED_END_REASON
    ):
        _fail("registration scheduled-end reason changed")
    artifact = spec.get("artifact", {})
    if artifact.get("schema") != ARTIFACT_SCHEMA:
        _fail("registration artifact schema changed")


def load_registration(path: Path) -> tuple[dict[str, Any], str]:
    """Load and validate the frozen registration plus its canonical hash."""

    try:
        spec = json.loads(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise ValueError(f"cannot read registration {path}: {error}") from error
    if not isinstance(spec, dict):
        _fail("registration must be a JSON object")
    validate_registration(spec)
    digest = "sha256:" + preregistration_hash(spec)
    if path.resolve() == DEFAULT_REGISTRATION.resolve() and digest != (
        FROZEN_REGISTRATION_SHA256
    ):
        _fail(
            "registration hash mismatch: "
            f"{digest} != {FROZEN_REGISTRATION_SHA256}"
        )
    return spec, digest


def history_spec(spec: Mapping[str, Any]) -> wallet_history.HistorySpec:
    history = spec["wallet_history"]
    return wallet_history.HistorySpec(
        min_settled_lots=int(history["min_settled_lots"]),
        shrink_lots=float(history["shrink_lots"]),
        price_buckets=tuple(float(value) for value in history["calibration_buckets"]),
        window_seconds=None,
    )


# ---------------------------------------------------------------------------
# Data loading (once)
# ---------------------------------------------------------------------------


def load_condition_leagues(tape_path: Path) -> dict[str, str]:
    """``condition_id -> league`` from the tape; absent values become unknown.

    The football tape carries ``condition_id`` and ``match_key``; its league is
    the leading ``match_key`` segment (``epl-...``).  A tape that already has a
    ``league`` column is used verbatim.
    """

    try:
        schema = pl.scan_parquet(tape_path).collect_schema().names()
        if "league" in schema:
            frame = (
                pl.scan_parquet(tape_path)
                .select(
                    pl.col("condition_id").cast(pl.String).alias("condition_id"),
                    pl.col("league").cast(pl.String).alias("league"),
                )
                .drop_nulls()
                .unique(subset=["condition_id"], keep="first")
                .collect()
            )
        else:
            if "match_key" not in schema:
                raise ValueError(
                    "tape has neither a league nor a match_key column"
                )
            frame = (
                pl.scan_parquet(tape_path)
                .select(
                    pl.col("condition_id").cast(pl.String).alias("condition_id"),
                    pl.col("match_key").cast(pl.String).alias("match_key"),
                )
                .drop_nulls()
                .unique(subset=["condition_id"], keep="first")
                .with_columns(
                    pl.col("match_key")
                    .str.split("-")
                    .list.first()
                    .alias("league")
                )
                .collect()
            )
    except pl.exceptions.PolarsError as error:
        raise ValueError(
            f"cannot read condition/league columns from tape {tape_path}: {error}"
        ) from error
    return {
        str(row["condition_id"]): str(row["league"])
        for row in frame.iter_rows(named=True)
        if row["league"]
    }


def build_cohorts(
    *,
    buys: pl.DataFrame,
    sells: pl.DataFrame,
    memberships: Mapping[str, Sequence[str]],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build the two cohorts exactly as the fixed-grid loader does."""

    windows = model.decision_windows(memberships)
    cohort_a = model.build_cohort_a_signals(
        buys, memberships=memberships, windows=windows
    )
    cohort_b = model.build_cohort_b_signals(buys)
    cohort_a_wallets = sorted(
        {wallet for group in memberships.values() for wallet in group}
    )
    cohort_b_wallets = list(model.COHORT_B_WALLETS)

    cohorts: dict[str, Any] = {}
    for cohort_id, signals, cohort_wallets, label, hindsight in (
        (
            "A",
            cohort_a,
            cohort_a_wallets,
            "Experiment C consistency cohort (point-in-time)",
            False,
        ),
        (
            "B",
            cohort_b,
            cohort_b_wallets,
            "hindsight set, not a tradeable selector",
            True,
        ),
    ):
        token_ids = sorted(set(int(value) for value in signals["token_id"].to_list()))
        buys_subset = buys.filter(pl.col("token_id").is_in(token_ids))
        sells_subset = sells.filter(
            pl.col("wallet").is_in(cohort_wallets)
            & pl.col("token_id").is_in(token_ids)
        )
        cohorts[cohort_id] = SLTP._Cohort(
            cohort_id=cohort_id,
            label=label,
            hindsight=hindsight,
            signals=signals,
            buys=buys_subset,
            sells=sells_subset,
            wallets=cohort_wallets,
        )
    counts = {
        "event_rows_used": int(buys.height + sells.height),
        "buy_prints": int(buys.height),
        "copied_wallet_sells": int(sells.height),
        "cohort_a_tokens": len(cohorts["A"].paths.token_ids()),
        "cohort_b_tokens": len(cohorts["B"].paths.token_ids()),
    }
    return cohorts, counts


@dataclass(frozen=True)
class HistoryContext:
    """Point-in-time wallet history plus the frozen condition metadata."""

    ledger: wallet_history.ExpandingWalletLedger
    prior_buys: Mapping[tuple[str, int], Sequence[int]]
    league_by_condition: Mapping[str, str]
    history_buys: int


def build_history_context(
    *,
    buys: pl.DataFrame,
    sells: pl.DataFrame,
    wallets: Sequence[str],
    tape_path: Path,
    spec: Mapping[str, Any],
) -> HistoryContext:
    """One ledger and one prior-buy index for the union of cohort wallets."""

    league_by_condition = load_condition_leagues(tape_path)
    history_buys = buys.filter(pl.col("wallet").is_in(list(wallets)))
    if league_by_condition:
        league_frame = pl.DataFrame(
            {
                "condition_id": list(league_by_condition.keys()),
                "league": list(league_by_condition.values()),
            }
        )
        history_buys = history_buys.join(league_frame, on="condition_id", how="left")
    else:
        history_buys = history_buys.with_columns(pl.lit(None).alias("league"))
    history_buys = history_buys.with_columns(
        pl.col("league").fill_null("unknown").cast(pl.String).alias("league")
    )
    lots, sell_observations = wallet_history.build_lots(
        buys=history_buys, sells=sells
    )
    ledger = wallet_history.ExpandingWalletLedger(
        lots=lots, sells=sell_observations, spec=history_spec(spec)
    )
    prior: dict[tuple[str, int], list[int]] = {}
    if history_buys.height:
        for wallet, token_id, timestamp in zip(
            history_buys["wallet"].to_list(),
            history_buys["token_id"].to_list(),
            history_buys["timestamp"].to_list(),
        ):
            prior.setdefault((str(wallet), int(token_id)), []).append(int(timestamp))
    for timestamps in prior.values():
        timestamps.sort()
    return HistoryContext(
        ledger=ledger,
        prior_buys=prior,
        league_by_condition=league_by_condition,
        history_buys=int(history_buys.height),
    )


def count_prior_buys(
    index: Mapping[tuple[str, int], Sequence[int]], wallet: str, token_id: int, signal_ts: int
) -> int:
    """Strictly-earlier wallet BUY count in one token (equal seconds excluded)."""

    timestamps = index.get((str(wallet), int(token_id)))
    if not timestamps:
        return 0
    return int(bisect.bisect_left(timestamps, int(signal_ts)))


# ---------------------------------------------------------------------------
# Row assembly
# ---------------------------------------------------------------------------


def _copy_entry_vwap(
    trade: Mapping[str, Any], pnl_row: Mapping[str, Any] | None
) -> float:
    """Actual paid entry per share: the profile fill, not the raw walk."""

    if pnl_row is not None and pnl_row.get("fill_entry") is not None:
        return float(pnl_row["fill_entry"])
    return model.profiled_price(
        float(trade["raw_entry"]),
        is_buy=True,
        slippage_bps=float(_PROFILE["slippage_bps"]),
        min_abs_slippage=float(_PROFILE["min_abs_slippage"]),
    )


def _exit_kind(value: Any) -> str:
    kind = str(value)
    mapped = _EXIT_MAP.get(kind)
    if mapped is None:
        _fail(f"unknown engine exit kind {kind!r}")
    return mapped


def _wallet_roi_bucket(
    history: wallet_history.WalletHistory,
    *,
    edges: Sequence[float],
    labels: Sequence[str],
    insufficient: str,
) -> str:
    if history.insufficient_history:
        return insufficient
    roi = history.settlement_roi_shrunk
    if roi is None or not math.isfinite(float(roi)):
        return "unknown"
    value = float(roi)
    for index, label in enumerate(labels):
        lo = float(edges[index])
        hi = float(edges[index + 1])
        if lo <= value < hi:
            return str(label)
    return "unknown"


def _leg_gross_usd(
    trade: Mapping[str, Any],
    signal: Mapping[str, Any],
    raw_entry: float,
    pnl_row: Mapping[str, Any] | None,
) -> tuple[float | None, float | None]:
    """Raw gross wallet-sell and settlement legs, before profile slippage.

    The engine exposes ``gross`` as raw gross (``raw_proceeds - shares *
    raw_entry``), so ``wallet_leg_gross_usd = gross - settlement_leg_gross_usd``
    with ``settlement_leg_gross_usd = shares_settled * (token_settlement -
    raw_entry)``.  An unresolved exit has no decomposed leg: both stay ``None``
    rather than guessing a value; a lot with no settled share has no settlement
    leg (``None``, not a zero leg).
    """

    if _exit_kind(trade["exit_kind"]) == "unresolved":
        return None, None
    if pnl_row is None or not pnl_row.get("closed"):
        return None, None
    shares_sold = float(trade["shares_sold"])
    shares_settled = float(trade["shares_settled"])
    settlement = signal.get("token_settlement")
    settlement_value: float | None = None
    if settlement is not None:
        candidate = float(settlement)
        if math.isfinite(candidate):
            settlement_value = candidate
    if shares_settled > 0.0:
        if settlement_value is None:
            return None, None
        settlement_leg = shares_settled * (settlement_value - raw_entry)
    else:
        # No settled share means no settlement leg at all, not a zero leg.
        settlement_leg = None
    wallet_leg = None
    if shares_sold > 0.0:
        wallet_leg = float(pnl_row["gross"]) - (settlement_leg or 0.0)
    return wallet_leg, settlement_leg


def build_trade_row(
    *,
    cohort_id: str,
    delay_seconds: int,
    signal: Mapping[str, Any],
    trade: Mapping[str, Any],
    pnl_row: Mapping[str, Any] | None,
    history: wallet_history.WalletHistory,
    league: str,
    token_volume_60m_usd: float,
    prior_buys_same_token: int,
    wallet_roi_buckets: Mapping[str, Any],
) -> dict[str, Any]:
    """Assemble one attribution row from a signal, a fill and history at signal time."""

    signal_price = float(signal["signal_price"])
    raw_entry = float(trade["raw_entry"])
    copy_entry_vwap = _copy_entry_vwap(trade, pnl_row)
    shares = float(trade["shares"])
    signal_cost = float(signal["signal_cost_usd"])
    closed = bool(pnl_row and pnl_row.get("closed"))
    if closed:
        gross = float(pnl_row["gross"])
        slippage = float(pnl_row["slip"])
        net = float(pnl_row["net"])
    else:
        gross = None
        slippage = None
        net = None
    volume = float(token_volume_60m_usd)
    wallet_leg, settlement_leg = _leg_gross_usd(trade, signal, raw_entry, pnl_row)
    return {
        "cohort": str(cohort_id),
        "delay_seconds": int(delay_seconds),
        "wallet": str(trade["wallet"]),
        "condition_id": str(signal["condition_id"]),
        "token_id": int(trade["token_id"]),
        "signal_ts": int(trade["signal_ts"]),
        "entry_ts": int(trade["entry_ts"]),
        "exit_ts": int(trade["exit_ts"]),
        "exit_kind": _exit_kind(trade["exit_kind"]),
        "shares_sold": float(trade["shares_sold"]),
        "shares_settled": float(trade["shares_settled"]),
        "shares_unresolved": float(trade.get("shares_unresolved") or 0.0),
        "remainder_kind": (
            None if trade.get("remainder_kind") is None else str(trade["remainder_kind"])
        ),
        "partial_exit": bool(trade.get("partial_exit", False)),
        "wallet_leg_gross_usd": wallet_leg,
        "settlement_leg_gross_usd": settlement_leg,
        "decision_month": str(signal["decision_month"]),
        "league": str(league) if league else "unknown",
        "signal_price": signal_price,
        "signal_cost_usd": signal_cost,
        "copy_entry_vwap": copy_entry_vwap,
        "copy_entry_raw_vwap": raw_entry,
        "entry_cost_usd": shares * copy_entry_vwap,
        "shares": shares,
        "holding_seconds": int(trade["holding_seconds"]),
        "gross_pnl_usd": gross,
        "slippage_cost_usd": slippage,
        "net_pnl_excl_fees_usd": net,
        "fees_usd": None,
        "deterioration_bps": attribution.price_deterioration_bps(
            copy_entry_vwap, signal_price
        ),
        "logit_change": attribution.logit_change(copy_entry_vwap, signal_price),
        "entry_price_bucket": attribution.price_bucket(copy_entry_vwap),
        "token_volume_60m_usd": volume,
        "signal_size_to_volume": (signal_cost / volume) if volume > 0.0 else None,
        "prior_buys_same_token": int(prior_buys_same_token),
        "is_addition": bool(prior_buys_same_token > 0),
        "wallet_settled_lots": int(history.settled_lots),
        "wallet_settlement_roi": history.settlement_roi,
        "wallet_settlement_roi_shrunk": history.settlement_roi_shrunk,
        "wallet_brier": history.brier,
        "wallet_calibration_error": history.calibration_error,
        "wallet_avg_holding_seconds": history.avg_holding_seconds,
        "wallet_sell_count": int(history.sell_count),
        "wallet_sell_edge_per_share": history.sell_edge_per_share,
        "wallet_insufficient_history": bool(history.insufficient_history),
        "wallet_roi_bucket": _wallet_roi_bucket(
            history,
            edges=wallet_roi_buckets["edges"],
            labels=wallet_roi_buckets["labels"],
            insufficient=str(wallet_roi_buckets["insufficient"]),
        ),
        "time_to_scheduled_end_s": None,
        "time_to_scheduled_end_reason": SCHEDULED_END_REASON,
        "deterioration_decile": None,
    }


def assign_deterioration_deciles(rows: Sequence[dict[str, Any]]) -> None:
    """Assign deciles per delay over finite logit change; ties by row index."""

    indices = [
        index
        for index, row in enumerate(rows)
        if row["logit_change"] is not None
        and math.isfinite(float(row["logit_change"]))
    ]
    for row in rows:
        row["deterioration_decile"] = None
    if not indices:
        return
    deciles = attribution.rank_deciles(
        [float(rows[index]["logit_change"]) for index in indices]
    )
    for index, decile in zip(indices, deciles):
        rows[index]["deterioration_decile"] = int(decile)


def join_signal_trades(
    signals: pl.DataFrame, trades: Sequence[Mapping[str, Any]]
) -> tuple[list[tuple[int, int, Mapping[str, Any], Mapping[str, Any]]], int]:
    """Two-pointer join in signal order; an unmatched fill fails closed."""

    rows = list(signals.iter_rows(named=True))
    pairs: list[tuple[int, int, Mapping[str, Any], Mapping[str, Any]]] = []
    cursor = 0
    for trade_index, trade in enumerate(trades):
        found: tuple[int, Mapping[str, Any]] | None = None
        while cursor < len(rows):
            signal = rows[cursor]
            if (
                str(signal["wallet"]) == str(trade["wallet"])
                and int(signal["token_id"]) == int(trade["token_id"])
                and int(signal["timestamp"]) == int(trade["signal_ts"])
            ):
                found = (cursor, signal)
                cursor += 1
                break
            cursor += 1
        if found is None:
            raise ValueError(
                "signal/trade join mismatch: no signal for "
                f"wallet={trade['wallet']!r} token_id={trade['token_id']!r} "
                f"signal_ts={trade['signal_ts']!r}; failing closed"
            )
        pairs.append((found[0], trade_index, found[1], trade))
    return pairs, 0


def _notional_sum(notionals: Any) -> float:
    if notionals is None:
        return 0.0
    try:
        return float(notionals.sum())
    except AttributeError:
        return float(sum(notionals))


def run_delay(
    cohort: Any,
    delay: int,
    *,
    spec: Mapping[str, Any],
    history: HistoryContext,
    unusable_buys: int,
    unusable_sells: int,
) -> tuple[list[dict[str, Any]], dict[str, Any], int]:
    """Run one cohort at one delay and assemble its per-trade rows."""

    cohort.prints.reset()
    result = sltp.simulate(
        signals=cohort.signal_frame,
        prints=cohort.prints,
        sells=cohort.sells,
        price_paths=cohort.paths,
        sizing=SizingSpec(mode=str(spec["execution"]["sizing"])),
        exit_spec=ExitSpec(
            stop_bps=None,
            take_bps=None,
            fill_model=str(spec["execution"]["fill_model"]),
        ),
        delay_s=int(delay),
        profiles=("conservative",),
        collect_trades=True,
        position_policy=str(spec["execution"]["position_policy"]),
    )
    trades = result["trades"]
    pnl_by_index = result["profiles"]["conservative"]["_trade_rows"]
    pairs, mismatches = join_signal_trades(cohort.signals, trades)
    rows: list[dict[str, Any]] = []
    for _signal_index, trade_index, signal, trade in pairs:
        token_id = int(trade["token_id"])
        signal_ts = int(trade["signal_ts"])
        _times, _prices, notionals = cohort.prints.window_before(
            token_id, since_ts=signal_ts - 3600, until_ts=signal_ts
        )
        rows.append(
            build_trade_row(
                cohort_id=str(cohort.cohort_id),
                delay_seconds=int(delay),
                signal=signal,
                trade=trade,
                pnl_row=pnl_by_index.get(int(trade_index)),
                history=history.ledger.history(str(trade["wallet"]), signal_ts),
                league=history.league_by_condition.get(
                    str(signal["condition_id"]), "unknown"
                ),
                token_volume_60m_usd=_notional_sum(notionals),
                prior_buys_same_token=count_prior_buys(
                    history.prior_buys,
                    str(trade["wallet"]),
                    token_id,
                    signal_ts,
                ),
                wallet_roi_buckets=spec["wallet_roi_buckets"],
            )
        )
    assign_deterioration_deciles(rows)
    return rows, result["counters"], mismatches


# ---------------------------------------------------------------------------
# Aggregation
# ---------------------------------------------------------------------------


def _finite(values: Iterable[Any]) -> list[float]:
    result: list[float] = []
    for value in values:
        if value is None or isinstance(value, bool):
            continue
        number = float(value)
        if math.isfinite(number):
            result.append(number)
    return result


def _mean(values: Iterable[Any]) -> float | None:
    numbers = _finite(values)
    return None if not numbers else math.fsum(numbers) / len(numbers)


def _median(values: Iterable[Any]) -> float | None:
    numbers = sorted(_finite(values))
    if not numbers:
        return None
    middle = len(numbers) // 2
    if len(numbers) % 2:
        return numbers[middle]
    return (numbers[middle - 1] + numbers[middle]) / 2.0


def _win_rate(values: Iterable[Any]) -> float | None:
    """Share of finite nets strictly above zero; ``None`` when there are none."""

    nets = _finite(values)
    if not nets:
        return None
    return sum(1 for net in nets if net > 0.0) / len(nets)


def _exit_win_rates(rows: Sequence[Mapping[str, Any]]) -> dict[str, float | None]:
    """Win rate per resolved exit kind, so settlement is never blended with sells."""

    return {
        "settlement_win_rate": _win_rate(
            row["net_pnl_excl_fees_usd"]
            for row in rows
            if row["exit_kind"] == "settlement"
        ),
        "wallet_sell_win_rate": _win_rate(
            row["net_pnl_excl_fees_usd"]
            for row in rows
            if row["exit_kind"] == "wallet_sell"
        ),
    }


def _summary(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    return attribution.summarise_rows(rows)


def exit_mix(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Primary exit kind counts and resolved net; unresolved has no PnL.

    ``basis`` names the classification: a partial exit keeps its trigger kind
    (for example ``wallet_sell``) even when its remainder settles.  The raw leg
    split is reported separately by :func:`exit_legs`.
    """

    result: dict[str, Any] = {
        "basis": "primary_exit_kind",
        "partial_exit_trades": sum(
            1 for row in rows if bool(row.get("partial_exit", False))
        ),
    }
    for kind in CANONICAL_EXIT_KINDS:
        subset = [row for row in rows if row["exit_kind"] == kind]
        nets = _finite(row["net_pnl_excl_fees_usd"] for row in subset)
        result[kind] = {
            "n": len(subset),
            "net_pnl_excl_fees_usd": (
                None if kind == "unresolved" else math.fsum(nets)
            ),
        }
    return result


def exit_legs(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Raw gross leg decomposition per delay, so partial exits are recoverable."""

    wallet_rows = [
        row for row in rows if row.get("wallet_leg_gross_usd") is not None
    ]
    settlement_rows = [
        row for row in rows if row.get("settlement_leg_gross_usd") is not None
    ]
    return {
        "basis": "raw gross leg decomposition",
        "partial_exit_trades": sum(
            1 for row in rows if bool(row.get("partial_exit", False))
        ),
        "wallet_sell_leg": {
            "n_trades": len(wallet_rows),
            "gross_usd": math.fsum(
                _finite(row["wallet_leg_gross_usd"] for row in wallet_rows)
            ),
        },
        "settlement_leg": {
            "n_trades": len(settlement_rows),
            "gross_usd": math.fsum(
                _finite(row["settlement_leg_gross_usd"] for row in settlement_rows)
            ),
        },
        "unresolved_trades": sum(
            1 for row in rows if row["exit_kind"] == "unresolved"
        ),
        # A partial exit keeps its trigger kind while its remainder is
        # unresolved: those trades are invisible to ``unresolved_trades``.
        "unresolved_remainder_trades": sum(
            1 for row in rows if row.get("remainder_kind") == "unresolved"
        ),
        "unresolved_shares": math.fsum(
            _finite(row.get("shares_unresolved") for row in rows)
        ),
    }


def deterioration_deciles(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """One summary per decile 1..10, including empty deciles."""

    out: list[dict[str, Any]] = []
    for decile in range(1, attribution.DECILE_COUNT + 1):
        subset = [row for row in rows if row["deterioration_decile"] == decile]
        summary = _summary(subset)
        rois = _finite(row["wallet_settlement_roi_shrunk"] for row in subset)
        summary.update(
            {
                "decile": decile,
                "mean_logit_change": _mean(row["logit_change"] for row in subset),
                "mean_deterioration_bps": _mean(
                    row["deterioration_bps"] for row in subset
                ),
                "median_logit_change": _median(
                    row["logit_change"] for row in subset
                ),
                "median_deterioration_bps": _median(
                    row["deterioration_bps"] for row in subset
                ),
                "distinct_conditions": len(
                    {str(row["condition_id"]) for row in subset}
                ),
                "mean_wallet_settlement_roi_shrunk": _mean(rois),
                "wallet_roi_coverage": (
                    None if not subset else len(rois) / len(subset)
                ),
                **_exit_win_rates(subset),
            }
        )
        out.append(summary)
    return out


def entry_price_buckets(
    rows: Sequence[Mapping[str, Any]],
    edges: Sequence[float],
) -> dict[str, Any]:
    """Pre-registered price buckets plus ``unknown`` when it occurs."""

    labels = [
        f"{float(edges[index]):.2f}-{float(edges[index + 1]):.2f}"
        for index in range(len(edges) - 1)
    ]
    buckets: list[dict[str, Any]] = []
    for label in labels:
        subset = [row for row in rows if row["entry_price_bucket"] == label]
        buckets.append(
            {"bucket": label, **_summary(subset), **_exit_win_rates(subset)}
        )
    if any(row["entry_price_bucket"] == "unknown" for row in rows):
        subset = [row for row in rows if row["entry_price_bucket"] == "unknown"]
        buckets.append(
            {"bucket": "unknown", **_summary(subset), **_exit_win_rates(subset)}
        )
    return {"edges": [float(value) for value in edges], "buckets": buckets}


def wallet_history_buckets(
    rows: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Wallet-ROI buckets in the frozen order, empty buckets included."""

    out: list[dict[str, Any]] = []
    for label in WALLET_HISTORY_BUCKET_ORDER:
        subset = [row for row in rows if row["wallet_roi_bucket"] == label]
        out.append(
            {"bucket": label, **_summary(subset), **_exit_win_rates(subset)}
        )
    return out


def summarise_groups(
    rows: Sequence[Mapping[str, Any]],
    *,
    key: str,
    top: int,
    other_label: str = "other",
) -> list[dict[str, Any]]:
    """Top-``n`` groups by row count, with the remainder folded into ``other``."""

    groups: dict[str, list[Mapping[str, Any]]] = {}
    for row in rows:
        value = row.get(key)
        label = "unknown" if value is None else str(value)
        groups.setdefault(label, []).append(row)
    ranked = sorted(groups, key=lambda label: (-len(groups[label]), label))
    chosen = ranked[:top]
    remainder = [label for label in ranked if label not in chosen]
    out: list[dict[str, Any]] = []
    for label in chosen:
        out.append({key: label, **_summary(groups[label])})
    if remainder:
        merged = [row for label in remainder for row in groups[label]]
        out.append({key: other_label, **_summary(merged)})
    return out


def market_concentration(
    rows: Sequence[Mapping[str, Any]], *, top: int = 10
) -> dict[str, Any]:
    """Top conditions by absolute resolved net plus their share of absolute net."""

    groups: dict[str, list[Mapping[str, Any]]] = {}
    for row in rows:
        groups.setdefault(str(row["condition_id"]), []).append(row)
    items: list[dict[str, Any]] = []
    for condition_id, subset in groups.items():
        net = math.fsum(_finite(row["net_pnl_excl_fees_usd"] for row in subset))
        items.append(
            {
                "condition_id": condition_id,
                "n_trades": len(subset),
                "net_pnl_excl_fees_usd": net,
            }
        )
    total_abs = math.fsum(abs(item["net_pnl_excl_fees_usd"]) for item in items)
    items.sort(
        key=lambda item: (-abs(item["net_pnl_excl_fees_usd"]), item["condition_id"])
    )
    selected = items[:top]
    for item in selected:
        item["share_of_abs_net"] = (
            None if total_abs <= 0.0 else abs(item["net_pnl_excl_fees_usd"]) / total_abs
        )
    return {"total_abs_net_usd": total_abs, "conditions": selected}


def feature_availability(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    total = len(rows)
    return {
        "logit_change": {
            "non_null": sum(row["logit_change"] is not None for row in rows),
            "total": total,
        },
        "token_volume_60m_usd": {
            "non_null": sum(
                row["token_volume_60m_usd"] is not None for row in rows
            ),
            "total": total,
        },
        "wallet_settlement_roi": {
            "non_null": sum(
                row["wallet_settlement_roi"] is not None for row in rows
            ),
            "total": total,
        },
        "wallet_sell_edge_per_share": {
            "non_null": sum(
                row["wallet_sell_edge_per_share"] is not None for row in rows
            ),
            "total": total,
        },
        "wallet_avg_holding_seconds": {
            "non_null": sum(
                row["wallet_avg_holding_seconds"] is not None for row in rows
            ),
            "total": total,
        },
        "wallet_sell_count": {
            "non_null": sum(
                row["wallet_sell_count"] is not None for row in rows
            ),
            "total": total,
        },
    }


def by_delay_table(rows_by_delay: Sequence[tuple[int, Sequence[Mapping[str, Any]]]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for delay, rows in rows_by_delay:
        summary = _summary(rows)
        out.append(
            {
                "delay_seconds": int(delay),
                "filled": len(rows),
                "settlement_n": summary["settlement_n"],
                "wallet_sell_n": summary["wallet_sell_n"],
                "unresolved_n": summary["unresolved_n"],
                "net_pnl_excl_fees_usd": summary["total_net_usd"],
                "win_rate": summary["win_rate"],
                **_exit_win_rates(rows),
            }
        )
    return out


# ---------------------------------------------------------------------------
# Artifact
# ---------------------------------------------------------------------------


def build_settings(
    spec: Mapping[str, Any], *, delays: Sequence[int] | None = None
) -> dict[str, Any]:
    execution = spec["execution"]
    history = spec["wallet_history"]
    roi = spec["wallet_roi_buckets"]
    return {
        "delays_seconds": list(
            spec["delays_seconds"] if delays is None else delays
        ),
        "profile": execution["profile"],
        "fill_model": execution["fill_model"],
        "sizing": execution["sizing"],
        "fixed_stake_usd": float(SizingSpec(mode="fixed_stake").fixed_stake_usd),
        "position_policy": execution["position_policy"],
        "net_definition": execution["net_definition"],
        "fees": None if execution["fees"] in (None, "null") else execution["fees"],
        "fees_reason": execution["fees_reason"],
        "wallet_history": {
            "outcome_availability": history["outcome_availability"],
            "window": history["window"],
            "min_settled_lots": int(history["min_settled_lots"]),
            "shrink_lots": float(history["shrink_lots"]),
            "shrink_target": float(history["shrink_target"]),
            "calibration_buckets": [
                float(value) for value in history["calibration_buckets"]
            ],
            "insufficient_label": roi["insufficient"],
        },
        "entry_price_bucket_edges": [
            float(value) for value in spec["entry_price_bucket_edges"]
        ],
        "wallet_roi_bucket_edges": [float(value) for value in roi["edges"]],
        "wallet_roi_bucket_labels": list(roi["labels"]),
        "wallet_roi_bucket_metric": "settlement_roi_shrunk",
        "deciles": dict(spec["deciles"]),
        "token_volume_window": "signal_ts-3600 <= t < signal_ts",
        "prior_buys_window": "timestamp < signal_ts (equal seconds excluded)",
        "time_to_scheduled_end_s": None,
        "time_to_scheduled_end_reason": SCHEDULED_END_REASON,
        "missing_data": dict(spec["missing_data"]),
    }


def _delay_block(
    *,
    delay: int,
    rows: Sequence[Mapping[str, Any]],
    counters: Mapping[str, Any],
    unusable_buys: int,
    unusable_sells: int,
    join_mismatches: int,
    spec: Mapping[str, Any],
) -> dict[str, Any]:
    return {
        "delay_seconds": int(delay),
        "filled": len(rows),
        "counters": dict(counters),
        "unusable_buys": int(unusable_buys),
        "unusable_sells": int(unusable_sells),
        "join_mismatches": int(join_mismatches),
        "exit_mix": exit_mix(rows),
        "exit_legs": exit_legs(rows),
        "deterioration_deciles": deterioration_deciles(rows),
        "entry_price_buckets": entry_price_buckets(
            rows, spec["entry_price_bucket_edges"]
        ),
        "wallet_history_buckets": wallet_history_buckets(rows),
        "by_league": summarise_groups(rows, key="league", top=10),
        "by_wallet": summarise_groups(rows, key="wallet", top=15),
        "market_concentration": market_concentration(rows),
        "feature_availability": feature_availability(rows),
        "time_to_scheduled_end": {
            "available": False,
            "reason": SCHEDULED_END_REASON,
            "null_rows": len(rows),
        },
    }


def assemble_artifact(
    *,
    generated_from: Mapping[str, Any],
    settings: Mapping[str, Any],
    cohorts: Mapping[str, Any],
    diagnostics: Mapping[str, Any],
    method_notes: Sequence[str],
) -> dict[str, Any]:
    return {
        "schema": ARTIFACT_SCHEMA,
        "generated_from": dict(generated_from),
        "settings": dict(settings),
        "cohorts": dict(cohorts),
        "diagnostics": dict(diagnostics),
        "method_notes": list(method_notes),
    }


def _clean(value: Any) -> Any:
    """Make a value canonical-JSON safe: finite, rounded, recursively."""

    if isinstance(value, dict):
        return {str(key): _clean(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(item) for item in value]
    if isinstance(value, bool) or value is None or isinstance(value, str):
        return value
    if hasattr(value, "item") and not isinstance(value, (int, float)):
        return _clean(value.item())
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        rounded = round(value, 6)
        return 0.0 if rounded == 0 else rounded
    return value


# ---------------------------------------------------------------------------
# Trade rows and atomic IO
# ---------------------------------------------------------------------------


def sort_trade_rows(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Frozen row order: cohort, delay, signal timestamp, wallet, token."""

    ordered = sorted(
        rows,
        key=lambda row: (
            str(row["cohort"]),
            int(row["delay_seconds"]),
            int(row["signal_ts"]),
            str(row["wallet"]),
            int(row["token_id"]),
        ),
    )
    return [dict(row) for row in ordered]


def trade_rows_frame(rows: Sequence[Mapping[str, Any]]) -> pl.DataFrame:
    """Typed frame in the frozen column order."""

    if not rows:
        return pl.DataFrame(schema=TRADE_SCHEMA)
    data = {
        name: [row[name] for row in rows]
        for name in TRADE_COLUMNS
    }
    return pl.DataFrame(data, schema=TRADE_SCHEMA)


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    _atomic_write_text(
        path,
        json.dumps(
            _clean(payload),
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        + "\n",
    )


def _atomic_write_parquet(path: Path, frame: pl.DataFrame) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    frame.write_parquet(temporary)
    os.replace(temporary, path)


def _display_path(path: Path) -> str:
    candidate = Path(path)
    try:
        return candidate.relative_to(ROOT).as_posix()
    except ValueError:
        return candidate.name


# ---------------------------------------------------------------------------
# Note
# ---------------------------------------------------------------------------


def _fmt(value: Any) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, str):
        return value
    if isinstance(value, int):
        return str(value)
    number = float(value)
    if not math.isfinite(number):
        return "n/a"
    return f"{number:.6g}"


def _table(headers: Sequence[str], rows: Sequence[Sequence[Any]]) -> list[str]:
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(_fmt(value) for value in row) + " |")
    return lines


def _summary_cells(summary: Mapping[str, Any]) -> list[Any]:
    return [
        summary["n"],
        summary["unresolved_n"],
        summary["win_rate"],
        summary["total_net_usd"],
    ]


def render_note(artifact: Mapping[str, Any]) -> str:
    """Deterministic research note rendered from the artifact only."""

    generated = artifact["generated_from"]
    settings = artifact["settings"]
    hash_token = str(generated["registration_sha256"])
    lines: list[str] = [
        "# Copy-trade entry attribution",
        "",
        "> Historical simulation output. This is **not evidence of profitability**",
        "> and not a trading recommendation. No order was placed, no venue",
        "> credential was used and no fund moved.",
        "",
        f"- Registration: `{generated['registration_path']}`",
        f"- Registration SHA-256 (canonical identity): `{hash_token}`",
        f"- Data version: `{str(generated['factor_data_version']).removeprefix('sha256:')}` (SHA-256)",
        f"- Data: `{generated['event_frame_path']}`",
        f"- Membership: `{generated['membership_path']}`",
        f"- Settlement: `{generated['settlement_path']}`",
        "",
        "## Method",
        "",
        "- Execution is the frozen Conservative profile with the `wallet_only`",
        "  fill model, fixed-stake sizing and the `permanent` position policy.",
        "- Wallet history is expanding-window and point-in-time: only lots whose",
        "  outcome was available at `resolved_ts <= signal_ts` enter a signal's",
        "  history. There is no fixed lookback and no full-sample fit.",
        "- A SELL print is a negative cash flow in the tape, so shares are",
        "  `abs(cost_usd) / exec_price`; an exit is never dropped for its sign.",
        "- Fees are unavailable in the tape, so every net figure excludes fees and",
        "  `fees_usd` stays `null`.",
        "- No scheduled match-end source exists, so `time_to_scheduled_end_s` stays",
        "  `null` with reason `no_scheduled_end_source`. The current trade's",
        "  observed end/resolution is never a feature; past lots are gated only by",
        "  `resolved_ts <= signal_ts`; holding time uses the first strictly later",
        "  sell only when it printed by the lot's `resolved_ts`, and is `null`",
        "  otherwise.",
        "- Unresolved positions keep a deterioration decile and contribute to counts",
        "  and feature means, but are excluded from PnL and win rate; they are never",
        "  zeroed into net. The decile, entry-price, wallet-history and delay",
        "  tables report win rates overall and per resolved exit kind, so a",
        "  settlement win rate is never a wallet-sell win rate.",
        "- `exit_mix` groups by primary exit kind; `exit_legs` decomposes raw gross",
        "  wallet-sell and settlement legs so partial exits are recoverable (before",
        "  profile slippage).",
        "- Cohort B is a hindsight set, not a tradeable selector.",
        "- Deterioration is `10000 * (copy_entry_vwap - signal_price) / signal_price`;",
        "  positive means the copy paid more than the wallet's signal price.",
        "",
    ]

    for cohort_id in sorted(artifact["cohorts"]):
        cohort = artifact["cohorts"][cohort_id]
        lines.extend(
            [
                f"## Cohort {cohort_id} — {cohort['label']}",
                "",
                f"- Signals: {cohort['signals_total']}",
                f"- Hindsight set: {'yes' if cohort['hindsight'] else 'no'}",
                "",
                "### Delay table",
                "",
            ]
        )
        lines.extend(
            _table(
                ["Delay (s)", "Filled", "Unresolved", "Net (USD)", "Win rate"],
                [
                    [
                        row["delay_seconds"],
                        row["filled"],
                        row["unresolved_n"],
                        row["net_pnl_excl_fees_usd"],
                        row["win_rate"],
                    ]
                    for row in cohort["by_delay"]
                ],
            )
        )
        lines.append("")

        for delay_block in cohort["delays"]:
            delay = delay_block["delay_seconds"]
            lines.extend([f"### Delay {delay}s", ""])
            lines.extend(
                [
                    "#### Deterioration deciles",
                    "",
                ]
            )
            lines.extend(
                _table(
                    [
                        "Decile",
                        "n",
                        "Unresolved",
                        "Win rate (all resolved)",
                        "Settlement win rate",
                        "Wallet-sell win rate",
                        "Net (USD)",
                        "Mean bps",
                        "Mean logit",
                        "Conditions",
                    ],
                    [
                        [
                            row["decile"],
                            row["n"],
                            row["unresolved_n"],
                            row["win_rate"],
                            row["settlement_win_rate"],
                            row["wallet_sell_win_rate"],
                            row["total_net_usd"],
                            row["mean_deterioration_bps"],
                            row["mean_logit_change"],
                            row["distinct_conditions"],
                        ]
                        for row in delay_block["deterioration_deciles"]
                    ],
                )
            )
            lines.append("")
            lines.extend(["#### Entry price buckets", ""])
            lines.extend(
                _table(
                    ["Bucket", "n", "Unresolved", "Win rate", "Net (USD)"],
                    [
                        [row["bucket"], *_summary_cells(row)]
                        for row in delay_block["entry_price_buckets"]["buckets"]
                    ],
                )
            )
            lines.append("")
            lines.extend(["#### Wallet history buckets", ""])
            lines.extend(
                _table(
                    ["Bucket", "n", "Unresolved", "Win rate", "Net (USD)"],
                    [
                        [row["bucket"], *_summary_cells(row)]
                        for row in delay_block["wallet_history_buckets"]
                    ],
                )
            )
            lines.append("")
            lines.extend(["#### League table", ""])
            lines.extend(
                _table(
                    ["League", "n", "Unresolved", "Win rate", "Net (USD)"],
                    [
                        [row["league"], *_summary_cells(row)]
                        for row in delay_block["by_league"]
                    ],
                )
            )
            lines.append("")

    lines.extend(
        [
            "## Diagnostics",
            "",
            f"- Trades written: {artifact['diagnostics']['rows_written']}",
            f"- Join mismatches: {artifact['diagnostics']['join_mismatches_total']}",
            f"- Fees: {artifact['diagnostics']['fees']}",
            f"- Scheduled end: {artifact['diagnostics']['time_to_scheduled_end']}",
            "",
        ]
    )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


def _memberships(path: Path) -> dict[str, list[str]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    memberships = payload.get("memberships", {}).get("consistency_primary")
    if not isinstance(memberships, dict):
        _fail(f"membership artifact has no memberships.consistency_primary: {path}")
    return {
        str(month): [str(wallet) for wallet in wallets]
        for month, wallets in memberships.items()
    }


def _selected_delays(
    spec: Mapping[str, Any], requested: Sequence[int] | None
) -> list[int]:
    allowed = [int(value) for value in spec["delays_seconds"]]
    if not requested:
        return allowed
    selected = sorted({int(value) for value in requested})
    unknown = [value for value in selected if value not in allowed]
    if unknown:
        _fail(f"delay(s) {unknown} are not in the frozen ladder {allowed}")
    return selected


def _selected_cohorts(requested: Sequence[str] | None) -> list[str]:
    if not requested:
        return ["A", "B"]
    return [cohort for cohort in ("A", "B") if cohort in set(requested)]


def run(args: argparse.Namespace) -> int:
    spec, digest = load_registration(args.registration)
    delays = _selected_delays(spec, args.delay)
    cohort_ids = _selected_cohorts(args.cohort)

    memberships = _memberships(args.membership)
    wallets = sorted(
        {wallet for group in memberships.values() for wallet in group}
        | set(model.COHORT_B_WALLETS)
    )
    buys, sells, _conditions, unusable_buys, unusable_sells = BASE.load_events(
        event_frame=args.event_frame, wallets=wallets
    )
    cohorts, data_counts = build_cohorts(
        buys=buys, sells=sells, memberships=memberships
    )
    history = build_history_context(
        buys=buys,
        sells=sells,
        wallets=wallets,
        tape_path=args.tape,
        spec=spec,
    )

    cohort_blocks: dict[str, Any] = {}
    all_rows: list[dict[str, Any]] = []
    total_mismatches = 0
    for cohort_id in cohort_ids:
        cohort = cohorts[cohort_id]
        delay_blocks: list[dict[str, Any]] = []
        rows_by_delay: list[tuple[int, Sequence[Mapping[str, Any]]]] = []
        for delay in delays:
            rows, counters, mismatches = run_delay(
                cohort,
                delay,
                spec=spec,
                history=history,
                unusable_buys=unusable_buys,
                unusable_sells=unusable_sells,
            )
            all_rows.extend(rows)
            rows_by_delay.append((delay, rows))
            total_mismatches += int(mismatches)
            delay_blocks.append(
                _delay_block(
                    delay=delay,
                    rows=rows,
                    counters=counters,
                    unusable_buys=unusable_buys,
                    unusable_sells=unusable_sells,
                    join_mismatches=mismatches,
                    spec=spec,
                )
            )
            print(
                f"  {cohort_id} {delay}s: {len(rows)} filled, "
                f"{mismatches} join mismatch(es)",
                file=sys.stderr,
                flush=True,
            )
        cohort_blocks[cohort_id] = {
            "id": cohort_id,
            "label": cohort.label,
            "hindsight": bool(cohort.hindsight),
            "signals_total": int(cohort.signals.height),
            "by_month": cohort.by_month(),
            "delays": delay_blocks,
            "by_delay": by_delay_table(rows_by_delay),
        }

    generated_from = {
        "code_version": config.code_version(),
        "factor_data_version": factor_data_version(),
        "tape_path": _display_path(args.tape),
        "event_frame_path": _display_path(args.event_frame),
        "membership_path": _display_path(args.membership),
        "settlement_path": _display_path(DEFAULT_SETTLEMENT),
        "registration_path": _display_path(args.registration),
        "registration_sha256": digest,
    }
    diagnostics = {
        **data_counts,
        "history_buys": history.history_buys,
        "wallets": len(wallets),
        "rows_written": len(all_rows),
        "join_mismatches_total": int(total_mismatches),
        "fees": "not available: the tape has no fee column; net excludes fees",
        "time_to_scheduled_end": (
            "not available: no scheduled match-end source; "
            "time_to_scheduled_end_s stays null"
        ),
        "warnings": [
            "fees_usd stays null: the tape has no fee column",
            "time_to_scheduled_end_s stays null: no scheduled match-end source",
            "unresolved positions are counted and excluded from net, never zeroed",
            "Cohort B is a hindsight set, not a tradeable selector",
            "wallet history uses only outcomes resolved by the signal time",
            "join mismatches fail closed; a mismatched fill is not guessed",
        ],
    }
    method_notes = [
        "Descriptive historical simulation only; no profitability is claimed.",
        "Entry price is the Conservative profile fill (actual paid), compared with "
        "the wallet's signal price.",
        "Wallet history is expanding-window and point-in-time: "
        "resolved_ts <= signal_ts, no fixed lookback; holding uses the first "
        "strictly later sell printed by the lot's resolved_ts and is null "
        "otherwise.",
        "A SELL print is a negative cash flow in the tape, so sell shares are "
        "abs(cost_usd) / exec_price and an exit is never dropped for its sign.",
        "Trailing 60-minute token volume uses signal_ts-3600 <= t < signal_ts.",
        "Fees are unavailable; net is gross minus slippage and excludes fees.",
        "Scheduled match end is unavailable; time_to_scheduled_end_s is null.",
        "The current trade's observed end/resolution is never a feature; past lots "
        "are gated only by resolved_ts <= signal_ts.",
        "Unresolved positions keep a deterioration decile and contribute to counts "
        "and feature means, but are excluded from PnL and win rate, never zeroed. "
        "Win rates are reported overall and per resolved exit kind.",
        "exit_mix groups by primary exit kind; exit_legs decomposes raw gross "
        "wallet-sell and settlement legs before profile slippage.",
        "Cohort B is a hindsight set, not a tradeable selector.",
        "Deciles are per delay over finite logit change, ties by row index.",
        "League labels come from the tape: the `league` column when present, "
        "otherwise the leading `match_key` segment.",
        "The engine aggregate trade rows do not retain fill_entry; the actual paid "
        "entry is reconstructed with the same model.profiled_price formula.",
    ]
    artifact = _clean(
        assemble_artifact(
            generated_from=generated_from,
            settings=build_settings(spec, delays=delays),
            cohorts=cohort_blocks,
            diagnostics=diagnostics,
            method_notes=method_notes,
        )
    )
    sorted_rows = sort_trade_rows(all_rows)
    _atomic_write_json(args.output, artifact)
    _atomic_write_parquet(args.trades, trade_rows_frame(sorted_rows))
    _atomic_write_text(args.note, render_note(artifact))
    print(
        "copy_trade_entry_attribution: "
        f"artifact={args.output} trades={args.trades} note={args.note}"
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--cohort",
        action="append",
        choices=("A", "B"),
        default=None,
        help="cohort to run (repeatable; default: both)",
    )
    parser.add_argument(
        "--delay",
        action="append",
        type=int,
        default=None,
        help="delay in seconds (repeatable; default: frozen ladder)",
    )
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--trades", type=Path, default=DEFAULT_TRADES)
    parser.add_argument("--note", type=Path, default=DEFAULT_NOTE)
    parser.add_argument("--note-only", action="store_true")
    parser.add_argument("--registration", type=Path, default=DEFAULT_REGISTRATION)
    parser.add_argument("--event-frame", type=Path, default=DEFAULT_EVENT_FRAME)
    parser.add_argument("--membership", type=Path, default=DEFAULT_MEMBERSHIP)
    parser.add_argument("--tape", type=Path, default=DEFAULT_TAPE)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        spec, digest = load_registration(args.registration)
        if args.note_only:
            artifact = json.loads(args.output.read_text(encoding="utf-8"))
            if artifact.get("schema") != ARTIFACT_SCHEMA:
                _fail(
                    f"artifact schema is {artifact.get('schema')!r}, "
                    f"expected {ARTIFACT_SCHEMA!r}"
                )
            generated = artifact.get("generated_from") or {}
            if generated.get("registration_sha256") != digest:
                _fail(
                    "artifact registration hash mismatch: "
                    f"{generated.get('registration_sha256')!r} != {digest!r}"
                )
            _atomic_write_text(args.note, render_note(artifact))
            print(f"copy_trade_entry_attribution: note={args.note}")
            return 0
        return run(args)
    except (ValueError, KeyError, OSError, pl.exceptions.PolarsError) as error:
        print(f"copy_trade_entry_attribution: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
