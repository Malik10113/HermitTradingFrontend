"""Tests for `scripts/build_dev_artifacts.sh` argument and safety contract.

Only the paths that exit before any work are exercised: help, a missing
required window, and the `HTF_VAR` guard. No build, no server, no network and
no write under `var/` happens in these tests.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from backend.config import ROOT

SCRIPT = Path(ROOT) / "scripts" / "build_dev_artifacts.sh"


def _run(*args: str, htf_var: str | None = None) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env.pop("HTF_VAR", None)
    if htf_var is not None:
        env["HTF_VAR"] = htf_var
    return subprocess.run(
        [str(SCRIPT), *args],
        cwd=ROOT,
        env=env,
        check=False,
        capture_output=True,
        text=True,
    )


def test_help_exits_zero_and_names_the_flags() -> None:
    result = _run("--help")

    assert result.returncode == 0, result.stderr
    for flag in (
        "--sample-from",
        "--sample-to",
        "--max-wallets",
        "--record",
        "--check",
    ):
        assert flag in result.stdout, f"{flag} missing from help output"
    assert "var/dev" in result.stdout


def test_missing_sample_from_is_a_usage_error() -> None:
    result = _run("--sample-to", "2025-02-01")

    assert result.returncode == 2
    assert "--sample-from" in result.stderr
    assert "YYYY-MM-DD" in result.stderr


def test_malformed_date_is_a_usage_error() -> None:
    result = _run("--sample-from", "2025/01/01", "--sample-to", "2025-02-01")

    assert result.returncode == 2
    assert "2025/01/01" in result.stderr


def test_non_positive_max_wallets_is_a_usage_error() -> None:
    result = _run(
        "--sample-from",
        "2025-01-01",
        "--sample-to",
        "2025-02-01",
        "--max-wallets",
        "0",
    )

    assert result.returncode == 2
    assert "--max-wallets" in result.stderr


def test_unknown_argument_is_a_usage_error() -> None:
    result = _run("--not-a-flag")

    assert result.returncode == 2
    assert "unknown argument" in result.stderr


def test_preset_non_dev_var_is_refused() -> None:
    result = _run(
        "--sample-from",
        "2025-01-01",
        "--sample-to",
        "2025-02-01",
        htf_var="/tmp/not-dev",
    )

    assert result.returncode == 2, result.stdout + result.stderr
    assert "HTF_VAR=var/dev" in result.stderr
    assert "/tmp/not-dev" in result.stderr
