"""Fair-value model for football match outcomes (roadmap §4.1, pure math).

Two independent Poisson goal processes, one per team, with rates ``lam_home`` and
``lam_away`` over the *remaining play time*.  The final goal difference from the
current state is ``goal_diff + Skellam(lam_home, lam_away)``, so

    home win  iff  goal_diff + H − A > 0
    draw      iff  goal_diff + H − A = 0
    away win  iff  goal_diff + H − A < 0

Implementation notes
--------------------
* Pure Python ``math`` only.  ``scipy`` is not installed in the project env, so the
  Skellam pmf is a direct double sum over the two Poisson pmfs (no Bessel function).
* Each Poisson pmf is summed up to ``_GOAL_CAP`` goals.  The roadmap sketch mentions
  15 goals; at λ = 8 that leaves about 1 % of mass outside the sum, so the three
  probabilities would not sum to 1.  40 goals leaves a tail below 1e-20 at λ = 8.
* ``fit_rates`` is a deterministic grid start followed by a bounded Nelder–Mead in
  log-rate space.  Bounds are λ ∈ [1e-4, 8].
* Red cards are not modelled; they are news only (``market_picture``).

Fair-value play clock
---------------------
``play_remaining_s`` and ``roll_forward`` use a play clock only: 5400 s of play, a
900 s half-time break at most, and no stoppage time.  It is not a lifecycle phase and
does not replace ``match_lifecycle``.

Pre-match
---------
``roll_forward`` does not know about kickoff.  A caller that moves the clock before
kickoff passes ``dt_s`` but keeps ``remaining_s`` unchanged; the rates then stay put.
"""

from __future__ import annotations

import math
from typing import Sequence

from backend.data.copy_trade.edge import contracts as C

_LAM_MIN = 1e-4
_LAM_MAX = 8.0
_GOAL_CAP = 40  # goals summed per team; see module docstring
_LEGS = {"home": 0, "draw": 1, "away": 2}


def _poisson_pmf(lam: float) -> list[float]:
    """Poisson pmf for k = 0 … _GOAL_CAP.  λ = 0 gives a point mass at 0."""

    if lam == 0.0:
        return [1.0] + [0.0] * _GOAL_CAP
    log_lam = math.log(lam)
    return [math.exp(-lam + k * log_lam - math.lgamma(k + 1)) for k in range(_GOAL_CAP + 1)]


def _check_rate(name: str, lam: float) -> float:
    value = float(lam)
    if not math.isfinite(value) or value < 0.0:
        raise ValueError(f"{name} must be a finite non-negative rate, got {lam!r}")
    return value


def outcome_probs(lam_home: float, lam_away: float, goal_diff: int) -> tuple[float, float, float]:
    """Skellam P(home win), P(draw), P(away win) given rates and the current goal difference.

    ``lam_*`` are expected goals over the remaining play time.  ``goal_diff`` is the
    home-minus-away score now.  A zero rate is allowed and gives a degenerate outcome.
    """

    lh = _check_rate("lam_home", lam_home)
    la = _check_rate("lam_away", lam_away)
    g = int(goal_diff)
    ph = _poisson_pmf(lh)
    pa = _poisson_pmf(la)
    p_home = p_draw = p_away = 0.0
    for h, wh in enumerate(ph):
        for a, wa in enumerate(pa):
            w = wh * wa
            total = g + h - a
            if total > 0:
                p_home += w
            elif total == 0:
                p_draw += w
            else:
                p_away += w
    return p_home, p_draw, p_away


def _normalised_targets(p_home: float, p_draw: float, p_away: float) -> tuple[float, float, float]:
    prices = []
    for name, value in (("p_home", p_home), ("p_draw", p_draw), ("p_away", p_away)):
        if value is None or not math.isfinite(float(value)):
            raise ValueError(f"{name} is missing or not finite: {value!r}")
        v = float(value)
        if v <= 0.0 or v >= 1.0:
            raise ValueError(f"{name} must lie strictly inside (0, 1), got {v!r}")
        prices.append(v)
    total = sum(prices)
    # Overround removal by proportional scaling.
    return prices[0] / total, prices[1] / total, prices[2] / total


def _sq_error(x: Sequence[float], target: tuple[float, float, float], goal_diff: int) -> float:
    probs = outcome_probs(math.exp(x[0]), math.exp(x[1]), goal_diff)
    return sum((p - t) ** 2 for p, t in zip(probs, target))


def _clamp_log(x: Sequence[float]) -> list[float]:
    lo, hi = math.log(_LAM_MIN), math.log(_LAM_MAX)
    return [min(max(v, lo), hi) for v in x]


def _nelder_mead(f, start: Sequence[float], step: float = 0.5, max_iter: int = 2000) -> list[float]:
    """Deterministic 2-D Nelder–Mead with the box clamp applied to every vertex."""

    simplex = [_clamp_log(start)]
    for i in range(2):
        v = list(start)
        v[i] += step
        simplex.append(_clamp_log(v))
    values = [f(v) for v in simplex]
    for _ in range(max_iter):
        order = sorted(range(3), key=lambda i: (values[i], simplex[i]))
        simplex = [simplex[i] for i in order]
        values = [values[i] for i in order]
        if values[-1] - values[0] < 1e-30 and max(
            abs(simplex[i][j] - simplex[0][j]) for i in (1, 2) for j in (0, 1)
        ) < 1e-12:
            break
        centroid = [(simplex[0][j] + simplex[1][j]) / 2.0 for j in range(2)]
        worst = simplex[2]
        refl = _clamp_log([centroid[j] + (centroid[j] - worst[j]) for j in range(2)])
        f_refl = f(refl)
        if f_refl < values[0]:
            exp_pt = _clamp_log([centroid[j] + 2.0 * (centroid[j] - worst[j]) for j in range(2)])
            f_exp = f(exp_pt)
            if f_exp < f_refl:
                simplex[2], values[2] = exp_pt, f_exp
            else:
                simplex[2], values[2] = refl, f_refl
        elif f_refl < values[1]:
            simplex[2], values[2] = refl, f_refl
        else:
            if f_refl < values[2]:
                contr = _clamp_log([centroid[j] + 0.5 * (refl[j] - centroid[j]) for j in range(2)])
            else:
                contr = _clamp_log([centroid[j] + 0.5 * (worst[j] - centroid[j]) for j in range(2)])
            f_contr = f(contr)
            if f_contr < min(f_refl, values[2]):
                simplex[2], values[2] = contr, f_contr
            else:
                for i in (1, 2):
                    simplex[i] = _clamp_log(
                        [simplex[0][j] + 0.5 * (simplex[i][j] - simplex[0][j]) for j in range(2)]
                    )
                    values[i] = f(simplex[i])
    best = min(range(3), key=lambda i: (values[i], simplex[i]))
    return simplex[best]


def fit_rates(p_home: float, p_draw: float, p_away: float, goal_diff: int) -> tuple[float, float]:
    """Invert the outcome probabilities to (lam_home, lam_away) for a given goal difference.

    The three prices are normalised to sum to 1 first (overround removal), then the
    squared error between ``outcome_probs`` and the normalised prices is minimised over
    log-rates with λ ∈ [1e-4, 8].  Raises ``ValueError`` if any price is missing, not
    finite, ≤ 0 or ≥ 1.
    """

    g = int(goal_diff)
    target = _normalised_targets(p_home, p_draw, p_away)

    def objective(x: Sequence[float]) -> float:
        return _sq_error(x, target, g)

    # Deterministic coarse grid to pick a starting point; avoids a poor local start.
    grid = (0.1, 0.5, 1.0, 2.0, 4.0, 8.0)
    best_start = min(
        ((math.log(a), math.log(b)) for a in grid for b in grid),
        key=lambda x: (objective(x), x),
    )
    x = _nelder_mead(objective, best_start)
    return math.exp(x[0]), math.exp(x[1])


def play_remaining_s(t_s: int, kickoff_s: int | None) -> int | None:
    """Remaining play seconds (PLAY_SECONDS_REGULAR, HALF_TIME_BREAK_S); fair-value clock only.

    None when kickoff is unknown.  Never a lifecycle phase.

    * before kickoff: ``PLAY_SECONDS_REGULAR``;
    * first half (elapsed ≤ 2700 s): ``5400 − elapsed``;
    * half-time break (≤ 2700 + ``HALF_TIME_BREAK_S``): ``2700``;
    * second half: ``max(0, 5400 − (elapsed − HALF_TIME_BREAK_S))``.

    Stoppage time is not modelled.
    """

    if kickoff_s is None:
        return None
    elapsed = int(t_s) - int(kickoff_s)
    half = C.PLAY_SECONDS_REGULAR // 2
    if elapsed < 0:
        return C.PLAY_SECONDS_REGULAR
    if elapsed <= half:
        return C.PLAY_SECONDS_REGULAR - elapsed
    if elapsed <= half + C.HALF_TIME_BREAK_S:
        return half
    return max(0, C.PLAY_SECONDS_REGULAR - (elapsed - C.HALF_TIME_BREAK_S))


def roll_forward(
    lam_home: float,
    lam_away: float,
    goal_diff: int,
    remaining_s: int,
    dt_s: int,
    goals: Sequence[tuple[int, str]] = (),
) -> tuple[float, float, float]:
    """Advance the outcome probabilities by ``dt_s``.

    ``goals`` are (ts offset s, "home" | "away") inside (0, dt_s]; rates scale with remaining play time.

    * The rates after the roll are ``lam * r`` with
      ``r = max(remaining_s − dt_s, 0) / remaining_s``.  When ``remaining_s == 0`` no
      further goals are possible and ``r = 0``.
    * Goals inside the window move ``goal_diff`` by +1 (home) or −1 (away).  They are
      observed events, so they change the score whatever the remaining time is.
    * Clock drift alone moves a leading team's win probability up, because the same
      goal difference is held with fewer goals still to come.
    * Red cards are not modelled.

    Returns the probabilities at t + dt_s.  Raises ``ValueError`` for negative times,
    rates, an unknown leg, or a goal offset outside (0, dt_s].
    """

    lh = _check_rate("lam_home", lam_home)
    la = _check_rate("lam_away", lam_away)
    remaining = int(remaining_s)
    dt = int(dt_s)
    if remaining < 0:
        raise ValueError(f"remaining_s must be >= 0, got {remaining_s!r}")
    if dt < 0:
        raise ValueError(f"dt_s must be >= 0, got {dt_s!r}")

    g = int(goal_diff)
    for offset, leg in goals:
        if not (0 < int(offset) <= dt):
            raise ValueError(f"goal offset {offset!r} outside (0, dt_s={dt}]")
        if leg == "home":
            g += 1
        elif leg == "away":
            g -= 1
        else:
            raise ValueError(f"goal leg must be 'home' or 'away', got {leg!r}")

    r = 0.0 if remaining == 0 else max(remaining - dt, 0) / remaining
    return outcome_probs(lh * r, la * r, g)


def fair_token_price(probs: tuple[float, float, float], leg: str) -> float:
    """Fair price of the token for ``leg`` in {"home", "draw", "away"} from (P_home, P_draw, P_away)."""

    if leg not in _LEGS:
        raise ValueError(f"leg must be one of {tuple(_LEGS)}, got {leg!r}")
    if len(probs) != 3:
        raise ValueError(f"probs must have three entries, got {len(probs)}")
    return float(probs[_LEGS[leg]])
