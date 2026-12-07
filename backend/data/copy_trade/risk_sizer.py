"""Two-stage copy-trade risk sizer.

Stage 1 is a wallet-calibrated fractional Kelly bet: the wallet's prior win
rate in the same price bucket is smoothed toward the pooled bucket rate, and
the pooled rate toward the market price. Stage 2 is a risk overlay that scales
the bet by prior-median volatility, liquidity and time-to-resolution.

Everything is point-in-time: history uses closed trades with ``exit_ts``
strictly before the signal, and overlay medians use strictly prior decision
months. No return is forecast and no outcome enters the current decision.
"""

from __future__ import annotations

import bisect
import math
import statistics
from collections.abc import Mapping, Sequence
from typing import Any

__all__ = [
    "PRICE_EDGES",
    "final_fractions",
    "kelly_fractions",
    "price_bucket",
    "risk_overlay",
    "vol_only_fractions",
    "wallet_q",
]

PRICE_EDGES: tuple[tuple[float, float], ...] = (
    (0.0, 0.1),
    (0.1, 0.25),
    (0.25, 0.5),
    (0.5, 0.75),
    (0.75, 0.9),
    (0.9, 1.0),
)


class RiskSizerError(ValueError):
    """A row or rule broke the frozen shape."""


def price_bucket(price: float) -> int:
    """Index of the half-open bucket; the last bucket is closed on the right."""

    value = float(price)
    for index, (low, high) in enumerate(PRICE_EDGES[:-1]):
        if low <= value < high:
            return index
    if PRICE_EDGES[-1][0] <= value <= PRICE_EDGES[-1][1]:
        return len(PRICE_EDGES) - 1
    raise RiskSizerError(f"price outside [0, 1]: {price!r}")


def _key(row: Mapping[str, Any]) -> tuple[str, int, int]:
    return (str(row["wallet"]), int(row["token_id"]), int(row["signal_ts"]))


def _closed(row: Mapping[str, Any]) -> bool:
    return (
        row.get("net_pnl_excl_fees_usd") is not None
        and row.get("exit_ts") is not None
        and str(row.get("exit_kind")) != "unresolved"
    )


def _win(row: Mapping[str, Any]) -> bool:
    return float(row["net_pnl_excl_fees_usd"]) > 0.0


class _History:
    """Sorted exit times and prefix win counts for one bucket."""

    def __init__(self) -> None:
        self.entries: list[tuple[int, bool]] = []
        self.times: list[int] = []
        self.prefix: list[int] = []

    def add(self, exit_ts: int, win: bool) -> None:
        self.entries.append((int(exit_ts), bool(win)))

    def finish(self) -> None:
        self.entries.sort(key=lambda item: item[0])
        self.times = [entry[0] for entry in self.entries]
        wins = 0
        prefix: list[int] = []
        for _ts, win in self.entries:
            wins += 1 if win else 0
            prefix.append(wins)
        self.prefix = prefix

    def counts(self, before_ts: int) -> tuple[int, int]:
        index = bisect.bisect_left(self.times, int(before_ts))
        wins = self.prefix[index - 1] if index > 0 else 0
        return index, wins


def wallet_q(
    rows: Sequence[Mapping[str, Any]],
    *,
    k: float = 20.0,
    alpha: float = 10.0,
) -> dict[tuple[str, int, int], dict[str, Any]]:
    """Point-in-time smoothed win probability per signal row.

    Rows must be one delay only, so a signal is not counted several times.
    """

    wallet_bucket: dict[tuple[str, int], _History] = {}
    pooled_bucket: dict[int, _History] = {}
    for row in rows:
        if not _closed(row):
            continue
        bucket = price_bucket(float(row["signal_price"]))
        exit_ts = int(row["exit_ts"])
        win = _win(row)
        wallet_bucket.setdefault((str(row["wallet"]), bucket), _History()).add(
            exit_ts, win
        )
        pooled_bucket.setdefault(bucket, _History()).add(exit_ts, win)
    for history in wallet_bucket.values():
        history.finish()
    for history in pooled_bucket.values():
        history.finish()

    out: dict[tuple[str, int, int], dict[str, Any]] = {}
    for row in rows:
        price = float(row["signal_price"])
        bucket = price_bucket(price)
        signal_ts = int(row["signal_ts"])
        wallet = str(row["wallet"])
        pooled = pooled_bucket.get(bucket)
        wallet_hist = wallet_bucket.get((wallet, bucket))
        pooled_n, pooled_wins = pooled.counts(signal_ts) if pooled else (0, 0)
        pooled_rate = (
            (pooled_wins + float(alpha) * price) / (pooled_n + float(alpha))
            if pooled_n > 0
            else price
        )
        n, wins = wallet_hist.counts(signal_ts) if wallet_hist else (0, 0)
        q = (
            (wins + float(k) * pooled_rate) / (n + float(k))
            if n > 0
            else pooled_rate
        )
        q = min(max(q, 0.0), 1.0)
        out[_key(row)] = {
            "q": q,
            "n": int(n),
            "wins": int(wins),
            "pooled_n": int(pooled_n),
            "pooled_rate": pooled_rate,
        }
    return out


def kelly_fractions(
    rows: Sequence[Mapping[str, Any]],
    q_by_key: Mapping[tuple[str, int, int], Mapping[str, Any]],
    *,
    fractional: float,
) -> dict[tuple[str, int, int], float]:
    """Fractional Kelly per row; ``0`` when the estimated edge is non-positive."""

    fractions: dict[tuple[str, int, int], float] = {}
    for row in rows:
        key = _key(row)
        estimate = q_by_key.get(key)
        if estimate is None:
            raise RiskSizerError(f"no q for {key}")
        price = float(row["signal_price"])
        q = float(estimate["q"])
        if q <= price or price >= 1.0:
            fractions[key] = 0.0
            continue
        full = (q - price) / (1.0 - price)
        fractions[key] = float(fractional) * full
    return fractions


def _median(values: Sequence[float]) -> float | None:
    return statistics.median(values) if values else None


def risk_overlay(
    rows: Sequence[Mapping[str, Any]],
    sigma_price_by_key: Mapping[tuple[str, int, int], float],
    *,
    horizon_minutes: float = 60.0,
    min_prior_months: int = 1,
) -> tuple[dict[tuple[str, int, int], float], dict[str, Any]]:
    """Volatility × liquidity overlay per signal row, fixed horizon."""

    months = sorted({str(row["decision_month"]) for row in rows})
    by_month: dict[str, list[Mapping[str, Any]]] = {}
    for row in rows:
        by_month.setdefault(str(row["decision_month"]), []).append(row)

    out: dict[tuple[str, int, int], float] = {}
    missing_sigma = 0
    horizon = max(float(horizon_minutes), 1.0)
    for month in months:
        prior_months = [name for name in months if name < month]
        if len(prior_months) < int(min_prior_months):
            for row in by_month[month]:
                out[_key(row)] = 1.0
            continue
        prior_rows = [row for name in prior_months for row in by_month[name]]
        prior_moves: list[float] = []
        prior_volumes: list[float] = []
        for row in prior_rows:
            sigma = sigma_price_by_key.get(_key(row))
            if sigma is not None and float(sigma) > 0.0:
                prior_moves.append(float(sigma) * math.sqrt(horizon))
            volume = row.get("token_volume_60m_usd")
            if volume is not None:
                prior_volumes.append(max(float(volume), 0.0))
        median_move = _median(prior_moves)
        median_volume = _median(prior_volumes)
        for row in by_month[month]:
            key = _key(row)
            sigma = sigma_price_by_key.get(key)
            if sigma is None or float(sigma) <= 0.0:
                missing_sigma += 1
                out[key] = 1.0
                continue
            move = float(sigma) * math.sqrt(horizon)
            if median_move is None or median_move <= 0.0 or move <= 0.0:
                out[key] = 1.0
                continue
            vol = min(max(median_move / move, 0.25), 2.0)
            volume = row.get("token_volume_60m_usd")
            if median_volume is None or median_volume <= 0.0 or volume is None:
                liquidity = 1.0
            else:
                ratio = max(float(volume), 0.0) / median_volume
                liquidity = 0.5 + 0.5 * min(1.0, ratio)
            out[key] = vol * liquidity
    return out, {
        "missing_sigma": missing_sigma,
        "months": len(months),
        "horizon_minutes": horizon,
    }


def final_fractions(
    stage1: Mapping[tuple[str, int, int], float],
    overlay: Mapping[tuple[str, int, int], float],
    *,
    cap: float = 0.05,
) -> dict[tuple[str, int, int], float]:
    out: dict[tuple[str, int, int], float] = {}
    for key, base in stage1.items():
        if base <= 0.0:
            out[key] = 0.0
            continue
        out[key] = min(max(float(base) * float(overlay.get(key, 1.0)), 0.0), float(cap))
    return out


def vol_only_fractions(
    rows: Sequence[Mapping[str, Any]],
    sigma_price_by_key: Mapping[tuple[str, int, int], float],
    *,
    base_fraction: float,
    min_fraction: float,
    max_fraction: float,
    min_prior_months: int = 1,
) -> dict[tuple[str, int, int], float]:
    """Simple control: base times prior-median price sigma over current sigma."""

    months = sorted({str(row["decision_month"]) for row in rows})
    by_month: dict[str, list[Mapping[str, Any]]] = {}
    for row in rows:
        by_month.setdefault(str(row["decision_month"]), []).append(row)
    out: dict[tuple[str, int, int], float] = {}
    for month in months:
        prior_months = [name for name in months if name < month]
        if len(prior_months) < int(min_prior_months):
            for row in by_month[month]:
                out[_key(row)] = float(base_fraction)
            continue
        priors = [
            float(sigma_price_by_key[_key(row)])
            for name in prior_months
            for row in by_month[name]
            if _key(row) in sigma_price_by_key
        ]
        median = _median(priors)
        for row in by_month[month]:
            sigma = sigma_price_by_key.get(_key(row))
            if median is None or median <= 0.0 or sigma is None or sigma <= 0.0:
                value = float(base_fraction)
            else:
                value = float(base_fraction) * median / float(sigma)
            out[_key(row)] = min(max(value, float(min_fraction)), float(max_fraction))
    return out
