"""Portfolio reporting metrics for copy-trade runs.

Pure functions only: no I/O, no clock, no randomness.  The runner feeds these
functions the resolved trade records of a copy-trade run and gets the realised
equity, drawdown, utilisation, concurrency and daily-return series described by
``docs/copy_trade_portfolio_preregistration_2026-12-06.json``.

Conventions frozen there and repeated here:

* Only **closed** trades move equity.  Equity at ``t`` is
  ``base_usd + sum(realized_net_usd for exits with exit_ts <= t)``; open
  positions are never marked.
* An unresolved exit books zero net but still closes its position at
  ``exit_ts``.
* Events at the same timestamp are applied exits first, then entries; ties are
  broken by ``(wallet, token_id)`` so the output is deterministic.
* A date without an exit produces no daily row; nothing is interpolated.
* Fees are not available on the tape, so no fee is invented here either.

Utilisation is sampled at every event tick (every distinct entry or exit
timestamp), not only at exits: ``sum(entry_cost_usd of open positions) /
equity_t``.  Equity is flat across an entry tick (it is still the base plus the
cumulative realised net of exits at or before that timestamp) and the open cost
is the state after all events at the tick.  The time-weighted mean drops any
interval whose equity is ``<= 0`` from both numerator and denominator, because
the ratio is undefined there; the number of dropped intervals is reported as
``intervals_skipped_nonpositive_equity``.

Every function accepts an in-memory sequence of trade mappings with at least
:data:`REQUIRED_TRADE_KEYS`.  A missing key, a non-finite net/cost or a
non-integral timestamp raises ``ValueError`` rather than silently emitting a
plausible number.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any, Final

REQUIRED_TRADE_KEYS: Final[tuple[str, ...]] = (
    "trade_index",
    "entry_ts",
    "exit_ts",
    "entry_cost_usd",
    "realized_net_usd",
    "exit_kind",
    "wallet",
    "token_id",
)

UNRESOLVED: Final[str] = "unresolved"

__all__ = [
    "REQUIRED_TRADE_KEYS",
    "build_report",
    "concurrency_series",
    "daily_returns",
    "drawdown_series",
    "equity_curve",
    "summarise_portfolio",
    "utilisation_series",
]


def _as_int(value: Any, *, field: str, position: int) -> int:
    """Accept an integer or an integral float, never a truncation.

    A float timestamp such as ``1767225600.5`` would silently lose its
    fractional second and move an event; an integral float or an ``int`` is
    exact.  Strings, bools and non-integral floats are rejected.
    """

    if isinstance(value, bool):
        raise ValueError(
            f"trade[{position}] {field} must be an integer nanosecond/seconds "
            f"timestamp, got {value!r}"
        )
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        if not math.isfinite(value) or not value.is_integer():
            raise ValueError(
                f"trade[{position}] {field} must be an integer or an integral "
                f"float, got {value!r}"
            )
        return int(value)
    raise ValueError(
        f"trade[{position}] {field} must be an integer or an integral float, "
        f"got {type(value).__name__} {value!r}"
    )


def _validated(trades: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Return canonical trade dicts, validating the frozen input contract."""

    rows: list[dict[str, Any]] = []
    for position, trade in enumerate(trades):
        if not isinstance(trade, Mapping):
            raise ValueError(f"trade[{position}] must be a mapping, got {type(trade).__name__}")
        for key in REQUIRED_TRADE_KEYS:
            if key not in trade:
                raise ValueError(f"trade[{position}] is missing required key {key!r}")
        net = float(trade["realized_net_usd"])
        cost = float(trade["entry_cost_usd"])
        if not math.isfinite(net):
            raise ValueError(
                f"trade[{position}] realized_net_usd must be finite, got {trade['realized_net_usd']!r}"
            )
        if not math.isfinite(cost):
            raise ValueError(
                f"trade[{position}] entry_cost_usd must be finite, got {trade['entry_cost_usd']!r}"
            )
        rows.append(
            {
                "_pos": position,
                "trade_index": trade["trade_index"],
                "entry_ts": _as_int(trade["entry_ts"], field="entry_ts", position=position),
                "exit_ts": _as_int(trade["exit_ts"], field="exit_ts", position=position),
                "entry_cost_usd": cost,
                "realized_net_usd": net,
                "exit_kind": str(trade["exit_kind"]),
                "wallet": str(trade["wallet"]),
                "token_id": str(trade["token_id"]),
            }
        )
    return rows


def _events_by_ts(rows: Sequence[Mapping[str, Any]]) -> dict[int, dict[str, list[dict[str, Any]]]]:
    """Bucket entries and exits by timestamp."""

    events: dict[int, dict[str, list[dict[str, Any]]]] = {}
    for row in rows:
        events.setdefault(int(row["entry_ts"]), {"entries": [], "exits": []})["entries"].append(row)
        events.setdefault(int(row["exit_ts"]), {"entries": [], "exits": []})["exits"].append(row)
    for bucket in events.values():
        bucket["entries"].sort(key=lambda r: (r["wallet"], r["token_id"], r["_pos"]))
        bucket["exits"].sort(key=lambda r: (r["wallet"], r["token_id"], r["_pos"]))
    return events


def _exit_order(row: Mapping[str, Any]) -> tuple[str, str, int]:
    return (str(row["wallet"]), str(row["token_id"]), int(row["_pos"]))


def _walk_ticks(
    rows: Sequence[Mapping[str, Any]],
) -> list[tuple[int, list[dict[str, Any]], float, int]]:
    """The single open/closed walk behind every event-tick series.

    Returns ``(ts, exits, open_cost_usd, open_positions)`` per distinct event
    timestamp, ascending.  Exits are applied before entries, so a position
    closed at ``ts`` is not open after it, and a trade whose exit already fired
    never opens.  The state is the one after all events at ``ts``.
    """

    events = _events_by_ts(rows)
    open_cost: dict[int, float] = {}
    closed: set[int] = set()
    ticks: list[tuple[int, list[dict[str, Any]], float, int]] = []
    for ts in sorted(events):
        bucket = events[ts]
        # An unresolved exit still closes with zero booked net.
        for row in bucket["exits"]:
            pos = int(row["_pos"])
            if pos in open_cost:
                del open_cost[pos]
            else:
                closed.add(pos)
        for row in bucket["entries"]:
            pos = int(row["_pos"])
            if pos in closed:
                continue
            open_cost[pos] = float(row["entry_cost_usd"])
        ticks.append((ts, bucket["exits"], math.fsum(open_cost.values()), len(open_cost)))
    return ticks


def _equity_from_ticks(
    ticks: Sequence[tuple[int, list[dict[str, Any]], float, int]], base_usd: float
) -> list[dict[str, Any]]:
    cumulative = 0.0
    curve: list[dict[str, Any]] = []
    for ts, exits, open_cost_usd, open_positions in ticks:
        cumulative += sum(float(row["realized_net_usd"]) for row in exits)
        for row in exits:
            curve.append(
                {
                    "ts": ts,
                    "equity_usd": base_usd + cumulative,
                    "realized_net_usd": float(row["realized_net_usd"]),
                    "cumulative_net_usd": cumulative,
                    "open_cost_usd": open_cost_usd,
                    "open_positions": open_positions,
                }
            )
    return curve


def _concurrency_from_ticks(
    ticks: Sequence[tuple[int, list[dict[str, Any]], float, int]],
) -> list[dict[str, Any]]:
    return [
        {"ts": ts, "open_positions": open_positions, "open_cost_usd": open_cost_usd}
        for ts, _exits, open_cost_usd, open_positions in ticks
    ]


def _equity_curve(rows: Sequence[Mapping[str, Any]], base_usd: float) -> list[dict[str, Any]]:
    """Build the exit-point equity curve from validated rows."""

    return _equity_from_ticks(_walk_ticks(rows), base_usd)


def _base_from_curve(curve: Sequence[Mapping[str, Any]]) -> float:
    first = curve[0]
    return float(first["equity_usd"]) - float(first["cumulative_net_usd"])


def equity_curve(
    trades: Sequence[Mapping[str, Any]], *, base_usd: float = 100_000.0
) -> list[dict[str, Any]]:
    """One row per exit event, ascending by ``(exit_ts, wallet, token_id)``.

    ``equity_usd`` and ``cumulative_net_usd`` include every exit stamped at the
    same ``ts``; ``open_cost_usd``/``open_positions`` are the state after all
    events at ``ts`` (exits then entries).
    """

    return _equity_curve(_validated(trades), float(base_usd))


def drawdown_series(curve: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Drawdown against the running peak, whose first value is the base equity."""

    if not curve:
        return []
    base = _base_from_curve(curve)
    peak = base
    out: list[dict[str, Any]] = []
    for point in curve:
        equity = float(point["equity_usd"])
        peak = max(peak, equity)
        drawdown = peak - equity
        out.append(
            {
                "ts": int(point["ts"]),
                "equity_usd": equity,
                "peak_equity_usd": peak,
                "drawdown_usd": drawdown,
                "drawdown_pct_base": (drawdown / base * 100.0) if base > 0.0 else None,
                "drawdown_pct_peak": (drawdown / peak * 100.0) if peak > 0.0 else None,
            }
        )
    return out


def _utilisation_from(
    rows: Sequence[Mapping[str, Any]],
    concurrency: Sequence[Mapping[str, Any]],
    base_usd: float,
) -> list[dict[str, Any]]:
    """Utilisation rows from already-validated rows and their concurrency series.

    The single implementation behind :func:`utilisation_series`; callers that
    already hold the concurrency series (the report builder) pass it in rather
    than walk the events a second time.
    """

    exit_events = sorted(
        (int(row["exit_ts"]), float(row["realized_net_usd"])) for row in rows
    )
    out: list[dict[str, Any]] = []
    cumulative = 0.0
    pointer = 0
    for point in concurrency:
        ts = int(point["ts"])
        while pointer < len(exit_events) and exit_events[pointer][0] <= ts:
            cumulative += exit_events[pointer][1]
            pointer += 1
        equity = float(base_usd) + cumulative
        open_cost = float(point["open_cost_usd"])
        out.append(
            {
                "ts": ts,
                "equity_usd": equity,
                "open_cost_usd": open_cost,
                "utilization": (open_cost / equity) if equity > 0.0 else None,
            }
        )
    return out


def utilisation_series(
    trades: Sequence[Mapping[str, Any]], *, base_usd: float
) -> list[dict[str, Any]]:
    """Open cost as a fraction of realised equity at every event tick.

    Ticks are every distinct entry and exit timestamp, matching
    :func:`concurrency_series`; equity is the base capital plus the cumulative
    realised net of exits at or before the tick, so it is flat across entry-only
    ticks.  An interval whose equity is non-positive yields ``None`` rather than
    a fabricated ratio.
    """

    rows = _validated(trades)
    return _utilisation_from(rows, _concurrency(rows), base_usd)


def _concurrency(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return _concurrency_from_ticks(_walk_ticks(rows))


def concurrency_series(trades: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Open position count and cost after all events at each timestamp."""

    return _concurrency(_validated(trades))


def daily_returns(curve: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """UTC-calendar-date returns; dates without an exit are omitted."""

    if not curve:
        return []
    out: list[dict[str, Any]] = []
    start_equity = _base_from_curve(curve)
    current_date: str | None = None
    end_equity = start_equity
    n_exits = 0
    for point in curve:
        date = datetime.fromtimestamp(int(point["ts"]), tz=timezone.utc).date().isoformat()
        if date != current_date:
            if current_date is not None:
                out.append(_daily_row(current_date, start_equity, end_equity, n_exits))
                start_equity = end_equity
            current_date = date
            end_equity = float(point["equity_usd"])
            n_exits = 1
        else:
            end_equity = float(point["equity_usd"])
            n_exits += 1
    if current_date is not None:
        out.append(_daily_row(current_date, start_equity, end_equity, n_exits))
    return out


def _daily_row(date: str, start: float, end: float, n_exits: int) -> dict[str, Any]:
    net_pnl = end - start
    return {
        "date": date,
        "start_equity_usd": start,
        "end_equity_usd": end,
        "net_pnl_usd": net_pnl,
        "return_pct": (net_pnl / start * 100.0) if start > 0.0 else None,
        "n_exits": n_exits,
    }


def _mean_utilization(
    rows: Sequence[Mapping[str, Any]], concurrency: Sequence[Mapping[str, Any]], base_usd: float
) -> tuple[float | None, int]:
    """Duration-weighted mean utilisation over the concurrency event ticks.

    Returns the mean and the number of intervals dropped because equity was
    ``<= 0`` (the ratio is undefined there).  Zero-length intervals are skipped
    without being counted: they carry no duration, not a non-positive equity.
    """

    if len(concurrency) < 2:
        return None, 0
    exits = sorted(
        (int(row["exit_ts"]), float(row["realized_net_usd"]))
        for row in rows
    )
    weighted = 0.0
    total_duration = 0
    cumulative = 0.0
    pointer = 0
    skipped_nonpositive_equity = 0
    for i in range(len(concurrency) - 1):
        ts = int(concurrency[i]["ts"])
        while pointer < len(exits) and exits[pointer][0] <= ts:
            cumulative += exits[pointer][1]
            pointer += 1
        equity = base_usd + cumulative
        if equity <= 0.0:
            skipped_nonpositive_equity += 1
            continue
        duration = int(concurrency[i + 1]["ts"]) - ts
        if duration <= 0:
            continue
        utilization = float(concurrency[i]["open_cost_usd"]) / equity
        weighted += utilization * duration
        total_duration += duration
    if total_duration == 0:
        return None, skipped_nonpositive_equity
    return weighted / total_duration, skipped_nonpositive_equity


def _summary_from(
    rows: Sequence[Mapping[str, Any]],
    base_usd: float,
    *,
    concurrency: Sequence[Mapping[str, Any]],
    drawdown: Sequence[Mapping[str, Any]],
    utilisation: Sequence[Mapping[str, Any]],
    daily: Sequence[Mapping[str, Any]],
    twmu: float | None,
    skipped_nonpositive_equity: int,
) -> dict[str, Any]:
    """Headline metrics from already-computed series (no recomputation)."""

    total_net = math.fsum(float(row["realized_net_usd"]) for row in rows)
    max_drawdown_usd = max((row["drawdown_usd"] for row in drawdown), default=None)
    pct_base_values = [
        row["drawdown_pct_base"] for row in drawdown if row["drawdown_pct_base"] is not None
    ]
    pct_peak_values = [
        row["drawdown_pct_peak"] for row in drawdown if row["drawdown_pct_peak"] is not None
    ]
    utilization_values = [
        row["utilization"] for row in utilisation if row["utilization"] is not None
    ]
    peak_positions = max((row["open_positions"] for row in concurrency), default=0)

    return {
        "base_usd": base_usd,
        "n_trades": len(rows),
        "n_unresolved": sum(1 for row in rows if row["exit_kind"] == UNRESOLVED),
        "final_equity_usd": base_usd + total_net,
        "total_return_pct": (total_net / base_usd * 100.0) if base_usd > 0.0 else None,
        "max_drawdown_usd": max_drawdown_usd,
        "max_drawdown_pct_base": max(pct_base_values, default=None),
        "max_drawdown_pct_peak": max(pct_peak_values, default=None),
        "peak_open_positions": peak_positions,
        "peak_utilization": max(utilization_values, default=None),
        "time_weighted_mean_utilization": twmu,
        "intervals_skipped_nonpositive_equity": skipped_nonpositive_equity,
        "n_daily_rows": len(daily),
    }


def _summary(rows: Sequence[Mapping[str, Any]], base_usd: float) -> dict[str, Any]:
    ticks = _walk_ticks(rows)
    curve = _equity_from_ticks(ticks, base_usd)
    concurrency = _concurrency_from_ticks(ticks)
    twmu, skipped_nonpositive_equity = _mean_utilization(rows, concurrency, base_usd)
    return _summary_from(
        rows,
        base_usd,
        concurrency=concurrency,
        drawdown=drawdown_series(curve),
        utilisation=_utilisation_from(rows, concurrency, base_usd),
        daily=daily_returns(curve),
        twmu=twmu,
        skipped_nonpositive_equity=skipped_nonpositive_equity,
    )


def summarise_portfolio(
    trades: Sequence[Mapping[str, Any]], *, base_usd: float = 100_000.0
) -> dict[str, Any]:
    """Headline portfolio metrics for a resolved copy-trade run."""

    return _summary(_validated(trades), float(base_usd))


def build_report(
    trades: Sequence[Mapping[str, Any]], *, base_usd: float = 100_000.0
) -> dict[str, Any]:
    """Summary plus every series, each computed exactly once."""

    base = float(base_usd)
    rows = _validated(trades)
    ticks = _walk_ticks(rows)
    curve = _equity_from_ticks(ticks, base)
    concurrency = _concurrency_from_ticks(ticks)
    drawdown = drawdown_series(curve)
    utilisation = _utilisation_from(rows, concurrency, base)
    daily = daily_returns(curve)
    twmu, skipped_nonpositive_equity = _mean_utilization(rows, concurrency, base)
    return {
        "summary": _summary_from(
            rows,
            base,
            concurrency=concurrency,
            drawdown=drawdown,
            utilisation=utilisation,
            daily=daily,
            twmu=twmu,
            skipped_nonpositive_equity=skipped_nonpositive_equity,
        ),
        "equity_curve": curve,
        "drawdown": drawdown,
        "utilisation": utilisation,
        "concurrency": concurrency,
        "daily_returns": daily,
    }
