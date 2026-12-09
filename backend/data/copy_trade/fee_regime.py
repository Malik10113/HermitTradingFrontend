"""Fee and maker-rebate regime math for the copy-trade re-score.

The copy-trade study has so far treated execution as frictionless.  The
re-score needs a single, explicit place that answers three questions:

* what taker fee did a trade pay under a named regime?
* what maker rebate share applied at a given instant?
* which Polymarket fee schedule was in force on a given date and league?

Polymarket charges takers ``fee = C * rate * p * (1 - p)`` on prediction
markets, where ``C`` is the share count and ``p`` the traded token price; the
fee is zero for makers.  Expressed as a fraction of notional (``C * p``) this
is ``rate * (1 - p)``, so the bps cost is price dependent.  That is why
:func:`taker_fee_bps` takes a price and not a share count.

This module is deliberately dependency-free: standard library only, no I/O, no
clock, no randomness, no ``polars``/``numpy``.  Every function is a pure
function of its arguments so a re-score can be recomputed bit-for-bit on any
machine.  A missing input yields ``None``; it is never silently substituted
with zero.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Final, Literal

__all__ = [
    "HISTORICAL_FEE_ALL_SPORTS_3PCT_UTC",
    "HISTORICAL_FEE_ALL_SPORTS_5PCT_UTC",
    "HISTORICAL_FEE_EXCEPTION_UTC",
    "HISTORICAL_FEE_SERIE_A_UTC",
    "HISTORICAL_MAKER_REBATE_AFTER",
    "HISTORICAL_MAKER_REBATE_BEFORE",
    "HISTORICAL_MAKER_REBATE_BOUNDARY_UTC",
    "MAKER_REBATE_TIERS",
    "NCAAB_LEAGUE_CODES",
    "REGIMES",
    "SERIE_A_LEAGUE_CODES",
    "FeeRegime",
    "RegimeKind",
    "historical_regime",
    "historical_sports_rate",
    "league_category",
    "maker_rebate_share",
    "maker_rebate_usd",
    "regime_by_id",
    "taker_fee_bps",
    "taker_fee_usd",
]

RegimeKind = Literal["gross", "constant", "historical", "maker_rebate"]

#: Polymarket fee-schedule boundaries, all UTC.
#: Serie A and NCAAB are charged from 2026-02-18, every sport from 2026-03-30,
#: and every sport moves to the 5% rate from 2026-07-10.
HISTORICAL_FEE_EXCEPTION_UTC: Final[datetime] = datetime(
    2026, 2, 18, tzinfo=timezone.utc
)
#: Backwards-compatible alias: the 2026-02-18 boundary also opens NCAAB.
HISTORICAL_FEE_SERIE_A_UTC: Final[datetime] = HISTORICAL_FEE_EXCEPTION_UTC
HISTORICAL_FEE_ALL_SPORTS_3PCT_UTC: Final[datetime] = datetime(
    2026, 3, 30, tzinfo=timezone.utc
)
HISTORICAL_FEE_ALL_SPORTS_5PCT_UTC: Final[datetime] = datetime(
    2026, 7, 10, tzinfo=timezone.utc
)

#: Maker rebate share paid out of the taker fee: 25% before the 2026-07-10
#: schedule change, 15% after it.
HISTORICAL_MAKER_REBATE_BOUNDARY_UTC: Final[datetime] = datetime(
    2026, 7, 10, tzinfo=timezone.utc
)
HISTORICAL_MAKER_REBATE_BEFORE: Final[float] = 0.25
HISTORICAL_MAKER_REBATE_AFTER: Final[float] = 0.15

#: Current published maker rebate tiers, for forward-looking scenarios.
MAKER_REBATE_TIERS: Final[tuple[float, ...]] = (0.03, 0.07, 0.10, 0.15)

#: The attribution and panel artifacts store the tape's ``league`` code, not a
#: display name.  These are the literal codes that name the two categories
#: charged from 2026-02-18 (``docs/COPY_TRADE_FEE_REGIME_PREREGISTRATION_2026-
#: 12-09.md`` §4).  Matching is on the normalised code -- case- and
#: punctuation-insensitive -- so ``ita1``, ``seriea`` and ``Serie A`` all hit.
SERIE_A_LEAGUE_CODES: Final[tuple[str, ...]] = ("ita1", "serie a", "seriea")
NCAAB_LEAGUE_CODES: Final[tuple[str, ...]] = ("ncaab", "ncaa b", "ncaab mens")

FEE_FORMULA: Final[str] = "fee = C * rate * p * (1 - p), taker only"
_FEES_SOURCE: Final[str] = "polymarket:trading/fees"
_CHANGELOG_SOURCE: Final[str] = (
    "polymarket:changelog (2026-02-18 serie-a, 2026-03-30 all sports 3%, "
    "2026-07-10 all sports 5%)"
)
_REBATE_SOURCE: Final[str] = "polymarket:changelog (maker rebate share)"


@dataclass(frozen=True)
class FeeRegime:
    """A named, immutable fee assumption used by the re-score."""

    id: str
    kind: RegimeKind
    rate: float
    description: str
    source: str


#: The five selectable regimes.  Read-only by convention: treat as a constant
#: mapping, never mutate it.  ``historical`` carries the current all-sports
#: rate in ``rate`` only as documentation; a dated rate must be obtained from
#: :func:`historical_regime`.  ``maker_rebate`` carries ``rate = 0.0`` because a
#: maker pays no taker fee; the rebate share is date dependent and comes from
#: :func:`maker_rebate_share`.
REGIMES: Final[dict[str, FeeRegime]] = {
    "gross": FeeRegime(
        id="gross",
        kind="gross",
        rate=0.0,
        description="No fee, no rebate; the raw tape price is the fill price.",
        source=_FEES_SOURCE,
    ),
    "cost_5pct": FeeRegime(
        id="cost_5pct",
        kind="constant",
        rate=0.05,
        description="Taker fee at the 5% rate on every trade.",
        source=_FEES_SOURCE,
    ),
    "cost_3pct": FeeRegime(
        id="cost_3pct",
        kind="constant",
        rate=0.03,
        description="Taker fee at the 3% rate on every trade.",
        source=_FEES_SOURCE,
    ),
    "historical": FeeRegime(
        id="historical",
        kind="historical",
        rate=0.05,
        description=(
            "Date- and league-dependent Polymarket schedule; the rate field "
            "holds the current all-sports rate, call historical_regime() for "
            "a dated rate."
        ),
        source=_CHANGELOG_SOURCE,
    ),
    "maker_rebate": FeeRegime(
        id="maker_rebate",
        kind="maker_rebate",
        rate=0.0,
        description=(
            "Maker execution: no taker fee, a rebate share of the fee is paid "
            "back; use maker_rebate_share() for the dated share."
        ),
        source=_REBATE_SOURCE,
    ),
}


def regime_by_id(regime_id: str) -> FeeRegime:
    """Return the regime named ``regime_id``; raise :class:`KeyError` if absent."""
    try:
        return REGIMES[regime_id]
    except KeyError:
        known = ", ".join(sorted(REGIMES))
        raise KeyError(f"unknown fee regime {regime_id!r}; known: {known}") from None


def _coerce_ts(ts_utc: datetime | int | None) -> datetime | None:
    """Normalise ``ts_utc`` to an aware UTC datetime, or ``None``."""
    if ts_utc is None:
        return None
    if isinstance(ts_utc, datetime):
        if ts_utc.tzinfo is None or ts_utc.tzinfo.utcoffset(ts_utc) is None:
            raise ValueError("ts_utc must be timezone-aware; naive datetime given")
        return ts_utc.astimezone(timezone.utc)
    if isinstance(ts_utc, int) and not isinstance(ts_utc, bool):
        return datetime.fromtimestamp(ts_utc, tz=timezone.utc)
    raise TypeError(f"ts_utc must be datetime, epoch seconds or None, got {type(ts_utc)!r}")


def _check_price(price: float) -> None:
    if not 0.0 <= price <= 1.0:
        raise ValueError(f"price must be in [0, 1], got {price!r}")


def _check_rate(rate: float) -> None:
    if rate < 0.0:
        raise ValueError(f"rate must be non-negative, got {rate!r}")


def _check_rebate_share(rebate_share: float) -> None:
    if not 0.0 <= rebate_share <= 1.0:
        raise ValueError(f"rebate_share must be in [0, 1], got {rebate_share!r}")


def taker_fee_usd(
    shares: float | None, price: float | None, rate: float | None
) -> float | None:
    """Taker fee in USD: ``abs(shares) * rate * p * (1 - p)``.

    ``shares`` may be signed; the size is taken as ``abs(shares)``.  Any
    ``None`` input returns ``None``.  An out-of-range price or a negative rate
    raises :class:`ValueError`.
    """
    if shares is None or price is None or rate is None:
        return None
    _check_price(price)
    _check_rate(rate)
    return abs(shares) * rate * price * (1.0 - price)


def taker_fee_bps(price: float | None, rate: float | None) -> float | None:
    """Taker fee in basis points of notional: ``rate * (1 - p) * 10_000``.

    The fee as a fraction of notional (``C * p``) is ``rate * (1 - p)``, so the
    bps cost depends on the traded token price.  Any ``None`` input returns
    ``None``.
    """
    if price is None or rate is None:
        return None
    _check_price(price)
    _check_rate(rate)
    return rate * (1.0 - price) * 10_000.0


def maker_rebate_usd(
    shares: float | None,
    price: float | None,
    rate: float | None,
    rebate_share: float | None,
) -> float | None:
    """Maker rebate in USD: ``taker_fee_usd(...) * rebate_share``.

    Any ``None`` input, or a fee that is ``None``, returns ``None``.  A rebate
    share outside ``[0, 1]`` raises :class:`ValueError`.
    """
    if shares is None or price is None or rate is None or rebate_share is None:
        return None
    _check_rebate_share(rebate_share)
    fee = taker_fee_usd(shares, price, rate)
    if fee is None:
        return None
    return fee * rebate_share


def maker_rebate_share(ts_utc: datetime | int | None) -> float | None:
    """Maker rebate share in force at ``ts_utc``: 0.25 before 2026-07-10, 0.15 after."""
    ts = _coerce_ts(ts_utc)
    if ts is None:
        return None
    if ts >= HISTORICAL_MAKER_REBATE_BOUNDARY_UTC:
        return HISTORICAL_MAKER_REBATE_AFTER
    return HISTORICAL_MAKER_REBATE_BEFORE


def historical_sports_rate(
    ts_utc: datetime | int | None, league: str | None
) -> float | None:
    """Polymarket taker rate in force for ``league`` at ``ts_utc``.

    ``0.0`` before the fee era; ``0.03`` for Serie A and NCAAB from 2026-02-18
    and for every sport from 2026-03-30; ``0.05`` for every sport from
    2026-07-10.  ``league`` is the artifact's tape code, resolved by
    :func:`league_category` (``ita1`` / ``seriea`` for Serie A, ``ncaab`` for
    NCAAB); an unknown or missing league follows the all-sports schedule.
    """
    ts = _coerce_ts(ts_utc)
    if ts is None:
        return None
    if ts >= HISTORICAL_FEE_ALL_SPORTS_5PCT_UTC:
        return 0.05
    if ts >= HISTORICAL_FEE_ALL_SPORTS_3PCT_UTC:
        return 0.03
    if league_category(league) is not None and ts >= HISTORICAL_FEE_EXCEPTION_UTC:
        return 0.03
    return 0.0


def _normalise_league(league: str) -> str:
    """Lower-case and collapse every non-alphanumeric run to one space."""

    return re.sub(r"[^a-z0-9]+", " ", league.strip().lower()).strip()


def league_category(league: str | None) -> str | None:
    """``"serie_a"``, ``"ncaab"`` or ``None`` for a stored league code.

    The artifacts carry the tape code (``epl``, ``lal``, ``bun``, ``fl1``), so a
    display name alone is not enough: the literal codes of the two 2026-02-18
    exceptions are matched after normalisation.
    """

    if not isinstance(league, str) or not league.strip():
        return None
    normalised = _normalise_league(league)
    if normalised in SERIE_A_LEAGUE_CODES:
        return "serie_a"
    if normalised in NCAAB_LEAGUE_CODES:
        return "ncaab"
    return None


def historical_regime(ts_utc: datetime | int | None, league: str | None) -> FeeRegime:
    """Return the ``historical`` regime with the dated rate for ``league``."""
    rate = historical_sports_rate(ts_utc, league)
    if rate is None:
        span = "no timestamp supplied"
    elif rate == 0.0:
        span = "pre-fee-era"
    else:
        span = f"{rate:.2%} taker rate"
    league_label = league if isinstance(league, str) and league else "unknown league"
    return FeeRegime(
        id="historical",
        kind="historical",
        rate=rate,  # type: ignore[arg-type]  # None only when ts_utc is None
        description=f"Historical Polymarket schedule ({span}) for {league_label}.",
        source=_CHANGELOG_SOURCE,
    )
