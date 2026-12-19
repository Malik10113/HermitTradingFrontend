#!/usr/bin/env python3
"""edge2: fetch football-data.co.uk closing odds and build the outside-odds parquet files.

    uv run python scripts/fetch_football_data.py                 # fetch missing CSVs only
    uv run python scripts/fetch_football_data.py --build         # also write parquet + manifest

Outputs (under ``--out-dir``, default ``var/external/football_data``):
  outside.parquet          OUTSIDE_SCHEMA rows mapped to Polymarket match keys
  outside_history.parquet  OUTSIDE_HISTORY_SCHEMA rows (every loaded match, mapped or not)
  manifest.json            file sha256s, row counts, mapping rate, unmapped team names, UTC time

Sources written by ``--build``: the closing sources (``pinnacle``, ``betfair_exchange``) and the
pre-closing sources (``avg_preclose``, ``max_preclose``, ``pinnacle_preclose``,
``betfair_preclose``). Pre-closing columns are read from the CSVs already on disk; no download is
needed for them.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import sys
from collections import Counter
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import polars as pl  # noqa: E402

from backend.data.challenge.edge2 import football_data as fd  # noqa: E402
from backend.data.challenge.edge2.contracts import VERSION  # noqa: E402
from backend.data.challenge.edge2.inputs import LIFECYCLE_COLS, lifecycle_plausibility  # noqa: E402

DEFAULT_OUT = REPO_ROOT / "var" / "external" / "football_data"
DEFAULT_LIFECYCLE = REPO_ROOT / "var" / "lifecycle" / "match_lifecycle.parquet"
DEFAULT_SEASONS = "1920,2021,2122,2223,2324,2425,2526"


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _write_parquet(frame: pl.DataFrame, path: Path) -> None:
    tmp = path.with_suffix(".parquet.tmp")
    frame.write_parquet(tmp)
    os.replace(tmp, path)


def build(out_dir: Path, seasons: list[str], lifecycle_path: Path, *,
          retrieved_at: str | None = None) -> dict:
    """Load the CSVs in ``out_dir``, write the two parquet files and the manifest."""
    raw = fd.load_raw(out_dir)
    lifecycle = pl.read_parquet(lifecycle_path, columns=list(LIFECYCLE_COLS))
    plaus = lifecycle_plausibility(lifecycle)
    implausible = plaus.filter(~pl.col("lifecycle_ok"))["lifecycle_reason"].to_list()
    history = fd.to_history(raw)
    outside = fd.map_to_match_keys(raw, lifecycle)
    if outside.height and outside["kickoff_date"].max() >= fd._LOAD_BEFORE:
        raise ValueError("football_data: a kickoff on or after 2026-01-01 reached outside.parquet")
    _write_parquet(history, out_dir / "outside_history.parquet")
    _write_parquet(outside, out_dir / "outside.parquet")
    csv_files = sorted(p for p in out_dir.glob("*.csv") if fd._FILE_RE.match(p.name))
    manifest = {
        "schema": "challenge.edge2.football_data.manifest.v1",
        "version": VERSION,
        "retrieved_at": retrieved_at or dt.datetime.now(dt.timezone.utc).isoformat(),
        "source": {
            "base_url": fd.BASE_URL,
            "notes_url": "https://www.football-data.co.uk/notes.txt",
            "user_agent": fd.USER_AGENT,
            "terms": "football-data.co.uk private-use terms; owner-accepted one-off download",
        },
        "seasons": seasons,
        "leagues": sorted(fd.LEAGUE_FILES),
        "pinnacle_stale_from": fd.PINNACLE_STALE_FROM,
        "lifecycle": {"path": str(lifecycle_path), "sha256": _sha256(lifecycle_path),
                      "rows": lifecycle.height,
                      "implausible_by_reason": dict(sorted(Counter(implausible).items()))},
        "team_codes_sha256": _sha256(Path(fd.__file__).with_name("team_codes.csv")),
        "csv_files": [{"name": p.name, "sha256": _sha256(p), "bytes": p.stat().st_size}
                      for p in csv_files],
        "row_counts": {"raw_rows": raw.height, "outside_history_rows": history.height,
                       "outside_rows": outside.height},
        "sources": {"closing": sorted(fd.SOURCE_COLUMNS), "preclose": sorted(fd.PRECLOSE_COLUMNS)},
        "history_rows_by_source": dict(sorted(Counter(history["source"].to_list()).items())),
        "outputs": {
            "outside.parquet": {"sha256": _sha256(out_dir / "outside.parquet"),
                                "rows": outside.height},
            "outside_history.parquet": {"sha256": _sha256(out_dir / "outside_history.parquet"),
                                        "rows": history.height},
        },
        "mapping": fd.mapping_stats(raw, lifecycle),
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n",
                                           encoding="utf-8")
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--seasons", default=DEFAULT_SEASONS,
                        help="comma-separated football-data season codes, e.g. 2425,2526")
    parser.add_argument("--lifecycle", type=Path, default=DEFAULT_LIFECYCLE,
                        help="read-only match_lifecycle.parquet (match_key, actual_kickoff_utc)")
    parser.add_argument("--build", action="store_true",
                        help="write outside.parquet, outside_history.parquet and manifest.json")
    args = parser.parse_args(argv)

    seasons = [s.strip() for s in args.seasons.split(",") if s.strip()]
    fd.fetch(args.out_dir, seasons)
    print(f"fetch: {len(seasons) * len(fd.LEAGUE_FILES)} expected files in {args.out_dir}")
    if not args.build:
        return 0
    if not args.lifecycle.exists():
        print(f"error: lifecycle file not found: {args.lifecycle}", file=sys.stderr)
        return 2
    manifest = build(args.out_dir, seasons, args.lifecycle)
    m = manifest["mapping"]
    print(f"rows raw={manifest['row_counts']['raw_rows']} "
          f"history={manifest['row_counts']['outside_history_rows']} "
          f"outside={manifest['row_counts']['outside_rows']} "
          f"mapping_rate_matches={m['mapping_rate_raw_matches']} "
          f"mapping_rate_keys={m['mapping_rate_keys']} "
          f"lifecycle_implausible={manifest['lifecycle']['implausible_by_reason']} "
          f"keys_implausible_in_window={m['lifecycle_keys_implausible_in_window']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
