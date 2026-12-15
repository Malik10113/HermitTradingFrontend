"""Fair-value model for football match outcomes (roadmap §4.1, pure math).

Skellam goal-difference model with rates scaled by remaining play time.  Numpy/scipy-free
in F1-S (scipy is not installed in the project env).  Red cards are not modelled (news only).
Stub in F1-S; no behaviour yet.
"""

from __future__ import annotations

from typing import Sequence


def outcome_probs(lam_home: float, lam_away: float, goal_diff: int) -> tuple[float, float, float]:
    """Skellam P(home win), P(draw), P(away win) given rates and the current goal difference."""

    raise NotImplementedError("F1-S skeleton")


def fit_rates(p_home: float, p_draw: float, p_away: float, goal_diff: int) -> tuple[float, float]:
    """Invert the outcome probabilities to (lam_home, lam_away) for a given goal difference."""

    raise NotImplementedError("F1-S skeleton")


def play_remaining_s(t_s: int, kickoff_s: int | None) -> int | None:
    """Remaining play seconds (PLAY_SECONDS_REGULAR, HALF_TIME_BREAK_S); fair-value clock only.

    None when kickoff is unknown.  Never a lifecycle phase.
    """

    raise NotImplementedError("F1-S skeleton")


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
    """

    raise NotImplementedError("F1-S skeleton")


def fair_token_price(probs: tuple[float, float, float], leg: str) -> float:
    """Fair price of the token for ``leg`` in {"home", "draw", "away"} from (P_home, P_draw, P_away)."""

    raise NotImplementedError("F1-S skeleton")
