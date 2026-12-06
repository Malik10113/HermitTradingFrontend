"""Pins the frozen Stage 3 entry-filter registration and its module constants.

Offline only: reads the two checked-in study files and the repository's
canonical-JSON hash helper. Nothing here touches the network, ``var/``, the
clock or ``random``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from backend.data.copy_trade import entry_filter_contracts as contracts
from backend.data.factors.preregistration import preregistration_hash
from backend.data.copy_trade.sltp_contracts import MIN_SELECTION_TRADES as SHARED_MIN

REPO_ROOT = Path(__file__).resolve().parents[2]
SPEC_PATH = (
    REPO_ROOT
    / "docs"
    / "copy_trade_entry_filter_preregistration_2026-12-06.json"
)
NOTE_PATH = (
    REPO_ROOT
    / "docs"
    / "COPY_TRADE_ENTRY_FILTER_PREREGISTRATION_2026-12-06.md"
)

HASH_TOKEN = re.compile(r"sha256:[0-9a-f]{64}")
PINNED_HASH = (
    "sha256:be0d9f5d9055c06df03db7f13ce1e41e83ebf56c3eb2f6b05db8928d5a6d5ae3"
)


def _spec() -> dict:
    return json.loads(SPEC_PATH.read_text(encoding="utf-8"))


def _write_mutated(tmp_path: Path, mutate) -> Path:
    document = json.loads(json.dumps(_spec()))
    mutate(document)
    target = tmp_path / "registration.json"
    target.write_text(json.dumps(document), encoding="utf-8")
    return target


def test_module_constants_are_frozen():
    assert contracts.SCHEMA == "copy_trade_entry_filter_preregistration_v1"
    assert contracts.FILTER_FAMILIES == ("price_band", "wallet_roi")
    assert contracts.FILTER_FIELD == {
        "price_band": "signal_price",
        "wallet_roi": "wallet_settlement_roi",
    }
    assert contracts.SELECTION_MODES == ("expanding", "full_sample")
    assert contracts.COHORT_MODES == {
        "A": ("expanding", "full_sample"),
        "B": ("full_sample",),
    }
    assert contracts.DELAYS_SECONDS == (0, 1, 5, 10, 15, 20, 30)
    assert contracts.CLUSTER_COLUMN == "condition_id"
    assert contracts.VALUE_COLUMN == "net_pnl_excl_fees_usd"
    assert contracts.BOOTSTRAP == {
        "n_boot": 1000,
        "seed": 0,
        "alpha": 0.05,
        "delay_seconds": 30,
    }


def test_min_selection_trades_matches_the_shared_constant():
    assert SHARED_MIN == 10
    assert contracts.MIN_SELECTION_TRADES == SHARED_MIN


def test_registration_path_resolves_from_the_repo_root():
    assert contracts.REGISTRATION_PATH == SPEC_PATH
    assert contracts.REGISTRATION_PATH.parent == REPO_ROOT / "docs"


def test_registration_bands_equal_the_module_constants():
    spec = _spec()
    price = [
        (entry["label"], entry["low"], entry["high"])
        for entry in spec["families"]["price_band"]["bands"]
    ]
    roi = [
        (entry["label"], entry["low"], entry["high"])
        for entry in spec["families"]["wallet_roi"]["bands"]
    ]
    assert tuple(price) == contracts.PRICE_BANDS
    assert tuple(roi) == contracts.WALLET_ROI_BANDS
    assert spec["families"]["price_band"]["field"] == contracts.FILTER_FIELD["price_band"]
    assert spec["families"]["wallet_roi"]["field"] == contracts.FILTER_FIELD["wallet_roi"]


def test_every_registered_band_has_a_matching_display_label():
    spec = _spec()
    registered = [
        entry["label"]
        for family in contracts.FILTER_FAMILIES
        for entry in spec["families"][family]["bands"]
    ]
    assert set(contracts.DISPLAY_LABEL) == set(registered)

    # The display text restates the implemented membership: every band is
    # ``low <= x < high`` except the last price band, which is closed right.
    assert contracts.DISPLAY_LABEL["p000_010"] == "0.00 <= p < 0.10"
    assert contracts.DISPLAY_LABEL["p090_100"] == "0.90 <= p <= 1.00"
    assert contracts.DISPLAY_LABEL["roi_le_m20"] == "ROI < -20%"
    assert contracts.DISPLAY_LABEL["roi_m20_000"] == "-20% <= ROI < 0%"
    assert contracts.DISPLAY_LABEL["roi_000_020"] == "0% <= ROI < 20%"
    assert contracts.DISPLAY_LABEL["roi_020_050"] == "20% <= ROI < 50%"
    assert contracts.DISPLAY_LABEL["roi_gt_050"] == "ROI >= 50%"


def test_price_bands_tile_the_unit_interval_and_close_at_one():
    bands = contracts.PRICE_BANDS
    assert bands[0][1] == 0.0
    assert bands[-1][2] == 1.0
    for left, right in zip(bands, bands[1:]):
        assert left[2] == right[1]


def test_hash_equals_canonical_json_hash():
    spec = _spec()
    assert PINNED_HASH == "sha256:" + preregistration_hash(spec)
    assert contracts.registration_hash(spec) == preregistration_hash(spec)


def test_note_has_exactly_one_hash_matching_canonical_json():
    note = NOTE_PATH.read_text(encoding="utf-8")
    matches = HASH_TOKEN.findall(note)
    assert len(matches) == 1
    assert matches[0] == PINNED_HASH
    assert matches[0] == "sha256:" + preregistration_hash(_spec())


def test_load_registration_accepts_the_frozen_document():
    spec = contracts.load_registration()
    assert spec["schema"] == contracts.SCHEMA
    assert spec["status"] == "frozen"


def test_changing_a_frozen_mode_makes_the_loader_raise(tmp_path):
    def mutate(document):
        document["estimation"]["modes"] = ["expanding"]

    with pytest.raises(ValueError, match="estimation.modes"):
        contracts.load_registration(_write_mutated(tmp_path, mutate))


def test_changing_the_primary_mode_makes_the_loader_raise(tmp_path):
    def mutate(document):
        document["estimation"]["primary_mode"] = "full_sample"

    with pytest.raises(ValueError, match="estimation.primary_mode"):
        contracts.load_registration(_write_mutated(tmp_path, mutate))


def test_adding_a_family_makes_the_loader_raise(tmp_path):
    def mutate(document):
        document["families"]["league"] = {
            "field": "league",
            "bands": [{"label": "epl", "low": None, "high": None}],
        }

    with pytest.raises(ValueError, match="families"):
        contracts.load_registration(_write_mutated(tmp_path, mutate))


def test_unregistered_band_label_makes_the_loader_raise(tmp_path):
    def mutate(document):
        document["families"]["price_band"]["bands"][0]["label"] = "p000_005"

    with pytest.raises(ValueError, match=r"families\.price_band\.bands"):
        contracts.load_registration(_write_mutated(tmp_path, mutate))


def test_unknown_roi_band_label_makes_the_loader_raise(tmp_path):
    def mutate(document):
        document["families"]["wallet_roi"]["bands"].append(
            {"label": "roi_gt_100", "low": 1.0, "high": None}
        )

    with pytest.raises(ValueError, match=r"families\.wallet_roi\.bands"):
        contracts.load_registration(_write_mutated(tmp_path, mutate))


def test_changing_the_cluster_column_makes_the_loader_raise(tmp_path):
    def mutate(document):
        document["estimation"]["cluster"] = "wallet"

    with pytest.raises(ValueError, match="estimation.cluster"):
        contracts.load_registration(_write_mutated(tmp_path, mutate))


def test_module_cluster_constant_drift_makes_the_loader_raise(tmp_path, monkeypatch):
    monkeypatch.setattr(contracts, "CLUSTER_COLUMN", "wallet")
    with pytest.raises(ValueError, match="estimation.cluster"):
        contracts.load_registration(SPEC_PATH)


def test_cohort_modes_gate_every_delayed_mode(tmp_path):
    # Cohort B is full-sample only: an expanding entry for B is rejected, and
    # every registered mode is legal exactly where COHORT_MODES permits it.
    assert "expanding" not in contracts.COHORT_MODES["B"]
    assert "expanding" in contracts.COHORT_MODES["A"]

    def mutate(document):
        document["estimation"]["cohort_modes"]["B"] = ["expanding", "full_sample"]

    with pytest.raises(ValueError, match=r"estimation\.cohort_modes\.B"):
        contracts.load_registration(_write_mutated(tmp_path, mutate))

    for cohort, modes in contracts.COHORT_MODES.items():
        for mode in modes:
            assert mode in contracts.SELECTION_MODES, (cohort, mode)


def test_changing_delays_or_value_column_makes_the_loader_raise(tmp_path):
    def drop_delay(document):
        document["estimation"]["delays_seconds"] = [0, 1, 5, 10, 15, 20]

    with pytest.raises(ValueError, match="estimation.delays_seconds"):
        contracts.load_registration(_write_mutated(tmp_path, drop_delay))

    def rename_value(document):
        document["value_column"] = "net_pnl_usd"

    with pytest.raises(ValueError, match="value_column"):
        contracts.load_registration(_write_mutated(tmp_path, rename_value))


def test_leakage_columns_are_absent_from_the_registration():
    serialised = SPEC_PATH.read_text(encoding="utf-8")
    for forbidden in ("entry_price_bucket", "copy_entry_vwap"):
        assert forbidden not in serialised


def test_fees_are_null_not_estimated():
    assert _spec()["fees"] == "null_not_available"
