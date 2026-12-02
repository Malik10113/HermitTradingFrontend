"""Tests for `scripts/build_dev_artifacts.sh` argument and safety contract.

The usage paths exit before any work; the `--check` snapshot preflight is
exercised against synthetic repository roots under `tmp_path` via
`HTF_REPO_ROOT`, with `HTF_DEV_CHECK_PREFLIGHT_ONLY=1` so no server is started.
No build, no server, no network and no write under the real `var/` happens in
these tests.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

from backend.config import ROOT

SCRIPT = Path(ROOT) / "scripts" / "build_dev_artifacts.sh"

# The six paths `--record` writes; `--check` requires at least this many.
API_PATHS: dict[str, str] = {
    "/api/meta": "meta.json",
    "/api/factors/top-traders": "top-traders.json",
    "/api/factors/top-traders/monthly": "top-traders-monthly.json",
    "/api/factors/model": "model.json",
    "/api/factors/consensus": "consensus.json",
    "/api/factors/traders/0xabc": "trader.json",
}


def _run(
    *args: str,
    htf_var: str | None = None,
    repo_root: Path | None = None,
    preflight_only: bool = False,
) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    for name in ("HTF_VAR", "HTF_REPO_ROOT", "HTF_DEV_CHECK_PREFLIGHT_ONLY"):
        env.pop(name, None)
    if htf_var is not None:
        env["HTF_VAR"] = htf_var
    if repo_root is not None:
        env["HTF_REPO_ROOT"] = str(repo_root)
    if preflight_only:
        env["HTF_DEV_CHECK_PREFLIGHT_ONLY"] = "1"
    return subprocess.run(
        [str(SCRIPT), *args],
        cwd=ROOT,
        env=env,
        check=False,
        capture_output=True,
        text=True,
    )


def _dev_root(
    tmp_path: Path,
    *,
    paths: dict[str, str] | None = None,
    written_files: list[str] | None = None,
) -> Path:
    """A synthetic repo root holding only what `--check` reads."""
    root = tmp_path / "repo"
    factors = root / "var" / "dev" / "factors"
    factors.mkdir(parents=True)
    (factors / "trader_tape_events.parquet").write_bytes(b"")
    snapshots = root / "var" / "dev" / "snapshots"
    if paths is not None:
        snapshots.mkdir(parents=True)
        (snapshots / "index.json").write_text(
            json.dumps(
                {
                    "generated_at_utc": "2025-02-01T00:00:00Z",
                    "data_version": "test",
                    "paths": paths,
                }
            ),
            encoding="utf-8",
        )
        for name in paths.values() if written_files is None else written_files:
            (snapshots / name).write_text(json.dumps({"ok": True}), encoding="utf-8")
    return root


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


def test_preset_var_dev_subdir_is_refused() -> None:
    result = _run("--check", htf_var="var/dev/alt")

    assert result.returncode == 2, result.stdout + result.stderr
    assert "HTF_VAR=var/dev" in result.stderr
    assert "var/dev/alt" in result.stderr


def test_check_fails_before_the_server_without_a_snapshot_index(
    tmp_path: Path,
) -> None:
    root = _dev_root(tmp_path)
    started = time.monotonic()

    result = _run("--check", repo_root=root)

    assert result.returncode == 1, result.stdout + result.stderr
    assert "index.json" in result.stderr
    assert "var/dev/snapshots/index.json" in result.stderr
    assert "--record" in result.stderr
    # The failure is the preflight, not a 30 s server-start timeout.
    assert time.monotonic() - started < 10


def test_check_names_a_missing_mapped_snapshot_file(tmp_path: Path) -> None:
    paths = dict(API_PATHS)
    root = _dev_root(
        tmp_path,
        paths=paths,
        written_files=[n for n in paths.values() if n != "trader.json"],
    )

    result = _run("--check", repo_root=root)

    assert result.returncode == 1, result.stdout + result.stderr
    assert "trader.json" in result.stderr
    assert "missing" in result.stderr
    assert "/api/factors/traders/0xabc" in result.stderr


def test_check_requires_six_api_paths(tmp_path: Path) -> None:
    paths = dict(list(API_PATHS.items())[:5])
    root = _dev_root(tmp_path, paths=paths)

    result = _run("--check", repo_root=root)

    assert result.returncode == 1, result.stdout + result.stderr
    assert "need at least 6" in result.stderr


def test_check_rejects_an_empty_snapshot_body(tmp_path: Path) -> None:
    root = _dev_root(tmp_path, paths=dict(API_PATHS))
    (root / "var" / "dev" / "snapshots" / "model.json").write_text(
        "{}", encoding="utf-8"
    )

    result = _run("--check", repo_root=root)

    assert result.returncode == 1, result.stdout + result.stderr
    assert "model.json" in result.stderr
    assert "empty JSON object/array" in result.stderr


def test_check_preflight_accepts_a_complete_snapshot_tree(tmp_path: Path) -> None:
    root = _dev_root(tmp_path, paths=dict(API_PATHS))

    result = _run("--check", repo_root=root, preflight_only=True)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "6 recorded /api paths" in result.stderr
