"""Tests for the test-slice partition (tests/slices.json, scripts/test_slices.py, --slice)."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "test_slices.py"
RUNNER = ROOT / "scripts" / "test_domains.sh"


def _mod():
    spec = importlib.util.spec_from_file_location("test_slices_script", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _cli(*args: str, root: Path = ROOT) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["python3", str(SCRIPT), "--root", str(root), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def test_real_manifest_partitions_every_test_file():
    result = _cli("check")
    assert result.returncode == 0, result.stderr
    S = _mod()
    slices = S.load(ROOT / "tests" / "slices.json")
    assigned = S.assign(slices, S.test_files(ROOT))
    assert assigned[""] == []
    every = [f for name in slices for f in assigned[name]]
    assert len(every) == len(set(every)) == len(S.test_files(ROOT))
    assert "tests/tooling/test_test_slices.py" in assigned["tooling"]


def test_first_matching_slice_wins_and_slow_stats_are_isolated():
    S = _mod()
    slices = S.load(ROOT / "tests" / "slices.json")
    assigned = S.assign(slices, S.test_files(ROOT))
    assert "tests/data/test_edge_skill_bayes_exact.py" in assigned["edge-stats"]
    assert "tests/data/test_edge_skill_bayes_exact.py" not in assigned["edge"]
    assert "tests/data/test_edge_run_r4.py" in assigned["edge-runs"]
    assert "tests/data/test_bars.py" in assigned["data-core"]


def _tiny_repo(tmp_path: Path, globs: dict[str, list[str]]) -> Path:
    (tmp_path / "tests" / "a").mkdir(parents=True)
    (tmp_path / "tests" / "a" / "test_one.py").write_text("def test_x():\n    pass\n")
    (tmp_path / "tests" / "a" / "test_two.py").write_text("def test_y():\n    pass\n")
    doc = {
        "schema": "test_slices_v1",
        "slices": {name: {"globs": g} for name, g in globs.items()},
    }
    (tmp_path / "tests" / "slices.json").write_text(json.dumps(doc))
    return tmp_path


def test_check_reports_unassigned_files_and_empty_slices(tmp_path):
    repo = _tiny_repo(tmp_path, {"one": ["tests/a/test_one.py"], "empty": ["tests/b/*.py"]})
    result = _cli("check", root=repo)
    assert result.returncode == 1
    assert "unassigned test file: tests/a/test_two.py" in result.stderr
    assert "empty slice: empty" in result.stderr


def test_files_and_unknown_slice(tmp_path):
    repo = _tiny_repo(tmp_path, {"all": ["tests/a/test_*.py"]})
    ok = _cli("files", "all", root=repo)
    assert ok.returncode == 0
    assert ok.stdout.split() == ["tests/a/test_one.py", "tests/a/test_two.py"]
    bad = _cli("files", "nope", root=repo)
    assert bad.returncode == 2 and "unknown slice: nope" in bad.stderr


def test_bad_manifest_exits_2(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "slices.json").write_text('{"schema": "other", "slices": {}}')
    assert _cli("list", root=tmp_path).returncode == 2


def test_runner_slice_runs_exactly_the_slice_files_with_worksteal(tmp_path):
    log = tmp_path / "uv.log"
    shim = tmp_path / "bin"
    shim.mkdir()
    fake = shim / "uv"
    fake.write_text('#!/usr/bin/env bash\nprintf "%s\\n" "$*" >> "$HTF_UV_LOG"\nexit 0\n')
    fake.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = f"{shim}{os.pathsep}{env['PATH']}"
    env["HTF_UV_LOG"] = str(log)

    result = subprocess.run(
        [str(RUNNER), "--slice", "microstructure", "--jobs", "2"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "passed=slice:microstructure" in result.stdout
    argv = log.read_text().splitlines()[0].split()
    expected = _cli("files", "microstructure").stdout.split()
    assert [a for a in argv if a.startswith("tests/")] == expected
    assert "-n" in argv and "2" in argv and "worksteal" in argv


def test_runner_list_slices_prints_every_slice():
    result = subprocess.run([str(RUNNER), "--list-slices"], cwd=ROOT, capture_output=True, text=True)
    assert result.returncode == 0
    names = [line.split("\t")[0] for line in result.stdout.splitlines()]
    assert names[0] == "edge-stats" and "microstructure" in names and "tooling" in names
