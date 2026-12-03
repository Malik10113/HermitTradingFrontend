"""Copy-trade feasibility simulation (research-only, no live trading)."""

from backend.data.copy_trade.model import (
    COHORT_B_WALLETS,
    DELAYS,
    PROFILE_TABLE,
    PROFILE_TABLE as PROFILES,
    aggregate_monthly,
    apply_profile,
    build_cohort_a_signals,
    build_cohort_b_signals,
    decision_windows,
    gate_for,
    monthly_table,
    prepare_events,
    profiled_price,
    robustness_cuts,
    simulate_fills,
    summarise_run,
)

__all__ = [
    "COHORT_B_WALLETS",
    "DELAYS",
    "PROFILE_TABLE",
    "PROFILES",
    "aggregate_monthly",
    "apply_profile",
    "build_cohort_a_signals",
    "build_cohort_b_signals",
    "decision_windows",
    "gate_for",
    "monthly_table",
    "prepare_events",
    "profiled_price",
    "robustness_cuts",
    "simulate_fills",
    "summarise_run",
]
