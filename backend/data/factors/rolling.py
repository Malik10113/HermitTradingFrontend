"""Rolling top-``q`` cohort selector over the point-in-time wallet panel.

The walk-forward panel (:func:`backend.data.factors.walkforward.
build_wallet_month_panel`) lists every wallet at every month end together with
the *backward-looking* facts known at that month end.  This module adds a
purely descriptive membership flag: at each month end it marks the eligible
wallets whose backward-looking metric sits in the top ``q`` fraction, so a
later, forward-return step can be compared against a size-matched random
control.

Everything here is a pure function of the panel it is given:

* no module-level mutable state, no I/O, no environment reads;
* no dependency on wall-clock time, process hash randomisation or row order;
* no import from :mod:`backend.data.factors.walkforward` or
  :mod:`backend.data.factors.leaderboards` (no coupling, no import cycle).

Selection is strictly point in time.  Only the caller-supplied ``metric``
column is ranked; any forward-looking column the caller has already joined
(``forward_roi``, ``forward_clv``, ...) is ignored, because it has no effect on
the rank, the size or the resulting flag.

The fixed cohort classifier (``classify_sharp_cohorts`` / ``active_10k``) is
never touched: this module only appends new boolean columns to a copy of the
panel.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Mapping
from typing import Final

import polars as pl

DEFAULT_MIN_NOTIONAL_USD: Final[float] = 10_000.0
DEFAULT_MIN_RESOLVED_MARKETS: Final[int] = 20
DEFAULT_RANDOM_SEED: Final[int] = 20261201
ROLLING_MEMBER_COLUMN: Final[str] = "rolling_member"
RANDOM_MEMBER_COLUMN: Final[str] = "random_member"
ADAPTIVE_MEMBER_COLUMN: Final[str] = "adaptive_member"

#: Metrics the rolling selector may rank by.  Both are backward-looking and
#: present on the point-in-time panel.
_ALLOWED_METRICS: Final[frozenset[str]] = frozenset(
    {"shrunk_roi", "notional_shrunk_roi"}
)

#: Columns a membership flag may never overwrite.
_RESERVED_COLUMNS: Final[frozenset[str]] = frozenset(
    {"wallet", "month", "month_index", "month_end"}
)

_ELIGIBILITY_COLUMNS: Final[tuple[str, ...]] = (
    "active_within_31d",
    "resolved_markets_count",
    "cum_notional_usd",
)


def _require_columns(panel: pl.DataFrame, columns: tuple[str, ...]) -> None:
    """Raise ``ValueError`` naming the first required column that is absent."""
    present = set(panel.columns)
    for column in columns:
        if column not in present:
            raise ValueError(f"panel is missing required column: {column}")


def _validate_q(q: float) -> float:
    """Return ``q`` as a float, or raise for a non-real or out-of-range value."""
    if isinstance(q, bool) or not isinstance(q, (int, float)):
        raise ValueError("q must be a real number in (0, 1]")
    value = float(q)
    if not math.isfinite(value) or not 0.0 < value <= 1.0:
        raise ValueError("q must be a real number in (0, 1]")
    return value


def _validate_metric(metric: str) -> str:
    if metric not in _ALLOWED_METRICS:
        raise ValueError(f"metric must be one of {sorted(_ALLOWED_METRICS)}")
    return metric


def _validate_out_column(panel: pl.DataFrame, out_column: str) -> None:
    if not isinstance(out_column, str) or not out_column:
        raise ValueError("out_column must be a non-empty string")
    if out_column in _RESERVED_COLUMNS:
        raise ValueError(f"out_column may not be a reserved column: {out_column}")
    if out_column in panel.columns:
        raise ValueError(f"out_column already exists: {out_column}")


def _cohort_size(q: float, n: int) -> int:
    """``max(1, int(round(q * n)))`` for a non-empty pool, else ``0``."""
    if n <= 0:
        return 0
    return max(1, int(round(q * n)))


def _eligible_mask(*, min_notional_usd: float, min_resolved_markets: int) -> pl.Expr:
    return (
        pl.col("active_within_31d").fill_null(False)
        & (pl.col("resolved_markets_count") >= min_resolved_markets)
        & (pl.col("cum_notional_usd") >= min_notional_usd)
    )


def eligible_wallets(
    panel: pl.DataFrame,
    *,
    min_notional_usd: float = DEFAULT_MIN_NOTIONAL_USD,
    min_resolved_markets: int = DEFAULT_MIN_RESOLVED_MARKETS,
) -> pl.DataFrame:
    """Return only the rows the leaderboard would list at their month end.

    A row is eligible when ``active_within_31d`` is true, at least
    ``min_resolved_markets`` markets have resolved and at least
    ``min_notional_usd`` of resolved notional has traded, all as of that month
    end.  Row order and every column are preserved; nothing is added.
    """
    _require_columns(panel, ("wallet", "month_index", *_ELIGIBILITY_COLUMNS))
    return panel.filter(
        _eligible_mask(
            min_notional_usd=min_notional_usd,
            min_resolved_markets=min_resolved_markets,
        )
    )


def _select(
    panel: pl.DataFrame,
    *,
    q: float,
    metric: str,
    min_notional_usd: float,
    min_resolved_markets: int,
    out_column: str,
    rank_key,
) -> pl.DataFrame:
    """Shared selection core: eligible pool, per-month size, rank, flag."""
    _validate_q(q)
    _validate_metric(metric)
    _validate_out_column(panel, out_column)
    _require_columns(panel, ("wallet", "month_index", metric, *_ELIGIBILITY_COLUMNS))
    q_value = float(q)

    columns = ["month_index", "wallet", metric]
    if panel.height:
        pool = panel.filter(
            _eligible_mask(
                min_notional_usd=min_notional_usd,
                min_resolved_markets=min_resolved_markets,
            )
            & pl.col(metric).is_not_null()
            # A NaN metric cannot be ranked; treat it like a missing value.
            & ~pl.col(metric).is_nan()
        ).select(columns)
    else:
        pool = panel.select(columns)

    selected: set[tuple[int, str]] = set()
    grouped = (
        pool.group_by("month_index").all().sort("month_index")
        if pool.height
        else None
    )
    for group in grouped.iter_rows(named=True) if grouped is not None else ():
        month_index = int(group["month_index"])
        rows = list(zip(group["wallet"], group[metric]))
        size = _cohort_size(q_value, len(rows))
        if size == 0:
            continue
        ranked = sorted(rows, key=lambda row: rank_key(month_index, row[0], row[1]))
        for wallet, _ in ranked[:size]:
            selected.add((month_index, wallet))

    keys = list(zip(panel.get_column("month_index").to_list(), panel.get_column("wallet").to_list()))
    flags = [key in selected for key in keys]
    return panel.with_columns(pl.Series(name=out_column, values=flags, dtype=pl.Boolean))


def select_rolling_cohort(
    panel: pl.DataFrame,
    *,
    q: float,
    metric: str = "shrunk_roi",
    min_notional_usd: float = DEFAULT_MIN_NOTIONAL_USD,
    min_resolved_markets: int = DEFAULT_MIN_RESOLVED_MARKETS,
    out_column: str = ROLLING_MEMBER_COLUMN,
) -> pl.DataFrame:
    """Flag the top ``q`` fraction of each month's eligible wallets.

    At every ``month_index`` the eligible rows with a non-null ``metric`` form
    the pool of size ``n``; ``size = max(1, int(round(q * n)))`` when ``n > 0``
    and ``0`` otherwise.  The pool is ranked by ``metric`` descending and
    ``wallet`` ascending as the tie-break, and the first ``size`` wallets get
    ``out_column`` true.  Every other row (ineligible rows included) gets
    false.  The input frame is returned with that one boolean column appended,
    in the same row order.
    """
    return _select(
        panel,
        q=q,
        metric=metric,
        min_notional_usd=min_notional_usd,
        min_resolved_markets=min_resolved_markets,
        out_column=out_column,
        rank_key=lambda _month, wallet, value: (-float(value), wallet),
    )


def _validate_q_by_month(
    panel: pl.DataFrame, q_by_month: Mapping[int, float]
) -> dict[int, float]:
    """Return ``q_by_month`` as floats, or raise naming ``q_by_month``.

    Every key must be a plain ``int`` (``bool`` is rejected even though it
    subclasses ``int``) and must occur in the panel's ``month_index``; every
    value must pass :func:`_validate_q`.  A month that is absent from the
    mapping is simply never selected — no other ``q`` is substituted.
    """
    if not isinstance(q_by_month, Mapping):
        raise ValueError("q_by_month must be a mapping of month_index to q")
    months = set(panel.get_column("month_index").to_list())
    validated: dict[int, float] = {}
    for month_index, q in q_by_month.items():
        if isinstance(month_index, bool) or not isinstance(month_index, int):
            raise ValueError(
                "q_by_month keys must be integers (month_index); "
                f"got {month_index!r}"
            )
        if month_index not in months:
            raise ValueError(
                f"q_by_month key {month_index} is not present in month_index"
            )
        try:
            validated[month_index] = _validate_q(q)
        except ValueError as error:
            raise ValueError(f"q_by_month[{month_index}]: {error}") from None
    return validated


def _select_by_month(
    panel: pl.DataFrame,
    *,
    q_by_month: Mapping[int, float],
    metric: str,
    min_notional_usd: float,
    min_resolved_markets: int,
    out_column: str,
) -> pl.DataFrame:
    """Per-month ``q`` selection core, sharing the fixed-``q`` ranking."""
    _validate_metric(metric)
    _validate_out_column(panel, out_column)
    _require_columns(panel, ("wallet", "month_index", metric, *_ELIGIBILITY_COLUMNS))
    sizes = _validate_q_by_month(panel, q_by_month)

    columns = ["month_index", "wallet", metric]
    if panel.height:
        pool = panel.filter(
            _eligible_mask(
                min_notional_usd=min_notional_usd,
                min_resolved_markets=min_resolved_markets,
            )
            & pl.col(metric).is_not_null()
            # A NaN metric cannot be ranked; treat it like a missing value.
            & ~pl.col(metric).is_nan()
        ).select(columns)
    else:
        pool = panel.select(columns)

    selected: set[tuple[int, str]] = set()
    grouped = (
        pool.group_by("month_index").all().sort("month_index")
        if pool.height
        else None
    )
    for group in grouped.iter_rows(named=True) if grouped is not None else ():
        month_index = int(group["month_index"])
        if month_index not in sizes:
            # A month absent from the mapping contributes no members and never
            # borrows another month's q.
            continue
        rows = list(zip(group["wallet"], group[metric]))
        size = _cohort_size(sizes[month_index], len(rows))
        if size == 0:
            continue
        ranked = sorted(rows, key=lambda row: (-float(row[1]), row[0]))
        for wallet, _ in ranked[:size]:
            selected.add((month_index, wallet))

    keys = list(zip(panel.get_column("month_index").to_list(), panel.get_column("wallet").to_list()))
    flags = [key in selected for key in keys]
    return panel.with_columns(pl.Series(name=out_column, values=flags, dtype=pl.Boolean))


def select_rolling_cohort_by_month(
    panel: pl.DataFrame,
    *,
    q_by_month: Mapping[int, float],
    metric: str = "shrunk_roi",
    min_notional_usd: float = DEFAULT_MIN_NOTIONAL_USD,
    min_resolved_markets: int = DEFAULT_MIN_RESOLVED_MARKETS,
    out_column: str = ADAPTIVE_MEMBER_COLUMN,
) -> pl.DataFrame:
    """Flag the top ``q`` fraction of eligible wallets, with a per-month ``q``.

    At every ``month_index`` present in ``q_by_month`` the eligible rows with a
    non-null, non-NaN ``metric`` form a pool of size ``n``; the cohort is the
    first ``max(1, int(round(q * n)))`` wallets when ranked by ``metric``
    descending and ``wallet`` ascending.  A month absent from the mapping gets
    no members at all — its ``q`` is not borrowed from a neighbouring month.
    Every ineligible row, and every row of an unmapped month, is false.

    Keys of ``q_by_month`` must be plain integers (never ``bool``) that occur
    in the panel, and values must be real numbers in ``(0, 1]``; any violation
    raises ``ValueError`` naming the field.  The input frame is returned with
    one boolean column appended, in the same row order, unmodified.
    """
    return _select_by_month(
        panel,
        q_by_month=q_by_month,
        metric=metric,
        min_notional_usd=min_notional_usd,
        min_resolved_markets=min_resolved_markets,
        out_column=out_column,
    )


def _hash_rank(seed: int, month_index: int, wallet: str) -> bytes:
    """The deterministic rank byte-string from ``(seed, month, wallet)``."""
    return hashlib.blake2b(
        f"{seed}:{month_index}:{wallet}".encode("utf-8"),
        digest_size=8,
    ).digest()


def select_random_cohort(
    panel: pl.DataFrame,
    *,
    q: float,
    metric: str = "shrunk_roi",
    min_notional_usd: float = DEFAULT_MIN_NOTIONAL_USD,
    min_resolved_markets: int = DEFAULT_MIN_RESOLVED_MARKETS,
    seed: int = DEFAULT_RANDOM_SEED,
    out_column: str = RANDOM_MEMBER_COLUMN,
) -> pl.DataFrame:
    """Size-matched random control for :func:`select_rolling_cohort`.

    The eligible pool and the per-month size are computed exactly as the
    rolling selector does, so the two cohorts always have the same headcount.
    The pool is ranked instead by ``blake2b(f"{seed}:{month_index}:{wallet}")``
    (8-byte digest) with ``wallet`` as the tie-break.  Membership therefore
    depends only on the seed, the month and the wallets present — never on the
    metric values, the input row order or the process' hash seed.
    """
    return _select(
        panel,
        q=q,
        metric=metric,
        min_notional_usd=min_notional_usd,
        min_resolved_markets=min_resolved_markets,
        out_column=out_column,
        rank_key=lambda month, wallet, _value: (_hash_rank(seed, month, wallet), wallet),
    )


def monthly_turnover(
    panel: pl.DataFrame,
    *,
    member_column: str,
    month_column: str = "month",
) -> list[dict]:
    """Per-month cohort headcount and month-over-month membership turnover.

    One dict per distinct ``month_index``, in ascending ``month_index`` order::

        {"month": <month_column label>, "members": <int>, "turnover": <float|None>}

    ``turnover`` is ``1 - |prev ∩ current| / |prev|`` and is ``None`` for the
    first month and for any month whose predecessor had zero members.
    """
    _require_columns(panel, ("wallet", member_column, month_column, "month_index"))
    if panel.height == 0:
        return []

    by_month = panel.group_by("month_index").all().sort("month_index")
    result: list[dict] = []
    previous: set[str] | None = None
    for group in by_month.iter_rows(named=True):
        month_index = int(group["month_index"])
        wallets = {
            wallet
            for wallet, is_member in zip(group["wallet"], group[member_column])
            if is_member
        }
        members = len(wallets)
        if previous is None or not previous:
            turnover: float | None = None
        else:
            turnover = 1.0 - len(previous & wallets) / len(previous)
        result.append(
            {
                "month": group[month_column][0],
                "members": members,
                "turnover": turnover,
            }
        )
        previous = wallets
    return result
