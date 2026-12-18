"""Firm-rule JSON loader (C1). Bodies owned by atom F1-E2; signatures frozen.

Firm JSON schema (``docs/challenge/firms/<firm>_<plan>.json``)::

    {"schema": "firm_rules_v1", "firm": "...", "plan": "...",
     "fields": {"<FirmRules field>": {"value": ..., "source_url": "...",
                "read_date": "YYYY-MM-DD", "tier": "1P", "note": "..."}},
     "conflicts": [{"field": "...", "values": [...], "sources": [...], "note": "..."}],
     "unmodelled_conflicts": [{"topic": "...", "values": [...], "sources": [...], "note": "..."}]}

Every key in ``fields`` must be a FirmRules field; a non-null value requires
``source_url`` and ``read_date``; ``value: null`` is ND. Required fields:
start_balance_usd, target_usd, max_drawdown_usd, drawdown_kind,
drawdown_lock_at_start, fee_rate. ``start_balance_usd``, ``target_usd`` and
``max_drawdown_usd`` must be > 0; other money fields must be >= 0.
``conflicts`` entries may carry an optional ``note`` (e.g. to mark a value as
derived). ``unmodelled_conflicts`` records open conflicts the FirmRules fields
cannot represent (topic is free text); read them with
``load_unmodelled_conflicts``. Violations raise RulesError naming the field.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import date
from pathlib import Path
from typing import Any, get_args

from backend.data.challenge.rules import DrawdownKind, FirmRules, Sourced


class RulesError(ValueError):
    pass


SCHEMA = "firm_rules_v1"

# Every FirmRules field a firm JSON may carry in ``fields``. ``firm``, ``plan``,
# ``rules_hash`` and ``sources`` are not rule values and are not accepted there.
RULE_FIELDS: tuple[str, ...] = (
    "start_balance_usd",
    "target_usd",
    "max_drawdown_usd",
    "drawdown_kind",
    "drawdown_lock_at_start",
    "fee_rate",
    "challenge_fee_usd",
    "daily_loss_usd",
    "max_days",
    "entry_cap",
    "entry_floor",
    "max_shares_per_event",
    "consistency_best_day_share",
    "extension_days",
    "extension_window_days",
    "extension_requires_breakeven",
)
REQUIRED_FIELDS: tuple[str, ...] = (
    "start_balance_usd",
    "target_usd",
    "max_drawdown_usd",
    "drawdown_kind",
    "drawdown_lock_at_start",
    "fee_rate",
)

_TOP_KEYS = frozenset({"schema", "firm", "plan", "fields", "conflicts", "unmodelled_conflicts"})
_ENTRY_KEYS = frozenset({"value", "source_url", "read_date", "tier", "note"})
_CONFLICT_REQUIRED = frozenset({"field", "values", "sources"})
_CONFLICT_OPTIONAL = frozenset({"note"})
_UNMODELLED_KEYS = frozenset({"topic", "values", "sources", "note"})
_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")

_KIND_VALUES = frozenset(get_args(DrawdownKind))
_BOOL_FIELDS = frozenset({"drawdown_lock_at_start", "extension_requires_breakeven"})
_KIND_FIELDS = frozenset({"drawdown_kind"})
_INT_FIELDS = frozenset({"max_days", "extension_days", "extension_window_days"})
_UNIT_FIELDS = frozenset({"entry_cap", "entry_floor", "consistency_best_day_share"})  # in [0, 1]
_POSITIVE_MONEY_FIELDS = frozenset({"start_balance_usd", "target_usd", "max_drawdown_usd"})  # > 0
_MONEY_FIELDS = frozenset(
    {"start_balance_usd", "target_usd", "max_drawdown_usd", "challenge_fee_usd", "daily_loss_usd"}
)  # >= 0 unless in _POSITIVE_MONEY_FIELDS
_NONNEG_FIELDS = frozenset({"fee_rate", "max_shares_per_event"})  # >= 0


def rules_hash(doc: Any) -> str:
    """sha256 hex of json.dumps(doc, sort_keys=True, separators=(",", ":"))."""
    canonical = json.dumps(doc, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _read_doc(path: str | Path) -> Any:
    p = Path(path)
    try:
        text = p.read_text(encoding="utf-8")
    except OSError as exc:
        raise RulesError(f"firm rules file not readable: {p} ({exc.strerror or exc})") from exc
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise RulesError(f"firm rules file is not valid JSON: {p}: {exc}") from exc


def _typed(field: str, value: Any) -> Any:
    """Validate one non-null value for ``field`` and return it in its canonical type."""
    if field in _BOOL_FIELDS:
        if not isinstance(value, bool):
            raise RulesError(f"{field}: expected true or false, got {value!r}")
        return value
    if field in _KIND_FIELDS:
        if not isinstance(value, str) or value not in _KIND_VALUES:
            raise RulesError(f"{field}: must be one of {sorted(_KIND_VALUES)}, got {value!r}")
        return value
    if field in _INT_FIELDS:
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise RulesError(f"{field}: expected a positive integer number of days, got {value!r}")
        return value
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RulesError(f"{field}: expected a number, got {type(value).__name__}")
    v = float(value)
    if not math.isfinite(v):
        raise RulesError(f"{field}: must be finite, got {value!r}")
    if field in _UNIT_FIELDS:
        if not 0.0 <= v <= 1.0:
            raise RulesError(f"{field}: must be within [0, 1], got {v}")
    elif field in _POSITIVE_MONEY_FIELDS:
        if v <= 0.0:
            raise RulesError(f"{field}: must be > 0, got {v}")
    elif field in _MONEY_FIELDS or field in _NONNEG_FIELDS:
        if v < 0.0:
            raise RulesError(f"{field}: must be >= 0, got {v}")
    return v


def _opt_str(field: str, raw: dict[str, Any], key: str) -> str | None:
    v = raw.get(key)
    if v is None:
        return None
    if not isinstance(v, str) or not v.strip():
        raise RulesError(f"{field}: {key} must be a non-empty string")
    return v


def _check_url(field: str, url: Any) -> None:
    if not isinstance(url, str) or not (url.startswith("https://") or url.startswith("http://")):
        raise RulesError(f"{field}: source_url must be an http(s) URL, got {url!r}")


def _check_date(field: str, text: str) -> None:
    if not _DATE_RE.fullmatch(text):
        raise RulesError(f"{field}: read_date must be YYYY-MM-DD, got {text!r}")
    try:
        date.fromisoformat(text)
    except ValueError as exc:
        raise RulesError(f"{field}: read_date is not a valid date: {text!r}") from exc


def _sourced(field: str, raw: Any) -> Sourced:
    if not isinstance(raw, dict):
        raise RulesError(f"{field}: entry must be an object with 'value' and provenance")
    extra = set(raw) - _ENTRY_KEYS
    if extra:
        raise RulesError(f"{field}: unknown entry key(s): {', '.join(sorted(extra))}")
    if "value" not in raw:
        raise RulesError(f"{field}: missing 'value' (use null for ND)")
    url = _opt_str(field, raw, "source_url")
    read = _opt_str(field, raw, "read_date")
    tier = _opt_str(field, raw, "tier")
    note = _opt_str(field, raw, "note")
    if url is not None:
        _check_url(field, url)
    if read is not None:
        _check_date(field, read)
    value = raw["value"]
    if value is None:
        if url is not None and read is None:
            raise RulesError(f"{field}: source_url given without read_date")
        return Sourced(value=None, source_url=url, read_date=read, tier=tier, note=note)
    if url is None:
        raise RulesError(f"{field}: non-null value has no source_url")
    if read is None:
        raise RulesError(f"{field}: non-null value has no read_date")
    return Sourced(value=_typed(field, value), source_url=url, read_date=read, tier=tier, note=note)


def _check_conflict(index: int, entry: Any) -> None:
    where = f"conflicts[{index}]"
    if not isinstance(entry, dict):
        raise RulesError(f"{where}: must be an object")
    missing = _CONFLICT_REQUIRED - set(entry)
    extra = set(entry) - _CONFLICT_REQUIRED - _CONFLICT_OPTIONAL
    if missing or extra:
        raise RulesError(
            f"{where}: must have field, values, sources and optional note "
            f"(missing {sorted(missing)}, unknown {sorted(extra)})"
        )
    field = entry["field"]
    if not isinstance(field, str) or field not in RULE_FIELDS:
        raise RulesError(f"{where}: {field!r} is not a FirmRules field")
    values = entry["values"]
    if not isinstance(values, list) or len(values) < 2:
        raise RulesError(f"{field}: conflict values must be a list of at least two values")
    for v in values:
        if v is None:
            raise RulesError(f"{field}: conflict values must be non-null")
        _typed(field, v)
    sources = entry["sources"]
    if not isinstance(sources, list) or not sources:
        raise RulesError(f"{field}: conflict sources must be a non-empty list of URLs")
    for url in sources:
        _check_url(field, url)
    if "note" in entry:
        _opt_str(field, entry, "note")


_SCALAR_TYPES = (str, int, float, bool)


def _check_unmodelled(index: int, entry: Any) -> None:
    where = f"unmodelled_conflicts[{index}]"
    if not isinstance(entry, dict):
        raise RulesError(f"{where}: must be an object")
    if set(entry) != _UNMODELLED_KEYS:
        raise RulesError(
            f"{where}: must have exactly topic, values, sources, note (got {sorted(entry)})"
        )
    topic = entry["topic"]
    if not isinstance(topic, str) or not topic.strip():
        raise RulesError(f"{where}: topic must be a non-empty string")
    values = entry["values"]
    if not isinstance(values, list) or not values:
        raise RulesError(f"{where} ({topic}): values must be a non-empty list")
    for v in values:
        if v is None or not isinstance(v, _SCALAR_TYPES):
            raise RulesError(f"{where} ({topic}): values must be non-null scalars, got {v!r}")
    sources = entry["sources"]
    if not isinstance(sources, list) or not sources:
        raise RulesError(f"{where} ({topic}): sources must be a non-empty list of URLs")
    for url in sources:
        _check_url(f"{where} ({topic})", url)
    if not isinstance(entry["note"], str) or not entry["note"].strip():
        raise RulesError(f"{where} ({topic}): note must be a non-empty string")


def _build(doc: Any) -> FirmRules:
    """Validate the whole firm document and build its FirmRules."""
    if not isinstance(doc, dict):
        raise RulesError("firm rules document must be a JSON object")
    unknown_top = set(doc) - _TOP_KEYS
    if unknown_top:
        raise RulesError(f"unknown top-level key(s): {', '.join(sorted(unknown_top))}")
    if doc.get("schema") != SCHEMA:
        raise RulesError(f"schema must be {SCHEMA!r}, got {doc.get('schema')!r}")
    for key in ("firm", "plan"):
        v = doc.get(key)
        if not isinstance(v, str) or not v.strip():
            raise RulesError(f"{key}: must be a non-empty string")
    raw_fields = doc.get("fields")
    if not isinstance(raw_fields, dict):
        raise RulesError("fields: must be an object")
    unknown = sorted(set(raw_fields) - set(RULE_FIELDS))
    if unknown:
        raise RulesError(f"unknown field(s) in fields: {', '.join(unknown)}")

    sources: dict[str, Sourced] = {}
    for name in raw_fields:
        sources[name] = _sourced(name, raw_fields[name])
    for name in REQUIRED_FIELDS:
        entry = sources.get(name)
        if entry is None or entry.value is None:
            raise RulesError(f"{name}: required field is missing or null (ND)")

    conflicts = doc.get("conflicts", [])
    if not isinstance(conflicts, list):
        raise RulesError("conflicts: must be a list")
    for i, entry in enumerate(conflicts):
        _check_conflict(i, entry)

    unmodelled = doc.get("unmodelled_conflicts", [])
    if not isinstance(unmodelled, list):
        raise RulesError("unmodelled_conflicts: must be a list")
    for i, entry in enumerate(unmodelled):
        _check_unmodelled(i, entry)

    def value(name: str) -> Any:
        entry = sources.get(name)
        return None if entry is None else entry.value

    return FirmRules(
        firm=doc["firm"],
        plan=doc["plan"],
        start_balance_usd=float(value("start_balance_usd")),
        target_usd=float(value("target_usd")),
        max_drawdown_usd=float(value("max_drawdown_usd")),
        drawdown_kind=value("drawdown_kind"),
        drawdown_lock_at_start=bool(value("drawdown_lock_at_start")),
        fee_rate=float(value("fee_rate")),
        challenge_fee_usd=value("challenge_fee_usd"),
        daily_loss_usd=value("daily_loss_usd"),
        max_days=value("max_days"),
        entry_cap=value("entry_cap"),
        entry_floor=value("entry_floor"),
        max_shares_per_event=value("max_shares_per_event"),
        consistency_best_day_share=value("consistency_best_day_share"),
        extension_days=value("extension_days"),
        extension_window_days=value("extension_window_days"),
        # ND keeps the conservative default: the extension needs breakeven.
        extension_requires_breakeven=(
            True
            if value("extension_requires_breakeven") is None
            else value("extension_requires_breakeven")
        ),
        rules_hash=rules_hash(doc),
        sources=sources,
    )


def load_rules(path: str | Path) -> FirmRules:
    return _build(_read_doc(path))


def load_conflicts(path: str | Path) -> list[dict[str, Any]]:
    """The ``conflicts`` list, for the convention grid."""
    doc = _read_doc(path)
    _build(doc)  # same validation and errors as load_rules
    return [dict(entry) for entry in doc.get("conflicts", [])]


def load_unmodelled_conflicts(path: str | Path) -> list[dict[str, Any]]:
    """The ``unmodelled_conflicts`` list: open conflicts no FirmRules field can hold.

    Empty when the document has none. Same validation and errors as ``load_rules``.
    """
    doc = _read_doc(path)
    _build(doc)
    return [dict(entry) for entry in doc.get("unmodelled_conflicts", [])]
