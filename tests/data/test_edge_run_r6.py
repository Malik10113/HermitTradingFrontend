"""R6 driver on a synthetic R5 directory with injected cost, quote and print seams.

Nothing here reads the sibling repository, the network or real data.  The cost, quote and print
functions are injected; the response policy itself (decide, calibrate_theta, simulate_actions,
ledger_rows) is the merged code under test.
"""

from __future__ import annotations

import importlib.util
import json
from datetime import datetime, timezone
from pathlib import Path

import polars as pl
import pytest

from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import ledger as L
from backend.data.copy_trade.edge import response as R
from backend.data.copy_trade.edge import run_r6 as R6

NOW = "2026-12-15T00:00:00Z"
MONTHS = ("2026-01", "2026-02", "2026-03")
UNSEEN = "2026-10"
FAR_PLACEBO_PRED = {
    "2026-01": (0.05, 0.03, 0.09), "2026-02": (0.10, 0.10, 0.10), "2026-03": (0.05, 0.03, 0.09),
    "2026-10": (0.05, 0.03, 0.09),
}
FALLBACK_EVENT = "2026-03-e0"
SKILLED_Y = 1.0
PLACEBO_Y = 0.0
FRESH_FILL = 0.51
FEE = 0.01
SKILLED_PRED = 0.2
PRICE_AT = 0.52
PRICE_BEFORE = 0.5
CLOCK_DRIFT = 0.01


def _start_s(month: str) -> int:
    return int(datetime(int(month[:4]), int(month[5:7]), 1, tzinfo=timezone.utc).timestamp())


def _events(month: str) -> pl.DataFrame:
    start = _start_s(month)
    rows = []
    for j in range(6):
        skilled = j < 3
        rows.append({
            "event_id": f"{month}-e{j}", "month": month, "wallet": f"w{'s' if skilled else 'p'}{j}",
            "token_key": f"{month}-tok{j}", "match_key": f"{month}-match{j % 3}", "league": "epl",
            "t0_s": start + 3600 + 100 * j, "entry_price": 0.5, "size_usd": 10.0,
            "p_skilled": 0.9 if skilled else 0.1, "own_edge_shrunk": 0.1, "is_skilled": skilled,
            "is_placebo": not skilled, "phase": "pre_match", "secs_to_kickoff": 3600, "goal_diff": 0,
            "price_band": "0.50", "y": SKILLED_Y if skilled else PLACEBO_Y,
        })
    return pl.DataFrame(rows, schema=C.SKILL_EVENT_SCHEMA)


def _distortion(month: str, events: pl.DataFrame) -> pl.DataFrame:
    placebo_pred = dict(zip(range(3, 6), FAR_PLACEBO_PRED[month]))
    rows = []
    for row in events.iter_rows(named=True):
        j = int(row["event_id"][-1])
        pred = SKILLED_PRED if row["is_skilled"] else placebo_pred[j]
        for label in [str(d) for d in C.RESPONSE_DELAYS_S] + [C.PICTURE_KICKOFF_LABEL]:
            rows.append({
                "event_id": row["event_id"], "delay_label": label, "pred_gap_mean": pred,
                "pred_gap_lo90": pred - 0.01, "pred_gap_hi90": pred + 0.01, "pit": None,
                "absorption": None, "moment_type": "quiet",
            })
    return pl.DataFrame(rows, schema=C.DISTORTION_SCHEMA)


def _picture(events: pl.DataFrame) -> pl.DataFrame:
    rows = []
    for row in events.iter_rows(named=True):
        t0 = row["t0_s"]
        gap = row["y"] - PRICE_AT
        for label, delay in [(str(d), d) for d in C.PICTURE_DELAYS_S] + [(C.PICTURE_KICKOFF_LABEL, None)]:
            rows.append({
                "event_id": row["event_id"], "delay_label": label, "delay_s": delay,
                "t_s": t0 + (delay or 0), "price_before": PRICE_BEFORE, "price_at": PRICE_AT,
                "price_source": "book_mid", "book_age_s": 1.0, "clock_drift": CLOCK_DRIFT,
                "news_jump": 0.0, "footprint": 0.0,
                "residual": PRICE_AT - PRICE_BEFORE - CLOCK_DRIFT, "gap_left": gap,
                "moment_type": "quiet", "n_news_events": 0,
            })
    return pl.DataFrame(rows, schema=C.PICTURE_SCHEMA)


def _write_r5(root: Path, months: tuple[str, ...] = MONTHS + (UNSEEN,)) -> Path:
    for m in months:
        ev = _events(m)
        for kind, frame in (("events", ev), ("picture", _picture(ev)), ("distortion", _distortion(m, ev))):
            (root / kind).mkdir(parents=True, exist_ok=True)
            frame.write_parquet(root / kind / f"{m}.parquet")
    return root


def _cost(rows: pl.DataFrame) -> pl.DataFrame:
    fresh = pl.col("event_id") != FALLBACK_EVENT
    return rows.with_columns(
        pl.when(fresh).then(pl.lit(FRESH_FILL)).otherwise(pl.lit(0.55)).cast(pl.Float64).alias("fill_price"),
        pl.lit(FEE).cast(pl.Float64).alias("fee"),
        fresh.alias("fresh"),
    ).with_columns(
        (pl.col("fill_price") - 0.5 + pl.col("fee")).alias("cost"),
        pl.when(pl.col("fresh")).then(pl.lit("book")).otherwise(pl.lit("conservative_fallback")).alias("exec_source"),
    )


def _quotes(keys: pl.DataFrame) -> pl.DataFrame:
    stale = pl.col("token_key") == f"{MONTHS[2]}-tok1"
    return keys.with_columns(
        pl.when(stale).then(pl.lit(500.0)).otherwise(pl.lit(10.0)).alias("book_age_s"),
        pl.lit(0.5).alias("best_bid"),
        pl.lit(None, dtype=pl.Utf8).alias("book_null_reason"),
    ).select("token_key", "ts_s", "book_age_s", "best_bid", "book_null_reason")


def _prints() -> pl.DataFrame:
    # One taker SELL at 0.49 on the first event's token, 100 s after its entry: a maker fill.
    # One taker BUY on the stale-quote token at 4400 s into its month (quiet-book rule): the exit
    # book snapshot (exit - 500 s, see _quotes) is then older than the last print, so it is stale.
    start = _start_s(MONTHS[1])
    start_3 = _start_s(MONTHS[2])
    return pl.DataFrame({
        "token_key": [f"{MONTHS[1]}-tok0", f"{MONTHS[2]}-tok1"],
        "ts_s": [start + 3700, start_3 + 4400],
        "role": ["taker", "taker"],
        "side": ["SELL", "BUY"], "price": [0.49, 0.5],
    }, schema={"token_key": pl.Utf8, "ts_s": pl.Int64, "role": pl.Utf8, "side": pl.Utf8, "price": pl.Float64})


def _bindings(month: str) -> R6.MonthBindings:
    return R6.MonthBindings(prints=_prints(), quotes_fn=_quotes, fills_fn=lambda q: q, prints_fn=lambda q: q)


@pytest.fixture()
def r5(tmp_path: Path) -> Path:
    return _write_r5(tmp_path / "r5")


@pytest.fixture()
def reg(tmp_path: Path) -> Path:
    path = tmp_path / "R6_registration.json"
    path.write_text(json.dumps({"registration": "R6 synthetic test"}), encoding="utf-8")
    return path


def _run(tmp_path: Path, r5: Path, reg: Path, **kw) -> dict:
    kw.setdefault("cost_fn", _cost)
    kw.setdefault("bindings_fn", _bindings)
    return R6.run_r6(
        r5_dir=r5, registration_path=reg, out_root=tmp_path / "out",
        ledger_path=tmp_path / "holdout.jsonl", now_utc=NOW, **kw,
    )


def test_theta_uses_only_prior_month_placebo_statistics(tmp_path: Path, r5: Path, reg: Path) -> None:
    results = _run(tmp_path, r5, reg)
    theta = results["theta"]
    assert theta["2026-01"] is None, "first month has no prior placebo statistic: no action"
    prior_02 = [0.03, 0.01, 0.07]  # 2026-01 placebo statistics: predicted gap minus cost 0.02
    assert theta["2026-02"] == pytest.approx(R.calibrate_theta(pl.Series(prior_02)))
    own_02 = R.calibrate_theta(pl.Series([0.08, 0.08, 0.08]))
    assert theta["2026-02"] != pytest.approx(own_02), "theta must not use the month's own placebos"
    prior_03 = [0.03, 0.01, 0.07, 0.08, 0.08, 0.08]
    assert theta["2026-03"] == pytest.approx(R.calibrate_theta(pl.Series(prior_03)))


def test_only_fresh_rows_are_acted_and_fallback_is_excluded_from_verdicts(tmp_path: Path, r5: Path, reg: Path) -> None:
    results = _run(tmp_path, r5, reg)
    resp = pl.read_parquet(tmp_path / "out" / "response" / "2026-03.parquet")
    fb = resp.filter((pl.col("event_id") == FALLBACK_EVENT) & (pl.col("action") == "none"))
    assert fb.height == 1 and fb["acted"][0] is False, "a stale-priced decision never acts"
    assert fb["realised_edge"][0] is None
    assert resp.filter(pl.col("action") == "take_hold").filter(pl.col("acted")).filter(~pl.col("fresh")).height == 0
    acted_fresh_s = (
        pl.concat([pl.read_parquet(p) for p in sorted((tmp_path / "out" / "response").glob("*.parquet"))])
        .filter((pl.col("action") == "take_hold") & pl.col("acted") & ~pl.col("is_placebo") & pl.col("fresh")
                & pl.col("realised_edge").is_not_null())
    )
    assert results["tests"]["T0"]["n_decisions"] == acted_fresh_s.height
    assert results["tests"]["T0"]["verdict"] == "pass", "every skilled realised edge is +0.48 on a fresh book"
    assert results["tests"]["T0"]["ci"]["mean"] == pytest.approx(1.0 - FRESH_FILL - FEE)


def test_t3_skilled_minus_placebo_is_computed_on_matches(tmp_path: Path, r5: Path, reg: Path) -> None:
    results = _run(tmp_path, r5, reg)
    t3 = results["tests"]["T3"]
    assert t3["verdict"] == "pass"
    assert t3["n_matches"] >= 1
    assert t3["ci"]["mean"] == pytest.approx((1.0 - FRESH_FILL - FEE) - (0.0 - FRESH_FILL - FEE))
    assert t3["ci"]["lo"] > 0.0


def test_fixed_instant_summary_is_copied(tmp_path: Path, r5: Path, reg: Path) -> None:
    fixed = tmp_path / "fixed"
    fixed.mkdir()
    (fixed / "summary.json").write_text(json.dumps({"instants": {"kickoff": {"verdict": "not_available"}}}),
                                        encoding="utf-8")
    results = _run(tmp_path, r5, reg, fixed_instant_dir=fixed)
    assert results["fixed_instant"]["summary"]["instants"]["kickoff"]["verdict"] == "not_available"
    assert (tmp_path / "out" / "fixed_instant_summary.json").is_file()


def test_g4_not_available_without_unseen_settled_matches_and_no_reveal(tmp_path: Path, r5: Path, reg: Path) -> None:
    results = _run(tmp_path, r5, reg, settled_fn=lambda: 0)
    assert results["g4"]["g4_verdict"] == "not_available"
    assert results["g4"]["n_unseen_settled_matches"] == 0
    records = L.read_ledger(tmp_path / "holdout.jsonl")
    assert {r.split for r in records} == set(MONTHS), "reveals only for the registered test months"
    assert UNSEEN not in {r.split for r in records}
    assert UNSEEN in results["skipped_months"]
    assert UNSEEN not in results["predicted_months"]


def test_g4_underpowered_with_few_settled_unseen_matches(tmp_path: Path, r5: Path, reg: Path) -> None:
    results = _run(tmp_path, r5, reg, settled_fn=lambda: 3)
    assert results["g4"]["g4_verdict"] == "underpowered"
    assert results["g4"]["power"]["mde"] > C.EFFECT_SIZE_PER_SHARE
    assert UNSEEN not in {r.split for r in L.read_ledger(tmp_path / "holdout.jsonl")}


def test_g4_without_base_layer_is_not_available(tmp_path: Path, r5: Path, reg: Path) -> None:
    results = _run(tmp_path, r5, reg)
    assert results["g4"]["g4_verdict"] == "not_available"
    assert results["g4"]["n_unseen_settled_matches"] is None


def test_results_manifest_note_and_ledger_are_written(tmp_path: Path, r5: Path, reg: Path) -> None:
    results = _run(tmp_path, r5, reg)
    out = tmp_path / "out"
    for name in ("results.json", "manifest.json", "note.md", "ledger.parquet", "attribution.json"):
        assert (out / name).is_file(), name
    assert (out / "response" / "2026-02.parquet").is_file()
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert set(manifest["reveals"]) == set(MONTHS)
    assert manifest["registration_hash"].startswith("sha256:")
    for test in results["tests"].values():
        assert test["verdict"] in C.VERDICTS
    assert results["g4"]["g4_verdict"] in C.VERDICTS
    assert "Historical simulation only" in (out / "note.md").read_text(encoding="utf-8")
    ledger = pl.read_parquet(out / "ledger.parquet")
    C.check_schema(ledger, C.ATTRIB_LEDGER_SCHEMA)
    assert ledger.height > 0
    gap = (ledger["own_edge"] - ledger["absorbed"] - ledger["clock_news"] - ledger["spread_impact"]
           - ledger["fee"] - ledger["realised_edge"]).abs().max()
    assert gap <= 1e-9


def test_arms_report_fallback_exit_and_maker_fill(tmp_path: Path, r5: Path, reg: Path) -> None:
    results = _run(tmp_path, r5, reg)
    assert results["arms"]["take_exit_skilled"]["fallback_rows"] >= 1
    assert results["arms"]["maker_bid_skilled"]["n_rows"] >= 1
    assert results["arms"]["maker_bid_skilled"]["fill_rate"] is not None
    assert results["arms"]["gap_curve"], "realised vs predicted gap per delay is reported"


def test_missing_r5_dataset_and_registration_fail_clearly(tmp_path: Path, r5: Path, reg: Path) -> None:
    (r5 / "picture" / "2026-02.parquet").unlink()
    with pytest.raises(FileNotFoundError, match="2026-02|no month"):
        _run(tmp_path, r5, reg)
    with pytest.raises(FileNotFoundError, match="registration"):
        _run(tmp_path, _write_r5(tmp_path / "r5b"), tmp_path / "absent.json")


def test_cli_help_smoke() -> None:
    path = Path(__file__).resolve().parents[2] / "scripts" / "edge_r6.py"
    spec = importlib.util.spec_from_file_location("edge_r6_cli", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with pytest.raises(SystemExit) as exc:
        module.main(["--help"])
    assert exc.value.code == 0


QUIET_EVENT = "{m}-e1"      # skilled, priced on a quiet book (owner 2026-12-15 quiet-book rule)
FALLBACK_HOLD_EVENT = "{m}-e2"  # skilled, priced on the conservative fallback


def _quiet_sim(dec, month, *, events, prints, fold):
    """Stand-in for a cost layer that prices some acted decisions on a quiet book.

    ``response.decide`` gates acting on ``fresh`` and ``cost_at`` does not emit ``book_quiet`` yet, so
    this wrapper relabels one skilled event per month as a quiet-book hold and one as a fallback hold
    (``fresh`` False) and lets the real ``simulate_actions`` price the holds, exits and maker legs.
    The test checks the verdict aggregation in run_r6, not the pricing rule.
    """

    quiet = pl.col("event_id") == QUIET_EVENT.format(m=month)
    fallback = pl.col("event_id") == FALLBACK_HOLD_EVENT.format(m=month)
    d = dec.with_columns(
        pl.when(quiet).then(pl.lit("book_quiet")).when(fallback).then(pl.lit("conservative_fallback"))
        .otherwise(pl.col("exec_source")).alias("exec_source"),
        pl.when(quiet | fallback).then(pl.lit(False)).otherwise(pl.col("fresh")).alias("fresh"),
    )
    return R.simulate_actions(d, month, events=events, prints=_prints(), quotes_fn=_quotes, fold=fold)


def test_book_quiet_rows_enter_primary_verdict_and_not_fresh_only(tmp_path: Path, r5: Path, reg: Path) -> None:
    results = _run(tmp_path, r5, reg, simulate_fn=_quiet_sim)
    resp = pl.concat([pl.read_parquet(p) for p in sorted((tmp_path / "out" / "response").glob("*.parquet"))])
    acted_s = resp.filter((pl.col("action") == "take_hold") & pl.col("acted").fill_null(False)
                          & ~pl.col("is_placebo").fill_null(False))
    settled_s = acted_s.filter(pl.col("realised_edge").is_not_null())
    quiet = settled_s.filter(pl.col("exec_source") == "book_quiet")
    book = settled_s.filter(pl.col("exec_source") == "book")
    fallback_rows = acted_s.filter(~pl.col("exec_source").is_in(["book", "book_quiet"]))

    assert quiet.height >= 1, "the quiet-book holds must exist in the test months"
    assert fallback_rows.height >= 1, "the fallback holds must exist in the test months"
    # Primary verdict: fresh and quiet books both enter; the fallback rows never do.
    assert results["tests"]["T0"]["n_decisions"] == book.height + quiet.height
    assert results["tests"]["T0"]["verdict"] == "pass"
    assert results["verdict_exec_sources"] == ["book", "book_quiet"]
    # Fresh-only sensitivity: the quiet rows are not in it.
    assert set(results["fresh_only"]) == {"T0", "T3"}
    assert results["fresh_only"]["T0"]["n_decisions"] == book.height
    assert results["fresh_only"]["T0"]["details"]["source"] == "fresh_only"
    assert results["tests"]["T0"]["details"]["source"] == "primary"
    # Fallback rows are counted and reported apart, never pooled.
    assert results["fallback"]["skilled_fallback_rows"] == fallback_rows.height
    assert results["fallback"]["skilled_quiet_rows"] == acted_s.filter(pl.col("exec_source") == "book_quiet").height
    assert results["arms"]["take_hold_skilled"]["fallback_rows"] == fallback_rows.height
    note = (tmp_path / "out" / "note.md").read_text(encoding="utf-8")
    assert "Sensitivity: fresh-only rows" in note


PROFIT_DELAY_S = 30
GOOD_FILL = FRESH_FILL     # skilled realises 1 - 0.51 - 0.01 = +0.48 at PROFIT_DELAY_S
BAD_FILL = 0.999           # skilled realises 1 - 0.999 - 0.01 = -0.009 at every other delay


def _cost_one_delay(rows: pl.DataFrame) -> pl.DataFrame:
    """Fresh-book cost that is profitable for skilled events at PROFIT_DELAY_S only."""

    fill = (pl.when(pl.col("delay_s") == PROFIT_DELAY_S).then(pl.lit(GOOD_FILL))
            .otherwise(pl.lit(BAD_FILL)).cast(pl.Float64))
    return rows.with_columns(
        fill.alias("fill_price"),
        pl.lit(FEE).cast(pl.Float64).alias("fee"),
        pl.lit(True).alias("fresh"),
        (fill - 0.5 + pl.lit(FEE)).alias("cost"),
        pl.lit("book").alias("exec_source"),
    )


def test_per_delay_arms_show_only_the_profitable_delay_and_are_not_pooled(tmp_path: Path, r5: Path, reg: Path) -> None:
    results = _run(tmp_path, r5, reg, cost_fn=_cost_one_delay)
    per_delay = results["per_delay"]
    assert set(per_delay) == {str(d) for d in C.RESPONSE_DELAYS_S}, "every response delay has an arm"
    for key, arm in per_delay.items():
        assert {"T0", "T3", "n_acted", "n_clusters", "delay_s", "theta_by_month"} <= set(arm)
        assert arm["delay_s"] == int(key)
        assert arm["n_clusters"] <= arm["n_acted"]
    good = per_delay[str(PROFIT_DELAY_S)]
    assert good["T0"]["verdict"] == "pass"
    assert good["T0"]["ci"]["mean"] == pytest.approx(1.0 - GOOD_FILL - FEE)
    assert good["n_acted"] >= 1
    for key, arm in per_delay.items():
        if int(key) == PROFIT_DELAY_S:
            continue
        assert arm["T0"]["verdict"] == "fail", f"delay {key} is not profitable and must not pass"
        assert arm["T0"]["ci"]["mean"] == pytest.approx(1.0 - BAD_FILL - FEE)
    # Not pooled: the chosen-delay policy takes the cheapest delay for every event, so its T0 equals
    # the PROFIT_DELAY_S arm; the loss-making arms do not inherit that pass.
    assert results["tests"]["T0"]["verdict"] == "pass"
    assert results["tests"]["T0"]["ci"]["mean"] == pytest.approx(good["T0"]["ci"]["mean"])
    assert results["tests"]["T0"]["ci"]["mean"] != pytest.approx(per_delay["1"]["T0"]["ci"]["mean"])
    note = (tmp_path / "out" / "note.md").read_text(encoding="utf-8")
    assert "Per fixed delay" in note
    assert f"| {PROFIT_DELAY_S} |" in note


def test_month_without_distortion_is_recorded_and_makes_no_decision(tmp_path: Path, r5: Path, reg: Path) -> None:
    """R5 has no prediction for its first month: kept, recorded, no decision, no placebo statistic."""

    first = MONTHS[0]
    (r5 / "distortion" / f"{first}.parquet").unlink()
    results = _run(tmp_path, r5, reg)
    out = tmp_path / "out"
    assert results["months_no_prediction"] == [first]
    assert json.loads((out / "manifest.json").read_text(encoding="utf-8"))["months_no_prediction"] == [first]
    resp_first = pl.read_parquet(out / "response" / f"{first}.parquet")
    assert resp_first.filter(pl.col("acted").fill_null(False)).height == 0, "no decision in the unpredicted month"
    # Its placebo statistics do not exist, so the next month has no theta; the one after uses month 2 only.
    assert results["theta"][MONTHS[1]] is None
    prior_02 = [0.08, 0.08, 0.08]  # 2026-02 placebo statistics: predicted gap 0.10 minus cost 0.02
    assert results["theta"][MONTHS[2]] == pytest.approx(R.calibrate_theta(pl.Series(prior_02)))


def test_distortion_month_without_events_still_fails(tmp_path: Path, r5: Path, reg: Path) -> None:
    src = _write_r5(tmp_path / "r5c")
    (src / "distortion" / f"{MONTHS[0]}.parquet").unlink()
    (src / "distortion" / "2026-06.parquet").write_bytes((src / "distortion" / f"{MONTHS[2]}.parquet").read_bytes())
    with pytest.raises(FileNotFoundError, match=r"events missing for months \['2026-06'\]"):
        _run(tmp_path, src, reg)


# ---------------------------------------------------------------------------
# maker arm, queue mode (v3): injected queue_fn, prints carry shares
# ---------------------------------------------------------------------------


def _prints_with_shares() -> pl.DataFrame:
    """_prints() plus, for each month's queued skilled token, one 1-share SELL at exactly the entry every
    5 s.  Every maker window (t_s, t_s + MAKER_WAIT_S] then holds 60 shares at the entry price, so the
    queue rule gives fill_frac (60 - 50) / (STAKE_USD / 0.5) = 0.5 for that token."""

    base = _prints().with_columns(pl.lit(1.0).cast(pl.Float64).alias("shares"))
    rows = [
        {"token_key": f"{m}-tok2", "ts_s": _start_s(m) + 3600 + k, "role": "taker", "side": "SELL",
         "price": 0.5, "shares": 1.0}
        for m in MONTHS for k in range(0, 1800, 5)
    ]
    extra = pl.DataFrame(rows, schema=base.schema)
    return pl.concat([base, extra], how="vertical")


def _fake_queue(queries: pl.DataFrame) -> pl.DataFrame:
    """Deterministic queue answers by skilled token: tok0 no snapshot, tok1 marketable, tok2 queued
    behind 50 shares (partial fill, see _prints_with_shares)."""

    rows = []
    for row in queries.iter_rows(named=True):
        tok = row["token_key"]
        if tok.endswith("-tok0"):
            best_ask, queue_ahead = None, None
        elif tok.endswith("-tok1"):
            best_ask, queue_ahead = 0.5, 0.0
        else:
            best_ask, queue_ahead = 0.6, 50.0
        rows.append({
            "qrow": row["qrow"], "book_ts_ms": int(row["ts_s"]) * 1000 - 1000, "book_age_s": 1.0,
            "best_bid": 0.49, "best_ask": best_ask, "queue_ahead_shares": queue_ahead,
        })
    return pl.DataFrame(rows, schema=C.MAKER_BOOK_SCHEMA)


def _bindings_queue(month: str) -> R6.MonthBindings:
    return R6.MonthBindings(prints=_prints_with_shares(), quotes_fn=_quotes, fills_fn=lambda q: q,
                            prints_fn=lambda q: q, queue_fn=_fake_queue)


def _maker_rows(out: Path) -> pl.DataFrame:
    resp = pl.concat([pl.read_parquet(p) for p in sorted((out / "response").glob("*.parquet"))])
    return resp.filter((pl.col("action") == "maker_bid") & ~pl.col("is_placebo").fill_null(False))


def test_queue_mode_manifest_exec_source_counts_and_weighted_mean(tmp_path: Path, r5: Path, reg: Path) -> None:
    results = _run(tmp_path, r5, reg, bindings_fn=_bindings_queue, maker_mode="queue")
    out = tmp_path / "out"
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["maker_mode"] == "queue"
    assert manifest["variant"] == R6.VARIANT_MAKER_QUEUE, "queue run with the default label is relabelled"
    assert "maker mode queue" in (out / "note.md").read_text(encoding="utf-8")

    mk = _maker_rows(out)
    arm = results["arms"]["maker_bid_skilled"]
    counts = {src: mk.filter(pl.col("exec_source") == src).height for src in C.MAKER_EXEC_SOURCES}
    assert arm["n_by_exec_source"] == counts, "zeros included for every maker exec source"
    assert set(arm["n_by_exec_source"]) == set(C.MAKER_EXEC_SOURCES)
    assert sum(counts.values()) == arm["n_rows"] == mk.height
    assert counts["maker_no_book"] >= 1 and counts["maker_marketable"] >= 1
    assert arm["n_excluded"] == counts["maker_no_book"] + counts["maker_marketable"]

    live = mk.filter(~pl.col("exec_source").is_in(["maker_no_book", "maker_marketable"]))
    assert live.height >= 1
    assert arm["fill_rate"] == pytest.approx((live["fill_frac"] > 0).sum() / live.height)
    assert arm["mean_fill_frac"] == pytest.approx(0.5), "queued token: 60 shares ahead-adjusted to 0.5 fill"
    weighted = live.filter(pl.col("realised_edge").is_not_null())
    expected = float((weighted["fill_frac"] * weighted["realised_edge"]).sum() / weighted["fill_frac"].sum())
    assert arm["mean_realised_filled"] == pytest.approx(expected)
    filled = live.filter(pl.col("fill_frac") > 0)
    unfilled = live.filter(pl.col("fill_frac") <= 0)
    if filled.height and unfilled.height:
        adverse = (filled["y"] - filled["entry_price"]).mean() - (unfilled["y"] - unfilled["entry_price"]).mean()
        assert arm["adverse_selection"] == pytest.approx(adverse)


def test_touch_mode_summary_keys_unchanged_and_manifest_records_touch(tmp_path: Path, r5: Path, reg: Path) -> None:
    results = _run(tmp_path, r5, reg)
    assert set(results["arms"]["maker_bid_skilled"]) == {
        "n_rows", "fill_rate", "mean_realised_filled", "adverse_selection", "adverse_selection_def",
    }
    manifest = json.loads((tmp_path / "out" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["maker_mode"] == "touch"


def test_invalid_maker_mode_raises_before_any_reveal(tmp_path: Path, r5: Path, reg: Path) -> None:
    with pytest.raises(ValueError, match="maker_mode"):
        _run(tmp_path, r5, reg, maker_mode="bogus")
    assert not (tmp_path / "holdout.jsonl").exists(), "validation precedes the reveal"


def test_queue_mode_without_queue_fn_raises(tmp_path: Path, r5: Path, reg: Path) -> None:
    with pytest.raises(ValueError, match="queue_fn"):
        _run(tmp_path, r5, reg, bindings_fn=_bindings, maker_mode="queue")


def test_cli_rejects_unknown_maker_mode(capsys: pytest.CaptureFixture[str]) -> None:
    path = Path(__file__).resolve().parents[2] / "scripts" / "edge_r6.py"
    spec = importlib.util.spec_from_file_location("edge_r6_cli_mode", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with pytest.raises(SystemExit) as exc:
        module.main(["--r5-dir", "unused", "--maker-mode", "bogus"])
    assert exc.value.code == 2
    assert "--maker-mode" in capsys.readouterr().err


def test_maker_queue_summary_weights_by_fill_frac_and_leaves_out_excluded_rows() -> None:
    mk = pl.DataFrame({
        "exec_source": ["maker_queue_full", "maker_queue_partial", "maker_queue_unfilled",
                        "maker_no_book", "maker_marketable"],
        "fill_frac": [1.0, 0.25, 0.0, None, None],
        "realised_edge": [0.2, 0.6, None, None, None],
        "y": [1.0, 1.0, 0.0, 1.0, 0.0],
        "entry_price": [0.8, 0.4, 0.5, 0.5, 0.5],
    }).with_columns((pl.col("y") - pl.col("entry_price")).alias("y_minus_entry"))
    arm = R6._maker_queue_summary(mk)
    assert arm["n_rows"] == 5 and arm["n_excluded"] == 2
    assert arm["n_by_exec_source"] == {src: 1 for src in C.MAKER_EXEC_SOURCES}
    assert arm["fill_rate"] == pytest.approx(2 / 3)
    assert arm["mean_fill_frac"] == pytest.approx(1.25 / 3)
    # weighted by fill_frac: (1.0 * 0.2 + 0.25 * 0.6) / 1.25 = 0.28 (unweighted would be 0.4)
    assert arm["mean_realised_filled"] == pytest.approx(0.28)
    # filled mean(y - entry) = 0.4 (full 0.2, partial 0.6); unfilled live row = -0.5; excluded rows ignored
    assert arm["adverse_selection"] == pytest.approx(0.9)
