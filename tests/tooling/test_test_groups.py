from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from backend.config import ROOT

HELPER = Path(ROOT) / "scripts" / "test_groups.py"


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / "tests" / "data").mkdir(parents=True)
    (repo / "dashboard").mkdir(parents=True)
    (repo / "dashboard" / "feature.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo / "tests" / "data" / "test_feature.py").write_text(
        "def test_ok():\n    assert True\n", encoding="utf-8"
    )
    return repo


def _manifest(repo: Path, groups: dict[str, object]) -> Path:
    path = repo / "tests" / "groups.json"
    path.write_text(json.dumps({"schema": "test_groups_v1", "groups": groups}), encoding="utf-8")
    return path


def _run(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(HELPER), "--file", str(repo / "tests" / "groups.json"), *args],
        cwd=repo,
        check=False,
        capture_output=True,
        text=True,
    )


def _valid(repo: Path) -> Path:
    return _manifest(
        repo,
        {
            "feature": {
                "owns": ["dashboard/feature.py"],
                "tests": ["tests/data/test_feature.py"],
            }
        },
    )


def test_repository_manifest_validates():
    result = subprocess.run(
        [sys.executable, str(HELPER), "--file", str(Path(ROOT) / "tests" / "groups.json"), "validate"],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("ok: ")


def test_names_tests_and_owns(tmp_path):
    repo = _repo(tmp_path)
    _valid(repo)

    assert _run(repo, "names").stdout.split() == ["feature"]
    assert _run(repo, "tests", "feature").stdout.split() == ["tests/data/test_feature.py"]
    assert _run(repo, "owns", "feature").stdout.split() == ["dashboard/feature.py"]


def test_map_marks_grouped_and_ungrouped(tmp_path):
    repo = _repo(tmp_path)
    _valid(repo)

    result = _run(repo, "map", "dashboard/feature.py", "dashboard/other.py")

    assert result.returncode == 0
    assert result.stdout.splitlines() == [
        "dashboard/feature.py\tfeature",
        "dashboard/other.py\t-",
    ]


def test_unknown_group_is_rejected(tmp_path):
    repo = _repo(tmp_path)
    _valid(repo)

    result = _run(repo, "tests", "nope")

    assert result.returncode == 2
    assert "unknown group 'nope'" in result.stderr


def test_missing_test_file_is_rejected(tmp_path):
    repo = _repo(tmp_path)
    _manifest(
        repo,
        {"feature": {"owns": ["dashboard/feature.py"], "tests": ["tests/data/test_gone.py"]}},
    )

    result = _run(repo, "validate")

    assert result.returncode == 2
    assert "tests/data/test_gone.py" in result.stderr


def test_duplicate_path_across_groups_is_rejected(tmp_path):
    repo = _repo(tmp_path)
    _manifest(
        repo,
        {
            "one": {"owns": ["dashboard/feature.py"], "tests": ["tests/data/test_feature.py"]},
            "two": {"owns": ["dashboard/feature.py"], "tests": ["tests/data/test_feature.py"]},
        },
    )

    result = _run(repo, "validate")

    assert result.returncode == 2
    assert "appears in one.owns and two.owns" in result.stderr or "appears in" in result.stderr


def test_absolute_and_parent_paths_are_rejected(tmp_path):
    repo = _repo(tmp_path)

    for bad in ("/etc/passwd", "../outside.py"):
        _manifest(repo, {"feature": {"owns": [bad], "tests": ["tests/data/test_feature.py"]}})
        result = _run(repo, "validate")
        assert result.returncode == 2
        assert "path must be relative" in result.stderr


def test_bad_schema_is_rejected(tmp_path):
    repo = _repo(tmp_path)
    path = repo / "tests" / "groups.json"
    path.write_text(json.dumps({"schema": "wrong", "groups": {}}), encoding="utf-8")

    result = _run(repo, "validate")

    assert result.returncode == 2
    assert "schema must be" in result.stderr
