from __future__ import annotations

import json
import os
import re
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


# ---------------------------------------------------------------------------
# `--changed` / `--module` / `--jobs` (D2 + D3).
#
# The regression these pin: `--changed` used to diff HEAD against the worktree,
# so after a commit on a topic branch it printed nothing and exited 0 ("nothing
# to run" = false green). It now diffs the merge-base of `--since` (default
# `origin/master`) and HEAD.
# ---------------------------------------------------------------------------

SELECTED_PREFIX = "Domains for changed paths:"
MODULE_PREFIX = "Domains for module:"


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.email=test@example.com",
            "-c",
            "user.name=test",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        check=True,
        capture_output=True,
        text=True,
    )


def _make_repo(tmp_path: Path) -> Path:
    """A throwaway git repo: one commit on `master`, released to `HTF_REPO_ROOT`."""
    repo = tmp_path / "repo"
    (repo / "backend" / "data" / "factors").mkdir(parents=True)
    (repo / "backend" / "data" / "factors" / "tape.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo / "README.md").write_text("fixture repo\n", encoding="utf-8")
    _git(repo, "init", "-b", "master")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "base")
    return repo


def _fake_uv(tmp_path: Path) -> tuple[Path, Path]:
    """A PATH shim that records each `uv` argv line instead of running pytest.

    The selection/mapping logic is what these tests exercise; running the real
    suite inside a throwaway repo would need a full uv project and the real
    backend. The shim fails nothing, so a selected domain reports `passed`.
    """
    log = tmp_path / "uv-calls.log"
    log.write_text("", encoding="utf-8")
    shim = tmp_path / "bin"
    shim.mkdir(exist_ok=True)
    fake = shim / "uv"
    fake.write_text(
        '#!/usr/bin/env bash\nprintf "%s\\n" "$*" >> "$HTF_UV_LOG"\nexit 0\n',
        encoding="utf-8",
    )
    fake.chmod(0o755)
    return shim, log


def _sandbox_env(repo: Path, tmp_path: Path) -> tuple[dict[str, str], Path]:
    shim, log = _fake_uv(tmp_path)
    env = os.environ.copy()
    env.pop("HTF_E2E", None)
    env.pop("HTF_E2E_SPEC_DIRS", None)
    env["HTF_REPO_ROOT"] = str(repo)
    env["PATH"] = f"{shim}{os.pathsep}{env['PATH']}"
    env["HTF_UV_LOG"] = str(log)
    return env, log


def _selected(stdout: str, prefix: str) -> list[str]:
    line = next(candidate for candidate in stdout.splitlines() if candidate.startswith(prefix))
    value = line.split(":", 1)[1].strip()
    return [] if value in ("", "none") else value.split()


def test_changed_sees_a_commit_on_a_topic_branch(tmp_path):
    """Regression pin: a committed change used to select nothing (false green)."""
    repo = _make_repo(tmp_path)
    env, log = _sandbox_env(repo, tmp_path)

    _git(repo, "switch", "-c", "topic")
    (repo / "backend" / "data" / "probe.py").write_text("X = 1\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "probe")

    # The old probe (`git diff --name-only HEAD`) is blind to this commit.
    assert _git(repo, "diff", "--name-only", "HEAD").stdout.strip() == ""

    result = _run("--changed", "--since", "master", env=env)

    selected = _selected(result.stdout, SELECTED_PREFIX)
    assert {"data", "indicators", "engine", "api", "e2e"} <= set(selected)
    assert "backend/data/probe.py" in result.stdout
    assert "nothing to run" not in result.stdout
    assert log.exists()


def test_changed_without_a_base_ref_is_exit_2(tmp_path):
    """An unresolvable `--since` is bad usage, never an empty selection."""
    result = _run("--changed", "--since", "no-such-ref")

    assert result.returncode == 2
    assert "cannot resolve --since ref: no-such-ref" in result.stderr
    assert "== summary:" not in result.stdout


def test_jobs_rejects_non_positive_and_junk(tmp_path):
    repo = _make_repo(tmp_path)
    env, _log = _sandbox_env(repo, tmp_path)

    for bad in ("0", "-1", "many", "1x", "auto "):
        result = _run("--domain", "tooling", "--jobs", bad, env=env)
        assert result.returncode == 2, bad
        assert f"invalid --jobs: {bad}" in result.stderr, bad


def test_jobs_defaults_to_no_xdist_flag(tmp_path):
    repo = _make_repo(tmp_path)
    (repo / "tests" / "tooling").mkdir(parents=True)
    (repo / "tests" / "tooling" / "test_probe.py").write_text(
        "def test_ok():\n    assert True\n", encoding="utf-8"
    )
    env, log = _sandbox_env(repo, tmp_path)

    result = _run("--domain", "tooling", env=env)

    assert result.returncode == 0
    argv = log.read_text(encoding="utf-8").split("\n")[0]
    assert "pytest" in argv
    assert "tests/tooling" in argv
    assert "-n" not in argv.split()


def test_jobs_auto_and_n_pass_the_xdist_flag(tmp_path):
    repo = _make_repo(tmp_path)
    (repo / "tests" / "tooling").mkdir(parents=True)
    (repo / "tests" / "tooling" / "test_probe.py").write_text(
        "def test_ok():\n    assert True\n", encoding="utf-8"
    )
    env, log = _sandbox_env(repo, tmp_path)

    assert _run("--domain", "tooling", "--jobs", "auto", env=env).returncode == 0
    assert "-n auto" in log.read_text(encoding="utf-8")

    log.write_text("", encoding="utf-8")
    assert _run("--domain", "tooling", "--jobs", "2", env=env).returncode == 0
    assert "-n 2" in log.read_text(encoding="utf-8")


def test_module_mapping_uses_importing_tests(tmp_path):
    """`tests/data/test_tape.py` imports the module, so `data` is selected."""
    repo = _make_repo(tmp_path)
    (repo / "tests" / "data").mkdir(parents=True)
    (repo / "tests" / "data" / "test_tape.py").write_text(
        "from backend.data.factors.tape import VALUE\n\n\ndef test_value():\n    assert VALUE == 1\n",
        encoding="utf-8",
    )
    env, log = _sandbox_env(repo, tmp_path)

    result = _run("--module", "backend/data/factors/tape.py", env=env)

    # The tmp repo only ships `tests/data`; dependent domains have no tests and
    # are therefore blocked, which is correct (exit 2). What matters is that
    # `data` was selected through the import scan and that pytest ran there.
    assert "rule: module-import" in result.stdout
    assert "data" in _selected(result.stdout, MODULE_PREFIX)
    assert _summary(result.stdout)["passed"] == ["data"]
    assert "tests/data" in log.read_text(encoding="utf-8")


def test_module_mapping_falls_back_to_owning_glob(tmp_path):
    """No test imports the module, so the owning glob decides and says so."""
    repo = _make_repo(tmp_path)
    env, _log = _sandbox_env(repo, tmp_path)
    (repo / "backend" / "data" / "orphan.py").write_text("Y = 2\n", encoding="utf-8")

    result = _run("--module", "backend/data/orphan.py", env=env)

    assert "rule: domain-fallback" in result.stdout
    assert "data" in _selected(result.stdout, MODULE_PREFIX)


def test_module_mapping_on_a_real_checkout_file(tmp_path):
    """`backend/data/factors/tape.py` maps to `data` through real imports."""
    env, log = _sandbox_env(Path(ROOT), tmp_path)
    env.pop("HTF_REPO_ROOT", None)  # default root: this checkout
    env.setdefault("HTF_UV_LOG", str(log))

    assert (Path(ROOT) / "tests" / "data" / "test_factors_tape.py").is_file()

    result = _run("--module", "backend/data/factors/tape.py", env=env)

    assert "rule: module-import" in result.stdout
    assert "data" in _selected(result.stdout, MODULE_PREFIX)
    assert "tests/data" in log.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Feature test groups (`tests/groups.json`, `scripts/test_groups.py`).
#
# Groups are the inner loop: a leaf feature change runs the few test files that
# cover it, not the whole domain. Ungrouped paths keep the domain mapping.
# ---------------------------------------------------------------------------

GROUPS_PREFIX = "Groups for changed paths:"


def _make_group_repo(tmp_path: Path) -> Path:
    """A throwaway repo with one feature group and two candidate test files."""
    repo = _make_repo(tmp_path)
    (repo / "dashboard").mkdir()
    (repo / "dashboard" / "feature.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo / "tests" / "data").mkdir(parents=True)
    (repo / "tests" / "data" / "test_feature.py").write_text(
        "def test_ok():\n    assert True\n", encoding="utf-8"
    )
    (repo / "tests" / "data" / "test_other.py").write_text(
        "def test_other():\n    assert True\n", encoding="utf-8"
    )
    (repo / "tests" / "groups.json").write_text(
        json.dumps(
            {
                "schema": "test_groups_v1",
                "groups": {
                    "feature": {
                        "owns": ["dashboard/feature.py"],
                        "tests": ["tests/data/test_feature.py"],
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "group fixture")
    return repo


def test_group_runs_only_listed_tests(tmp_path):
    repo = _make_group_repo(tmp_path)
    env, log = _sandbox_env(repo, tmp_path)

    result = _run("--group", "feature", env=env)

    assert result.returncode == 0
    assert _summary(result.stdout)["passed"] == ["group:feature"]
    calls = log.read_text(encoding="utf-8")
    assert "tests/data/test_feature.py" in calls
    assert "test_other.py" not in calls
    assert "pytest tests/data -q" not in calls


def test_unknown_group_is_blocked(tmp_path):
    repo = _make_group_repo(tmp_path)
    env, _log = _sandbox_env(repo, tmp_path)

    result = _run("--group", "nope", env=env)

    assert result.returncode == 2
    assert "unknown group 'nope'" in result.stderr


def test_group_with_missing_test_is_blocked(tmp_path):
    repo = _make_group_repo(tmp_path)
    manifest = repo / "tests" / "groups.json"
    document = json.loads(manifest.read_text(encoding="utf-8"))
    document["groups"]["feature"]["tests"] = ["tests/data/test_gone.py"]
    manifest.write_text(json.dumps(document), encoding="utf-8")
    env, _log = _sandbox_env(repo, tmp_path)

    result = _run("--group", "feature", env=env)

    assert result.returncode == 2
    assert "tests/data/test_gone.py" in result.stderr


def test_changed_prefers_a_group(tmp_path):
    repo = _make_group_repo(tmp_path)
    env, log = _sandbox_env(repo, tmp_path)
    (repo / "dashboard" / "feature.py").write_text("VALUE = 2\n", encoding="utf-8")

    result = _run("--changed", "--since", "master", env=env)

    assert result.returncode == 0
    assert _selected(result.stdout, GROUPS_PREFIX) == ["feature"]
    assert _selected(result.stdout, SELECTED_PREFIX) == []
    assert _summary(result.stdout)["passed"] == ["group:feature"]
    assert "test_feature.py" in log.read_text(encoding="utf-8")


def test_changed_mixed_group_and_ungrouped(tmp_path):
    repo = _make_group_repo(tmp_path)
    env, log = _sandbox_env(repo, tmp_path)
    (repo / "dashboard" / "feature.py").write_text("VALUE = 2\n", encoding="utf-8")
    (repo / "backend" / "data" / "ungrouped.py").write_text("OTHER = 1\n", encoding="utf-8")

    result = _run("--changed", "--since", "master", env=env)

    assert "feature" in _selected(result.stdout, GROUPS_PREFIX)
    assert "data" in _selected(result.stdout, SELECTED_PREFIX)
    summary = _summary(result.stdout)
    assert "group:feature" in summary["passed"]
    assert "data" in summary["passed"]
    calls = log.read_text(encoding="utf-8")
    assert "test_feature.py" in calls
    assert "pytest tests/data -q" in calls


def test_module_in_a_group_uses_the_group(tmp_path):
    repo = _make_group_repo(tmp_path)
    env, log = _sandbox_env(repo, tmp_path)

    result = _run("--module", "dashboard/feature.py", env=env)

    assert result.returncode == 0
    assert "rule: group" in result.stdout
    assert _summary(result.stdout)["passed"] == ["group:feature"]
    calls = log.read_text(encoding="utf-8")
    assert "test_feature.py" in calls
    assert "test_other.py" not in calls


# ---------------------------------------------------------------------------
# `stats_mc` Monte Carlo tests leave the default gate; `--with-stats` brings
# them back; `--slice` keeps them; a skill_bayes change under `--changed` runs
# them as a gate; every selected domain reports its wall time.
# ---------------------------------------------------------------------------

STATS_GATE_HEADER = "== stats_mc gate"


def _data_repo(tmp_path: Path) -> tuple[Path, dict[str, str], Path]:
    repo = _make_repo(tmp_path)
    (repo / "tests" / "data").mkdir(parents=True)
    (repo / "tests" / "data" / "test_probe.py").write_text(
        "def test_ok():\n    assert True\n", encoding="utf-8"
    )
    env, log = _sandbox_env(repo, tmp_path)
    return repo, env, log


def _argv_lines(log: Path) -> list[str]:
    return [line for line in log.read_text(encoding="utf-8").split("\n") if line]


def test_default_gate_excludes_stats_mc(tmp_path):
    _repo, env, log = _data_repo(tmp_path)

    result = _run("--domain", "data", env=env)

    assert result.returncode == 0
    assert "pytest tests/data -q -m not stats_mc" in _argv_lines(log)[0]


def test_fast_gate_uses_one_combined_marker_expression(tmp_path):
    _repo, env, log = _data_repo(tmp_path)

    result = _run("--domain", "data", "--fast", env=env)

    assert result.returncode == 0
    argv = _argv_lines(log)[0]
    assert "-m not slow and not stats_mc" in argv
    assert argv.split().count("-m") == 1


def test_with_stats_drops_the_exclusion(tmp_path):
    _repo, env, log = _data_repo(tmp_path)

    assert _run("--domain", "data", "--with-stats", env=env).returncode == 0
    plain = _argv_lines(log)[-1]
    assert "stats_mc" not in plain
    assert "-m" not in plain.split()

    assert _run("--domain", "data", "--with-stats", "--fast", env=env).returncode == 0
    fast = _argv_lines(log)[-1]
    assert "stats_mc" not in fast
    assert "-m not slow" in fast


def test_slice_edge_stats_keeps_stats_mc(tmp_path):
    repo, env, log = _data_repo(tmp_path)
    (repo / "tests" / "data" / "test_edge_skill_bayes.py").write_text(
        "def test_ok():\n    assert True\n", encoding="utf-8"
    )
    slices = repo / "tests" / "slices.json"
    slices.write_text(
        json.dumps(
            {
                "schema": "test_slices_v1",
                "note": "fixture",
                "slices": {
                    "edge-stats": {
                        "about": "fixture",
                        "globs": ["tests/data/test_edge_skill_bayes.py"],
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    env["HTF_TEST_SLICES"] = str(slices)

    result = _run("--slice", "edge-stats", env=env)

    assert result.returncode == 0
    argv = _argv_lines(log)[-1]
    assert "tests/data/test_edge_skill_bayes.py" in argv
    assert "stats_mc" not in argv
    assert "-m" not in argv.split()

    assert _run("--slice", "edge-stats", "--fast", env=env).returncode == 0
    fast = _argv_lines(log)[-1]
    assert "-m not slow" in fast
    assert "stats_mc" not in fast


def test_changed_skill_bayes_runs_the_stats_gate(tmp_path):
    repo, env, log = _data_repo(tmp_path)
    (repo / "tests" / "data" / "test_edge_skill_bayes.py").write_text(
        "def test_ok():\n    assert True\n", encoding="utf-8"
    )
    (repo / "backend" / "data" / "copy_trade" / "edge").mkdir(parents=True)
    (repo / "backend" / "data" / "copy_trade" / "edge" / "skill_bayes.py").write_text(
        "X = 1\n", encoding="utf-8"
    )

    result = _run("--changed", "--since", "master", env=env)

    assert STATS_GATE_HEADER in result.stdout
    assert "form: -m stats_mc" in result.stdout
    assert "stats_mc" in _summary(result.stdout)["passed"]
    assert any("pytest tests/data/test_edge_skill_bayes.py -m stats_mc" in line for line in _argv_lines(log))
    assert re.search(r"^== stats_mc gate took \d+s$", result.stdout, re.MULTILINE)


def test_changed_with_stats_does_not_add_a_gate(tmp_path):
    repo, env, log = _data_repo(tmp_path)
    (repo / "tests" / "data" / "test_edge_skill_bayes.py").write_text(
        "def test_ok():\n    assert True\n", encoding="utf-8"
    )
    (repo / "backend" / "data" / "copy_trade" / "edge").mkdir(parents=True)
    (repo / "backend" / "data" / "copy_trade" / "edge" / "skill_bayes.py").write_text(
        "X = 1\n", encoding="utf-8"
    )

    result = _run("--changed", "--since", "master", "--with-stats", env=env)

    assert STATS_GATE_HEADER not in result.stdout
    assert "-m stats_mc" not in log.read_text(encoding="utf-8")
    assert "stats_mc" not in _summary(result.stdout)["passed"]


def test_changed_non_skill_bayes_path_makes_no_gate_call(tmp_path):
    repo, env, log = _data_repo(tmp_path)
    (repo / "backend" / "data" / "probe.py").write_text("X = 1\n", encoding="utf-8")

    # Exit is not asserted: the fixture's dependent domains have no tests (blocked).
    result = _run("--changed", "--since", "master", env=env)

    assert STATS_GATE_HEADER not in result.stdout
    assert "stats_mc" not in _summary(result.stdout)["passed"]
    calls = log.read_text(encoding="utf-8")
    assert "test_edge_skill_bayes" not in calls
    assert "-m stats_mc" not in calls


def test_changed_test_only_skill_bayes_runs_gate_without_marker(tmp_path):
    """A test-only edit routes to no domain, so the gate runs every test in the file."""
    repo, env, log = _data_repo(tmp_path)
    (repo / "tests" / "data" / "test_edge_skill_bayes_exact.py").write_text(
        "def test_ok():\n    assert True\n", encoding="utf-8"
    )

    result = _run("--changed", "--since", "master", env=env)

    assert result.returncode == 0
    assert "data" not in _selected(result.stdout, SELECTED_PREFIX)
    assert STATS_GATE_HEADER in result.stdout
    assert "form: no marker filter" in result.stdout
    assert "stats_mc" in _summary(result.stdout)["passed"]
    gate_line = next(line for line in _argv_lines(log) if "test_edge_skill_bayes_exact.py" in line)
    assert "-m" not in gate_line.split()


def test_changed_fast_skips_the_stats_gate(tmp_path):
    repo, env, log = _data_repo(tmp_path)
    (repo / "tests" / "data" / "test_edge_skill_bayes.py").write_text(
        "def test_ok():\n    assert True\n", encoding="utf-8"
    )
    (repo / "backend" / "data" / "copy_trade" / "edge").mkdir(parents=True)
    (repo / "backend" / "data" / "copy_trade" / "edge" / "skill_bayes.py").write_text(
        "X = 1\n", encoding="utf-8"
    )

    # Exit is not asserted: the fixture's dependent domains have no tests (blocked).
    result = _run("--changed", "--since", "master", "--fast", env=env)

    assert (
        "== stats_mc gate: skipped under --fast (run --slice edge-stats or --with-stats)"
        in result.stdout
    )
    summary = _summary(result.stdout)
    assert "stats_mc" in summary["skipped"]
    assert "stats_mc" not in summary["passed"]
    calls = log.read_text(encoding="utf-8")
    assert "test_edge_skill_bayes" not in calls
    assert "-m stats_mc" not in calls


def test_group_and_module_runs_exclude_stats_mc(tmp_path):
    repo = _make_group_repo(tmp_path)
    env, log = _sandbox_env(repo, tmp_path)
    assert _run("--group", "feature", env=env).returncode == 0
    group_line = next(line for line in _argv_lines(log) if "test_feature.py" in line)
    assert "-m not stats_mc" in group_line

    repo = _make_repo(tmp_path / "module")
    (repo / "tests" / "data").mkdir(parents=True)
    (repo / "tests" / "data" / "test_tape.py").write_text(
        "from backend.data.factors.tape import VALUE\n\n\ndef test_value():\n    assert VALUE == 1\n",
        encoding="utf-8",
    )
    env, log = _sandbox_env(repo, tmp_path / "module")
    # Exit is not asserted: dependent domains have no tests in this fixture (blocked).
    _run("--module", "backend/data/factors/tape.py", env=env)
    module_line = next(line for line in _argv_lines(log) if "tests/data" in line)
    assert "-m not stats_mc" in module_line


def test_each_domain_reports_its_wall_time(tmp_path):
    _repo, env, _log = _data_repo(tmp_path)

    result = _run("--domain", "data", env=env)

    assert re.search(r"^== domain: data took \d+s$", result.stdout, re.MULTILINE)
