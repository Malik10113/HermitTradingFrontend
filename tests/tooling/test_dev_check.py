"""Tests for `scripts/dev_check.sh`: touched paths -> file-level test set.

The selector is exercised against a throwaway git repo with a PATH shim for
`uv` and a fixture-backed `trail`, so no real wiring graph and no real pytest
run is needed. What is pinned here is the selection contract, the pytest argv,
and the exit codes.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from backend.config import ROOT

SCRIPT = Path(ROOT) / "scripts" / "dev_check.sh"
TAPE = "backend/data/factors/tape.py"
TAPE_TEST = "tests/data/test_factors_tape.py"
LEADERBOARD_TEST = "tests/data/test_factors_leaderboards.py"
API_TEST = "tests/api/test_factors_api.py"


def _run(*args: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(SCRIPT), *args],
        cwd=ROOT,
        env=env,
        check=False,
        capture_output=True,
        text=True,
    )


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
    """A throwaway repo with the factor module and three importers of it."""
    repo = tmp_path / "repo"
    (repo / "backend" / "data" / "factors").mkdir(parents=True)
    (repo / "backend" / "data" / "factors" / "tape.py").write_text(
        "def extract_wallet_events():\n    return 1\n", encoding="utf-8"
    )
    (repo / "backend" / "data" / "factors" / "__init__.py").write_text(
        "from backend.data.factors.tape import extract_wallet_events\n", encoding="utf-8"
    )
    (repo / "tests" / "data").mkdir(parents=True)
    (repo / "tests" / "data" / "test_factors_tape.py").write_text(
        "from backend.data.factors.tape import extract_wallet_events\n\n\n"
        "def test_it():\n    assert extract_wallet_events() == 1\n",
        encoding="utf-8",
    )
    (repo / "tests" / "data" / "test_factors_leaderboards.py").write_text(
        "from backend.data.factors.tape import extract_wallet_events\n", encoding="utf-8"
    )
    (repo / "tests" / "api").mkdir(parents=True)
    (repo / "tests" / "api" / "test_factors_api.py").write_text(
        "from backend.data.factors import extract_wallet_events\n", encoding="utf-8"
    )
    (repo / "tests" / "tooling").mkdir(parents=True)
    (repo / "tests" / "tooling" / "test_unrelated.py").write_text(
        "def test_ok():\n    assert True\n", encoding="utf-8"
    )
    (repo / "scripts").mkdir()
    (repo / "scripts" / "test_domains.sh").write_text(
        '#!/usr/bin/env bash\nprintf "%s\\n" "$*" >> "$HTF_DELEGATE_LOG"\n'
        'echo "== module ${2:-} (rule: domain-fallback)"\n'
        'echo "nothing to run: no domain selected (see the mapping above)"\n'
        "exit 0\n",
        encoding="utf-8",
    )
    stub = repo / "scripts" / "test_domains.sh"
    stub.chmod(0o755)
    (repo / "README.md").write_text("fixture repo\n", encoding="utf-8")
    _git(repo, "init", "-b", "master")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "base")
    return repo


TRAIL_SHIM = """#!/usr/bin/env python3
import json, os, sys

args = sys.argv[1:]
log = os.environ.get("HTF_TRAIL_LOG")
if log:
    with open(log, "a", encoding="utf-8") as fh:
        fh.write(" ".join(args) + "\\n")
code = int(os.environ.get("HTF_TRAIL_EXIT") or 0)
if code:
    sys.exit(code)
fixture = os.environ["HTF_TRAIL_FIXTURE"]
if args and args[0] == "skeleton":
    entries = json.loads((open(os.path.join(fixture, "skeleton.json"), encoding="utf-8")).read())
    print(json.dumps({"file": args[1], "entries": entries}))
elif args and args[0] == "callers":
    path = os.path.join(fixture, "callers-" + args[1] + ".json")
    hits = json.loads(open(path, encoding="utf-8").read()) if os.path.exists(path) else []
    symbol = {"path": os.environ.get("HTF_TRAIL_SYMBOL_PATH", "")}
    print(json.dumps({"query": args[1], "matches": [{"symbol": symbol, "hits": hits}]}))
else:
    sys.exit(2)
"""


def _trail_fixture(tmp_path: Path, callers: dict[str, list[dict[str, str]]]) -> Path:
    fixture = tmp_path / "trail"
    fixture.mkdir(exist_ok=True)
    entries = [{"name": name, "kind": "function", "span": "L1-L2"} for name in callers]
    (fixture / "skeleton.json").write_text(json.dumps(entries), encoding="utf-8")
    for name, hits in callers.items():
        (fixture / f"callers-{name}.json").write_text(json.dumps(hits), encoding="utf-8")
    return fixture


def _env(
    repo: Path,
    tmp_path: Path,
    fixture: Path,
    *,
    uv_exit: int = 0,
    trail_exit: int = 0,
) -> tuple[dict[str, str], Path, Path, Path]:
    shim = tmp_path / "bin"
    shim.mkdir(exist_ok=True)
    uv_log = tmp_path / "uv-calls.log"
    uv_log.write_text("", encoding="utf-8")
    (shim / "uv").write_text(
        '#!/usr/bin/env bash\nprintf "%s\\n" "$*" >> "$HTF_UV_LOG"\nexit "${HTF_UV_EXIT:-0}"\n',
        encoding="utf-8",
    )
    (shim / "uv").chmod(0o755)
    trail = shim / "trail"
    trail.write_text(TRAIL_SHIM, encoding="utf-8")
    trail.chmod(0o755)
    env = os.environ.copy()
    env["HTF_REPO_ROOT"] = str(repo)
    env["PATH"] = f"{shim}{os.pathsep}{env['PATH']}"
    env["HTF_UV_LOG"] = str(uv_log)
    env["HTF_UV_EXIT"] = str(uv_exit)
    env["HTF_TRAIL_BIN"] = str(trail)
    env["HTF_TRAIL_FIXTURE"] = str(fixture)
    env["HTF_TRAIL_LOG"] = str(tmp_path / "trail-calls.log")
    env["HTF_TRAIL_SYMBOL_PATH"] = TAPE
    env["HTF_TRAIL_EXIT"] = str(trail_exit)
    env["HTF_DELEGATE_LOG"] = str(tmp_path / "delegate.log")
    return env, uv_log, Path(env["HTF_TRAIL_LOG"]), Path(env["HTF_DELEGATE_LOG"])


def _pytest_paths(uv_log: Path) -> list[str]:
    """Test paths from the single `uv run pytest ...` argv line."""
    line = uv_log.read_text(encoding="utf-8").strip().splitlines()[0]
    parts = line.split()
    assert parts[:2] == ["run", "pytest"], line
    return [part for part in parts[2:] if part.endswith(".py")]


TAPE_CALLERS = {
    "extract_wallet_events": [
        {"path": TAPE_TEST, "name": "test_it", "relation": "calls", "depth": 1},
    ]
}


def test_touched_module_selects_file_level_tests(tmp_path):
    repo = _make_repo(tmp_path)
    env, uv_log, trail_log, _log = _env(repo, tmp_path, _trail_fixture(tmp_path, TAPE_CALLERS))

    result = _run(TAPE, env=env)

    assert result.returncode == 0, result.stdout + result.stderr
    selected = _pytest_paths(uv_log)
    assert TAPE_TEST in selected
    # Import scan: the leaderboard and API modules use the same module/package.
    assert LEADERBOARD_TEST in selected
    assert API_TEST in selected
    # Never a bare domain directory, never the whole suite.
    assert "tests" not in selected
    assert "tests/tooling" not in selected
    assert all(path.startswith("tests/") for path in selected)
    # The reverse-dep call really happened, symbol-scoped.
    calls = trail_log.read_text(encoding="utf-8")
    assert "skeleton backend/data/factors/tape.py --json --no-refresh" in calls
    assert "callers extract_wallet_events --json --no-refresh" in calls


def test_pytest_invocation_carries_fail_fast_and_last_failed(tmp_path):
    repo = _make_repo(tmp_path)
    env, uv_log, _trail, _log = _env(repo, tmp_path, _trail_fixture(tmp_path, TAPE_CALLERS))

    assert _run(TAPE, env=env).returncode == 0

    parts = uv_log.read_text(encoding="utf-8").strip().splitlines()[0].split()
    assert "-x" in parts
    assert "--lf" in parts
    assert "-q" in parts


def test_uv_failure_propagates_and_five_is_green(tmp_path):
    repo = _make_repo(tmp_path)
    fixture = _trail_fixture(tmp_path, TAPE_CALLERS)

    env, _uv_log, _trail, _log = _env(repo, tmp_path, fixture, uv_exit=1)
    assert _run(TAPE, env=env).returncode == 1

    env, _uv_log, _trail, _log = _env(repo, tmp_path, fixture, uv_exit=5)
    result = _run(TAPE, env=env)
    assert result.returncode == 0
    assert "collected no tests" in result.stdout


def test_empty_caller_hits_still_select_the_importing_test(tmp_path):
    """No reverse-dep edge is fine: the dotted-import scan is the safety net."""
    repo = _make_repo(tmp_path)
    env, uv_log, _trail, _log = _env(
        repo, tmp_path, _trail_fixture(tmp_path, {"extract_wallet_events": []})
    )

    result = _run(TAPE, env=env)

    assert result.returncode == 0, result.stdout + result.stderr
    assert TAPE_TEST in _pytest_paths(uv_log)


def test_non_python_path_delegates_to_the_domain_runner(tmp_path):
    repo = _make_repo(tmp_path)
    env, uv_log, _trail, delegate_log = _env(
        repo, tmp_path, _trail_fixture(tmp_path, TAPE_CALLERS)
    )

    result = _run("README.md", env=env)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "delegating README.md" in result.stdout
    assert delegate_log.read_text(encoding="utf-8").strip() == "--module README.md"
    assert "rule: domain-fallback" in result.stdout
    assert "nothing to run" in result.stdout
    # Nothing was handed to pytest directly.
    assert uv_log.read_text(encoding="utf-8") == ""


def test_unknown_argument_is_usage_error(tmp_path):
    repo = _make_repo(tmp_path)
    env, *_ = _env(repo, tmp_path, _trail_fixture(tmp_path, TAPE_CALLERS))

    result = _run("--nope", env=env)

    assert result.returncode == 2
    assert "unknown argument: --nope" in result.stderr


def test_stale_trail_is_exit_2(tmp_path):
    """A stale graph must not silently degrade into a full-suite run."""
    repo = _make_repo(tmp_path)
    env, uv_log, *_ = _env(repo, tmp_path, _trail_fixture(tmp_path, TAPE_CALLERS), trail_exit=1)

    result = _run(TAPE, env=env)

    assert result.returncode == 2
    assert "trail unavailable or stale" in result.stderr
    assert uv_log.read_text(encoding="utf-8") == ""


def test_default_touched_set_uses_the_merge_base(tmp_path):
    """A commit on a topic branch is still 'touched' until it is merged."""
    repo = _make_repo(tmp_path)
    env, uv_log, _trail, _log = _env(repo, tmp_path, _trail_fixture(tmp_path, TAPE_CALLERS))
    _git(repo, "switch", "-c", "topic")
    (repo / "backend" / "data" / "factors" / "tape.py").write_text(
        "def extract_wallet_events():\n    return 2\n", encoding="utf-8"
    )
    _git(repo, "commit", "-am", "probe")
    assert _git(repo, "diff", "--name-only", "HEAD").stdout.strip() == ""

    result = _run("--since", "master", env=env)

    assert result.returncode == 0, result.stdout + result.stderr
    assert TAPE_TEST in _pytest_paths(uv_log)
    assert "cannot resolve --since" not in result.stderr


@pytest.mark.parametrize("bad", ["--since"])
def test_missing_since_value_is_exit_2(tmp_path, bad):
    repo = _make_repo(tmp_path)
    env, *_ = _env(repo, tmp_path, _trail_fixture(tmp_path, TAPE_CALLERS))

    assert _run(bad, env=env).returncode == 2
