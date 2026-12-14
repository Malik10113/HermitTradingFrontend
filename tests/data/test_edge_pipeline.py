"""Known-answer tests for the layer pipeline facade (edge/pipeline.py).

Synthetic fixture only (``tests.data.fixtures.edge.synthetic``), written under ``tmp_path``.
``backend.config`` paths are monkeypatched to the fixture; nothing reads ``var/`` or the
sibling data repository.

Facts used (see the fixture docstring): M1 = 2026-02 (test month), kickoff K1; M2 =
2025-11 (training month), kickoff K2.  Spine rows: M1 18, M2 6.  Tokens: c_home:YES,
c_away:NO, c_away:YES, c_draw:YES (unresolved), c2_home:NO, c2_home:YES = 6.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import polars as pl
import pytest

from backend import config
from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import grid as G
from backend.data.copy_trade.edge import match_events as ME
from backend.data.copy_trade.edge import pipeline as P
from backend.data.copy_trade.edge import spine as S
from tests.data.fixtures.edge import synthetic as F

M1 = "2026-02"
M2 = "2025-11"


@pytest.fixture()
def env(tmp_path, monkeypatch):
    paths = F.write_inputs(tmp_path / "in")
    markets = tmp_path / "markets.parquet"
    pl.DataFrame(
        {"condition_id": ["c_home"], "token1": ["tok_c_home_yes"], "token2": ["tok_c_home_no"]}
    ).write_parquet(markets)
    monkeypatch.setattr(config, "BOOKS_DIR", paths["books_dir"])
    monkeypatch.setattr(config, "MARKETS", markets)
    return {"paths": paths, "root": tmp_path, "markets": markets}


def _build(env, out: Path, months=None) -> dict:
    p = env["paths"]
    return P.build_base(
        out,
        events_path=p["events"],
        lifecycle_path=p["lifecycle"],
        match_events_path=p["match_events"],
        fixture_map_path=p["fixture_map"],
        books_dir=p["books_dir"],
        months=months,
    )


@pytest.fixture()
def base(env):
    out = env["root"] / "base"
    manifest = _build(env, out)
    return out, manifest


def _tree_digest(root: Path) -> dict[str, str]:
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def _reveal(split: str) -> C.RevealRecord:
    return C.RevealRecord(
        universe="fixture",
        registration_hash="sha256:test",
        split=split,
        reveal_index=1,
        variant="test",
        ts_utc="2026-12-15T00:00:00Z",
        code_sha="test",
        code_dirty=False,
    )


# ---------------------------------------------------------------------------
# build_base
# ---------------------------------------------------------------------------


def test_build_base_counts_and_partitions(env, base):
    out, manifest = base
    counts = manifest["counts"]
    assert counts["tokens"] == 6
    assert counts["tokens_unresolved"] == 1          # c_draw:YES
    assert counts["matches"] == 2
    assert counts["matches_observed"] == 2
    assert counts["matches_without_lifecycle"] == 0
    assert counts["token_map_rows"] == 1             # only c_home:YES is in the book store
    assert counts["per_month"][M1]["spine_rows"] == 18
    assert counts["per_month"][M2]["spine_rows"] == 6

    ver16 = manifest["spine_ver16"]
    for month, rows in ((M1, 18), (M2, 6)):
        part = out / "spine" / ver16 / f"month={month}.parquet"
        assert part.is_file()
        frame = pl.read_parquet(part)
        C.check_schema(frame, C.SPINE_SCHEMA)
        assert frame.height == rows
        assert set(frame["month"].unique().to_list()) == {month}

    tokens = pl.read_parquet(out / "tokens.parquet")
    C.check_schema(tokens, C.TOKENS_SCHEMA)
    assert tokens.filter(~pl.col("resolved"))["token_key"].to_list() == [f"c_draw:YES"]


def test_build_base_idempotent_and_byte_identical(env, base):
    out, _ = base
    other = env["root"] / "base_again"
    _build(env, other)
    assert _tree_digest(out) == _tree_digest(other)

    part = next((out / "spine").rglob("month=2025-11.parquet"))
    before = part.stat().st_mtime_ns
    _build(env, out)
    assert part.stat().st_mtime_ns == before  # existing partition reused, not rewritten


def test_load_spine_months_concatenates_partitions(env, base):
    out, _ = base
    both = P.load_spine_months(out, [M1, M2])
    C.check_schema(both, C.SPINE_SCHEMA)
    assert both.height == 24
    assert both["month"].to_list() == sorted(both["month"].to_list())
    direct = S.load_spine(env["paths"]["events"], months=[M2])
    assert P.load_spine_months(out, [M2]).height == direct.height == 6


# ---------------------------------------------------------------------------
# grids
# ---------------------------------------------------------------------------


def _grid(out: Path, month: str, variant: str) -> pl.DataFrame:
    return P.build_grid_month(out, month, variant=variant)


def test_base60_grid_known_counts(base):
    out, _ = base
    m2 = _grid(out, M2, "base60")
    C.check_schema(m2, C.GRID_SCHEMA)
    # 2 tokens x 467 instants: t0 = K2 - 21600, instants t0 + 60k < K2 + 6400 -> k = 0..466.
    assert m2.height == 934
    assert m2["step_s"].unique().to_list() == [60]
    assert m2["weight"].unique().to_list() == [1.0]
    assert m2["month"].unique().to_list() == [M2]

    m1 = _grid(out, M1, "base60")
    # 4 tokens x 465 instants: t0 = K1 - 21600, 60k < 27900 -> k = 0..464.
    assert m1.height == 1860


def test_dense_grid_follows_the_step_rule(env, base):
    out, _ = base
    dense = _grid(out, M1, "base60_dense")
    C.check_schema(dense, C.GRID_SCHEMA)
    assert dense.height > _grid(out, M1, "base60").height
    assert set(dense["step_s"].unique().to_list()) <= {1, 5, 60}

    # Triggers the grid used: kickoff, ESPN events, price moves (module functions on the fixture).
    p = env["paths"]
    matches = pl.read_parquet(out / "matches.parquet").filter(pl.col("month") == M1)
    trig = [G.kickoff_triggers(matches)]
    trig.append(ME.event_triggers(ME.load_match_events(p["match_events"], lag_s=0)))
    spine = P.load_spine_months(out, [M1])
    trig.append(G.price_move_triggers(spine).filter(pl.col("match_key") == matches["match_key"][0]))
    ts = sorted(pl.concat(trig)["trigger_ts_s"].to_list())

    rows = dense.filter(pl.col("step_s") < 60).select("ts_s", "step_s").iter_rows()
    for t, step in rows:
        if step == 1:
            assert any(t - 60 <= x < t for x in ts), t
        else:
            assert not any(t - 60 <= x < t for x in ts), t
            assert any(t - 300 <= x < t - 60 for x in ts), t


def test_dense_grid_kind_is_a_trigger_kind(base):
    out, _ = base
    dense = _grid(out, M1, "base60_dense")
    kinds = set(dense.filter(pl.col("dense"))["trigger_kind"].drop_nulls().unique().to_list())
    assert kinds <= set(C.TRIGGER_KINDS)
    assert kinds  # the fixture has triggers


def test_write_grid_month_writes_both_variants_and_reuses(base):
    out, _ = base
    first = P.write_grid_month(out, M1, variant="base60")
    assert first["built"] is True and first["rows"] == 1860
    again = P.write_grid_month(out, M1, variant="base60")
    assert again["built"] is False and again["path"] == first["path"]
    dense = P.write_grid_month(out, M1, variant="base60_dense")
    assert "base60_dense" in dense["path"]


# ---------------------------------------------------------------------------
# edge rows and the outcome guard
# ---------------------------------------------------------------------------


def test_edge_rows_known_answer_for_training_month(base):
    out, _ = base
    grid = _grid(out, M2, "base60").select("token_key", "match_key", "ts_s")
    rows = P.edge_rows_month(out, M2, grid)
    C.check_schema(rows, C.EDGE_ROW_SCHEMA)
    assert rows.height == 934

    # Decision NO token at K2-600 (grid instant). Only print before exec (K2-595) is the
    # NO buy at K2-900 at 0.45, so the conservative ask is 0.45 + max(0.45*10bps, 0.001).
    row = rows.filter((pl.col("token_key") == "c2_home:NO") & (pl.col("ts_s") == F.K2 - 600)).row(0, named=True)
    assert row["exec_source"] == "conservative_fallback"
    assert row["fill_frac"] == 1.0
    assert row["a"] == pytest.approx(0.451, abs=1e-12)
    assert row["m_15m"] == pytest.approx(0.45, abs=1e-12)     # prints < K2+300
    assert row["y"] == 1.0                                    # NO settles 1 when YES settles 0
    assert row["fee"] is not None and row["fee_rate"] is not None
    assert row["fee"] == pytest.approx(row["fee_rate"] * row["a"] * (1 - row["a"]), rel=1e-12)
    assert row["edge_settle"] == pytest.approx(1.0 - row["a"] - row["fee"], rel=1e-12)
    assert row["null_reason"] is None


def test_edge_rows_refuse_test_month_without_reveal(base):
    out, _ = base
    grid = _grid(out, M1, "base60").select("token_key", "match_key", "ts_s")
    with pytest.raises(PermissionError):
        P.edge_rows_month(out, M1, grid)


def test_edge_rows_test_month_with_matching_reveal(base):
    out, _ = base
    grid = _grid(out, M1, "base60").select("token_key", "match_key", "ts_s").head(5)
    rows = P.edge_rows_month(out, M1, grid, reveal=_reveal(M1))
    assert rows.height == 5


def test_guard_rejects_reveal_for_other_split(base):
    out, _ = base
    grid = _grid(out, M1, "base60").select("token_key", "match_key", "ts_s").head(2)
    with pytest.raises(PermissionError):
        P.edge_rows_month(out, M1, grid, reveal=_reveal("2026-03"))


def test_guard_rejects_excluded_month(base):
    out, _ = base
    grid = _grid(out, M2, "base60").select("token_key", "match_key", "ts_s").head(2)
    with pytest.raises(PermissionError):
        P.edge_rows_month(out, "2026-10", grid)


# ---------------------------------------------------------------------------
# power check
# ---------------------------------------------------------------------------


def test_power_check_counts_on_fixture(base):
    out, _ = base
    result = P.power_check(out)
    assert result["n_test_matches"] == 1          # M1: observed, c_home:YES resolved and mapped
    assert result["per_month"][M1] == 1
    assert sum(result["per_month"].values()) == 1
    assert result["verdict"]["underpowered"] is True
    assert result["verdict"]["mde"] is None or result["verdict"]["mde"] > 0


# ---------------------------------------------------------------------------
# R1 reference
# ---------------------------------------------------------------------------


def _leaves(obj):
    if isinstance(obj, dict):
        for v in obj.values():
            yield from _leaves(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _leaves(v)
    else:
        yield obj


def test_r1_reference_runs_on_training_month_only(env, base):
    out, _ = base
    res = P.r1_reference(out, env["root"] / "ref", months=[M2], registration={"id": "fixture"})
    written = json.loads((env["root"] / "ref" / "r1_reference.json").read_text())
    assert written["months"] == [M2]
    assert res["registration_hash"].startswith("sha256:")
    assert set(res["code"]) == {"code_sha", "dirty"}

    numbers = res["numbers"]
    assert numbers["a_always_buy_base60"]["n_rows"] <= 934
    assert numbers["a_always_buy_base60"]["n_rows"] > 0
    assert numbers["c_price_level"]["folds"] == []     # fewer than four training months
    assert numbers["c_price_level"]["acted"]["mean"] == "not_available"
    assert numbers["h_power_check"]["n_test_matches"] == 1

    for leaf in _leaves(numbers):
        if isinstance(leaf, float):
            assert leaf == leaf and abs(leaf) != float("inf")
        assert leaf is not None


def test_walk_forward_folds_start_on_fourth_month(base):
    """The fixture has one training month, so the folds are exercised on a synthetic stack
    of four labelled months built from the real M2 base rows."""

    out, _ = base
    template = P._base60_rows(out, M2)
    months = ["2025-08", "2025-09", "2025-10", "2025-11"]
    rows = {m: template.with_columns(pl.lit(m).alias("month")) for m in months}
    for kind in ("price_level", "momentum"):
        res = P._walk_forward(kind, months, rows)
        assert [f["test_month"] for f in res["folds"]] == ["2025-11"]
        fold = res["folds"][0]
        assert fold["status"] in ("ok", "fit_failed")
        if fold["status"] == "ok":
            assert res["acted"].filter(pl.col("acted")).height == res["acted"].height
            assert fold["n_acted"] == res["acted"].height


def test_last_print_lookback_rule(env):
    """Coverage flags decide between a found print, outside_coverage and no_prior_print."""

    prints = S.load_spine(env["paths"]["events"]).filter(pl.col("role") == "taker")
    q = pl.DataFrame({"token_key": ["c2_home:NO", "c2_home:NO"], "ts_s": [F.K2 - 600, F.K2 - 1000]})
    base_cov = {"prev_in_tape": False, "next_in_tape": False, "next_loaded": False, "next_start_s": F.K2 + 10**9}

    found = P._last_prints(prints, base_cov, q)
    assert found["last_price"].to_list()[0] == pytest.approx(0.45)
    assert found["print_null_reason"].to_list() == [None, "no_prior_print"]

    prev_in = {**base_cov, "prev_in_tape": True}
    unseen = P._last_prints(prints, prev_in, q)
    assert unseen["print_null_reason"].to_list() == [None, "outside_coverage"]

    # A query at or after the next month's start with that month in the tape but not loaded.
    late = pl.DataFrame({"token_key": ["c2_home:NO"], "ts_s": [F.K2 + 1000]})
    lost = {"prev_in_tape": True, "next_in_tape": True, "next_loaded": False, "next_start_s": F.K2 + 500}
    res = P._last_prints(prints, lost, late)
    assert res["last_price"].to_list() == [None]
    assert res["print_null_reason"].to_list() == ["outside_coverage"]

    loaded = {**lost, "next_loaded": True}
    assert P._last_prints(prints, loaded, late)["last_price"].to_list() == [pytest.approx(0.45)]


def test_r1_reference_refuses_test_month(env, base):
    out, _ = base
    with pytest.raises(PermissionError):
        P.r1_reference(out, env["root"] / "ref2", months=[M1])


def _json_docs(text: str) -> list[dict]:
    decoder = json.JSONDecoder()
    docs, idx = [], 0
    while idx < len(text):
        if text[idx].isspace():
            idx += 1
            continue
        obj, idx = decoder.raw_decode(text, idx)
        docs.append(obj)
    return docs


def test_cli_base_then_power_prints_json(env, capsys):
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "edge_pipeline_cli", Path(__file__).resolve().parents[2] / "scripts" / "edge_pipeline.py"
    )
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    p = env["paths"]
    out = env["root"] / "cli"
    args = [
        "base",
        "--out",
        str(out),
        "--events",
        str(p["events"]),
        "--lifecycle",
        str(p["lifecycle"]),
        "--match-events",
        str(p["match_events"]),
        "--fixture-map",
        str(p["fixture_map"]),
        "--books-dir",
        str(p["books_dir"]),
    ]
    assert cli.main(args) == 0
    assert cli.main(["power", "--out", str(out)]) == 0
    docs = _json_docs(capsys.readouterr().out)
    assert [d["cmd"] for d in docs] == ["base", "power"]
    assert docs[1]["n_test_matches"] == 1
