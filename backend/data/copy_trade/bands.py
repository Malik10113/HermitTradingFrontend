"""Price-band selection for the copy-trade latency study.

Pure functions only.  A band is an absolute probability window around the
copied wallet's own fill price: a candidate print is eligible only when
``abs(print_price - reference_price) <= band``.  The no-filter baseline is
``None``.

Selection is deliberately simple and auditable:

* ``rolling_1m``: month ``m`` uses the band with the highest net in month
  ``m - 1`` (at least ``min_trades`` closed trades);
* ``expanding``: month ``m`` uses the band with the highest cumulative net over
  months strictly before ``m`` (at least ``min_trades`` trades overall);
* ``full_sample``: one band with the highest total net over the whole sample,
  applied to every month.  This is an in-sample upper bound, not a selector.

Ties prefer less filtering: no band first, then the widest band.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

from backend.data.copy_trade.model import PAPER_BANKROLL_USD, PRICE_BANDS

SELECTION_MODES: tuple[str, ...] = ("rolling_1m", "expanding", "full_sample")
MIN_SELECTION_TRADES: int = 10
BAND_PREFERENCE: tuple[float | None, ...] = (
    None,
    0.10,
    0.05,
    0.02,
    0.01,
    0.005,
    0.0025,
)


def band_label(band: float | None) -> str:
    return "none" if band is None else f"{band:.4f}"


def previous_month(month: str) -> str:
    year, number = (int(part) for part in month.split("-"))
    index = year * 12 + (number - 1) - 1
    return f"{index // 12:04d}-{index % 12 + 1:02d}"


def select_bands(
    monthly_net: Mapping[str, Mapping[float | None, float]],
    monthly_trades: Mapping[str, Mapping[float | None, int]],
    *,
    mode: str,
    min_trades: int = MIN_SELECTION_TRADES,
) -> tuple[dict[str, float | None], list[dict[str, Any]]]:
    """Return ``(month -> band, selection_path)``.

    ``monthly_net[month][band]`` is the net PnL for that band/month;
    ``monthly_trades`` is the closed-trade count.  Missing entries are zero.
    """

    if mode not in SELECTION_MODES:
        raise ValueError(f"unknown selection mode: {mode!r}")
    months = sorted(monthly_net)
    if not months:
        return {}, []

    def best(history: Sequence[str]) -> tuple[float | None, float, int]:
        candidates: list[tuple[float | None, float, int]] = []
        for band in BAND_PREFERENCE:
            net = math.fsum(float(monthly_net[month].get(band, 0.0)) for month in history)
            count = sum(int(monthly_trades[month].get(band, 0)) for month in history)
            if count >= min_trades:
                candidates.append((band, net, count))
        if not candidates:
            return None, 0.0, 0
        # BAND_PREFERENCE is ordered from least to most filtering; `>` keeps
        # the first candidate on a net tie.
        chosen = candidates[0]
        for candidate in candidates[1:]:
            if candidate[1] > chosen[1]:
                chosen = candidate
        return chosen

    selection: dict[str, float | None] = {}
    path: list[dict[str, Any]] = []
    if mode == "full_sample":
        band, net, count = best(months)
        for month in months:
            selection[month] = band
            path.append(
                {
                    "month": month,
                    "band": band_label(band),
                    "selection_net_usd": round(net, 6),
                    "selection_trades": count,
                    "history": "full_sample",
                }
            )
        return selection, path

    for month in months:
        if mode == "rolling_1m":
            prior = previous_month(month)
            history = [prior] if prior in monthly_net else []
            history_label = prior
        else:
            history = [candidate for candidate in months if candidate < month]
            history_label = "expanding"
        band, net, count = best(history)
        selection[month] = band
        path.append(
            {
                "month": month,
                "band": band_label(band),
                "selection_net_usd": round(net, 6),
                "selection_trades": count,
                "history": history_label,
                "history_months": history,
            }
        )
    return selection, path


def summarise_selected(
    rows_by_month: Mapping[str, Mapping[float | None, Sequence[Mapping[str, Any]]]],
    selection: Mapping[str, float | None],
    *,
    mode: str,
    profile: str,
) -> dict[str, Any]:
    """Stitch the selected band's trades per month and summarise them."""

    from backend.data.copy_trade import model as copy_model

    selected_rows: list[Mapping[str, Any]] = []
    band_counts: dict[str, int] = {}
    for month in sorted(selection):
        band = selection[month]
        key = band_label(band)
        band_counts[key] = band_counts.get(key, 0) + 1
        for row in rows_by_month.get(month, {}).get(band, []):
            selected_rows.append(row)

    monthly = copy_model.monthly_table(selected_rows)
    net_values = [
        float(row["net_pnl_excl_fees_usd"])
        for row in selected_rows
        if row.get("net_pnl_excl_fees_usd") is not None
    ]
    gross_values = [
        float(row["gross_pnl_usd"])
        for row in selected_rows
        if row.get("gross_pnl_usd") is not None
    ]
    slip_values = [
        float(row["slippage_cost_usd"])
        for row in selected_rows
        if row.get("slippage_cost_usd") is not None
    ]
    entry_values = [
        float(row["entry_cost_usd_profiled"])
        for row in selected_rows
        if row.get("entry_cost_usd_profiled") is not None
    ]
    net = math.fsum(net_values)
    concentration = copy_model.concentration(selected_rows)
    drawdown = copy_model.drawdown(selected_rows)
    return {
        "selection_mode": mode,
        "profile": profile,
        "trades_selected": len(net_values),
        "gross_pnl_usd": round(math.fsum(gross_values), 6),
        "slippage_cost_usd": round(math.fsum(slip_values), 6),
        "net_pnl_excl_fees_usd": round(net, 6),
        "fees_usd": None,
        "net_roi_on_bankroll": round(net / PAPER_BANKROLL_USD, 6),
        "cost_bps": (
            None
            if math.fsum(entry_values) <= 0
            else round(10_000.0 * math.fsum(slip_values) / math.fsum(entry_values), 6)
        ),
        "turnover_x": round(math.fsum(entry_values) / PAPER_BANKROLL_USD, 6),
        "max_drawdown_usd": drawdown["max_drawdown_usd"],
        "max_drawdown_pct_bankroll": drawdown["max_drawdown_pct_bankroll"],
        "top_wallet_abs_share": concentration["top_wallet_abs_share"],
        "top_month_abs_share": concentration["top_month_abs_share"],
        "monthly": monthly,
        "wallet_contributions": concentration["wallet_contributions"],
        "month_contributions": concentration["month_contributions"],
        "band_counts": band_counts,
        "aggregate": copy_model.aggregate_monthly(monthly),
    }


__all__ = [
    "BAND_PREFERENCE",
    "MIN_SELECTION_TRADES",
    "PRICE_BANDS",
    "SELECTION_MODES",
    "band_label",
    "previous_month",
    "select_bands",
    "summarise_selected",
]
