"""backup_irreplaceable: bundles only the listed groups, snapshots app.db, and the manifest hashes match the archive.

Runs on a synthetic repo root in tmp_path; nothing reads the real var/ or the network.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import importlib.util
import io
import json
import shutil
import sqlite3
import subprocess
import tarfile
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "backup_irreplaceable.py"
spec = importlib.util.spec_from_file_location("backup_irreplaceable", SCRIPT)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

pytestmark = pytest.mark.skipif(shutil.which("zstd") is None, reason="zstd binary not installed")


def _write(root: Path, rel: str, data: bytes = b"x") -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _repo(root: Path) -> None:
    _write(root, "var/edge/holdout_ledger.jsonl", b'{"reveal":1}\n')
    _write(root, "var/edge/r6/r6_response/ledger.parquet", b"ledger")
    _write(root, "var/cache/signals/holdout_ledger.jsonl", b"cached, must be skipped")
    _write(root, "var/edge/edge_layers.parquet", b"derived, must be skipped")
    _write(root, "docs/data_register.json", b"[]\n")
    con = sqlite3.connect(root / "var" / "app.db")
    con.execute("create table holdout_ledger (id integer)")
    con.execute("insert into holdout_ledger values (7)")
    con.commit()
    con.close()


def _members(archive: Path) -> dict[str, bytes]:
    raw = subprocess.run(["zstd", "-dc", str(archive)], capture_output=True, check=True).stdout
    with tarfile.open(fileobj=io.BytesIO(raw)) as tar:
        return {m.name: tar.extractfile(m).read() for m in tar.getmembers() if m.isfile()}


def test_bundle_contents_and_manifest_hashes(tmp_path):
    root = tmp_path / "repo"
    _repo(root)
    now = dt.datetime(2026, 12, 25, 21, 0, tzinfo=dt.timezone.utc)
    archive, manifest = mod.build(root, tmp_path / "out", 3, now)

    assert archive.name == "hermit-irreplaceable-20261225T210000Z.tar.zst"
    sidecar = (archive.parent / (archive.name + ".sha256")).read_text().split()
    assert sidecar == [hashlib.sha256(archive.read_bytes()).hexdigest(), archive.name]

    members = _members(archive)
    prefix = "hermit-irreplaceable/"
    paths = {name.removeprefix(prefix) for name in members}
    assert "var/edge/holdout_ledger.jsonl" in paths
    assert "var/edge/r6/r6_response/ledger.parquet" in paths
    assert "var/app.db" in paths
    assert "var/cache/signals/holdout_ledger.jsonl" not in paths
    assert "var/edge/edge_layers.parquet" not in paths
    assert {"MANIFEST.json", "RESTORE.md", "docs/data_register.json"} <= paths

    inner = json.loads(members[prefix + "MANIFEST.json"])
    for item in inner["files"]:
        assert hashlib.sha256(members[prefix + item["path"]]).hexdigest() == item["sha256"]
    assert {i["path"]: i["group"] for i in inner["files"]}["var/app.db"] == "append_only_state"

    db = tmp_path / "restored.db"
    db.write_bytes(members[prefix + "var/app.db"])
    assert sqlite3.connect(db).execute("select id from holdout_ledger").fetchall() == [(7,)]


def test_inputs_are_not_modified(tmp_path):
    root = tmp_path / "repo"
    _repo(root)
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    mod.build(root, tmp_path / "out", 3, dt.datetime(2026, 12, 25, tzinfo=dt.timezone.utc))
    assert {p: p.read_bytes() for p in root.rglob("*") if p.is_file()} == before
