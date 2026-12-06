"""Pins the frozen copy-trade portfolio-reporting registration and its hash.

Offline only: reads the two checked-in study files, the sizing registration
that supplies the capital convention, and the repository's canonical-JSON hash
helper. Nothing here touches the network, ``var/``, the clock or ``random``.
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path

from backend.data.copy_trade.model import PAPER_BANKROLL_USD
from backend.data.factors.preregistration import preregistration_hash

REPO_ROOT = Path(__file__).resolve().parents[2]
SPEC_PATH = (
    REPO_ROOT / "docs" / "copy_trade_portfolio_preregistration_2026-12-06.json"
)
NOTE_PATH = (
    REPO_ROOT / "docs" / "COPY_TRADE_PORTFOLIO_PREREGISTRATION_2026-12-06.md"
)
SIZING_PATH = (
    REPO_ROOT / "docs" / "copy_trade_sizing_sltp_preregistration_2026-12-04.json"
)

HASH_TOKEN = re.compile(r"sha256:[0-9a-f]{64}")
PINNED_HASH = (
    "sha256:7bb227c61090661c9dc8453a562bc7c5117f9a170f8266253df99db844531c2d"
)
REQUIRED_KEYS = (
    "capital",
    "created_utc",
    "empty_day_policy",
    "fees",
    "matrix",
    "metrics",
    "purpose",
    "schema",
    "status",
    "tie_break",
    "unresolved_policy",
    "value_column",
)
FORBIDDEN_NOTE_WORDS = ("profit", "edge", "works")


def _spec() -> dict:
    return json.loads(SPEC_PATH.read_text(encoding="utf-8"))


def _sizing_spec() -> dict:
    return json.loads(SIZING_PATH.read_text(encoding="utf-8"))


def test_schema_status_and_created_at():
    spec = _spec()
    assert spec["schema"] == "copy_trade_portfolio_preregistration_v1"
    assert spec["status"] == "frozen"
    assert spec["created_utc"] == "2026-12-06"


def test_required_keys_are_present():
    spec = _spec()
    missing = [key for key in REQUIRED_KEYS if key not in spec]
    assert missing == []


def test_capital_matches_the_frozen_bankroll_convention():
    capital = _spec()["capital"]
    assert capital["base_usd"] == PAPER_BANKROLL_USD == 100_000.0
    assert capital["basis"] == "closed_trade_realized_net_pnl_only"
    assert capital["open_positions_marked"] is False
    assert capital["source"] == (
        "docs/copy_trade_sizing_sltp_preregistration_2026-12-04.json"
        "#sizing.bankroll"
    )


def test_capital_agrees_with_the_sizing_registration():
    bankroll = _sizing_spec()["sizing"]["bankroll"]
    capital = _spec()["capital"]
    assert capital["base_usd"] == bankroll["base_usd"]
    assert capital["basis"] == bankroll["basis"]
    assert capital["open_positions_marked"] is bankroll["open_positions_marked"]


def test_matrix_is_frozen():
    matrix = _spec()["matrix"]
    assert matrix["cohorts"] == ["A", "B"]
    assert matrix["delay_seconds"] == 30
    assert matrix["sizing_modes"] == [
        "fixed_stake",
        "fixed_fraction",
        "risk_to_stop",
    ]
    assert matrix["profile"] == "frictionless"
    assert matrix["exit_policy"] == "first_sell"


def test_delay_is_one_of_the_stage_one_delays():
    stage_one_delays = _sizing_spec()["delays_seconds"]
    assert _spec()["matrix"]["delay_seconds"] in stage_one_delays


def test_metric_definitions_are_frozen():
    metrics = _spec()["metrics"]
    assert metrics["drawdown"] == ["vs_base_bankroll", "vs_running_peak"]
    assert "base_usd + cumulative realised net" in metrics["equity"]
    assert "unresolved exits book zero" in metrics["equity"]
    assert "entry_cost_usd" in metrics["utilisation"]
    assert "/ equity_t" in metrics["utilisation"]
    assert "exits before entries at equal ts" in metrics["concurrency"]
    assert "UTC exit date" in metrics["daily_returns"]
    assert "dates without exits omitted" in metrics["daily_returns"]
    assert metrics["time_weighted_mean_utilisation"] == (
        "sum(utilisation_i * duration_i) / sum(duration_i) over event intervals"
    )


def test_policies_are_frozen():
    spec = _spec()
    assert spec["unresolved_policy"] == "counted_with_zero_net"
    assert spec["fees"] == "null_not_available"
    assert spec["empty_day_policy"] == "omit_dates_without_exits"
    assert spec["tie_break"] == "(exit_ts, wallet, token_id)"
    assert spec["value_column"] == "net_pnl_excl_fees_usd"


def test_hash_is_stable_and_matches_the_note():
    spec = _spec()
    first = preregistration_hash(spec)
    reloaded = json.loads(SPEC_PATH.read_text(encoding="utf-8"))
    assert preregistration_hash(reloaded) == first
    assert "sha256:" + first == PINNED_HASH
    note = NOTE_PATH.read_text(encoding="utf-8")
    matches = HASH_TOKEN.findall(note)
    assert len(matches) == 1
    assert matches[0] == PINNED_HASH


def test_key_order_does_not_change_the_hash():
    spec = _spec()
    reordered = dict(reversed(list(spec.items())))
    assert preregistration_hash(reordered) == preregistration_hash(spec)


def test_changed_base_changes_the_hash():
    spec = _spec()
    altered = copy.deepcopy(spec)
    altered["capital"]["base_usd"] = 50_000.0
    assert preregistration_hash(altered) != preregistration_hash(spec)


def test_extra_sizing_mode_changes_the_hash():
    spec = _spec()
    altered = copy.deepcopy(spec)
    altered["matrix"]["sizing_modes"].append("kelly")
    assert preregistration_hash(altered) != preregistration_hash(spec)


def test_changed_profile_changes_the_hash():
    spec = _spec()
    altered = copy.deepcopy(spec)
    altered["matrix"]["profile"] = "conservative"
    assert preregistration_hash(altered) != preregistration_hash(spec)


def test_note_carries_no_profitability_wording():
    prose = HASH_TOKEN.sub("", NOTE_PATH.read_text(encoding="utf-8")).lower()
    found = [word for word in FORBIDDEN_NOTE_WORDS if word in prose]
    assert found == []


def test_note_states_the_diagnostic_boundary():
    note = NOTE_PATH.read_text(encoding="utf-8").lower()
    assert "diagnostic" in note
    assert "not" in note
    assert "no claim" in note
