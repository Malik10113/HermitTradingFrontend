"""Skill identification v2: two-group Bayesian mixture over wallets (roadmap §2, Phase A).

Contract (DESIGN_V2 §2).  Units are wallet x match.  Point-in-time: a month uses only
lots resolved strictly before the month start.  Stub in F1-S; no behaviour yet.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

import polars as pl

from backend.data.copy_trade.edge import contracts as C


@dataclass(frozen=True)
class TwoGroupFit:
    """Two-group mixture fit: pi = skilled share, mu = skilled edge offset."""

    pi_mean: float
    pi_lo90: float
    pi_hi90: float
    mu: float
    wallets: pl.DataFrame  # wallet, n_lots, n_matches, own_edge_mean, own_edge_se, own_edge_shrunk, p_skilled


def lot_units(lots: pl.DataFrame) -> pl.DataFrame:
    """Collapse lots (LOTS_SCHEMA + ``fee``) to wallet x match units.

    Output columns: wallet, match_key, n_lots, n_shares, edge_sum (sum of shares*(y-price-fee)),
    var_sum (sum of shares^2 * p*(1-p)).
    """

    raise NotImplementedError("F1-S skeleton")


def fit_two_group(units: pl.DataFrame, *, prior: tuple[float, float] = C.SKILL_V2_PI_PRIOR) -> TwoGroupFit:
    """Fit the two-group mixture on wallet x match units with a Beta(prior) prior on pi."""

    raise NotImplementedError("F1-S skeleton")


def wash_mask(fills: pl.DataFrame, *, window_s: int = C.WASH_WINDOW_S) -> pl.Series:
    """Boolean per fill: True when the wallet also trades the opposite token within ``window_s``."""

    raise NotImplementedError("F1-S skeleton")


def price_sensitivity(fills: pl.DataFrame) -> pl.DataFrame:
    """Kyle-style variant (registered, not primary): per wallet beta, beta_se, n."""

    raise NotImplementedError("F1-S skeleton")


def build_skill_v2(lots: pl.DataFrame, months: Sequence[str]) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Return (SKILL_V2_SCHEMA rows, SKILL_PI_SCHEMA rows); month m uses lots with resolved_ts_s < month start."""

    raise NotImplementedError("F1-S skeleton")
