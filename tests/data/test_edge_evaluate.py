"""Known-answer tests for the edge evaluator (C4): T0/T1/T2, power rule, manifest, note, CLI.

Synthetic frames built inline only.  Nothing here touches var/ or the sibling repo.  The
code-provenance helper is monkeypatched only in manifest and note tests, never in the T-tests.
"""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

import polars as pl
import pytest

from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import evaluate as E
from backend.data.copy_trade.edge import harness as H

ROOT = Path(__file__).resolve().parents[2]
REG = "sha256:" + "c" * 64
N_POWERED = 1300      # MDE ~ 0.0389 < 0.05
N_UNDER = 500         # MDE ~ 0.0627 > 0.05

ACTED_SCHEMA = {"match_key": pl.Utf8, "edge_settle": pl.Float64}
MATCHED_SCHEMA = {
    "match_key": pl.Utf8,
    "token_key": pl.Utf8,
    "edge_settle_model": pl.Float64,
    "edge_settle_random": pl.Float64,
}


def _acted(rows: list[tuple[str, float | None]]) -> pl.DataFrame:
    return pl.DataFrame(
        {"match_key": [m for m, _ in rows], "edge_settle": [v for _, v in rows]},
        schema=ACTED_SCHEMA,
    )


def _empty_acted() -> pl.DataFrame:
    return pl.DataFrame(schema=ACTED_SCHEMA)


def _empty_matched() -> pl.DataFrame:
    return pl.DataFrame(schema=MATCHED_SCHEMA)


def _ll(q: float | None = 0.5, market: float | None = 0.6, n: int = 10, per_match=None) -> dict:
    return {"q": q, "market": market, "n": n, "per_match": per_match}


def _run(acted, *, matched=None, baselines=None, logloss=None, n=N_POWERED):
    return E.evaluate_registration(
        acted,
        matched=_empty_matched() if matched is None else matched,
        baselines={} if baselines is None else baselines,
        logloss=_ll() if logloss is None else logloss,
        n_test_matches=n,
        registration_hash=REG,
    )


def _by_test(results: list[C.EvalResult]) -> dict[str, C.EvalResult]:
    return {r.test: r for r in results}


def _positive_acted() -> pl.DataFrame:
    rows = []
    for i in range(30):
        for j in range(4):
            rows.append((f"m{i:02d}", 0.2 + 0.01 * ((i + j) % 3 - 1)))
    return _acted(rows)


# ---------------------------------------------------------------------------
# T0
# ---------------------------------------------------------------------------


def test_t0_passes_when_cluster_lower_bound_is_positive():
    acted = _positive_acted()
    out = _by_test(_run(acted))
    t0 = out["T0"]
    expected_mean = sum(acted["edge_settle"].to_list()) / acted.height
    assert t0.verdict == "pass"
    assert t0.ci.mean == pytest.approx(expected_mean, abs=1e-12)
    assert t0.ci.lo > 0
    assert t0.ci.n_clusters == 30
    assert t0.n_matches == 30
    assert t0.n_decisions == 120
    assert t0.registration_hash == REG
    assert t0.mde == pytest.approx(H.power_verdict(N_POWERED)["mde"])


def test_t0_fails_on_negative_mean():
    acted = _acted([(f"m{i}", -0.1) for i in range(5)])
    t0 = _by_test(_run(acted))["T0"]
    assert t0.verdict == "fail"
    assert t0.ci.mean == pytest.approx(-0.1)


def test_t0_fails_when_mean_positive_but_ci_straddles_zero():
    # Two clusters, one row each: mean (1.0 - 0.9) / 2 = 0.05.  Every bootstrap draw is one of
    # {1.0, 0.05, -0.9} with probabilities 1/4, 1/2, 1/4, so the 2.5% quantile is -0.9 and the
    # 97.5% quantile is 1.0.
    acted = _acted([("m1", 1.0), ("m2", -0.9)])
    t0 = _by_test(_run(acted))["T0"]
    assert t0.ci.mean == pytest.approx(0.05)
    assert t0.ci.lo == pytest.approx(-0.9)
    assert t0.ci.hi == pytest.approx(1.0)
    assert t0.verdict == "fail"


def test_t0_not_available_without_settled_rows():
    acted = _acted([("m1", None), ("m2", None)])
    t0 = _by_test(_run(acted))["T0"]
    assert t0.verdict == "not_available"
    assert t0.ci is None
    assert t0.n_matches == 0 and t0.n_decisions == 0
    assert t0.details["dropped_null_rows"] == 2


def test_t0_drops_null_rows_and_counts_them():
    acted = _acted([("m1", 0.3), ("m1", None), ("m2", 0.3), ("m3", 0.3)])
    t0 = _by_test(_run(acted))["T0"]
    assert t0.details["dropped_null_rows"] == 1
    assert t0.ci.n_rows == 3


def test_t0_weighted_mean_uses_weight_column():
    acted = pl.DataFrame(
        {"match_key": ["m1", "m2"], "edge_settle": [0.1, 0.5], "weight": [3.0, 1.0]}
    )
    t0 = _by_test(_run(acted))["T0"]
    assert t0.ci.mean == pytest.approx((0.1 * 3.0 + 0.5 * 1.0) / 4.0)


# ---------------------------------------------------------------------------
# Power rule
# ---------------------------------------------------------------------------


def test_underpowered_short_circuits_every_test_and_still_reports_numbers():
    acted = _positive_acted()
    under = _run(acted, n=N_UNDER)
    powered = _run(acted, n=N_POWERED)

    assert H.power_verdict(N_UNDER)["underpowered"] is True
    assert {r.verdict for r in under} == {"underpowered"}
    for r in under:
        assert r.details["underpowered_report_only"] is True
        assert r.mde == pytest.approx(H.power_verdict(N_UNDER)["mde"])
    t0_under = _by_test(under)["T0"]
    assert t0_under.ci is not None and t0_under.ci.lo > 0
    assert t0_under.details["would_be_verdict"] == "pass"

    assert H.power_verdict(N_POWERED)["underpowered"] is False
    t0_pow = _by_test(powered)["T0"]
    assert t0_pow.verdict == "pass"
    assert t0_pow.details["underpowered_report_only"] is False


def test_zero_test_matches_is_underpowered_with_no_mde():
    results = _run(_positive_acted(), n=0)
    assert {r.verdict for r in results} == {"underpowered"}
    assert all(r.mde is None for r in results)


def test_rejects_negative_test_match_count():
    with pytest.raises(ValueError):
        _run(_positive_acted(), n=-1)


# ---------------------------------------------------------------------------
# T1
# ---------------------------------------------------------------------------


def test_t1_pairs_model_minus_matched_random_by_hand():
    matched = pl.DataFrame(
        {
            "match_key": ["m1", "m1", "m2", "m2"],
            "token_key": ["a", "b", "c", "d"],
            "edge_settle_model": [0.30, 0.50, 0.20, 0.40],
            "edge_settle_random": [0.20, 0.40, 0.20, None],
        },
        schema=MATCHED_SCHEMA,
    )
    t1 = _by_test(_run(_positive_acted(), matched=matched))["T1"]
    # Diffs: 0.10, 0.10, 0.00 (the row with a null random entry is dropped and counted).
    assert t1.details["dropped_null_rows"] == 1
    assert t1.ci.n_rows == 3
    assert t1.ci.n_clusters == 2
    assert t1.ci.mean == pytest.approx(0.2 / 3)
    assert t1.n_matches == 2 and t1.n_decisions == 3


def test_t1_not_available_when_no_matched_pair_is_complete():
    matched = pl.DataFrame(
        {"match_key": ["m1"], "token_key": ["a"], "edge_settle_model": [0.3], "edge_settle_random": [None]},
        schema=MATCHED_SCHEMA,
    )
    t1 = _by_test(_run(_positive_acted(), matched=matched))["T1"]
    assert t1.verdict == "not_available"
    assert t1.details["dropped_null_rows"] == 1


def test_t1_passes_on_constant_positive_difference():
    matched = pl.DataFrame(
        {
            "match_key": [f"m{i}" for i in range(12)],
            "token_key": [f"t{i}" for i in range(12)],
            "edge_settle_model": [0.25] * 12,
            "edge_settle_random": [0.20] * 12,
        },
        schema=MATCHED_SCHEMA,
    )
    t1 = _by_test(_run(_positive_acted(), matched=matched))["T1"]
    assert t1.verdict == "pass"
    assert t1.ci.mean == pytest.approx(0.05)
    assert t1.ci.lo == pytest.approx(0.05) and t1.ci.hi == pytest.approx(0.05)


# ---------------------------------------------------------------------------
# T2a
# ---------------------------------------------------------------------------


def test_t2a_pairs_per_match_means_by_hand():
    acted = _acted([("m1", 0.2), ("m1", 0.4), ("m2", 0.1), ("m3", 0.5)])
    baseline = _acted([("m1", 0.1), ("m2", 0.0), ("m2", 0.2), ("m4", 0.9)])
    t2a = _by_test(_run(acted, baselines={"price_level": baseline}))["T2a:price_level"]
    # Per-match means: model m1=0.3, m2=0.1, m3=0.5; baseline m1=0.1, m2=0.1, m4=0.9.
    # Paired: m1 -> 0.2, m2 -> 0.0 (m3 and m4 are one-sided and dropped).
    assert t2a.details["paired_matches"] == 2
    assert t2a.details["model_only_matches"] == 1
    assert t2a.details["baseline_only_matches"] == 1
    assert t2a.details["paired_model_rows"] == 3
    assert t2a.ci.mean == pytest.approx(0.1)
    assert t2a.n_matches == 2
    # Two clusters: draws give 0.2, 0.1, 0.0 with probabilities 1/4, 1/2, 1/4, so lo = 0 and the
    # test does not pass.
    assert t2a.ci.lo == pytest.approx(0.0, abs=1e-12)
    assert t2a.verdict == "fail"


def test_t2a_passes_when_model_clearly_beats_baseline():
    acted_rows, base_rows, expected = [], [], []
    for i in range(20):
        model = 0.30 + 0.01 * (i % 3 - 1)
        base = 0.10 + 0.005 * (i % 2)
        acted_rows.append((f"m{i:02d}", model))
        base_rows.append((f"m{i:02d}", base))
        expected.append(model - base)
    t2a = _by_test(_run(_acted(acted_rows), baselines={"copy_all": _acted(base_rows)}))["T2a:copy_all"]
    assert t2a.verdict == "pass"
    assert t2a.ci.mean == pytest.approx(sum(expected) / len(expected), abs=1e-12)
    assert t2a.ci.lo > 0


def test_t2a_no_skilled_set_when_baseline_is_empty():
    results = _run(_positive_acted(), baselines={"copy_all": _empty_acted()})
    t2a = _by_test(results)["T2a:copy_all"]
    assert t2a.verdict == "no_skilled_set"
    assert t2a.ci is None and t2a.n_matches == 0


def test_t2a_not_available_without_overlapping_matches():
    baseline = _acted([("zz1", 0.5)])
    t2a = _by_test(_run(_positive_acted(), baselines={"momentum": baseline}))["T2a:momentum"]
    assert t2a.verdict == "not_available"
    assert t2a.details["paired_matches"] == 0


def test_t2a_one_result_per_baseline_in_sorted_order():
    results = _run(
        _positive_acted(),
        baselines={"momentum": _empty_acted(), "copy_all": _empty_acted(), "price_level": _empty_acted()},
    )
    names = [r.test for r in results]
    assert names == ["T0", "T1", "T2a:copy_all", "T2a:momentum", "T2a:price_level", "T2b"]


# ---------------------------------------------------------------------------
# T2b
# ---------------------------------------------------------------------------


def test_t2b_without_per_match_passes_on_q_below_market_only():
    out = _by_test(_run(_positive_acted(), logloss=_ll(q=0.5, market=0.6)))["T2b"]
    assert out.verdict == "pass"
    assert out.ci is None
    assert out.details["ci_computed"] is False


def test_t2b_fails_when_q_not_below_market():
    out = _by_test(_run(_positive_acted(), logloss=_ll(q=0.7, market=0.6)))["T2b"]
    assert out.verdict == "fail"


def test_t2b_per_match_ci_upper_bound_below_zero_passes():
    per_match = pl.DataFrame(
        {
            "match_key": [f"m{i}" for i in range(10)],
            "ll_q": [0.50] * 10,
            "ll_market": [0.55] * 10,
        }
    )
    out = _by_test(_run(_positive_acted(), logloss=_ll(q=0.5, market=0.55, per_match=per_match)))["T2b"]
    assert out.verdict == "pass"
    assert out.ci.hi == pytest.approx(-0.05)
    assert out.ci.hi < 0


def test_t2b_fails_when_per_match_ci_straddles_zero():
    # Two matches with differences -1.0 and +0.8: means -1.0, -0.1, 0.8 with probabilities
    # 1/4, 1/2, 1/4, so the 97.5% quantile is 0.8 > 0.  q is below market overall.
    per_match = pl.DataFrame(
        {"match_key": ["m1", "m2"], "ll_q": [0.0, 1.8], "ll_market": [1.0, 1.0]}
    )
    out = _by_test(_run(_positive_acted(), logloss=_ll(q=0.5, market=0.6, per_match=per_match)))["T2b"]
    assert out.verdict == "fail"
    assert out.ci.hi == pytest.approx(0.8)


def test_t2b_not_available_without_logloss():
    out = _by_test(_run(_positive_acted(), logloss={}))["T2b"]
    assert out.verdict == "not_available"


def test_evaluation_is_deterministic():
    acted = _positive_acted()
    assert _run(acted) == _run(acted)


# ---------------------------------------------------------------------------
# Manifest
# ---------------------------------------------------------------------------


@pytest.fixture
def fixed_provenance(monkeypatch):
    monkeypatch.setattr(E, "_code_provenance", lambda: {"sha": "a" * 40, "dirty": True})


_EXEC_MIX = {"book": 6, "book_partial": 2, "conservative_fallback": 2, "unfilled": 5}
_REVEAL = C.RevealRecord(
    universe="copy_trade_fixture",
    registration_hash=REG,
    split="T1",
    reveal_index=1,
    variant="v1",
    ts_utc="2026-12-15T00:30:00Z",
    code_sha="a" * 40,
    code_dirty=True,
    warning=None,
)


def _extra(**over):
    base = {
        "generated_utc": "2026-12-15T00:30:00Z",
        "data_versions": {"trader_tape_events": "sha256:" + "1" * 64},
        "fee_regime": "rate * a * (1 - a) per share (fixture)",
        "ledger_reveal": _REVEAL,
    }
    base.update(over)
    return base


def _manifest(results, exec_mix=_EXEC_MIX, **extra_over):
    return E.build_manifest(
        registration={"registration_hash": REG, "theta": 0.0, "delay_s": 5},
        layer_versions={"spine": "sha256:" + "2" * 64, "target": "sha256:" + "3" * 64},
        results=results,
        exec_mix=exec_mix,
        extra=_extra(**extra_over),
    )


def test_manifest_carries_plan_section5_fields(fixed_provenance):
    results = _run(_positive_acted())
    m = _manifest(results)
    for key in (
        "builder_version", "contracts_version", "generated_utc", "registration_hash", "registration",
        "layer_versions", "data_versions", "code", "fee_regime", "execution", "book_coverage",
        "power", "verdicts", "verdict_counts", "ledger_reveal", "extra",
    ):
        assert key in m, key
    assert m["generated_utc"] == "2026-12-15T00:30:00Z"
    assert m["registration_hash"] == REG
    assert m["code"] == {"sha": "a" * 40, "dirty": True}
    assert m["fee_regime"] == "rate * a * (1 - a) per share (fixture)"
    assert m["data_versions"] == {"trader_tape_events": "sha256:" + "1" * 64}
    assert m["book_coverage"]["start_utc"] == C.BOOK_COVERAGE[0]
    assert m["book_coverage"]["end_utc"] == C.BOOK_COVERAGE[1]
    assert m["power"]["mde"] == pytest.approx(H.power_verdict(N_POWERED)["mde"])
    assert m["power"]["underpowered"] is False
    assert [v["test"] for v in m["verdicts"]] == ["T0", "T1", "T2b"]
    assert m["verdict_counts"]["pass"] == 2 and m["verdict_counts"]["not_available"] == 1
    assert m["ledger_reveal"]["reveal_index"] == 1
    assert m["extra"] == {}


def test_manifest_fallback_rate_is_fallback_over_filled(fixed_provenance):
    m = _manifest(_run(_positive_acted()))
    ex = m["execution"]
    assert ex["total_decisions"] == 15
    assert ex["filled"] == 10
    assert ex["fallback_rate"] == pytest.approx(0.2)


def test_manifest_fallback_rate_not_available_when_nothing_filled(fixed_provenance):
    zero = {"book": 0, "book_partial": 0, "conservative_fallback": 0, "unfilled": 4}
    m = _manifest(_run(_positive_acted()), exec_mix=zero)
    assert m["execution"]["filled"] == 0
    assert m["execution"]["fallback_rate"] is None


def test_manifest_is_json_serialisable_and_round_trips(fixed_provenance):
    m = _manifest(_run(_positive_acted()))
    assert json.loads(json.dumps(m, sort_keys=True, allow_nan=False)) == m


def test_manifest_takes_timestamp_only_from_extra(fixed_provenance):
    m = _manifest(_run(_positive_acted()), generated_utc="2026-12-15T01:02:03Z")
    assert m["generated_utc"] == "2026-12-15T01:02:03Z"


def test_manifest_rejects_naive_or_missing_timestamp(fixed_provenance):
    results = _run(_positive_acted())
    with pytest.raises(ValueError):
        _manifest(results, generated_utc="2026-12-15T00:30:00")
    with pytest.raises(KeyError):
        E.build_manifest(
            registration={}, layer_versions={}, results=results, exec_mix=_EXEC_MIX,
            extra={"data_versions": {}, "fee_regime": "x"},
        )


def test_manifest_rejects_incomplete_or_unknown_exec_mix(fixed_provenance):
    results = _run(_positive_acted())
    with pytest.raises(ValueError):
        _manifest(results, exec_mix={"book": 1})
    with pytest.raises(ValueError):
        _manifest(results, exec_mix={**_EXEC_MIX, "mystery": 1})


def test_manifest_rejects_mixed_registration_hashes(fixed_provenance):
    a = _run(_positive_acted())
    b = E.evaluate_registration(
        _positive_acted(), matched=_empty_matched(), baselines={}, logloss=_ll(),
        n_test_matches=N_POWERED, registration_hash="sha256:" + "d" * 64,
    )
    with pytest.raises(ValueError):
        _manifest(a + b)


def test_manifest_records_underpowered_verdicts(fixed_provenance):
    m = _manifest(_run(_positive_acted(), n=N_UNDER))
    assert m["power"]["underpowered"] is True
    assert m["verdict_counts"]["underpowered"] == len(m["verdicts"])


def test_code_provenance_reads_this_repository():
    prov = E._code_provenance()
    assert re.fullmatch(r"[0-9a-f]{40}", prov["sha"])
    assert isinstance(prov["dirty"], bool)


# ---------------------------------------------------------------------------
# Note
# ---------------------------------------------------------------------------


def _numeric_leaves(obj, out: set[float]) -> None:
    if isinstance(obj, bool):
        return
    if isinstance(obj, float):
        out.add(obj)
    elif isinstance(obj, dict):
        for v in obj.values():
            _numeric_leaves(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _numeric_leaves(v, out)


def test_note_has_disclaimer_and_every_4dp_number_comes_from_manifest(fixed_provenance):
    m = _manifest(_run(_positive_acted()))
    note = E.render_note(m)
    assert E.DISCLAIMER in note
    leaves: set[float] = set()
    _numeric_leaves(m, leaves)
    allowed = {f"{x:.4f}" for x in leaves}
    found = re.findall(r"-?\d+\.\d{4}\b", note)
    assert found, "expected at least one 4-dp figure in the note"
    assert set(found) <= allowed


def test_note_is_deterministic(fixed_provenance):
    m = _manifest(_run(_positive_acted()))
    assert E.render_note(m) == E.render_note(m)


def test_note_renders_underpowered_as_first_class_outcome(fixed_provenance):
    note = E.render_note(_manifest(_run(_positive_acted(), n=N_UNDER)))
    assert "**underpowered**" in note
    assert "underpowered: no test month revealed" in note


def test_note_renders_no_skilled_set_and_not_available(fixed_provenance):
    results = _run(_positive_acted(), baselines={"copy_all": _empty_acted()})
    note = E.render_note(_manifest(results))
    assert "**no_skilled_set**" in note
    assert "**not_available**" in note


def test_note_says_no_reveal_when_none_recorded(fixed_provenance):
    m = _manifest(_run(_positive_acted()), ledger_reveal=None)
    assert "No reveal recorded for this run." in E.render_note(m)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _load_cli():
    path = ROOT / "scripts" / "edge_evaluate.py"
    spec = importlib.util.spec_from_file_location("htf_edge_evaluate", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_cli_renders_note_from_manifest(fixed_provenance, tmp_path: Path):
    m = _manifest(_run(_positive_acted()))
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(m, sort_keys=True), encoding="utf-8")
    out = tmp_path / "note" / "edge.md"
    assert _load_cli().main(["--manifest", str(manifest_path), "--out", str(out)]) == 0
    assert out.read_text(encoding="utf-8") == E.render_note(m)


def test_cli_missing_manifest_exits_2(tmp_path: Path, capsys):
    missing = tmp_path / "nope.json"
    assert _load_cli().main(["--manifest", str(missing)]) == 2
    assert str(missing) in capsys.readouterr().err
