"""Pins the frozen copy-trade exit-policy registration and its document hash.

Offline only: reads the two checked-in study files and the repository's
canonical-JSON hash helper.  Nothing here touches the network, ``var/``, the
clock or ``random``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from backend.data.factors.preregistration import preregistration_hash

REPO_ROOT = Path(__file__).resolve().parents[2]
SPEC_PATH = (
    REPO_ROOT
    / "docs"
    / "copy_trade_exit_policy_preregistration_2026-12-05.json"
)
NOTE_PATH = (
    REPO_ROOT
    / "docs"
    / "COPY_TRADE_EXIT_POLICY_PREREGISTRATION_2026-12-05.md"
)

HASH_TOKEN = re.compile(r"sha256:[0-9a-f]{64}")
PINNED_HASH = (
    "sha256:e03767e0dc1e413b6423ff29bba54e40686c0fc8f42bebe0a6fc51b4e177ee35"
)
EXPECTED_WALLETS = [
    "0xdc876e6873772d38716fda7f2452a78d426d7ab6",
    "0x37e053beabee77acc15e641dfe8e395b2b2d024e",
    "0x8b3234f9027f4e994e949df4b48b90ab79015950",
    "0x2c335066fe58fe9237c3d3dc7b275c2a034a0563",
    "0x71cd52a9bf9121cf8376ba13999468f5d659912d",
]
EXPECTED_POLICIES = [
    ("any_sell_full", "first_sell", None),
    ("reduce_50_full", "reduction_full", 0.5),
    ("reduce_50_proportional", "reduction_proportional", 0.5),
    ("reduce_100_full", "reduction_full", 1.0),
    ("hold_to_settlement", "hold_to_settlement", None),
]


def _spec() -> dict:
    return json.loads(SPEC_PATH.read_text(encoding="utf-8"))


def test_schema_and_created_at():
    spec = _spec()
    assert spec["schema"] == "copy_trade_exit_policy_preregistration_v1"
    assert spec["created_utc"] == "2026-12-05T00:00:00Z"


def test_delays_are_frozen():
    assert _spec()["delays_seconds"] == [0, 1, 5, 10, 15, 20, 30]


def test_cohort_a_is_experiment_c_primary():
    cohort = _spec()["cohorts"]["A"]
    assert cohort["definition"] == "frozen Experiment C consistency_primary per decision month"
    assert cohort["decision_delay_days"] == 7
    assert cohort["forward_horizon_months"] == 2
    assert cohort["gap_overrides"] == {
        "2025-05": ["2025-08", "2025-09"],
        "2026-05": ["2026-08", "2026-09"],
    }


def test_cohort_b_is_labelled_hindsight():
    cohort = _spec()["cohorts"]["B"]
    assert cohort["definition"] == "five fixed wallets, same window"
    assert cohort["label"] == "hindsight set, not a tradeable selector"
    assert cohort["wallets"] == EXPECTED_WALLETS


def test_execution_profile_and_fill_model():
    execution = _spec()["execution"]
    assert execution["profile"] == "conservative"
    assert execution["fill_model"] == "wallet_only"
    assert execution["sizing"] == "fixed_stake"
    assert execution["position_policy"] == "permanent"
    assert execution["fees"] == "null"
    assert "no fee column" in execution["fees_reason"]


def test_exactly_five_policy_ids_and_thresholds():
    policies = _spec()["exit_policies"]
    assert len(policies) == 5
    observed = [
        (
            entry["id"],
            entry["wallet_exit_policy"],
            entry["wallet_reduction_threshold"],
        )
        for entry in policies
    ]
    assert observed == EXPECTED_POLICIES
    for entry in policies:
        assert entry["description"].strip()


def test_first_sell_control_description_is_frozen():
    policy = _spec()["exit_policies"][0]
    assert policy["id"] == "any_sell_full"
    assert policy["description"] == (
        "current control: first wallet sell, entire position"
    )


def test_100_percent_proportional_is_not_run_twice():
    policy = _spec()["exit_policies"][3]
    assert policy["id"] == "reduce_100_full"
    assert policy["wallet_reduction_threshold"] == 1.0
    assert "identical to this row and is therefore not run twice" in policy["description"]


def test_hold_to_settlement_ignores_wallet_sells():
    policy = _spec()["exit_policies"][4]
    assert policy["id"] == "hold_to_settlement"
    assert policy["wallet_reduction_threshold"] is None
    assert "wallet sells ignored" in policy["description"]


def test_reduction_definition_is_frozen():
    reduction = _spec()["reduction_definition"]
    assert "timestamp <= signal_ts" in reduction["denominator"]
    assert "lower-bound inventory book" in reduction["denominator"]
    assert "entry_fill_ts < timestamp <= window_end" in reduction["numerator"]
    assert "abs(cost_usd) / exec_price" in reduction["share_source"]
    assert "no signed_tokens" in reduction["share_source"]
    assert reduction["cumulative_fraction"] == (
        "min(cumulative sold, at_signal) / at_signal, capped at 1.0"
    )
    assert reduction["trigger"] == (
        "first sell print whose cumulative fraction reaches the threshold"
    )
    assert "never reached" in reduction["missing_holding"]
    assert "neither a reduction nor an exit" in reduction["complement_policy"]
    assert "wallet_only" in reduction["protective_levels"]


def test_tables_are_frozen():
    assert _spec()["tables"] == [
        "policy_summary",
        "exit_mix",
        "by_delay",
        "reduction_fraction_at_trigger",
        "holding_time",
        "cohort_b_hindsight",
        "entry_sample",
        "common_entry",
    ]


def test_comparison_basis_is_frozen():
    basis = _spec()["comparison_basis"]
    assert "same signals" in basis["signal_universe"]
    assert "frees the (wallet, token) slot at a different time" in (
        basis["entry_selection"]
    )
    assert "common-entry intersection" in basis["like_for_like"]
    assert "(signal_ts, wallet, token_id)" in basis["like_for_like"]
    assert "shared print pool is consumed in policy-specific order" in (
        basis["residual_caveat"]
    )
    assert "not every liquidity interaction" in basis["residual_caveat"]
    objective = _spec()["objective"]
    assert "same signal universe" in objective
    assert "same realised wallet trades" not in objective


def test_reported_metrics_and_caveat():
    reported = _spec()["reported_metrics"]
    assert reported["policy_summary"] == [
        "gross_pnl_usd",
        "slippage_usd",
        "net_pnl_usd_excluding_fees",
        "unresolved_n",
        "win_rate",
        "holding_seconds",
    ]
    assert "50-99 %" in reported["caveat"]
    assert "not evidence of a clean exit signal" in reported["caveat"]


def test_artifact_paths_and_schema():
    artifact = _spec()["artifact"]
    assert artifact["schema"] == "copy_trade_exit_policy_v1"
    assert artifact["json"] == "var/factors/copy_trade_exit_policy.json"
    assert (
        artifact["trades_parquet"]
        == "var/factors/copy_trade_exit_policy_trades.parquet"
    )
    assert artifact["note"] == "var/factors/copy_trade_exit_policy_note.md"


def test_no_profitability_or_entry_filter_claim():
    claims = _spec()["claims"]
    assert claims["profitability_claim"] is False
    assert claims["diagnostic_only"] is True
    assert claims["historical_simulation_only"] is True
    assert claims["entry_filter"] is False
    assert claims["cohort_b_pooling"] is False


def test_determinism_row_order_and_rounding():
    determinism = _spec()["determinism"]
    assert determinism["row_order"] == [
        "cohort",
        "delay_seconds",
        "policy",
        "signal_ts",
        "wallet",
        "token_id",
    ]
    assert determinism["wall_clock_inputs"] == "none except the git SHA"
    assert determinism["rounding_decimals"] == 6
    assert determinism["atomic_write"] is True
    assert determinism["canonical_json"] == "sorted keys, no spaces, allow_nan false"


def test_no_data_version_is_baked_into_the_registration():
    assert "data_version" not in json.dumps(_spec())


def test_note_has_exactly_one_hash_matching_canonical_json():
    note = NOTE_PATH.read_text(encoding="utf-8")
    matches = HASH_TOKEN.findall(note)
    assert len(matches) == 1
    assert matches[0] == PINNED_HASH
    assert matches[0] == "sha256:" + preregistration_hash(_spec())


def test_note_mentions_every_policy_id():
    note = NOTE_PATH.read_text(encoding="utf-8")
    for policy_id, _, _ in EXPECTED_POLICIES:
        assert policy_id in note


def test_determinism_has_no_wall_clock_or_random_inputs():
    serialised = json.dumps(_spec(), sort_keys=True).lower()
    for forbidden in ("time.time", "datetime.now", "utcnow", "random", "seed"):
        assert forbidden not in serialised
