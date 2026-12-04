"""Smoke and freeze checks for the sizing / SL-TP contracts.

These tests read only the checked-in registration and the contract module; they
never touch ``var/``, the sibling repository or the network. They pin the schema,
that the module constants match the frozen JSON, the canonical hash printed in
the note, and that the registration path resolves inside the repository.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from backend.data.copy_trade import sltp_contracts as contracts

NOTE_PATH = (
    contracts.REPO_ROOT
    / "docs/COPY_TRADE_SIZING_SLTP_PREREGISTRATION_2026-12-04.md"
)
SHA_PATTERN = re.compile(r"sha256:[0-9a-f]{64}")


@pytest.fixture(scope="module")
def spec() -> dict[str, Any]:
    return contracts.load_registration()


def test_load_registration_schema_and_constants(spec: dict[str, Any]) -> None:
    assert spec["schema"] == contracts.SCHEMA

    exits = spec["exits"]
    assert tuple(exits["stop_bps_grid"]) == contracts.STOP_BPS_GRID
    assert tuple(exits["take_bps_grid"]) == contracts.TAKE_BPS_GRID
    assert exits["tick"] == contracts.TICK
    assert tuple(exits["fill_models"]) == (
        contracts.FILL_MODELS[1],
        contracts.FILL_MODELS[2],
    )

    sizing = spec["sizing"]
    assert tuple(sizing["modes"]) == contracts.SIZING_MODES
    assert sizing["fixed_stake_usd"] == pytest.approx(
        contracts.SizingSpec(mode="fixed_stake").fixed_stake_usd
    )
    assert sizing["fraction"] == pytest.approx(
        contracts.SizingSpec(mode="fixed_fraction").fraction
    )
    assert sizing["risk_fraction"] == pytest.approx(
        contracts.SizingSpec(mode="risk_to_stop").risk_fraction
    )

    caps = sizing["caps"]
    defaults = contracts.SizingSpec(mode="fixed_stake")
    assert caps["max_position_fraction"] == pytest.approx(
        defaults.max_position_fraction
    )
    assert caps["signal_notional_fraction"] == pytest.approx(
        defaults.signal_notional_fraction
    )

    selection = spec["selection"]
    assert tuple(selection["methods"]) == contracts.SELECTION_METHODS
    assert selection["min_closed_trades"] == contracts.MIN_SELECTION_TRADES
    assert spec["baseline"]["fill_model"] == contracts.FILL_MODELS[0]
    assert tuple(spec["profiles"]) == contracts.PROFILES


def test_registration_hash_matches_note(spec: dict[str, Any]) -> None:
    digest = contracts.registration_hash(spec)
    note = NOTE_PATH.read_text(encoding="utf-8")
    matches = SHA_PATTERN.findall(note)
    assert len(matches) == 1, matches
    assert matches[0] == f"sha256:{digest}"


def test_repository_paths_resolve() -> None:
    assert (contracts.REPO_ROOT / "backend/data/copy_trade/sltp_contracts.py").is_file()
    assert contracts.REPO_ROOT == Path(__file__).resolve().parents[2]
    assert contracts.REGISTRATION_PATH.is_file()
    assert contracts.REGISTRATION_PATH.parent == contracts.REPO_ROOT / "docs"
    assert json.loads(contracts.REGISTRATION_PATH.read_text()) == contracts.load_registration()
