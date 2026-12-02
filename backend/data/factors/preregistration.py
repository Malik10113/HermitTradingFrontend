"""Pre-registered out-of-sample walk-forward specification.

The P0-b experiment states, *before* the run, which cohorts are compared,
against which baseline, over which months, and how multiplicity and overlapping
windows are handled.  Freezing that in a checked-in JSON file is what makes the
result a test rather than a search: every knob a later reader might suspect was
tuned after seeing the numbers is already written down here.

This module is the leaf that reads and validates that file.  It knows nothing
about panels, returns or statistics; it does not import the walk-forward
runner, reads no file except the one it is handed, and never looks at the clock.
The registered date is a literal in the document, not the day the loader ran.

Conventions
-----------
* Every validation failure raises :class:`PreregistrationError` (a
  ``ValueError``) whose message starts with the offending field path, for
  example ``hypotheses[1].horizon_months``.
* A ``bool`` is never accepted where an integer is required: ``True`` is not
  ``1``.
* ``NaN`` and ``Infinity`` are invalid JSON for this contract.  They are
  rejected while parsing, so a document that contains them cannot reach the
  validator at all.
* The hash is taken over the canonical form (:func:`canonicalise_preregistration`)
  so key order and whitespace in the file do not change the identity of the
  registration, but any semantic edit does.
* The ``evaluation`` block may also carry ``window_mode`` and
  ``outcome_months``.  A document that omits both is the contiguous window
  mode, which is what the first registration used; ``next_trading`` names the
  outcome months of a decision month whose calendar window spans a structural
  gap.
* ``excluded_months`` is the optional machine-readable list of months ruled
  out by rule: off-season, forward-window or sensitivity-only months that are
  absent from ``holdout_month_ends`` on purpose.  Writing them in the document
  keeps "excluded by rule" distinguishable from "missing", and lets the
  artifact print the exact labels it dropped.  An excluded label may also name
  an outcome month (an outcome month is not a decision month) but never a
  holdout decision month.
* The ``reference`` block is registered too: the null distribution the verdict
  reads its p-values from (Student-t, ``df = n_minus_1``) is part of the frozen
  contract, because switching the tail after seeing a t-statistic is a
  different test.

Nothing here claims a cohort is profitable or tradeable.  It records what will
be measured and how the decision will be made.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import math
import re
from pathlib import Path
from typing import Any, Mapping, Sequence

__all__ = [
    "SCHEMA_VERSION",
    "PreregistrationError",
    "canonicalise_preregistration",
    "holdout_month_ends",
    "hypotheses_for_family",
    "load_preregistration",
    "preregistration_hash",
    "validate_preregistration",
]


SCHEMA_VERSION = "walkforward_preregistration_v2"

_TOP_LEVEL_KEYS = (
    "schema_version",
    "id",
    "registered_utc",
    "hypotheses",
    "evaluation",
    "multiplicity",
    "overlap",
    "reference",
)

_HYPOTHESIS_KEYS = (
    "id",
    "cohort",
    "baseline",
    "metric",
    "direction",
    "horizon_months",
    "decision_delay_days",
    "family",
)

_EVALUATION_KEYS = ("holdout_month_ends",)
# Optional evaluation keys: a v2 document written before the gap-aware window
# existed carries neither, and must keep validating unchanged.
_EVALUATION_OPTIONAL_KEYS = ("window_mode", "outcome_months", "excluded_months")
_WINDOW_MODES = frozenset({"contiguous", "next_trading"})
_MULTIPLICITY_KEYS = ("family", "method", "alpha")
_OVERLAP_KEYS = ("method", "lag")
_REFERENCE_KEYS = ("distribution", "df")

_METRIC = "paired_month_mean_roi_diff"
_DIRECTION = "two_sided"
_MULTIPLICITY_METHODS = frozenset({"holm", "bh"})
_OVERLAP_METHOD = "newey_west"
_REFERENCE_DISTRIBUTION = "student_t"
_REFERENCE_DF = "n_minus_1"

_REGISTERED_UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


class PreregistrationError(ValueError):
    """A pre-registration document that cannot be honoured as written."""


# ---------------------------------------------------------------------------
# small typed helpers
# ---------------------------------------------------------------------------


def _error(path: str, message: str) -> PreregistrationError:
    return PreregistrationError(f"{path}: {message}")


def _require_mapping(value: Any, path: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise _error(path, f"expected an object, got {type(value).__name__}")
    return value


def _join(path: str, key: str) -> str:
    return f"{path}.{key}" if path else str(key)


def _check_keys(
    obj: Mapping[str, Any],
    expected: Sequence[str],
    path: str,
    *,
    optional: Sequence[str] = (),
) -> None:
    """Reject unknown fields and missing required ones.

    ``optional`` names fields that may be present but need not be.  Only the
    evaluation block uses it: ``window_mode`` and ``outcome_months`` were added
    to schema v2 after the first registration was frozen.
    """

    expected_set = set(expected)
    optional_set = set(optional)
    for key in obj:
        if key not in expected_set and key not in optional_set:
            raise _error(_join(path, key), "unknown field")
    for key in expected:
        if key not in obj:
            raise _error(_join(path, key), "missing required field")


def _require_str(value: Any, path: str, *, non_empty: bool = True) -> str:
    if not isinstance(value, str):
        raise _error(path, f"expected a string, got {type(value).__name__}")
    if non_empty and not value.strip():
        raise _error(path, "must be a non-empty string")
    return value


def _require_int(value: Any, path: str) -> int:
    # bool is a subclass of int; a boolean answer is not an integer answer.
    if isinstance(value, bool) or not isinstance(value, int):
        raise _error(path, f"expected an integer, got {type(value).__name__}")
    return value


def _require_real(value: Any, path: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _error(path, f"expected a number, got {type(value).__name__}")
    number = float(value)
    if not math.isfinite(number):
        raise _error(path, "must be finite")
    return number


# ---------------------------------------------------------------------------
# public API
# ---------------------------------------------------------------------------


def _reject_constant(token: str) -> Any:
    raise PreregistrationError(
        f"document: {token} is not valid JSON for a pre-registration"
    )


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Build one JSON object, refusing a repeated key.

    ``json`` keeps the last value for a duplicated key, which would let a
    document mean something other than what it prints.  A frozen registration
    cannot afford that ambiguity, and the ``outcome_months`` mapping is
    keyed by month label, so it is checked here as well as in the validator.
    """

    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise PreregistrationError(f"document: duplicate key {key!r}")
        obj[key] = value
    return obj


def load_preregistration(path: Path | str) -> dict[str, Any]:
    """Read and shape-check a pre-registration document.

    Cohort membership is *not* checked here: the caller owns the cohort
    vocabulary and passes it to :func:`validate_preregistration`.  Everything
    structural — keys, types, ranges, month ordering, hashing invariants — is
    checked, and ``NaN``/``Infinity`` are rejected at parse time.
    """

    text = Path(path).read_text(encoding="utf-8")
    try:
        spec = json.loads(
            text,
            parse_constant=_reject_constant,
            object_pairs_hook=_no_duplicate_keys,
        )
    except json.JSONDecodeError as exc:
        raise PreregistrationError(f"document: malformed JSON ({exc})") from exc
    if not isinstance(spec, dict):
        raise _error("document", f"expected a JSON object, got {type(spec).__name__}")

    validate_preregistration(spec, allowed_cohorts=None)
    return spec


def validate_preregistration(
    spec: Mapping[str, Any], *, allowed_cohorts: Sequence[str] | None
) -> None:
    """Validate ``spec`` in full; raise :class:`PreregistrationError` on the first defect.

    ``allowed_cohorts`` is the cohort vocabulary the caller can actually
    evaluate.  Pass ``None`` to skip only that membership test (used by the
    loader, which has no panel in hand).
    """

    spec = _require_mapping(spec, "document")
    _check_keys(spec, _TOP_LEVEL_KEYS, "")

    if spec["schema_version"] != SCHEMA_VERSION:
        raise _error(
            "schema_version",
            f"expected {SCHEMA_VERSION!r}, got {spec['schema_version']!r}",
        )
    _require_str(spec["id"], "id")

    registered = _require_str(spec["registered_utc"], "registered_utc")
    if not _REGISTERED_UTC_RE.match(registered):
        raise _error("registered_utc", "expected YYYY-MM-DD")
    # The shape check alone accepts impossible days (``2026-13-45``) and, on
    # 3.11+, the basic ``20261202`` form; the calendar itself decides.
    try:
        datetime.date.fromisoformat(registered)
    except ValueError:
        raise _error("registered_utc", f"{registered!r} is not a calendar date") from None

    allowed = None if allowed_cohorts is None else frozenset(allowed_cohorts)

    _validate_hypotheses(spec["hypotheses"], allowed)

    family_names = {h["family"] for h in spec["hypotheses"]}
    _validate_evaluation(spec["evaluation"], spec["hypotheses"])
    _validate_multiplicity(spec["multiplicity"], family_names)
    _validate_overlap(spec["overlap"])
    _validate_reference(spec["reference"])


def _validate_hypotheses(value: Any, allowed: frozenset[str] | None) -> None:
    if not isinstance(value, (list, tuple)):
        raise _error("hypotheses", f"expected a list, got {type(value).__name__}")
    if not value:
        raise _error("hypotheses", "must not be empty")

    seen_ids: set[str] = set()
    for index, entry in enumerate(value):
        path = f"hypotheses[{index}]"
        entry = _require_mapping(entry, path)
        _check_keys(entry, _HYPOTHESIS_KEYS, path)

        hypothesis_id = _require_str(entry["id"], f"{path}.id")
        if hypothesis_id in seen_ids:
            raise _error(f"{path}.id", f"duplicate hypothesis id {hypothesis_id!r}")
        seen_ids.add(hypothesis_id)

        cohort = _require_str(entry["cohort"], f"{path}.cohort")
        baseline = _require_str(entry["baseline"], f"{path}.baseline")
        if allowed is not None:
            if cohort not in allowed:
                raise _error(
                    f"{path}.cohort",
                    f"{cohort!r} is not an evaluable cohort",
                )
            if baseline not in allowed:
                raise _error(
                    f"{path}.baseline",
                    f"{baseline!r} is not an evaluable cohort",
                )
        if cohort == baseline:
            raise _error(f"{path}.baseline", "must differ from cohort")

        metric = _require_str(entry["metric"], f"{path}.metric")
        if metric != _METRIC:
            raise _error(f"{path}.metric", f"expected {_METRIC!r}, got {metric!r}")

        direction = _require_str(entry["direction"], f"{path}.direction")
        if direction != _DIRECTION:
            raise _error(
                f"{path}.direction", f"expected {_DIRECTION!r}, got {direction!r}"
            )

        horizon = _require_int(entry["horizon_months"], f"{path}.horizon_months")
        if not 1 <= horizon <= 3:
            raise _error(f"{path}.horizon_months", "must be in [1, 3]")

        delay = _require_int(
            entry["decision_delay_days"], f"{path}.decision_delay_days"
        )
        if not 0 <= delay <= 90:
            raise _error(f"{path}.decision_delay_days", "must be in [0, 90]")

        _require_str(entry["family"], f"{path}.family")


def _month_key(label: str) -> tuple[int, int]:
    return (int(label[:4]), int(label[5:]))


def _validate_evaluation(value: Any, hypotheses: Sequence[Any]) -> None:
    value = _require_mapping(value, "evaluation")
    _check_keys(
        value, _EVALUATION_KEYS, "evaluation", optional=_EVALUATION_OPTIONAL_KEYS
    )

    months = value["holdout_month_ends"]
    path = "evaluation.holdout_month_ends"
    if not isinstance(months, (list, tuple)):
        raise _error(path, f"expected a list, got {type(months).__name__}")
    if not months:
        raise _error(path, "must not be empty")

    seen: set[str] = set()
    previous: tuple[int, int] | None = None
    for index, month in enumerate(months):
        item_path = f"{path}[{index}]"
        if not isinstance(month, str):
            raise _error(item_path, f"expected a YYYY-MM string, got {type(month).__name__}")
        if not _MONTH_RE.match(month):
            raise _error(item_path, f"expected YYYY-MM, got {month!r}")
        if month in seen:
            raise _error(item_path, f"duplicate month {month!r}")
        seen.add(month)
        key = _month_key(month)
        if previous is not None and key <= previous:
            raise _error(item_path, "months must be strictly increasing")
        previous = key

    window_mode = _require_str(
        value.get("window_mode", "contiguous"), "evaluation.window_mode"
    )
    if window_mode not in _WINDOW_MODES:
        raise _error(
            "evaluation.window_mode",
            f"expected one of {sorted(_WINDOW_MODES)}, got {window_mode!r}",
        )
    _validate_outcome_months(
        value.get("outcome_months"), window_mode, tuple(months), hypotheses
    )
    _validate_excluded_months(value.get("excluded_months"), tuple(months))


def _primary_horizon(hypotheses: Sequence[Any]) -> int:
    """The single ``horizon_months`` shared by the primary hypotheses."""

    horizons = {
        entry["horizon_months"]
        for entry in hypotheses
        if isinstance(entry, Mapping) and entry.get("family") == "primary"
    }
    if len(horizons) != 1:
        raise _error(
            "evaluation.outcome_months",
            "primary hypotheses must share one horizon_months "
            f"under window_mode 'next_trading', found {sorted(horizons)}",
        )
    return next(iter(horizons))


def _validate_outcome_months(
    raw: Any, window_mode: str, holdout: Sequence[str], hypotheses: Sequence[Any]
) -> None:
    """The gap-aware decision → outcome month mapping.

    ``contiguous`` windows need no mapping.  ``next_trading`` windows do: a
    decision month whose next two calendar months fall in a structural gap
    names its outcome months explicitly, so the window that was measured is
    written down rather than inferred.
    """

    path = "evaluation.outcome_months"
    if raw is None:
        raw = {}
    raw = _require_mapping(raw, path)

    if window_mode == "contiguous":
        if raw:
            raise _error(path, "must be absent or empty for window_mode 'contiguous'")
        return

    if not raw:
        raise _error(path, "must not be empty for window_mode 'next_trading'")

    horizon = _primary_horizon(hypotheses)
    registered = set(holdout)
    seen_keys: set[str] = set()

    for decision, labels in raw.items():
        key_path = f"{path}.{decision}"
        if not isinstance(decision, str) or not _MONTH_RE.match(decision):
            raise _error(
                key_path, f"expected a YYYY-MM decision month, got {decision!r}"
            )
        if decision in seen_keys:
            raise _error(key_path, f"duplicate decision month {decision!r}")
        seen_keys.add(decision)
        if decision not in registered:
            raise _error(
                key_path, "decision month is not a registered holdout month end"
            )
        if not isinstance(labels, (list, tuple)):
            raise _error(
                key_path,
                f"expected a list of YYYY-MM outcome months, got {type(labels).__name__}",
            )
        if not labels:
            raise _error(key_path, "must not be empty")
        if len(labels) != horizon:
            raise _error(
                key_path,
                f"expected {horizon} outcome months for horizon_months={horizon}, "
                f"got {len(labels)}",
            )

        decision_key = _month_key(decision)
        previous: tuple[int, int] | None = None
        seen_labels: set[str] = set()
        for index, label in enumerate(labels):
            label_path = f"{key_path}[{index}]"
            if not isinstance(label, str):
                raise _error(
                    label_path, f"expected a YYYY-MM string, got {type(label).__name__}"
                )
            if not _MONTH_RE.match(label):
                raise _error(label_path, f"expected YYYY-MM, got {label!r}")
            if label in seen_labels:
                raise _error(label_path, f"duplicate outcome month {label!r}")
            seen_labels.add(label)
            label_key = _month_key(label)
            if label_key <= decision_key:
                raise _error(
                    label_path,
                    f"outcome month {label!r} must be strictly after "
                    f"decision month {decision!r}",
                )
            if previous is not None and label_key <= previous:
                raise _error(
                    label_path,
                    f"outcome month {label!r} does not follow the previous label",
                )
            previous = label_key


def _validate_excluded_months(raw: Any, holdout: Sequence[str]) -> None:
    """The pre-registered exclusions: months ruled out by rule, not by outcome.

    The labels are written down instead of being inferred from the gap they
    leave in ``holdout_month_ends``, so a later reader can tell "excluded by
    rule" from "missing".  A label may name an outcome month (an outcome month
    is not a decision month), but a registered holdout decision month can never
    be excluded: the series and the exclusion list would then disagree.
    """

    path = "evaluation.excluded_months"
    if raw is None:
        return
    if not isinstance(raw, (list, tuple)):
        raise _error(path, f"expected a list, got {type(raw).__name__}")

    registered = frozenset(holdout)
    seen: set[str] = set()
    previous: tuple[int, int] | None = None
    for index, label in enumerate(raw):
        item_path = f"{path}[{index}]"
        if not isinstance(label, str):
            raise _error(
                item_path, f"expected a YYYY-MM string, got {type(label).__name__}"
            )
        if not _MONTH_RE.match(label):
            raise _error(item_path, f"expected YYYY-MM, got {label!r}")
        if label in seen:
            raise _error(item_path, f"duplicate month {label!r}")
        seen.add(label)
        key = _month_key(label)
        if previous is not None and key <= previous:
            raise _error(item_path, "months must be strictly increasing")
        previous = key
        if label in registered:
            raise _error(
                item_path,
                f"excluded month {label!r} is a registered holdout month end",
            )


def _validate_multiplicity(value: Any, family_names: set[str]) -> None:
    value = _require_mapping(value, "multiplicity")
    _check_keys(value, _MULTIPLICITY_KEYS, "multiplicity")

    family = _require_str(value["family"], "multiplicity.family")
    if family not in family_names:
        raise _error(
            "multiplicity.family",
            f"{family!r} is not a family declared by any hypothesis",
        )

    method = _require_str(value["method"], "multiplicity.method")
    if method not in _MULTIPLICITY_METHODS:
        raise _error(
            "multiplicity.method",
            f"expected one of {sorted(_MULTIPLICITY_METHODS)}, got {method!r}",
        )

    alpha = _require_real(value["alpha"], "multiplicity.alpha")
    if not 0.0 < alpha < 1.0:
        raise _error("multiplicity.alpha", "must be in (0, 1)")


def _validate_overlap(value: Any) -> None:
    value = _require_mapping(value, "overlap")
    _check_keys(value, _OVERLAP_KEYS, "overlap")

    method = _require_str(value["method"], "overlap.method")
    if method != _OVERLAP_METHOD:
        raise _error("overlap.method", f"expected {_OVERLAP_METHOD!r}, got {method!r}")

    lag = _require_int(value["lag"], "overlap.lag")
    if not 0 <= lag <= 12:
        raise _error("overlap.lag", "must be in [0, 12]")


def _validate_reference(value: Any) -> None:
    """The null distribution the verdict's p-values are read from.

    Fixing it here is the point: a procedure that switches from a normal
    approximation to a Student-t tail after seeing the numbers is a different
    test with a different error rate.
    """

    value = _require_mapping(value, "reference")
    _check_keys(value, _REFERENCE_KEYS, "reference")

    distribution = _require_str(value["distribution"], "reference.distribution")
    if distribution != _REFERENCE_DISTRIBUTION:
        raise _error(
            "reference.distribution",
            f"expected {_REFERENCE_DISTRIBUTION!r}, got {distribution!r}",
        )

    degrees_of_freedom = _require_str(value["df"], "reference.df")
    if degrees_of_freedom != _REFERENCE_DF:
        raise _error(
            "reference.df", f"expected {_REFERENCE_DF!r}, got {degrees_of_freedom!r}"
        )


def canonicalise_preregistration(spec: Mapping[str, Any]) -> str:
    """The exact byte string the hash is taken over (sorted keys, no spaces)."""

    return json.dumps(
        spec,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def preregistration_hash(spec: Mapping[str, Any]) -> str:
    """Lowercase hex SHA-256 of the canonical form."""

    return hashlib.sha256(
        canonicalise_preregistration(spec).encode("utf-8")
    ).hexdigest()


def hypotheses_for_family(
    spec: Mapping[str, Any], family: str = "primary"
) -> list[dict[str, Any]]:
    """Hypotheses in ``family``, in document order."""

    entries = spec.get("hypotheses")
    if not isinstance(entries, (list, tuple)):
        raise _error("hypotheses", "expected a list of hypotheses")

    selected: list[dict[str, Any]] = []
    for index, entry in enumerate(entries):
        entry = _require_mapping(entry, f"hypotheses[{index}]")
        if entry.get("family") == family:
            selected.append(dict(entry))
    if not selected:
        raise _error("hypotheses", f"no hypothesis declares family {family!r}")
    return selected


def holdout_month_ends(spec: Mapping[str, Any]) -> list[str]:
    """The registered holdout month ends, in order, as copied from the spec."""

    evaluation = spec.get("evaluation")
    if not isinstance(evaluation, Mapping):
        raise _error("evaluation", "expected an object")
    months = evaluation.get("holdout_month_ends")
    if not isinstance(months, (list, tuple)):
        raise _error("evaluation.holdout_month_ends", "expected a list")
    return list(months)
