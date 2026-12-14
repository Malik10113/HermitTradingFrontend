"""Known-answer tests for the edge attribution module (B3).

All data is synthetic and built inline; nothing touches var/ or the sibling repo.
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone

import numpy as np
import polars as pl
import pytest

from backend import config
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


_ARTIFACT_SCHEMA = {
    "cohort": pl.Utf8, "delay_seconds": pl.Int64, "condition_id": pl.Utf8, "token_id": pl.Int64,
    "wallet": pl.Utf8, "league": pl.Utf8, "signal_ts": pl.Int64, "entry_ts": pl.Int64,
    "signal_price": pl.Float64, "copy_entry_vwap": pl.Float64, "copy_entry_raw_vwap": pl.Float64,
    "gross_pnl_usd": pl.Float64, "slippage_cost_usd": pl.Float64, "net_pnl_excl_fees_usd": pl.Float64,
}
_TAPE_SCHEMA = {
    "condition_id": pl.Utf8, "token_symbol": pl.Utf8, "match_key": pl.Utf8, "league": pl.Utf8,
    "token_settlement": pl.Float64, "settlement_known": pl.Boolean,
}

M1, M2, M3 = "epl-m1", "lal-m2", "bun-m3"
# M1 kickoff in April 2026 (0.03 for every sport); M2 kickoff in January 2026 (rate 0: before the fee era).
K1 = int(datetime(2026, 4, 15, 15, 0, tzinfo=timezone.utc).timestamp())
END1 = K1 + 6300
K2 = int(datetime(2026, 1, 10, 20, 0, tzinfo=timezone.utc).timestamp())
END2 = K2 + 6400
JAN = K2 - 3600  # entry before M2 kickoff; before every fee exception -> rate 0.0
_KICKOFF = {M1: K1, M2: K2}
_END = {M1: END1, M2: END2}

# (cohort, delay, condition, token_id, wallet, league, signal_ts, entry_ts, signal_price, vwap, raw)
# token_id parity: even -> YES, odd -> NO.
_SPECS = [
    ("A", 0, "0xa", 6, "w1", "epl", K1 - 300, K1 - 240, 0.38, 0.40, 0.399),   # YES, settles 1, pre-match
    ("A", 5, "0xa", 7, "w2", "epl", K1 + 1000, K1 + 1010, 0.69, 0.70, 0.699),  # NO, settles 0, in-play
    ("B", 0, "0xb", 6, "w1", None, K1 + 7000, K1 + 7010, 0.30, 0.30, 0.299),   # YES unresolved, post-match, league from tape
    ("B", 0, "0xc", 9, "w3", "lal", JAN - 60, JAN, 0.24, 0.25, 0.249),         # NO, settles 1, pre-match, fee rate 0
    ("B", 0, "0xd", 8, "w4", "bun", K1 + 100, K1 + 110, 0.49, 0.50, 0.499),    # YES settles 1, match has no lifecycle
]
_TAPE = [
    ("0xa", "YES", M1, "epl", 1.0, True),
    ("0xa", "YES", M1, "epl", 1.0, True),  # repeated fill of the same token: same settlement, no conflict
    ("0xa", "NO", M1, "epl", 0.0, True),
    ("0xb", "YES", M1, "epl", None, False),
    ("0xb", "NO", M1, "epl", None, False),
    ("0xc", "YES", M2, "lal", 0.0, True),
    ("0xc", "NO", M2, "lal", 1.0, True),
    ("0xd", "YES", M3, "bun", 1.0, True),
    ("0xd", "NO", M3, "bun", 0.0, True),
]
_MANIFEST = {"cohorts": {
    "A": {"by_delay": [{"delay_seconds": 0, "filled": 1}, {"delay_seconds": 5, "filled": 1}]},
    "B": {"by_delay": [{"delay_seconds": 0, "filled": 3}]},
}}


def _artifact_rows() -> list[dict]:
    shares = 10.0
    rows = []
    for cohort, delay, cid, tid, wallet, league, sig, ent, sp, vwap, raw in _SPECS:
        gross = shares * (0.5 - vwap)
        slip = shares * (vwap - raw)
        rows.append({
            "cohort": cohort, "delay_seconds": delay, "condition_id": cid, "token_id": tid,
            "wallet": wallet, "league": league, "signal_ts": sig, "entry_ts": ent,
            "signal_price": sp, "copy_entry_vwap": vwap, "copy_entry_raw_vwap": raw,
            "gross_pnl_usd": gross, "slippage_cost_usd": slip, "net_pnl_excl_fees_usd": gross - slip,
        })
    return rows


def _write_world(tmp_path, monkeypatch, *, tape=_TAPE, lifecycle_keys=(M1, M2), lifecycle_file=True,
                 manifest=_MANIFEST, artifact_rows=None):
    """Artifact + manifest + tape under ``tmp_path/factors`` and a lifecycle file; config redirected."""

    factors = tmp_path / "factors"
    factors.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "VAR_DIR", tmp_path)
    monkeypatch.setattr(config, "LIFECYCLE_PATH", tmp_path / "match_lifecycle.parquet")
    rows = _artifact_rows() if artifact_rows is None else artifact_rows
    artifact = factors / "copy_trade_entry_attribution_trades.parquet"
    pl.DataFrame(rows, schema=_ARTIFACT_SCHEMA).write_parquet(artifact)
    (factors / "copy_trade_entry_attribution.json").write_text(json.dumps(manifest))
    pl.DataFrame(list(tape), schema=_TAPE_SCHEMA, orient="row").write_parquet(factors / "trader_tape_events.parquet")
    if lifecycle_file:
        keys = list(lifecycle_keys)
        pl.DataFrame(
            {
                "match_key": keys,
                "actual_kickoff_utc": [datetime.fromtimestamp(_KICKOFF[k], timezone.utc) for k in keys],
                "actual_end_utc": [datetime.fromtimestamp(_END[k], timezone.utc) for k in keys],
            },
            schema={"match_key": pl.Utf8, "actual_kickoff_utc": pl.Datetime("us", "UTC"),
                    "actual_end_utc": pl.Datetime("us", "UTC")},
        ).write_parquet(tmp_path / "match_lifecycle.parquet")
    return artifact


def _load_world(tmp_path, monkeypatch, **kwargs) -> dict[str, dict]:
    """Load the synthetic world and index rows by token_key (unique in every fixture here)."""

    _write_world(tmp_path, monkeypatch, **kwargs)
    out = A.load_copied_trades()
    C.check_schema(out, C.ATTRIBUTION_SCHEMA)
    rows = {r["token_key"]: r for r in out.iter_rows(named=True)}
    assert len(rows) == out.height
    return rows


def test_token_symbol_from_token_id_parity(tmp_path, monkeypatch):
    rows = _load_world(tmp_path, monkeypatch)
    # token_id 6 -> YES, 7 -> NO, 9 -> NO, 8 -> YES (even YES, odd NO)
    assert set(rows) == {"0xa:YES", "0xa:NO", "0xb:YES", "0xc:NO", "0xd:YES"}
    assert rows["0xa:YES"]["match_key"] == M1
    assert rows["0xc:NO"]["match_key"] == M2
    assert rows["0xa:NO"]["ts_s"] == K1 + 1010  # ts_s is entry_ts
    assert rows["0xa:NO"]["trade_set"] == "copied"
    assert rows["0xa:NO"]["wallet"] == "w2"


def test_settlement_edge_known_answers(tmp_path, monkeypatch):
    rows = _load_world(tmp_path, monkeypatch)
    # fee per share = 0.03 * a * (1 - a) for April 2026 (all sports at 0.03)
    yes = rows["0xa:YES"]  # y = 1, a = 0.40, fee = 0.03 * 0.40 * 0.60 = 0.0072
    assert yes["cost_fee"] == pytest.approx(0.0072, abs=1e-12)
    assert yes["edge_settle"] == pytest.approx(1.0 - 0.40 - 0.0072, abs=1e-12)
    assert yes["cost_delay"] == pytest.approx(0.399 - 0.38, abs=1e-12)
    assert yes["cost_delay"] + yes["cost_spread_impact"] == pytest.approx(0.40 - 0.38, abs=1e-12)
    assert yes["cost_spread_impact"] == pytest.approx(0.40 - 0.399, abs=1e-12)
    assert yes["logit_price"] == pytest.approx(math.log(0.40 / 0.60), abs=1e-12)

    no = rows["0xa:NO"]  # y = 0, a = 0.70, fee = 0.03 * 0.70 * 0.30 = 0.0063
    assert no["cost_fee"] == pytest.approx(0.0063, abs=1e-12)
    assert no["edge_settle"] == pytest.approx(0.0 - 0.70 - 0.0063, abs=1e-12)

    cheap = rows["0xd:YES"]  # y = 1, a = 0.50, fee = 0.03 * 0.25 = 0.0075
    assert cheap["edge_settle"] == pytest.approx(1.0 - 0.50 - 0.0075, abs=1e-12)

    # January 2026 (before the fee era): the rate is 0.0, a real zero, not a missing value
    pre_fee = rows["0xc:NO"]  # y = 1, a = 0.25
    assert pre_fee["cost_fee"] == 0.0
    assert pre_fee["edge_settle"] == pytest.approx(1.0 - 0.25, abs=1e-12)


def test_unresolved_settlement_keeps_row_with_null_edge(tmp_path, monkeypatch):
    rows = _load_world(tmp_path, monkeypatch)
    unresolved = rows["0xb:YES"]
    assert unresolved["edge_settle"] is None
    assert unresolved["cost_fee"] == pytest.approx(0.03 * 0.30 * 0.70, abs=1e-12)  # fee still known
    assert unresolved["cost_delay"] == pytest.approx(-0.001, abs=1e-12)  # raw vwap 0.001 below signal
    assert unresolved["league"] == "epl"  # artifact league null -> tape league
    assert len(rows) == 5


def test_phase_is_taken_from_lifecycle_at_signal_ts(tmp_path, monkeypatch):
    rows = _load_world(tmp_path, monkeypatch)
    assert rows["0xa:YES"]["phase"] == "pre_match"   # signal 5 min before kickoff
    assert rows["0xa:NO"]["phase"] == "in_play"      # signal 1000 s after kickoff, before end
    assert rows["0xb:YES"]["phase"] == "post_match"  # signal after end
    assert rows["0xc:NO"]["phase"] == "pre_match"
    assert rows["0xd:YES"]["phase"] == "unknown"     # M3 has no lifecycle row
    assert all(r["phase"] in C.PHASES for r in rows.values())


def test_missing_lifecycle_row_gives_unknown_phase_and_leaves_edge(tmp_path, monkeypatch):
    rows = _load_world(tmp_path, monkeypatch, lifecycle_keys=(M2,))
    for key in ("0xa:YES", "0xa:NO", "0xb:YES", "0xd:YES"):
        assert rows[key]["phase"] == "unknown", key
    assert rows["0xc:NO"]["phase"] == "pre_match"
    # the phase never changes the settlement edge
    assert rows["0xa:YES"]["edge_settle"] == pytest.approx(1.0 - 0.40 - 0.0072, abs=1e-12)


def test_missing_lifecycle_file_fails_closed(tmp_path, monkeypatch):
    _write_world(tmp_path, monkeypatch, lifecycle_file=False)
    with pytest.raises(FileNotFoundError, match="match_lifecycle"):
        A.load_copied_trades()


def test_missing_artifact_names_the_dataset(tmp_path, monkeypatch):
    _write_world(tmp_path, monkeypatch)
    with pytest.raises(FileNotFoundError, match="copy_trade_entry_attribution_trades"):
        A.load_copied_trades(tmp_path / "nope" / "copy_trade_entry_attribution_trades.parquet")


def test_conflicting_tape_settlement_raises(tmp_path, monkeypatch):
    tape = list(_TAPE) + [("0xa", "YES", M1, "epl", 0.0, True)]
    _write_world(tmp_path, monkeypatch, tape=tape)
    with pytest.raises(ValueError, match="conflicting"):
        A.load_copied_trades()


def test_unmapped_condition_fails_closed(tmp_path, monkeypatch):
    tape = [r for r in _TAPE if r[0] != "0xd"]
    _write_world(tmp_path, monkeypatch, tape=tape)
    with pytest.raises(ValueError, match="no tape match_key"):
        A.load_copied_trades()


def test_manifest_count_mismatch_raises(tmp_path, monkeypatch):
    manifest = {"cohorts": {
        "A": {"by_delay": [{"delay_seconds": 0, "filled": 2}, {"delay_seconds": 5, "filled": 1}]},
        "B": {"by_delay": [{"delay_seconds": 0, "filled": 3}]},
    }}
    _write_world(tmp_path, monkeypatch, manifest=manifest)
    with pytest.raises(ValueError, match="reproduction check failed"):
        A.load_copied_trades()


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
