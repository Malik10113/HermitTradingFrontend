"""Known-answer tests for the edge attribution module (B3).

All data is synthetic and built inline; nothing touches var/ or the sibling repo.
"""

from __future__ import annotations

import json
import math

import numpy as np
import polars as pl
import pytest

from backend.data.copy_trade.edge import attribution as A
from backend.data.copy_trade.edge import contracts as C


def _row(**kw) -> dict:
    """One ATTRIBUTION_SCHEMA record with nulls by default."""

    base = {name: None for name in C.ATTRIBUTION_SCHEMA}
    base.update({"trade_set": "copied", "token_key": "c:1", "match_key": "m0", "wallet": "w0",
                 "ts_s": 0, "league": "epl", "phase": None})
    base.update(kw)
    return base


def _frame(records: list[dict]) -> pl.DataFrame:
    return pl.DataFrame(records, schema=C.ATTRIBUTION_SCHEMA)


def _linear_rows(noise_sd: float = 0.0, seed: int = 3) -> tuple[pl.DataFrame, dict[str, float]]:
    """20 matches x 10 rows with a known linear edge; returns rows and the true coefficients.

    Truth (dropped levels: league ``bun``, phase ``in_play``):
    edge = 0.01 + 0.02 * logit + league_d[league] + phase_d[phase] + 0.05 * anticipated
    """

    league_d = {"bun": 0.0, "epl": 0.04, "fl1": -0.01, "lal": 0.02}
    phase_d = {"in_play": 0.0, "pre_match": 0.03}
    leagues = ["epl", "lal", "bun", "fl1"]
    prices = [0.15, 0.3, 0.45, 0.6, 0.75]
    rng = np.random.default_rng(seed)
    records = []
    for m in range(20):
        league = leagues[m % 4]
        for j in range(10):
            i = m * 10 + j
            p = prices[i % 5]
            logit = math.log(p / (1 - p))
            phase = "pre_match" if i % 2 == 0 else "in_play"
            anticipated = i % 3 == 0
            edge = (0.01 + 0.02 * logit + league_d[league] + phase_d[phase]
                    + 0.05 * float(anticipated) + float(rng.normal(0.0, noise_sd)))
            records.append(_row(
                trade_set="acted", token_key=f"tok{i % 7}", match_key=f"m{m}", wallet=f"w{i % 40}",
                ts_s=1_000 + i, league=league, phase=phase, logit_price=logit,
                anticipated=anticipated, edge_settle=edge,
            ))
    truth = {
        "intercept": 0.01, "logit_price": 0.02, "league:epl": 0.04, "league:fl1": -0.01,
        "league:lal": 0.02, "phase:pre_match": 0.03, "anticipated": 0.05,
    }
    return _frame(records), truth


def test_decompose_recovers_noise_free_linear_effect():
    rows, truth = _linear_rows(noise_sd=0.0)
    report = A.decompose(rows, n_boot=50, seed=7)
    coef = report["acted"]["coef"]
    assert set(coef) == set(truth)
    for name, value in truth.items():
        assert coef[name]["est"] == pytest.approx(value, abs=1e-9), name
        # zero residuals: every bootstrap replicate reproduces the exact coefficient
        assert coef[name]["lo_match"] == pytest.approx(value, abs=1e-9), name
        assert coef[name]["hi_match"] == pytest.approx(value, abs=1e-9), name
        assert coef[name]["lo_wallet"] == pytest.approx(value, abs=1e-9), name
        assert coef[name]["hi_wallet"] == pytest.approx(value, abs=1e-9), name
    assert report["acted"]["n"] == 200
    assert report["acted"]["n_matches"] == 20
    assert report["acted"]["n_wallets"] == 40


def test_decompose_with_noise_is_close_and_ordered():
    rows, truth = _linear_rows(noise_sd=0.005)
    report = A.decompose(rows, n_boot=200, seed=11)
    coef = report["acted"]["coef"]
    for name, value in truth.items():
        entry = coef[name]
        assert abs(entry["est"] - value) < 0.01, name
        assert entry["lo_match"] <= entry["est"] <= entry["hi_match"], name
        assert entry["lo_wallet"] <= entry["est"] <= entry["hi_wallet"], name


def test_decompose_is_deterministic_for_a_seed():
    rows, _ = _linear_rows(noise_sd=0.005)
    first = A.decompose(rows, n_boot=100, seed=5)
    second = A.decompose(rows, n_boot=100, seed=5)
    assert first == second


def test_decompose_drops_constant_null_indicators_and_null_edges():
    # copied-style rows: anticipated and phase are null, two rows have no edge (unfilled)
    records = [
        _row(match_key="a", wallet="w0", league="epl", logit_price=-1.0, edge_settle=0.1),
        _row(match_key="a", wallet="w1", league="lal", logit_price=0.0, edge_settle=0.2),
        _row(match_key="b", wallet="w0", league="epl", logit_price=1.0, edge_settle=0.4),
        _row(match_key="b", wallet="w1", league="lal", logit_price=2.0, edge_settle=None),
        _row(match_key="c", wallet="w0", league="epl", logit_price=0.5, edge_settle=0.3),
        _row(match_key="c", wallet="w1", league="epl", logit_price=-0.5, edge_settle=None),
    ]
    report = A.decompose(_frame(records), n_boot=20, seed=1)
    coef = report["copied"]["coef"]
    assert report["copied"]["n"] == 4
    # sorted league levels are (epl, lal): the first level (epl) is the dropped reference
    assert set(coef) == {"intercept", "logit_price", "league:lal"}
    assert not any("anticipated" in name or name.startswith("phase") for name in coef)


def test_cost_split_by_hand():
    records = [
        _row(match_key="m1", cost_delay=0.01, cost_spread_impact=0.002, edge_settle=0.5),
        _row(match_key="m1", cost_delay=0.03, cost_spread_impact=0.002, edge_settle=None),
        _row(match_key="m2", cost_delay=-0.01, cost_spread_impact=0.002, edge_settle=0.1),
        _row(match_key="m2", cost_delay=0.00, cost_spread_impact=0.002, edge_settle=None),
    ]
    split = A.cost_split(_frame(records))["copied"]

    delay = split["cost_delay"]
    assert delay["mean"] == pytest.approx(0.0075, abs=1e-12)  # (0.01 + 0.03 - 0.01 + 0.00) / 4
    assert delay["n_rows"] == 4
    assert delay["n_clusters"] == 2
    assert delay["lo"] <= delay["mean"] <= delay["hi"]

    spread = split["cost_spread_impact"]
    assert spread["mean"] == pytest.approx(0.002, abs=1e-12)
    assert spread["lo"] == pytest.approx(0.002, abs=1e-12)  # constant column: every replicate equal
    assert spread["hi"] == pytest.approx(0.002, abs=1e-12)

    # cost_fee is never populated: a null mean, never 0
    assert split["cost_fee"] == {"mean": None, "lo": None, "hi": None, "n_clusters": 0, "n_rows": 0}

    unfilled = split["unfilled_share"]
    assert unfilled["mean"] == pytest.approx(0.5, abs=1e-12)  # rows 2 and 4 have null edge
    assert 0.0 <= unfilled["lo"] <= 0.5 <= unfilled["hi"] <= 1.0


def test_markout_means_by_hand():
    records = [
        _row(trade_set="acted", phase="in_play", match_key="a", markout_30s=0.1),
        _row(trade_set="acted", phase="in_play", match_key="a", markout_30s=0.3),
        _row(trade_set="acted", phase="in_play", match_key="b", markout_30s=0.2),
        _row(trade_set="acted", phase="pre_match", match_key="c", markout_30s=0.5),
    ]
    out = A.markout_curves(_frame(records), by=("trade_set", "phase"))
    assert out.columns == ["trade_set", "phase", "horizon_s", "mean", "lo", "hi", "n"]
    C_ = {(r["phase"], r["horizon_s"]): r for r in out.iter_rows(named=True)}

    in_play_30 = C_[("in_play", 30)]
    assert in_play_30["mean"] == pytest.approx(0.2, abs=1e-12)  # (0.1 + 0.3 + 0.2) / 3
    assert in_play_30["n"] == 3
    assert in_play_30["lo"] <= 0.2 <= in_play_30["hi"]

    pre_30 = C_[("pre_match", 30)]
    assert pre_30["mean"] == pytest.approx(0.5, abs=1e-12)
    assert pre_30["lo"] == pytest.approx(0.5, abs=1e-12)
    assert pre_30["n"] == 1

    # no markout columns populated at 60 s: null mean and n = 0, never 0
    empty = C_[("in_play", 60)]
    assert empty["mean"] is None and empty["lo"] is None and empty["hi"] is None
    assert empty["n"] == 0
    assert out.height == 2 * len(A.MARKOUT_HORIZONS)


def _manifest(a0: int, a5: int, b0: int) -> dict:
    return {"cohorts": {
        "A": {"by_delay": [{"delay_seconds": 0, "filled": a0}, {"delay_seconds": 5, "filled": a5}]},
        "B": {"by_delay": [{"delay_seconds": 0, "filled": b0}]},
    }}


def _check_frame(net_offset: float = 0.0) -> pl.DataFrame:
    return pl.DataFrame({
        "design": ["A", "A", "A", "B"],
        "delay_seconds": [0, 0, 5, 0],
        "gross_pnl_usd": [3.0, -1.0, 2.0, 0.5],
        "slippage_cost_usd": [0.5, 0.25, 0.1, 0.0],
        "net_pnl_excl_fees_usd": [2.5, -1.25 + net_offset, 1.9, 0.5],
    })


def test_reproduction_check_passes_on_consistent_frame():
    result = A._reproduction_check(_check_frame(), _manifest(a0=2, a5=1, b0=1))
    assert result["ok"] is True
    assert result["count_check"] == "done"
    assert result["count_mismatches"] == []
    assert result["net_check"] == "done"
    assert result["net_checked"] == 4
    assert result["max_net_abs_err"] <= 1e-12


def test_reproduction_check_fails_on_count_mismatch():
    result = A._reproduction_check(_check_frame(), _manifest(a0=3, a5=1, b0=1))
    assert result["ok"] is False
    assert result["count_mismatches"] == [{"design": "A", "delay_s": 0, "got": 2, "want": 3}]


def test_reproduction_check_fails_on_net_mismatch():
    result = A._reproduction_check(_check_frame(net_offset=1e-6), _manifest(a0=2, a5=1, b0=1))
    assert result["ok"] is False
    assert result["max_net_abs_err"] == pytest.approx(1e-6, rel=1e-6)


def test_reproduction_check_without_manifest_skips_counts():
    result = A._reproduction_check(_check_frame())
    assert result["ok"] is True
    assert result["count_check"] == "skipped"


def _write_artifact(tmp_path, *, condition_ids, manifest):
    artifact = tmp_path / "copy_trade_entry_attribution_trades.parquet"
    rows = []
    for i, cid in enumerate(condition_ids):
        cohort = "A" if i < 2 else "B"
        vwap = 0.521 if i == 0 else 0.4
        rows.append({
            "cohort": cohort, "delay_seconds": 0, "condition_id": cid, "token_id": 7,
            "wallet": "w_skill", "league": "epl", "entry_ts": 1_700_000_000 + i,
            "signal_price": 0.5 if i == 0 else 0.38, "copy_entry_vwap": vwap,
            "copy_entry_raw_vwap": vwap - 0.001, "shares": 10.0, "shares_sold": 0.0,
            "shares_unresolved": 0.0, "gross_pnl_usd": 10.0 - 10.0 * vwap,
            "net_pnl_excl_fees_usd": 10.0 - 10.0 * vwap - 0.01, "slippage_cost_usd": 0.01,
        })
    pl.DataFrame(rows).with_columns(
        pl.col("token_id").cast(pl.UInt32), pl.col("delay_seconds").cast(pl.Int64)
    ).write_parquet(artifact)
    (tmp_path / "copy_trade_entry_attribution.json").write_text(json.dumps(manifest))
    return artifact


def _write_tape(tmp_path, mapping: dict[str, str]):
    tape = tmp_path / "trader_tape_events.parquet"
    pl.DataFrame({"condition_id": list(mapping), "match_key": list(mapping.values())}).write_parquet(tape)
    return tape


def test_load_copied_trades_maps_artifact_rows(tmp_path, monkeypatch):
    artifact = _write_artifact(tmp_path, condition_ids=["0xa", "0xb", "0xc"],
                               manifest=_manifest(a0=2, a5=0, b0=1))
    monkeypatch.setattr(A, "TAPE_PATH", _write_tape(tmp_path, {"0xa": "m1", "0xb": "m1", "0xc": "m2"}))
    out = A.load_copied_trades(artifact)
    C.check_schema(out, C.ATTRIBUTION_SCHEMA)
    assert out.height == 3
    first = out.row(0, named=True)
    assert first["trade_set"] == "copied"
    assert first["token_key"] == "0xa:7"
    assert first["match_key"] == "m1"
    assert first["ts_s"] == 1_700_000_000
    assert first["logit_price"] == pytest.approx(math.log(0.521 / 0.479), abs=1e-12)
    assert first["edge_settle"] == pytest.approx((10.0 - 10.0 * 0.521) / 10.0, abs=1e-12)
    assert first["cost_delay"] == pytest.approx((0.521 - 0.001) - 0.5, abs=1e-12)
    assert first["cost_spread_impact"] == pytest.approx(0.001, abs=1e-12)
    assert out["cost_fee"].null_count() == 3
    assert out["anticipated"].null_count() == 3
    assert out["markout_30s"].null_count() == 3


def test_load_copied_trades_fails_closed_on_unmapped_condition(tmp_path, monkeypatch):
    artifact = _write_artifact(tmp_path, condition_ids=["0xa", "0xb", "0xc"],
                               manifest=_manifest(a0=2, a5=0, b0=1))
    monkeypatch.setattr(A, "TAPE_PATH", _write_tape(tmp_path, {"0xa": "m1", "0xb": "m1"}))
    with pytest.raises(ValueError, match="no tape match_key"):
        A.load_copied_trades(artifact)


def test_load_copied_trades_raises_on_manifest_count_mismatch(tmp_path, monkeypatch):
    artifact = _write_artifact(tmp_path, condition_ids=["0xa", "0xb", "0xc"],
                               manifest=_manifest(a0=5, a5=0, b0=1))
    monkeypatch.setattr(A, "TAPE_PATH", _write_tape(tmp_path, {"0xa": "m1", "0xb": "m1", "0xc": "m2"}))
    with pytest.raises(ValueError, match="reproduction check failed"):
        A.load_copied_trades(artifact)


def test_rank_candidates_orders_significant_then_effect_size():
    def stats(est, lo, hi):
        return {"est": est, "lo_match": lo, "hi_match": hi, "lo_wallet": None, "hi_wallet": None}

    report = {
        "copied": {"coef": {
            "intercept": stats(9.0, 8.0, 10.0),
            "logit_price": stats(0.02, 0.01, 0.03),
            "league:epl": stats(-0.05, -0.07, -0.01),
            "phase:pre_match": stats(0.5, -0.1, 1.1),
            "anticipated": stats(-0.3, -0.4, 0.2),
        }},
    }
    ranked = A.rank_candidates(report)
    assert [r["name"] for r in ranked] == [
        "copied:league:epl", "copied:logit_price", "copied:phase:pre_match", "copied:anticipated",
    ]
    assert set(ranked[0]) == {"name", "effect", "lo", "hi", "source"}
    assert ranked[0]["source"] == "decompose:copied"
    assert ranked[0]["effect"] == -0.05 and ranked[0]["lo"] == -0.07 and ranked[0]["hi"] == -0.01


def test_rank_candidates_handles_empty_report():
    assert A.rank_candidates({}) == []
