"""Shared helpers for the copy-trade stop-policy runners.

Verbatim moves of the private helpers that ``scripts/copy_trade_stop_policy.py``
defined and that the sibling runners (``copy_trade_stop_policy_v2``,
``copy_trade_sizing_model``, ``copy_trade_entry_filter_grid``,
``copy_trade_portfolio``) reached through a loaded module. Output bytes, error
messages and temporary-file naming are unchanged. Paths are resolved against
``backend.config.ROOT``, which is the repository root the scripts used.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from backend import config


class RunnerError(RuntimeError):
    """A pinned input or registered rule did not hold."""


def display_path(path: Path) -> str:
    """Repository-relative POSIX path, or the bare file name outside the repo."""

    candidate = Path(path)
    try:
        return candidate.relative_to(config.ROOT).as_posix()
    except ValueError:
        return candidate.name


def sha256_file_prefixed(path: Path) -> str:
    """``sha256:<hex>`` over the file bytes, read in 1 MiB chunks."""

    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return "sha256:" + digest.hexdigest()


def prefixed_digest(digest: str) -> str:
    """Add the ``sha256:`` prefix unless it is already present."""

    return digest if digest.startswith("sha256:") else f"sha256:{digest}"


def resolve_output(path: Path, *, label: str) -> Path:
    """Resolve a generated-artifact path and require it under ``<repo>/var/``."""

    resolved = Path(path).resolve()
    var_root = (config.ROOT / "var").resolve()
    try:
        resolved.relative_to(var_root)
    except ValueError as error:
        raise RunnerError(
            f"{label} {path} resolves to {resolved}, outside {var_root}; "
            "generated artifacts must be written under var/"
        ) from error
    return resolved


def membership_version(path: Path) -> str:
    """The ``data_version`` carried by a walk-forward membership artifact."""

    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise RunnerError(f"cannot read membership {path}: {error}") from error
    version = payload.get("data_version")
    if not isinstance(version, str) or not version:
        raise RunnerError(f"membership {path} has no data_version")
    return version
