"""Build the L0 book token map for the copy-trade edge programme (read-only on the store).

Usage::

    uv run python scripts/edge_book.py --tokens <tokens.parquet> --out <dir> [--books-dir <dir>]

``<tokens.parquet>`` must carry a ``token_key`` column (TOKENS_SCHEMA).  Writes
``<out>/token_map.parquet`` and ``<out>/coverage_summary.json``.  The book store
and the markets table are opened read-only.  Do not run this on the full token
universe without a bounded token list: it scans every book partition.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import duckdb
import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend import config  # noqa: E402
from backend.data.copy_trade.edge import book  # noqa: E402
from backend.data.copy_trade.edge import contracts as C  # noqa: E402


def _summary(token_map: pl.DataFrame, tokens: pl.DataFrame, books_dir: Path) -> dict:
    files = sorted(str(p) for p in books_dir.glob("year_month=*/*/*.parquet"))
    per_token: list[tuple] = []
    if files and token_map.height:
        con = duckdb.connect()
        con.execute("SET enable_progress_bar = false")
        con.execute("SET memory_limit = '2GB'")
        con.execute("SET threads = 2")
        con.register("tm_src", token_map.select(["book_token_id"]).unique())
        con.execute("CREATE TEMP TABLE tm AS SELECT * FROM tm_src")
        per_token = con.execute(
            "SELECT b.token_id, count(*), min(b.timestamp_ms), max(b.timestamp_ms) "
            "FROM read_parquet(?) b WHERE b.token_id IN (SELECT book_token_id FROM tm) "
            "GROUP BY b.token_id",
            [files],
        ).fetchall()
        con.close()
    snaps = {t: n for t, n, _, _ in per_token}
    return {
        "builder_version": book.BUILDER_VERSION,
        "contracts_version": C.CONTRACTS_VERSION,
        "books_dir": str(books_dir),
        "markets_table": str(config.MARKETS),
        "coverage_window_utc": list(C.BOOK_COVERAGE),
        "tokens_requested": tokens.height,
        "tokens_mapped": token_map.height,
        "tokens_unmapped": tokens.height - token_map.height,
        "mapped_by_book_side": {
            side: int(n) for side, n in token_map.group_by("book_side").len().iter_rows()
        },
        "mapped_with_snapshots": len(snaps),
        "snapshots_total_for_mapped": int(sum(snaps.values())),
        "first_snapshot_ms": min((r[2] for r in per_token), default=None),
        "last_snapshot_ms": max((r[3] for r in per_token), default=None),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--tokens", required=True, type=Path, help="parquet with a token_key column")
    parser.add_argument("--out", required=True, type=Path, help="output directory")
    parser.add_argument("--books-dir", type=Path, default=None, help="override config.BOOKS_DIR")
    args = parser.parse_args()

    tokens = pl.read_parquet(args.tokens, columns=["token_key"]).unique()
    books_dir = Path(args.books_dir) if args.books_dir is not None else Path(config.BOOKS_DIR)
    token_map = book.map_tokens(tokens, books_dir=books_dir)

    args.out.mkdir(parents=True, exist_ok=True)
    token_map.write_parquet(args.out / "token_map.parquet")
    summary = _summary(token_map, tokens, books_dir)
    (args.out / "coverage_summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n")
    print(json.dumps({k: summary[k] for k in ("tokens_requested", "tokens_mapped", "tokens_unmapped")}))


if __name__ == "__main__":
    main()
