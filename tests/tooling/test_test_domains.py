from __future__ import annotations

import os
import subprocess
from pathlib import Path

from backend.config import ROOT


def _run(*args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(Path(ROOT) / "scripts" / "test_domains.sh"), *args],
        cwd=ROOT,
        env=env,
        check=False,
        capture_output=True,
        text=True,
    )


def test_unknown_domain_is_rejected():
    result = _run("--domain", "not-a-domain")

    assert result.returncode == 2
    assert "unknown domain: not-a-domain" in result.stderr


def test_unconfigured_e2e_is_reported_as_blocked_not_passed():
    env = os.environ.copy()
    env.pop("HTF_E2E", None)
    env.pop("HTF_E2E_SPEC_DIRS", None)
    result = _run("--domain", "e2e", env=env)

    assert result.returncode == 2
    assert "BLOCKED: set HTF_E2E=1" in result.stdout
    assert "blocked=e2e" in result.stdout
    assert "passed=none" in result.stdout


def _e2e_env(tmp_path: Path, specs: list[str] | None) -> dict[str, str]:
    """Environment for an e2e run whose spec roots are a temp directory.

    `HTF_E2E_SPEC_DIRS` overrides the roots the runner scans, so the empty and
    populated cases can be pinned without adding or removing specs in the repo.
    """
    env = os.environ.copy()
    env.pop("HTF_E2E", None)
    spec_dir = tmp_path / "specs"
    spec_dir.mkdir(exist_ok=True)
    for name in specs or []:
        (spec_dir / name).write_text("// fixture spec\n", encoding="utf-8")
    env["HTF_E2E_SPEC_DIRS"] = str(spec_dir)
    return env


def test_e2e_without_specs_is_not_configured_not_blocked(tmp_path):
    """A domain with no specs has nothing to run: not configured, exit 0."""
    result = _run("--domain", "e2e", env=_e2e_env(tmp_path, None))

    assert result.returncode == 0
    assert "e2e: not configured (no specs under tests/e2e)" in result.stdout
    assert "not configured=e2e" in result.stdout
    assert "blocked=e2e" not in result.stdout
    assert "blocked=none" in result.stdout


def test_e2e_with_specs_and_missing_prerequisite_is_still_blocked(tmp_path):
    """Specs present but HTF_E2E unset is a real shortfall, not 'not configured'."""
    result = _run("--domain", "e2e", env=_e2e_env(tmp_path, ["workspace.spec.ts"]))

    assert result.returncode == 2
    assert "BLOCKED: set HTF_E2E=1" in result.stdout
    assert "blocked=e2e" in result.stdout
    assert "not configured=e2e" not in result.stdout
    assert "not configured=none" in result.stdout


def test_e2e_failure_is_still_non_zero(tmp_path):
    """When specs exist and the runner fails, the domain is failed and non-zero."""
    env = _e2e_env(tmp_path, ["workspace.spec.ts"])
    env["HTF_E2E"] = "1"
    shim = tmp_path / "bin"
    shim.mkdir()
    fake_npx = shim / "npx"
    fake_npx.write_text("#!/usr/bin/env bash\nexit 1\n", encoding="utf-8")
    fake_npx.chmod(0o755)
    env["PATH"] = f"{shim}{os.pathsep}{env['PATH']}"

    result = _run("--domain", "e2e", env=env)

    assert result.returncode == 1
    assert "failed=e2e" in result.stdout
    assert "blocked=e2e" not in result.stdout
    assert "not configured=e2e" not in result.stdout


def test_checkout_specs_count_as_configured():
    """This checkout's Playwright specs must never be reported as 'not configured'.

    The runner executes `cd frontend && npx playwright test`, and
    `frontend/playwright.config.ts` sets `testDir: "./e2e"`, so
    `frontend/e2e/*.spec.ts` is real coverage. `tests/e2e` being empty does not
    make the domain unconfigured.
    """
    env = os.environ.copy()
    env.pop("HTF_E2E", None)
    env.pop("HTF_E2E_SPEC_DIRS", None)
    result = _run("--domain", "e2e", env=env)

    assert "e2e: not configured" not in result.stdout
    assert "blocked=e2e" in result.stdout

