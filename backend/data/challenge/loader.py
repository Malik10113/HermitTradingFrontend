"""Firm-rule JSON loader (C1). Bodies owned by atom F1-E2; signatures frozen.

Firm JSON schema (``docs/challenge/firms/<firm>_<plan>.json``)::

    {"schema": "firm_rules_v1", "firm": "...", "plan": "...",
     "fields": {"<FirmRules field>": {"value": ..., "source_url": "...",
                "read_date": "YYYY-MM-DD", "tier": "1P", "note": "..."}},
     "conflicts": [{"field": "...", "values": [...], "sources": [...]}]}

Every key in ``fields`` must be a FirmRules field; a non-null value requires
``source_url`` and ``read_date``; ``value: null`` is ND. Required fields:
start_balance_usd, target_usd, max_drawdown_usd, drawdown_kind,
drawdown_lock_at_start, fee_rate. Violations raise RulesError naming the field.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from backend.data.challenge.rules import FirmRules


class RulesError(ValueError):
    pass


def rules_hash(doc: Any) -> str:
    """sha256 hex of json.dumps(doc, sort_keys=True, separators=(",", ":"))."""
    raise NotImplementedError


def load_rules(path: str | Path) -> FirmRules:
    raise NotImplementedError


def load_conflicts(path: str | Path) -> list[dict[str, Any]]:
    """The ``conflicts`` list, for the convention grid."""
    raise NotImplementedError
