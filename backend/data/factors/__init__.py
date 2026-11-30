"""Top-trader factor model: frozen public contract.

The model ranks Polymarket football wallets by their demonstrated skill,
computes 18 causal factors per wallet, fits a point-in-time panel regression
and turns the fit into non-negative trader weights and a market consensus
probability.  This package is the only entry point: the UI, the API and the
CLI call these names, never the leaf modules directly.

Leaf modules are imported lazily so this package imports before they exist:

``backend.data.factors.tape``
    Wallet event extraction and the point-in-time top-50 ranking.
``backend.data.factors.compute``
    The 18 core factors, computed strictly before an observation time.
``backend.data.factors.regression``
    Walk-forward ridge/elastic-net fit, trader scores and market consensus.
``backend.data.factors.store``
    Artifact persistence and the DuckDB read model.

Constants here are frozen for the whole run.  A later atom that needs a
different value reports a missing contract instead of editing this module.
"""

from __future__ import annotations

from typing import Any

# The 18 factors of the initial model, in the brief's order: six historical
# skill, three timing, two sizing, three specialisation, two crowd, one risk,
# one execution.
CORE_18_FACTORS: tuple[str, ...] = (
    "net_clv",
    "markout_1h",
    "markout_6h",
    "net_roi",
    "risk_adjusted_return",
    "calibration_brier_skill",
    "early_mover_score",
    "momentum_sensitivity",
    "pre_vs_inplay_edge",
    "conviction_calibration",
    "relative_size",
    "league_alpha",
    "leg_alpha",
    "price_bucket_alpha",
    "lead_lag_consensus",
    "unique_contribution",
    "max_drawdown",
    "liquidity_adjusted_return",
)

# How the top-50 leaderboard can be ordered; every metric is stored, the
# ranking is a view over the same panel.
RANKING_METRICS: tuple[str, ...] = ("shrunk_roi", "net_pnl_usd", "shrunk_clv")

# Empirical-Bayes pseudo-observations pulling a thin sample to the trader (or
# population) mean.
DEFAULT_SHRINKAGE_LAMBDA: float = 30.0
# A wallet below either floor is still shown, never ranked: the sample is too
# small for its score to mean anything.
DEFAULT_MIN_RESOLVED_MARKETS: int = 20
DEFAULT_MIN_NOTIONAL_USD: float = 1000.0
DEFAULT_TOP_K: int = 50

# Walk-forward split.  The factor model uses a fixed walk-forward window
# (``resolved_ts <= 2026-05-31``) plus a summer/fall out-of-sample window
# (``2026-06-01`` .. ``2026-09-30``), reported in
# ``FactorModelSummaryResponse``.  Backtest *run* holdout reveals are a
# separate concern and use the backtest holdout ledger.
TRAIN_END_UTC: str = "2026-05-31T23:59:59Z"
HOLDOUT_START_UTC: str = "2026-06-01T00:00:00Z"
HOLDOUT_END_UTC: str = "2026-09-30T23:59:59Z"

FACTOR_GROUPS: tuple[str, ...] = (
    "skill",
    "timing",
    "sizing",
    "specialisation",
    "crowd",
    "risk",
    "execution",
)

# ``unit`` is the stored unit, not a display suffix: ``pts`` is price points
# (0-1 probability scale, reported x100 by the UI), ``ratio`` is a unitless
# ratio, ``score`` a bounded or normalised index, ``pct`` a fraction of 1.
# ``higher_is_better`` only orients display and sorting; the regression learns
# the sign of every factor from the data.
FACTOR_DEFINITIONS: list[dict[str, Any]] = [
    {
        "id": "net_clv",
        "label": "Net CLV",
        "group": "skill",
        "unit": "pts",
        "higher_is_better": True,
        "description": "Notional-weighted, direction-signed entry-to-closing-price difference.",
    },
    {
        "id": "markout_1h",
        "label": "1h forward markout",
        "group": "skill",
        "unit": "pts",
        "higher_is_better": True,
        "description": "Notional-weighted, direction-signed price move one hour after each fill.",
    },
    {
        "id": "markout_6h",
        "label": "6h forward markout",
        "group": "skill",
        "unit": "pts",
        "higher_is_better": True,
        "description": "Notional-weighted, direction-signed price move six hours after each fill.",
    },
    {
        "id": "net_roi",
        "label": "Net ROI",
        "group": "skill",
        "unit": "ratio",
        "higher_is_better": True,
        "description": "Realised net PnL divided by notional deployed, after modelled costs.",
    },
    {
        "id": "risk_adjusted_return",
        "label": "Risk-adjusted return",
        "group": "skill",
        "unit": "ratio",
        "higher_is_better": True,
        "description": "Mean over standard deviation of daily PnL, zero when the deviation is zero.",
    },
    {
        "id": "calibration_brier_skill",
        "label": "Brier calibration skill",
        "group": "skill",
        "unit": "score",
        "higher_is_better": True,
        "description": "Benchmark Brier score minus the trader-implied Brier score.",
    },
    {
        "id": "early_mover_score",
        "label": "Early mover score",
        "group": "timing",
        "unit": "score",
        "higher_is_better": True,
        "description": "Lead time between a fill and the next significant move in its direction.",
    },
    {
        "id": "momentum_sensitivity",
        "label": "Momentum sensitivity",
        "group": "timing",
        "unit": "ratio",
        "higher_is_better": False,
        "description": "Regression of trade direction on trailing market return; high means chasing.",
    },
    {
        "id": "pre_vs_inplay_edge",
        "label": "Pre-match vs in-play edge",
        "group": "timing",
        "unit": "pts",
        "higher_is_better": True,
        "description": "Pre-kickoff markout minus in-play markout for the same wallet.",
    },
    {
        "id": "conviction_calibration",
        "label": "Conviction calibration",
        "group": "sizing",
        "unit": "score",
        "higher_is_better": True,
        "description": "Markout slope across trade-size deciles; positive means sizing up on better trades.",
    },
    {
        "id": "relative_size",
        "label": "Relative trade size",
        "group": "sizing",
        "unit": "ratio",
        "higher_is_better": True,
        "description": "Log fill notional minus the log of the wallet's rolling median notional.",
    },
    {
        "id": "league_alpha",
        "label": "League alpha",
        "group": "specialisation",
        "unit": "ratio",
        "higher_is_better": True,
        "description": "Empirical-Bayes shrunk ROI in the wallet's strongest league versus its overall ROI.",
    },
    {
        "id": "leg_alpha",
        "label": "Market-leg alpha",
        "group": "specialisation",
        "unit": "ratio",
        "higher_is_better": True,
        "description": "Empirical-Bayes shrunk ROI on the home/draw/away leg the wallet trades best.",
    },
    {
        "id": "price_bucket_alpha",
        "label": "Price-bucket alpha",
        "group": "specialisation",
        "unit": "ratio",
        "higher_is_better": True,
        "description": "Empirical-Bayes shrunk ROI in the entry-price bucket the wallet trades best.",
    },
    {
        "id": "lead_lag_consensus",
        "label": "Lead-lag vs top-50",
        "group": "crowd",
        "unit": "score",
        "higher_is_better": True,
        "description": "How often the wallet trades the eventual top-50 direction before the group does.",
    },
    {
        "id": "unique_contribution",
        "label": "Unique contribution",
        "group": "crowd",
        "unit": "score",
        "higher_is_better": True,
        "description": "Predictive coefficient on the wallet's flow after controlling for the rest of the top 50.",
    },
    {
        "id": "max_drawdown",
        "label": "Maximum drawdown",
        "group": "risk",
        "unit": "ratio",
        "higher_is_better": False,
        "description": "Largest peak-to-trough decline of cumulative net PnL, as a positive fraction of peak equity.",
    },
    {
        "id": "liquidity_adjusted_return",
        "label": "Liquidity-adjusted return",
        "group": "execution",
        "unit": "ratio",
        "higher_is_better": True,
        "description": "Net ROI after subtracting modelled spread and slippage from every fill.",
    },
]

FACTOR_IDS: tuple[str, ...] = tuple(item["id"] for item in FACTOR_DEFINITIONS)


def extract_wallet_events(*args: Any, **kwargs: Any) -> Any:
    """Explode the fill tape into per-wallet, per-token events. See ``tape``."""
    from .tape import extract_wallet_events as _impl

    return _impl(*args, **kwargs)


def rank_top_traders_as_of(*args: Any, **kwargs: Any) -> Any:
    """Top-K wallets using only information available at ``as_of``. See ``tape``."""
    from .tape import rank_top_traders_as_of as _impl

    return _impl(*args, **kwargs)


def compute_trader_factors_as_of(*args: Any, **kwargs: Any) -> Any:
    """All 18 core factors for one wallet before ``as_of``. See ``compute``."""
    from .compute import compute_trader_factors_as_of as _impl

    return _impl(*args, **kwargs)


def fit_factor_regression(*args: Any, **kwargs: Any) -> Any:
    """Walk-forward panel fit and per-trader forward alpha. See ``regression``."""
    from .regression import fit_factor_regression as _impl

    return _impl(*args, **kwargs)


def score_traders_and_consensus(*args: Any, **kwargs: Any) -> Any:
    """Trader weights and the market consensus probability. See ``regression``."""
    from .regression import score_traders_and_consensus as _impl

    return _impl(*args, **kwargs)


def build_factor_artifacts(*args: Any, **kwargs: Any) -> Any:
    """Write the panel, events and fit artifacts under ``var/factors``. See ``store``."""
    from .store import build_factor_artifacts as _impl

    return _impl(*args, **kwargs)


def query_top_traders(*args: Any, **kwargs: Any) -> Any:
    """Read the ranked top traders for an ``as_of`` time. See ``store``."""
    from .store import query_top_traders as _impl

    return _impl(*args, **kwargs)


def get_trader_profile(*args: Any, **kwargs: Any) -> Any:
    """One wallet's factor decomposition and fit weights. See ``store``."""
    from .store import get_trader_profile as _impl

    return _impl(*args, **kwargs)


def get_factor_model_summary(*args: Any, **kwargs: Any) -> Any:
    """Fit diagnostics, train/holdout split and factor weights. See ``store``."""
    from .store import get_factor_model_summary as _impl

    return _impl(*args, **kwargs)


def get_market_consensus(*args: Any, **kwargs: Any) -> Any:
    """Weighted smart-money consensus for one market. See ``store``."""
    from .store import get_market_consensus as _impl

    return _impl(*args, **kwargs)


def build_monthly_leaderboards(*args: Any, **kwargs: Any) -> Any:
    """Build the cumulative month-end top-trader artifact. See ``leaderboards``."""
    from .leaderboards import build_monthly_leaderboards as _impl

    return _impl(*args, **kwargs)


def query_top_traders_monthly(*args: Any, **kwargs: Any) -> Any:
    """Read the cumulative month-end top-trader leaderboards. See ``leaderboards``."""
    from .leaderboards import query_top_traders_monthly as _impl

    return _impl(*args, **kwargs)


__all__ = [
    "CORE_18_FACTORS",
    "DEFAULT_MIN_NOTIONAL_USD",
    "DEFAULT_MIN_RESOLVED_MARKETS",
    "DEFAULT_SHRINKAGE_LAMBDA",
    "DEFAULT_TOP_K",
    "FACTOR_DEFINITIONS",
    "FACTOR_GROUPS",
    "FACTOR_IDS",
    "HOLDOUT_END_UTC",
    "HOLDOUT_START_UTC",
    "RANKING_METRICS",
    "TRAIN_END_UTC",
    "build_factor_artifacts",
    "build_monthly_leaderboards",
    "compute_trader_factors_as_of",
    "extract_wallet_events",
    "fit_factor_regression",
    "get_factor_model_summary",
    "get_market_consensus",
    "get_trader_profile",
    "query_top_traders",
    "query_top_traders_monthly",
    "rank_top_traders_as_of",
    "score_traders_and_consensus",
]
