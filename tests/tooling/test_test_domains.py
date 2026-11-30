from __future__ import annotations

import os
import subprocess
from pathlib import Path

from backend.config import ROOT

E2E_SUITE = Path(ROOT) / "frontend" / "e2e" / "workspace.spec.ts"
OPT_IN_COMMAND = "e2e: skipped (HTF_E2E not set; run with HTF_E2E=1 after installing @playwright/test)"


def _run(*args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(Path(ROOT) / "scripts" / "test_domains.sh"), *args],
        cwd=ROOT,
        env=env,
        check=False,
        capture_output=True,
        text=True,
    )


def _summary(stdout: str) -> dict[str, list[str]]:
    """Parse the machine-readable summary line into {key: [domains]}.

    `--all` is never invoked from these tests (it would recurse into the whole
    suite and take minutes), so the `--all` exit-code contract is pinned out of
    band by `--domain` runs plus the summary shape asserted here.
    """
    line = next(
        candidate for candidate in stdout.splitlines() if candidate.startswith("== summary:")
    )
    body = line.removeprefix("== summary: ")
    parsed: dict[str, list[str]] = {}
    for part in body.split("; "):
        key, _, value = part.partition("=")
        parsed[key] = [] if value == "none" else value.split()
    return parsed


def test_unknown_domain_is_rejected():
    result = _run("--domain", "not-a-domain")

    assert result.returncode == 2
    assert "unknown domain: not-a-domain" in result.stderr


def _e2e_env(
    tmp_path: Path,
    specs: list[str] | None,
    *,
    opted_in: bool = False,
    toolchain: bool = True,
    browsers: bool = True,
) -> dict[str, str]:
    """Environment for a hermetic e2e run.

    `HTF_E2E_SPEC_DIRS`, `HTF_E2E_PLAYWRIGHT_PKG` and `HTF_E2E_BROWSERS_DIR` are
    test-only overrides, so every case is pinned without touching the checkout
    or invoking a real Playwright runner.
    """
    env = os.environ.copy()
    env.pop("HTF_E2E", None)
    env.pop("HTF_E2E_SPEC_DIRS", None)

    spec_dir = tmp_path / "specs"
    spec_dir.mkdir(exist_ok=True)
    for name in specs or []:
        (spec_dir / name).write_text("// fixture spec\n", encoding="utf-8")
    env["HTF_E2E_SPEC_DIRS"] = str(spec_dir)

    package = tmp_path / "playwright-test"
    if toolchain:
        package.mkdir()
    env["HTF_E2E_PLAYWRIGHT_PKG"] = str(package)

    browser_cache = tmp_path / "ms-playwright"
    if browsers:
        browser_cache.mkdir()
    env["HTF_E2E_BROWSERS_DIR"] = str(browser_cache)

    if opted_in:
        env["HTF_E2E"] = "1"
    return env


def _fake_npx(tmp_path: Path, exit_code: int) -> Path:
    shim = tmp_path / "bin"
    shim.mkdir()
    fake = shim / "npx"
    fake.write_text(f"#!/usr/bin/env bash\nexit {exit_code}\n", encoding="utf-8")
    fake.chmod(0o755)
    return shim


def test_unset_htf_e2e_is_an_operator_skip_not_a_shortfall(tmp_path):
    """Unset `HTF_E2E` is a deliberate operator skip: exit 0, never `passed`."""
    result = _run("--domain", "e2e", env=_e2e_env(tmp_path, ["workspace.spec.ts"]))

    assert result.returncode == 0
    assert OPT_IN_COMMAND in result.stdout
    summary = _summary(result.stdout)
    assert summary["skipped"] == ["e2e"]
    assert "e2e" not in summary["passed"]
    assert summary["blocked"] == []
    assert summary["failed"] == []


def test_htf_e2e_zero_is_an_operator_skip(tmp_path):
    """An explicit `HTF_E2E=0` means the same as unset."""
    env = _e2e_env(tmp_path, ["workspace.spec.ts"])
    env["HTF_E2E"] = "0"

    result = _run("--domain", "e2e", env=env)

    assert result.returncode == 0
    assert OPT_IN_COMMAND in result.stdout
    assert _summary(result.stdout)["skipped"] == ["e2e"]


def test_opted_in_with_missing_toolchain_is_blocked(tmp_path):
    """Opted in but `@playwright/test` absent is a real shortfall, not a skip."""
    env = _e2e_env(tmp_path, ["workspace.spec.ts"], opted_in=True, toolchain=False)

    result = _run("--domain", "e2e", env=env)

    assert result.returncode == 2
    assert "@playwright/test" in result.stdout
    summary = _summary(result.stdout)
    assert summary["blocked"] == ["e2e"]
    assert summary["skipped"] == []
    assert summary["failed"] == []


def test_opted_in_with_missing_browser_binary_is_blocked(tmp_path):
    env = _e2e_env(tmp_path, ["workspace.spec.ts"], opted_in=True, browsers=False)

    result = _run("--domain", "e2e", env=env)

    assert result.returncode == 2
    assert "Playwright browser is not installed" in result.stdout
    assert _summary(result.stdout)["blocked"] == ["e2e"]


def test_opted_in_without_specs_is_skipped_not_blocked(tmp_path):
    """No specs means nothing to run: skipped, exit 0, described accurately."""
    env = _e2e_env(tmp_path, None, opted_in=True)

    result = _run("--domain", "e2e", env=env)

    assert result.returncode == 0
    assert "e2e: skipped (no Playwright specs found in:" in result.stdout
    summary = _summary(result.stdout)
    assert summary["skipped"] == ["e2e"]
    assert summary["blocked"] == []


def test_opted_in_failure_is_failed_not_blocked(tmp_path):
    """When specs exist, the toolchain is present and the runner fails, fail."""
    env = _e2e_env(tmp_path, ["workspace.spec.ts"], opted_in=True)
    env["PATH"] = f"{_fake_npx(tmp_path, 1)}{os.pathsep}{env['PATH']}"

    result = _run("--domain", "e2e", env=env)

    assert result.returncode == 1
    summary = _summary(result.stdout)
    assert summary["failed"] == ["e2e"]
    assert summary["blocked"] == []
    assert summary["skipped"] == []


def test_opted_in_pass_is_reported_as_passed(tmp_path):
    env = _e2e_env(tmp_path, ["workspace.spec.ts"], opted_in=True)
    env["PATH"] = f"{_fake_npx(tmp_path, 0)}{os.pathsep}{env['PATH']}"

    result = _run("--domain", "e2e", env=env)

    assert result.returncode == 0
    summary = _summary(result.stdout)
    assert summary["passed"] == ["e2e"]
    assert summary["skipped"] == []


def test_checkout_suite_is_recognised_and_skipped_not_blocked():
    """`frontend/e2e/workspace.spec.ts` is real coverage and is recognised."""
    env = os.environ.copy()
    env.pop("HTF_E2E", None)
    env.pop("HTF_E2E_SPEC_DIRS", None)

    result = _run("--domain", "e2e", env=env)

    assert E2E_SUITE.is_file()
    assert result.returncode == 0
    assert "skipped (HTF_E2E not set" in result.stdout
    assert "not configured" not in result.stdout
    summary = _summary(result.stdout)
    assert summary["skipped"] == ["e2e"]
    assert summary["blocked"] == []


def test_summary_keys_stay_append_only(tmp_path):
    """Callers parsing `blocked=`/`failed=` keep working; `skipped` is appended."""
    result = _run("--domain", "e2e", env=_e2e_env(tmp_path, ["workspace.spec.ts"]))

    line = next(l for l in result.stdout.splitlines() if l.startswith("== summary:"))
    keys = [part.partition("=")[0] for part in line.removeprefix("== summary: ").split("; ")]
    assert keys == ["passed", "blocked", "failed", "skipped"]
