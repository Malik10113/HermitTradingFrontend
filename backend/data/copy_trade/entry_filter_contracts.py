"""Frozen contracts for the Stage 3 copy-trade entry-filter study.

This module is the seam the Stage 3 leaves import. It holds only the frozen
constants, the loaded registration and the validation that keeps the JSON and
the module in step; it deliberately carries no behaviour. Filtering, expanding
selection, bootstrap and the runner are implemented by later atoms.

Every constant here mirrors
``docs/copy_trade_entry_filter_preregistration_2026-12-06.json``. The loader
rejects any document whose schema, families, band labels, modes, cohort modes,
delays, cluster column or value column drift from these constants, so a change
to a frozen mode cannot be smuggled in through the JSON alone.

The leakage rule is part of the contract: only ``signal_price`` (pre-decision)
and ``wallet_settlement_roi`` (point-in-time) may be filtered on. Post-delay
columns such as ``entry_price_bucket`` and ``copy_entry_vwap`` are never filter
fields, and neither appears in this module.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

from backend.data.copy_trade.sltp_contracts import (
    MIN_SELECTION_TRADES as _SHARED_MIN_SELECTION_TRADES,
)
from backend.data.factors.preregistration import (
    preregistration_hash as _preregistration_hash,
)

__all__ = [
    "REPO_ROOT",
    "REGISTRATION_PATH",
    "SCHEMA",
    "FILTER_FAMILIES",
    "FILTER_FIELD",
    "PRICE_BANDS",
    "WALLET_ROI_BANDS",
    "DISPLAY_LABEL",
    "SELECTION_MODES",
    "PRIMARY_MODE",
    "COHORT_MODES",
    "MIN_SELECTION_TRADES",
    "DELAYS_SECONDS",
    "CLUSTER_COLUMN",
    "BOOTSTRAP",
    "VALUE_COLUMN",
    "MISSING_DATA_POLICY",
    "load_registration",
    "registration_hash",
]

REPO_ROOT: Path = Path(__file__).resolve().parents[3]
REGISTRATION_PATH: Path = (
    REPO_ROOT / "docs/copy_trade_entry_filter_preregistration_2026-12-06.json"
)
SCHEMA = "copy_trade_entry_filter_preregistration_v1"

FILTER_FAMILIES: tuple[str, ...] = ("price_band", "wallet_roi")
FILTER_FIELD: dict[str, str] = {
    "price_band": "signal_price",
    "wallet_roi": "wallet_settlement_roi",
}

#: ``(label, low, high)``; membership is ``low <= x < high``, ``None`` is an
#: open end. The final price band is closed on the right so ``x == 1.0`` lands
#: in ``p090_100``.
PRICE_BANDS: tuple[tuple[str, float | None, float | None], ...] = (
    ("p000_010", 0.0, 0.1),
    ("p010_025", 0.1, 0.25),
    ("p025_050", 0.25, 0.5),
    ("p050_075", 0.5, 0.75),
    ("p075_090", 0.75, 0.9),
    ("p090_100", 0.9, 1.0),
)
WALLET_ROI_BANDS: tuple[tuple[str, float | None, float | None], ...] = (
    ("roi_le_m20", None, -0.2),
    ("roi_m20_000", -0.2, 0.0),
    ("roi_000_020", 0.0, 0.2),
    ("roi_020_050", 0.2, 0.5),
    ("roi_gt_050", 0.5, None),
)

#: Human labels for the frozen band ids.  The ids are stable keys in the
#: registration and the artifact; a note prints these instead.  Each label
#: restates the implemented membership ``low <= x < high`` (the final price
#: band is closed on the right), never a looser reading of the id.
DISPLAY_LABEL: dict[str, str] = {
    "p000_010": "0.00 <= p < 0.10",
    "p010_025": "0.10 <= p < 0.25",
    "p025_050": "0.25 <= p < 0.50",
    "p050_075": "0.50 <= p < 0.75",
    "p075_090": "0.75 <= p < 0.90",
    "p090_100": "0.90 <= p <= 1.00",
    "roi_le_m20": "ROI < -20%",
    "roi_m20_000": "-20% <= ROI < 0%",
    "roi_000_020": "0% <= ROI < 20%",
    "roi_020_050": "20% <= ROI < 50%",
    "roi_gt_050": "ROI >= 50%",
}

SELECTION_MODES: tuple[str, ...] = ("expanding", "full_sample")
PRIMARY_MODE = "expanding"
#: Cohort B is a fixed hindsight wallet set with no per-month decision point,
#: so only the full-sample (in-sample upper bound) mode is registered for it.
COHORT_MODES: dict[str, tuple[str, ...]] = {
    "A": ("expanding", "full_sample"),
    "B": ("full_sample",),
}
MIN_SELECTION_TRADES: int = 10
DELAYS_SECONDS: tuple[int, ...] = (0, 1, 5, 10, 15, 20, 30)
CLUSTER_COLUMN = "condition_id"
BOOTSTRAP: dict[str, Any] = {
    "n_boot": 1000,
    "seed": 0,
    "alpha": 0.05,
    "delay_seconds": 30,
}
VALUE_COLUMN = "net_pnl_excl_fees_usd"
MISSING_DATA_POLICY: dict[str, str] = {
    "unknown_feature": "exclude",
    "insufficient_history": "exclude",
    "unresolved_outcome": "counted_not_zeroed",
}

# One shared ceiling with the Stage 2 sizing/SLTP registration: ten closed
# trades is the smallest history a selection rule may act on.
assert MIN_SELECTION_TRADES == _SHARED_MIN_SELECTION_TRADES

_BANDS_BY_FAMILY: dict[str, tuple[tuple[str, float | None, float | None], ...]] = {
    "price_band": PRICE_BANDS,
    "wallet_roi": WALLET_ROI_BANDS,
}


def _bands(value: Any, family: str) -> list[tuple[str, Any, Any]]:
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"families.{family}.bands: expected a list")
    parsed: list[tuple[str, Any, Any]] = []
    for index, entry in enumerate(value):
        if not isinstance(entry, Mapping):
            raise ValueError(f"families.{family}.bands[{index}]: not an object")
        label = entry.get("label")
        if not isinstance(label, str):
            raise ValueError(f"families.{family}.bands[{index}]: bad label")
        parsed.append((label, entry.get("low"), entry.get("high")))
    return parsed


def _assert_equal(actual: Any, expected: Any, path: str) -> None:
    if actual != expected:
        raise ValueError(f"{path}: {actual!r} != frozen {expected!r}")


def _validate(spec: Mapping[str, Any]) -> None:
    schema = spec.get("schema")
    if schema != SCHEMA:
        raise ValueError(f"schema is {schema!r}, expected {SCHEMA!r}")

    families = spec.get("families")
    if not isinstance(families, Mapping):
        raise ValueError("families: expected an object")
    # Rejecting an added or missing family is the point: the grid is one family
    # at a time, and each family owns exactly one field.
    _assert_equal(tuple(sorted(families)), tuple(sorted(FILTER_FAMILIES)), "families")
    for family in FILTER_FAMILIES:
        entry = families[family]
        if not isinstance(entry, Mapping):
            raise ValueError(f"families.{family}: expected an object")
        _assert_equal(entry.get("field"), FILTER_FIELD[family], f"families.{family}.field")
        _assert_equal(
            _bands(entry.get("bands"), family),
            list(_BANDS_BY_FAMILY[family]),
            f"families.{family}.bands",
        )

    estimation = spec.get("estimation")
    if not isinstance(estimation, Mapping):
        raise ValueError("estimation: expected an object")
    _assert_equal(tuple(estimation.get("modes", ())), SELECTION_MODES, "estimation.modes")
    _assert_equal(
        estimation.get("primary_mode"), PRIMARY_MODE, "estimation.primary_mode"
    )
    cohort_modes = estimation.get("cohort_modes")
    if not isinstance(cohort_modes, Mapping):
        raise ValueError("estimation.cohort_modes: expected an object")
    _assert_equal(
        tuple(sorted(cohort_modes)), tuple(sorted(COHORT_MODES)), "estimation.cohort_modes"
    )
    for cohort, modes in COHORT_MODES.items():
        # A mode is permitted only where its cohort registers it: cohort B has
        # no per-month decision point, so expanding is not legal there.
        _assert_equal(
            tuple(cohort_modes[cohort]), modes, f"estimation.cohort_modes.{cohort}"
        )
    _assert_equal(
        tuple(estimation.get("delays_seconds", ())), DELAYS_SECONDS, "estimation.delays_seconds"
    )
    _assert_equal(estimation.get("cluster"), CLUSTER_COLUMN, "estimation.cluster")
    _assert_equal(
        estimation.get("min_selection_trades"),
        MIN_SELECTION_TRADES,
        "estimation.min_selection_trades",
    )
    _assert_equal(estimation.get("bootstrap"), BOOTSTRAP, "estimation.bootstrap")

    _assert_equal(spec.get("value_column"), VALUE_COLUMN, "value_column")
    _assert_equal(
        spec.get("missing_data_policy"), MISSING_DATA_POLICY, "missing_data_policy"
    )


def load_registration(path: Path | None = None) -> dict[str, Any]:
    """Load the frozen JSON, validate it against the constants, return the dict."""

    target = REGISTRATION_PATH if path is None else Path(path)
    spec = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(spec, dict):
        raise ValueError(f"{target}: registration root is not an object")
    try:
        _validate(spec)
    except ValueError as error:  # name the file once, keep the field path
        raise ValueError(f"{target}: {error}") from None
    return spec


def registration_hash(spec: Mapping[str, Any]) -> str:
    """Delegate to backend.data.factors.preregistration.preregistration_hash."""

    return _preregistration_hash(spec)
