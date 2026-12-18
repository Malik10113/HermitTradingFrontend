"""Firm-rules loader: the sourced Funding Predicts 10K file and RulesError cases.

Bad documents are written to ``tmp_path``; the checked-in FP file is read in
place and never modified. No network, no sibling repository.
"""

from __future__ import annotations

import copy
import dataclasses
import json
from pathlib import Path

import pytest

from backend.data.challenge.loader import (
    REQUIRED_FIELDS,
    RULE_FIELDS,
    RulesError,
    load_conflicts,
    load_rules,
    rules_hash,
)
from backend.data.challenge.rules import FirmRules

REPO_ROOT = Path(__file__).resolve().parents[2]
FP_PATH = REPO_ROOT / "docs" / "challenge" / "firms" / "fundingpredicts_10k.json"
PURCHASE = "https://fundingpredicts.com/purchase"


def _fp_doc() -> dict:
    return json.loads(FP_PATH.read_text(encoding="utf-8"))


def _base_doc() -> dict:
    """Minimal valid document: every required field, each sourced."""
    src = {"source_url": PURCHASE, "read_date": "2026-12-18", "tier": "1P"}
    return {
        "schema": "firm_rules_v1",
        "firm": "Test Firm",
        "plan": "Test Plan",
        "fields": {
            "start_balance_usd": {"value": 10000, **src},
            "target_usd": {"value": 600, **src},
            "max_drawdown_usd": {"value": 400, **src},
            "drawdown_kind": {"value": "trailing_eod", **src},
            "drawdown_lock_at_start": {"value": True, **src},
            "fee_rate": {"value": 0.05, **src},
        },
    }


def _write(tmp_path: Path, doc: dict, name: str = "rules.json") -> Path:
    p = tmp_path / name
    p.write_text(json.dumps(doc), encoding="utf-8")
    return p


def test_rule_fields_are_the_firmrules_value_fields():
    names = {f.name for f in dataclasses.fields(FirmRules)}
    assert set(RULE_FIELDS) == names - {"firm", "plan", "rules_hash", "sources"}
    assert set(REQUIRED_FIELDS) <= set(RULE_FIELDS)


def test_fp_file_loads_with_sourced_values():
    rules = load_rules(FP_PATH)
    assert isinstance(rules, FirmRules)
    assert rules.firm == "Funding Predicts"
    assert rules.plan == "Standard 10K"
    assert rules.start_balance_usd == 10000.0
    assert rules.target_usd == 600.0
    assert rules.max_drawdown_usd == 400.0
    assert rules.drawdown_kind == "trailing_eod"
    assert rules.drawdown_lock_at_start is True
    assert rules.fee_rate == 0.05
    assert rules.challenge_fee_usd == 85.0
    assert rules.daily_loss_usd == 200.0
    assert rules.max_days == 45
    assert rules.entry_cap == 0.85
    assert rules.entry_floor is None  # ND: first-party states only a cap
    assert rules.max_shares_per_event == 750.0
    assert rules.consistency_best_day_share == 0.5


def test_fp_every_field_has_sources_and_non_null_values_have_url_and_date():
    doc = _fp_doc()
    rules = load_rules(FP_PATH)
    assert set(doc["fields"]) <= set(RULE_FIELDS)
    assert set(rules.sources) == set(doc["fields"])
    for name, raw in doc["fields"].items():
        sourced = rules.sources[name]
        assert sourced.value == raw["value"], name
        if raw["value"] is not None:
            assert sourced.source_url and sourced.read_date, name
            assert sourced.read_date == "2026-12-18", name


def test_fp_required_fields_are_all_present():
    rules = load_rules(FP_PATH)
    for name in REQUIRED_FIELDS:
        assert rules.sources[name].value is not None, name


def test_fp_rules_hash_matches_canonical_document_hash():
    rules = load_rules(FP_PATH)
    assert rules.rules_hash == rules_hash(_fp_doc())
    assert rules.rules_hash == load_rules(FP_PATH).rules_hash
    assert len(rules.rules_hash) == 64


def test_hash_ignores_key_order_and_changes_with_a_value(tmp_path):
    base = _base_doc()
    reordered = {k: base[k] for k in reversed(list(base))}
    a = load_rules(_write(tmp_path, base, "a.json")).rules_hash
    b = load_rules(_write(tmp_path, reordered, "b.json")).rules_hash
    assert a == b

    changed = copy.deepcopy(base)
    changed["fields"]["target_usd"]["value"] = 650
    c = load_rules(_write(tmp_path, changed, "c.json")).rules_hash
    assert c != a


def test_conflicts_load_for_fp():
    conflicts = load_conflicts(FP_PATH)
    by_field = {c["field"]: c for c in conflicts}
    assert by_field["entry_cap"]["values"] == [0.85, 0.9]
    assert by_field["consistency_best_day_share"]["values"] == [0.5, 0.35]
    assert by_field["fee_rate"]["values"] == [0.05, 0.1]
    assert by_field["max_days"]["values"] == [45, 30]
    assert all(c["field"] in RULE_FIELDS for c in conflicts)
    assert all(c["sources"] for c in conflicts)


def test_conflicts_default_to_empty_list(tmp_path):
    assert load_conflicts(_write(tmp_path, _base_doc())) == []


def test_conflicts_entries_are_validated(tmp_path):
    doc = _base_doc()
    doc["conflicts"] = [{"field": "not_a_field", "values": [1, 2], "sources": [PURCHASE]}]
    with pytest.raises(RulesError, match="not_a_field"):
        load_conflicts(_write(tmp_path, doc))


def test_missing_required_field_names_the_field(tmp_path):
    doc = _base_doc()
    del doc["fields"]["target_usd"]
    with pytest.raises(RulesError, match="target_usd"):
        load_rules(_write(tmp_path, doc))


def test_required_field_null_names_the_field(tmp_path):
    doc = _base_doc()
    doc["fields"]["fee_rate"]["value"] = None
    with pytest.raises(RulesError, match="fee_rate"):
        load_rules(_write(tmp_path, doc))


def test_unknown_field_is_rejected(tmp_path):
    doc = _base_doc()
    doc["fields"]["bogus_field"] = {"value": 1, **{"source_url": PURCHASE, "read_date": "2026-12-18"}}
    with pytest.raises(RulesError, match="bogus_field"):
        load_rules(_write(tmp_path, doc))


def test_firm_and_plan_are_not_rule_fields(tmp_path):
    doc = _base_doc()
    doc["fields"]["firm"] = {"value": "X", "source_url": PURCHASE, "read_date": "2026-12-18"}
    with pytest.raises(RulesError, match="firm"):
        load_rules(_write(tmp_path, doc))


def test_unsourced_non_null_value_is_rejected(tmp_path):
    doc = _base_doc()
    del doc["fields"]["start_balance_usd"]["source_url"]
    with pytest.raises(RulesError, match="start_balance_usd"):
        load_rules(_write(tmp_path, doc))


def test_non_null_value_without_read_date_is_rejected(tmp_path):
    doc = _base_doc()
    del doc["fields"]["max_drawdown_usd"]["read_date"]
    with pytest.raises(RulesError, match="max_drawdown_usd"):
        load_rules(_write(tmp_path, doc))


def test_null_value_with_url_but_no_date_is_rejected(tmp_path):
    doc = _base_doc()
    doc["fields"]["entry_floor"] = {"value": None, "source_url": PURCHASE}
    with pytest.raises(RulesError, match="entry_floor"):
        load_rules(_write(tmp_path, doc))


def test_null_value_without_any_source_is_nd(tmp_path):
    doc = _base_doc()
    doc["fields"]["entry_floor"] = {"value": None}
    rules = load_rules(_write(tmp_path, doc))
    assert rules.entry_floor is None
    assert rules.sources["entry_floor"].value is None


def test_bad_read_date_is_rejected(tmp_path):
    doc = _base_doc()
    doc["fields"]["target_usd"]["read_date"] = "18/12/2026"
    with pytest.raises(RulesError, match="target_usd"):
        load_rules(_write(tmp_path, doc))


def test_bad_schema_is_rejected(tmp_path):
    doc = _base_doc()
    doc["schema"] = "firm_rules_v0"
    with pytest.raises(RulesError, match="schema"):
        load_rules(_write(tmp_path, doc))


def test_unknown_top_level_key_is_rejected(tmp_path):
    doc = _base_doc()
    doc["extra"] = {}
    with pytest.raises(RulesError, match="extra"):
        load_rules(_write(tmp_path, doc))


def test_bad_drawdown_kind_is_rejected(tmp_path):
    doc = _base_doc()
    doc["fields"]["drawdown_kind"]["value"] = "rolling"
    with pytest.raises(RulesError, match="drawdown_kind"):
        load_rules(_write(tmp_path, doc))


@pytest.mark.parametrize("field", ["entry_cap", "entry_floor", "consistency_best_day_share"])
@pytest.mark.parametrize("bad", [1.2, -0.1])
def test_price_out_of_range_is_rejected(tmp_path, field, bad):
    doc = _base_doc()
    doc["fields"][field] = {"value": bad, "source_url": PURCHASE, "read_date": "2026-12-18"}
    with pytest.raises(RulesError, match=field):
        load_rules(_write(tmp_path, doc))


@pytest.mark.parametrize("field", ["start_balance_usd", "max_drawdown_usd", "challenge_fee_usd"])
def test_negative_money_is_rejected(tmp_path, field):
    doc = _base_doc()
    doc["fields"][field] = {"value": -1, "source_url": PURCHASE, "read_date": "2026-12-18"}
    with pytest.raises(RulesError, match=field):
        load_rules(_write(tmp_path, doc))


@pytest.mark.parametrize("bad", [45.5, "45", True, 0])
def test_max_days_must_be_positive_int(tmp_path, bad):
    doc = _base_doc()
    doc["fields"]["max_days"] = {"value": bad, "source_url": PURCHASE, "read_date": "2026-12-18"}
    with pytest.raises(RulesError, match="max_days"):
        load_rules(_write(tmp_path, doc))


def test_drawdown_lock_must_be_boolean(tmp_path):
    doc = _base_doc()
    doc["fields"]["drawdown_lock_at_start"]["value"] = "yes"
    with pytest.raises(RulesError, match="drawdown_lock_at_start"):
        load_rules(_write(tmp_path, doc))


def test_boolean_is_not_a_money_value(tmp_path):
    doc = _base_doc()
    doc["fields"]["target_usd"]["value"] = True
    with pytest.raises(RulesError, match="target_usd"):
        load_rules(_write(tmp_path, doc))


def test_conflict_with_null_value_is_rejected(tmp_path):
    doc = _base_doc()
    doc["conflicts"] = [{"field": "fee_rate", "values": [0.05, None], "sources": [PURCHASE]}]
    with pytest.raises(RulesError, match="fee_rate"):
        load_conflicts(_write(tmp_path, doc))


def test_invalid_json_is_rejected(tmp_path):
    p = tmp_path / "broken.json"
    p.write_text("{not json", encoding="utf-8")
    with pytest.raises(RulesError, match="not valid JSON"):
        load_rules(p)


def test_missing_file_is_rejected(tmp_path):
    with pytest.raises(RulesError, match="not readable"):
        load_rules(tmp_path / "absent.json")
