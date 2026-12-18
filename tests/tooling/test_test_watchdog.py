"""Tests for the per-test watchdog (tests/_watchdog.py) and scripts/diagnose_test_timeouts.py.

No network: the diagnosis command is replaced by a local fake.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests import _watchdog as W

ROOT = Path(__file__).resolve().parents[2]
DIAG = ROOT / "scripts" / "diagnose_test_timeouts.py"
RUNNER = ROOT / "scripts" / "test_domains.sh"


def _pytest_in(tmp_path: Path, body: str, **env_extra: str) -> subprocess.CompletedProcess[str]:
    (tmp_path / "test_probe.py").write_text(body, encoding="utf-8")
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT)
    env["HTF_TEST_WATCHDOG_DIR"] = str(tmp_path / "wd")
    env["HTF_TEST_RUN_ID"] = "run1"
    env.pop("PYTEST_XDIST_WORKER", None)
    env.update(env_extra)
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "tests._watchdog", "-p", "no:cacheprovider",
         "--rootdir", str(tmp_path), str(tmp_path / "test_probe.py")],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120, check=False,
    )


def test_over_budget_test_is_interrupted_with_a_bundle(tmp_path):
    result = _pytest_in(
        tmp_path,
        "import time, pytest\n\n"
        "@pytest.mark.timeout_s(1)\n"
        "def test_slow():\n    payload = list(range(5))\n    time.sleep(30)\n\n"
        "def test_fast():\n    assert True\n",
    )
    assert result.returncode == 1, result.stdout
    assert "TestBudgetExceeded" in result.stdout and "1 passed" in result.stdout
    run = tmp_path / "wd" / "run1"
    bundles = list(run.glob("*.json"))
    assert len(bundles) == 1
    b = json.loads(bundles[0].read_text())
    assert b["schema"] == "test_watchdog_bundle_v1"
    assert b["nodeid"].endswith("test_probe.py::test_slow")
    assert b["budget_s"] == 1.0 and 0.9 <= b["elapsed_s"] < 10
    assert "time.sleep(30)" in "".join(b["interrupted_at"])
    assert b["interrupted_locals"]["payload"] == "list len=5"
    assert "timeout_s" in b["marks"]
    # the faulthandler backstop file is removed when it never fired
    assert not list(run.glob("faulthandler-*.txt"))


def test_env_default_budget_applies_and_zero_disables(tmp_path):
    body = "import time\n\ndef test_slowish():\n    time.sleep(2)\n"
    assert _pytest_in(tmp_path, body, HTF_TEST_TIMEOUT_S="1").returncode == 1
    assert _pytest_in(tmp_path, body, HTF_TEST_TIMEOUT_S="0").returncode == 0


class _Mark:
    def __init__(self, *args):
        self.args = args


class _Item:
    def __init__(self, **marks):
        self._marks = marks

    def get_closest_marker(self, name):
        return self._marks.get(name)


def test_budget_resolution_order(monkeypatch):
    monkeypatch.delenv("HTF_TEST_TIMEOUT_S", raising=False)
    monkeypatch.delenv("HTF_TEST_SLOW_TIMEOUT_S", raising=False)
    assert W.budget_s(_Item()) == W.DEFAULT_TIMEOUT_S == 300.0
    assert W.budget_s(_Item(slow=_Mark())) == W.DEFAULT_SLOW_TIMEOUT_S == 1200.0
    assert W.budget_s(_Item(slow=_Mark(), timeout_s=_Mark(5))) == 5.0
    monkeypatch.setenv("HTF_TEST_SLOW_TIMEOUT_S", "60")
    assert W.budget_s(_Item(slow=_Mark())) == 60.0
    monkeypatch.setenv("HTF_TEST_TIMEOUT_S", "not-a-number")
    assert W.budget_s(_Item()) == 300.0


def _bundle(tmp_path: Path) -> Path:
    run = tmp_path / "run"
    run.mkdir()
    frame = f'  File "{ROOT / "tests" / "_watchdog.py"}", line 30, in budget_s\n    x = 1\n'
    (run / "t.json").write_text(json.dumps({
        "schema": "test_watchdog_bundle_v1",
        "nodeid": "tests/x.py::test_y",
        "budget_s": 1.0,
        "elapsed_s": 1.2,
        "interrupted_at": [frame, '  File "/usr/lib/python3/x.py", line 3, in f\n'],
        "interrupted_locals": {},
        "threads": {},
    }))
    return run


def test_diagnose_writes_prompt_and_diagnosis_with_a_fake_command(tmp_path):
    run = _bundle(tmp_path)
    fake = f"{sys.executable} -c \"import sys; print('DIAG ' + str(len(sys.argv[1])))\""
    res = subprocess.run([sys.executable, str(DIAG), str(run), "--cmd", fake],
                         capture_output=True, text=True, check=False)
    assert res.returncode == 0, res.stderr
    prompt = (run / "t.prompt.md").read_text()
    assert "tests/x.py::test_y" in prompt
    assert "### tests/_watchdog.py:30 in budget_s" in prompt  # repo frame gets a source snippet
    assert "/usr/lib/python3/x.py:3" not in prompt  # non-repo frames do not
    diag = (run / "t.diagnosis.md").read_text()
    assert diag.startswith("# Diagnosis: `tests/x.py::test_y`") and "DIAG " in diag
    # second run skips an already-diagnosed bundle
    again = subprocess.run([sys.executable, str(DIAG), str(run), "--cmd", fake],
                           capture_output=True, text=True, check=False)
    assert "skip (diagnosed)" in again.stdout


def test_diagnose_dry_run_failing_command_and_missing_dir(tmp_path):
    run = _bundle(tmp_path)
    dry = subprocess.run([sys.executable, str(DIAG), str(run), "--dry-run", "--cmd", "false"],
                         capture_output=True, text=True, check=False)
    assert dry.returncode == 0 and (run / "t.prompt.md").exists() and not (run / "t.diagnosis.md").exists()
    bad = subprocess.run([sys.executable, str(DIAG), str(run), "--cmd", "false"],
                         capture_output=True, text=True, check=False)
    assert bad.returncode == 1 and not (run / "t.diagnosis.md").exists()
    missing = subprocess.run([sys.executable, str(DIAG), str(tmp_path / "nope")],
                             capture_output=True, text=True, check=False)
    assert missing.returncode == 2


def test_runner_reports_watchdog_bundles(tmp_path):
    shim = tmp_path / "bin"
    shim.mkdir()
    (shim / "uv").write_text("#!/usr/bin/env bash\nexit 0\n")
    (shim / "uv").chmod(0o755)
    wd = tmp_path / "wd"
    (wd / "rid").mkdir(parents=True)
    (wd / "rid" / "b.json").write_text("{}")
    env = os.environ.copy()
    env.update(PATH=f"{shim}{os.pathsep}{env['PATH']}", HTF_TEST_WATCHDOG_DIR=str(wd), HTF_TEST_RUN_ID="rid")
    res = subprocess.run([str(RUNNER), "--slice", "microstructure"], cwd=ROOT, env=env,
                         capture_output=True, text=True, check=False)
    assert "== watchdog: 1 test(s) ran past their budget" in res.stdout
    assert "diagnose with: python3 scripts/diagnose_test_timeouts.py" in res.stdout
