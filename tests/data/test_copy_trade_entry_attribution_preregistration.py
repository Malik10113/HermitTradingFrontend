"""Pins the frozen entry-attribution registration and its document hash.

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
    / "copy_trade_entry_attribution_preregistration_2026-12-04.json"
)
NOTE_PATH = (
    REPO_ROOT
    / "docs"
    / "COPY_TRADE_ENTRY_ATTRIBUTION_PREREGISTRATION_2026-12-04.md"
)

HASH_TOKEN = re.compile(r"sha256:[0-9a-f]{64}")
EXPECTED_WALLETS = [
    "0xdc876e6873772d38716fda7f2452a78d426d7ab6",
    "0x37e053beabee77acc15e641dfe8e395b2b2d024e",
    "0x8b3234f9027f4e994e949df4b48b90ab79015950",
    "0x2c335066fe58fe9237c3d3dc7b275c2a034a0563",
    "0x71cd52a9bf9121cf8376ba13999468f5d659912d",
]


def _spec() -> dict:
    return json.loads(SPEC_PATH.read_text(encoding="utf-8"))


def test_schema_and_created_at():
    spec = _spec()
    assert spec["schema"] == "copy_trade_entry_attribution_preregistration_v1"
    assert spec["created_utc"] == "2026-12-04T00:00:00Z"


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
    assert execution["net_definition"] == "gross_pnl_usd - slippage_cost_usd"


def test_wallet_history_expanding_and_availability_cutoff():
    history = _spec()["wallet_history"]
    assert history["outcome_availability"] == "resolved_ts <= signal_ts"
    assert history["window"] == "expanding from the wallet's first resolved lot; no fixed lookback"
    assert history["min_settled_lots"] == 20
    assert history["shrink_lots"] == 20.0
    assert history["shrink_target"] == 0.0
    assert history["no_future_leakage"] is True
    assert history["calibration_buckets"] == [0.0, 0.2, 0.4, 0.6, 0.8, 1.0]


def test_scheduled_end_is_explicitly_unavailable():
    features = _spec()["entry_features"]
    assert features["time_to_scheduled_end_s"] == "null"
    assert features["time_to_scheduled_end_reason"] == "no_scheduled_end_source"
    missing = _spec()["missing_data"]
    assert missing["scheduled_match_end"] == "not available; time_to_scheduled_end_s stays null"
    assert missing["fees"] == "not available; fees_usd stays null"


def test_tables_deciles_and_buckets_are_frozen():
    spec = _spec()
    assert spec["tables"] == [
        "exit_mix",
        "exit_legs",
        "deterioration_deciles",
        "entry_price_buckets",
        "wallet_history_buckets",
        "by_league",
        "by_wallet",
        "by_delay",
        "market_concentration",
        "feature_availability",
        "time_to_scheduled_end",
    ]
    assert spec["deciles"]["count"] == 10
    assert spec["deciles"]["lowest"] == 1
    assert spec["entry_price_bucket_edges"] == [0.0, 0.1, 0.25, 0.5, 0.75, 0.9, 1.0]
    buckets = spec["wallet_roi_buckets"]
    assert buckets["labels"] == ["negative", "0-10pct", "10-25pct", "ge25pct"]
    assert buckets["insufficient"] == "insufficient_history"


def test_artifact_paths_and_schema():
    artifact = _spec()["artifact"]
    assert artifact["schema"] == "copy_trade_entry_attribution_v1"
    assert artifact["json"] == "var/factors/copy_trade_entry_attribution.json"
    assert (
        artifact["trades_parquet"]
        == "var/factors/copy_trade_entry_attribution_trades.parquet"
    )
    assert artifact["note"] == "var/factors/copy_trade_entry_attribution_note.md"


def test_no_profitability_or_ml_claim():
    claims = _spec()["claims"]
    assert claims["profitability_claim"] is False
    assert claims["ml_model"] is False
    assert claims["walk_forward_only"] is True


def test_note_has_exactly_one_hash_matching_canonical_json():
    note = NOTE_PATH.read_text(encoding="utf-8")
    matches = HASH_TOKEN.findall(note)
    assert len(matches) == 1
    assert matches[0] == "sha256:" + preregistration_hash(_spec())


def test_determinism_has_no_wall_clock_or_random_inputs():
    determinism = _spec()["determinism"]
    assert determinism["wall_clock_inputs"] == "none except the git SHA"
    assert determinism["atomic_write"] is True
    serialised = json.dumps(_spec(), sort_keys=True).lower()
    for forbidden in ("time.time", "datetime.now", "utcnow", "random", "seed"):
        assert forbidden not in serialised
