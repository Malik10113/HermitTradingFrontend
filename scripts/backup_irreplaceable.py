#!/usr/bin/env python
"""Bundle the data this repo cannot reliably re-create into one .tar.zst.

Usage::

    python scripts/backup_irreplaceable.py [--out-dir var/backup] [--level 19] [--dry-run]

Writes ``<out-dir>/hermit-irreplaceable-<UTC stamp>.tar.zst`` and a ``.sha256`` sidecar. The archive holds
``hermit-irreplaceable/`` with the files at their repo-relative paths, plus ``MANIFEST.json`` (every file with size and
sha256, the group and register entry it belongs to, the git sha, and what was left out and why), ``RESTORE.md`` and a
copy of ``docs/data_register.json``.

What is in (see ``GROUPS``): append-only state that no command can rebuild (``var/app.db`` and every holdout/dev
ledger). What is out (``EXCLUDED``): the sibling repository's data, credentials, re-downloadable raw caches and
everything with a deterministic rebuild command.

Read-only on its inputs. ``var/app.db`` is copied with the SQLite backup API from a read-only connection, so the copy is
consistent even if the app is running. Needs the ``zstd`` binary on PATH.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import io
import json
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
ARCHIVE_ROOT = "hermit-irreplaceable"
APP_DB = "var/app.db"

# (group, register entry or None, reason, globs relative to the repo root)
GROUPS: list[tuple[str, str | None, str, list[str]]] = [
    ("append_only_state", None,
     "holdout and dev reveal ledgers: an append-only record that no command can rebuild",
     ["var/**/*ledger*.jsonl", "var/**/*ledger*.parquet"]),
    ("append_only_state", None, "app state: runs, holdout_ledger and experiments tables (SQLite backup API copy)",
     [APP_DB]),
]

EXCLUDED = [
    ("../FundedBetBacktesting/data/**", "owned by the sibling repository; this repo never writes it; back it up there"),
    ("credentials and env files", "never bundled; re-issue from the provider"),
    ("var/raw/**", "raw API caches; re-fetchable (rebuild commands in docs/DATA_REGISTER.md)"),
    ("var/cache/**, var/runs/**, other derived outputs", "deterministic rebuild commands in docs/DATA_REGISTER.md"),
]

SKIP_PARTS = {"cache", "backup"}


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _git_sha(root: Path) -> str | None:
    try:
        res = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True, timeout=30,
                             check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return res.stdout.strip() or None


def collect(root: Path) -> tuple[list[dict], list[str]]:
    """Files to bundle (sorted, de-duplicated; first group wins) and globs that matched nothing."""
    seen: dict[str, dict] = {}
    empty: list[str] = []
    for group, entry, reason, globs in GROUPS:
        for pattern in globs:
            hits = [p for p in sorted(root.glob(pattern))
                    if p.is_file() and not SKIP_PARTS.intersection(p.relative_to(root).parts[1:2])]
            if not hits:
                empty.append(pattern)
            for path in hits:
                rel = path.relative_to(root).as_posix()
                seen.setdefault(rel, {"path": rel, "group": group, "register_entry": entry, "reason": reason})
    return [seen[k] for k in sorted(seen)], empty


def _sqlite_copy(src: Path, dst: Path) -> None:
    source = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    try:
        target = sqlite3.connect(dst)
        try:
            source.backup(target)
        finally:
            target.close()
    finally:
        source.close()


def _restore_md(stamp: str) -> str:
    return f"""# Restore: hermit-irreplaceable ({stamp})

1. Check the archive: `sha256sum -c <archive>.sha256`.
2. Extract into a scratch directory: `zstd -dc <archive> | tar -x -C <scratch>`.
3. Check every file against MANIFEST.json (`files[].sha256`).
4. From the repository root, copy `<scratch>/{ARCHIVE_ROOT}/var/...` to `var/...` (same relative paths). Do not overwrite
   a newer `var/app.db` or ledger without comparing them first: ledgers are append-only.
5. Run `uv run --no-sync python scripts/data_register.py verify`, then rebuild derived data with the register commands.

Not in this archive (see MANIFEST.json `excluded`): the sibling repository's data, credentials, re-downloadable raw
caches and derived outputs with rebuild commands.
"""


def build(root: Path, out_dir: Path, level: int, now: dt.datetime) -> tuple[Path, dict]:
    files, empty = collect(root)
    if not files:
        raise SystemExit("backup_irreplaceable: nothing to bundle")
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    out_dir.mkdir(parents=True, exist_ok=True)
    final = out_dir / f"{ARCHIVE_ROOT}-{stamp}.tar.zst"
    with tempfile.TemporaryDirectory(dir=out_dir) as tmp:
        tmpdir = Path(tmp)
        sources: dict[str, Path] = {}
        for item in files:
            src = root / item["path"]
            if item["path"] == APP_DB:
                snap = tmpdir / "app.db"
                _sqlite_copy(src, snap)
                src = snap
                item["note"] = "SQLite backup API copy"
            sources[item["path"]] = src
            item["size_bytes"] = src.stat().st_size
            item["sha256"] = _sha256(src)
        register = root / "docs" / "data_register.json"
        manifest = {
            "archive": final.name,
            "created_utc": now.isoformat(),
            "git_sha": _git_sha(root),
            "n_files": len(files),
            "total_bytes": sum(f["size_bytes"] for f in files),
            "files": files,
            "globs_without_match": empty,
            "excluded": [{"what": w, "why": y} for w, y in EXCLUDED],
            "data_register_sha256": _sha256(register) if register.is_file() else None,
        }
        extras = {
            "MANIFEST.json": (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode(),
            "RESTORE.md": _restore_md(stamp).encode(),
        }
        if register.is_file():
            extras["docs/data_register.json"] = register.read_bytes()
        mtime = int(now.timestamp())
        tar_path = tmpdir / "bundle.tar"
        with tarfile.open(tar_path, "w", format=tarfile.PAX_FORMAT) as tar:
            def _norm(info: tarfile.TarInfo) -> tarfile.TarInfo:
                info.uid = info.gid = 0
                info.uname = info.gname = ""
                info.mode = 0o644
                info.mtime = mtime
                return info
            for name, data in extras.items():
                info = _norm(tarfile.TarInfo(f"{ARCHIVE_ROOT}/{name}"))
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
            for rel, src in sources.items():
                tar.add(src, arcname=f"{ARCHIVE_ROOT}/{rel}", filter=_norm)
        zst = tmpdir / "bundle.tar.zst"
        subprocess.run(["zstd", "-q", f"-{level}", "-T0", str(tar_path), "-o", str(zst)], check=True)
        subprocess.run(["zstd", "-q", "-t", str(zst)], check=True)
        shutil.move(zst, final)
    digest = _sha256(final)
    final.with_name(final.name + ".sha256").write_text(f"{digest}  {final.name}\n", encoding="utf-8")
    manifest["archive_sha256"] = digest
    manifest["archive_bytes"] = final.stat().st_size
    return final, manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help=argparse.SUPPRESS)
    parser.add_argument("--out-dir", type=Path, default=None, help="default: <repo>/var/backup")
    parser.add_argument("--level", type=int, default=19, choices=range(1, 20), metavar="1-19")
    parser.add_argument("--dry-run", action="store_true", help="list what would be bundled and exit")
    args = parser.parse_args(argv)
    if shutil.which("zstd") is None and not args.dry_run:
        parser.error("zstd binary not found on PATH")
    root = args.root.resolve()
    if args.dry_run:
        files, empty = collect(root)
        for item in files:
            print(f"{item['group']:<24}{(root / item['path']).stat().st_size:>12,}  {item['path']}")
        for pattern in empty:
            print(f"WARNING: no file matched {pattern}", file=sys.stderr)
        return 0
    out_dir = args.out_dir or root / "var" / "backup"
    final, manifest = build(root, out_dir, args.level, dt.datetime.now(dt.timezone.utc).replace(microsecond=0))
    for pattern in manifest["globs_without_match"]:
        print(f"WARNING: no file matched {pattern}", file=sys.stderr)
    print(f"wrote {final} ({manifest['archive_bytes']:,} bytes; {manifest['n_files']} files, "
          f"{manifest['total_bytes']:,} bytes raw) sha256 {manifest['archive_sha256']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
