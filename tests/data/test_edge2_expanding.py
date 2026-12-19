"""edge2 expanding tests (atom-owned; extend, do not delete the import smoke test).

Synthetic frames and scripted methods only: nothing here reads the network, the sibling repo or
var/. The CLI is loaded from its file path and run in-process against a tmp_path tape."""

from __future__ import annotations

import importlib.util
import json
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import polars as pl
import pytest

from backend.data.challenge.edge2 import common, expanding
from backend.data.challenge.edge2.calibrate import FACTORIES
from backend.data.challenge.edge2.common import empty_estimates, estimates_frame
from backend.data.challenge.edge2.contracts import (
    ENTRY_SCHEMA,
    FDR_Q,
    MIN_MATCHES,
    SNAPSHOT_SCHEMA,
    STABLE_SHARE,
    TOKEN_SCHEMA,
    Inputs,
    MethodSpec,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
CLI_PATH = REPO_ROOT / "scripts" / "challenge_edge2.py"


def _months(k: int) -> list[str]:
    return [f"2025-{i:02d}" for i in range(1, k + 1)]


def _inputs(months: list[str], n: int = 40, seed: int = 7) -> Inputs:
    """One token per synthetic match, ``n`` matches per month, mixed outcomes and legs."""
    rng = np.random.default_rng(seed)
    rows = []
    for mi, m in enumerate(months):
        p = rng.uniform(0.15, 0.85, n)
        y = (rng.uniform(size=n) < p).astype(float)
        for i in range(n):
            rows.append({
                "match_key": f"k-{m}-{i:03d}", "condition_id": f"c-{m}-{i:03d}", "token": "YES",
                "leg": ["home", "draw", "away"][i % 3], "league": "EPL", "month": m,
                "kickoff_price": float(p[i]), "outcome": float(y[i]),
            })
    tokens = pl.DataFrame(rows, schema=TOKEN_SCHEMA)
    return Inputs(entries=pl.DataFrame(schema=ENTRY_SCHEMA), tokens=tokens,
                  snapshots=pl.DataFrame(schema=SNAPSHOT_SCHEMA))


def _row(edge, se, n, *, band="0.35-0.50", timing="pre:15-60", n_entries=None) -> dict:
    return {"method": "scripted", "estimand": "e", "price_band": band, "timing": timing,
            "n_entries": n_entries if n_entries is not None else 2 * n, "n_matches": n,
            "edge": edge, "se": se, "clv": None, "calib": None, "note": ""}


def _scripted(rows_by_month: dict[str, list[dict]], name: str = "scripted") -> MethodSpec:
    def fit(train, cfg):
        return None

    def estimate(state, test, cfg):
        rows = rows_by_month.get(cfg["test_month"], [])
        return estimates_frame(rows) if rows else empty_estimates()

    return MethodSpec(name=name, phase="both", fit=fit, estimate=estimate)


def _spy(calls: list) -> MethodSpec:
    def fit(train, cfg):
        calls.append(("fit", cfg["test_month"], train.months()))
        return None

    def estimate(state, test, cfg):
        calls.append(("est", cfg["test_month"], test.months()))
        return empty_estimates()

    return MethodSpec(name="spy", phase="both", fit=fit, estimate=estimate)


def test_expanding_imports():
    assert expanding.__doc__


# --- split discipline -------------------------------------------------------------------------

def test_expanding_never_trains_on_test_month_and_respects_min_train():
    months = _months(6)
    calls: list = []
    out = expanding.run_expanding(_inputs(months), [(_spy(calls), {})], min_train=3)
    fits = [c for c in calls if c[0] == "fit"]
    ests = [c for c in calls if c[0] == "est"]
    assert [c[1] for c in fits] == ["2025-04", "2025-05", "2025-06"]
    for _, m, train_months in fits:
        assert m not in train_months
        assert all(x < m for x in train_months)
        assert train_months == [x for x in months if x < m]
    assert [c[2] for c in ests] == [["2025-04"], ["2025-05"], ["2025-06"]]
    assert len(fits[0][2]) == 3
    assert out["monthly"].height == 0 and out["pooled"].height == 0


def test_min_train_is_honoured_when_larger():
    calls: list = []
    expanding.run_expanding(_inputs(_months(6)), [(_spy(calls), {})], min_train=4)
    assert [c[1] for c in calls if c[0] == "fit"] == ["2025-05", "2025-06"]
    first_train = [c for c in calls if c[0] == "fit"][0][2]
    assert len(first_train) == 4


def test_months_beyond_2025_12_are_rejected():
    with pytest.raises(ValueError, match="2026"):
        expanding.run_expanding(_inputs(["2025-11", "2025-12", "2026-01"]), [], min_train=1)


def test_min_train_must_be_positive():
    with pytest.raises(ValueError):
        expanding.run_expanding(_inputs(_months(4)), [], min_train=0)


def test_duplicate_variant_labels_are_rejected():
    a = _scripted({}, name="dup")
    with pytest.raises(ValueError, match="duplicate"):
        expanding.run_expanding(_inputs(_months(4)), [(a, {}), (a, {})], min_train=3)


def test_variant_label_comes_from_cfg_and_distinguishes_same_method():
    rows = {"2025-04": [_row(0.01, 0.01, 12)]}
    spec = _scripted(rows)
    out = expanding.run_expanding(
        _inputs(_months(4)), [(spec, {"variant": "a"}), (spec, {"variant": "b"})], min_train=3)
    assert sorted(out["monthly"]["variant"].unique().to_list()) == ["a", "b"]
    assert out["monthly"].columns[-2:] == ["variant", "month"]


# --- skips ------------------------------------------------------------------------------------

def test_needs_missing_is_skipped_and_recorded_without_calling_the_method():
    calls: list = []
    spec = _spy(calls)
    needy = MethodSpec(name="needy", phase="in_play", fit=spec.fit, estimate=spec.estimate,
                       needs=("events",))
    out = expanding.run_expanding(_inputs(_months(4)), [(needy, {"variant": "needy"})], min_train=3)
    assert calls == []
    sk = out["skips"].to_dicts()
    assert sk == [{"variant": "needy", "month": "2025-04", "reason": "missing input: events"}]
    assert out["monthly"].height == 0


def test_value_and_key_errors_are_recorded_and_the_run_continues():
    rows = {"2025-04": [_row(0.01, 0.01, 12)], "2025-06": [_row(0.02, 0.01, 12)]}

    def fit(train, cfg):
        return None

    def estimate(state, test, cfg):
        m = cfg["test_month"]
        if m == "2025-05":
            raise ValueError("no usable cells")
        if m == "2025-06" and cfg.get("raise_key"):
            raise KeyError("calibrator")
        return estimates_frame(rows.get(m, [])) if rows.get(m) else empty_estimates()

    spec = MethodSpec(name="flaky", phase="both", fit=fit, estimate=estimate)
    out = expanding.run_expanding(_inputs(_months(6)), [(spec, {"variant": "flaky"})], min_train=3)
    sk = out["skips"].filter(pl.col("variant") == "flaky").to_dicts()
    assert sk == [{"variant": "flaky", "month": "2025-05", "reason": "no usable cells"}]
    assert sorted(out["monthly"]["month"].unique().to_list()) == ["2025-04", "2025-06"]

    keyed = MethodSpec(name="keyed", phase="both", fit=fit, estimate=estimate)
    out2 = expanding.run_expanding(_inputs(_months(6)),
                                   [(keyed, {"variant": "keyed", "raise_key": True})], min_train=3)
    reasons = {r["month"]: r["reason"] for r in out2["skips"].to_dicts()}
    assert reasons["2025-05"] == "no usable cells"
    assert reasons["2025-06"] == "'calibrator'"


def test_other_exceptions_propagate():
    def fit(train, cfg):
        raise RuntimeError("engine broke")

    spec = MethodSpec(name="boom", phase="both", fit=fit,
                      estimate=lambda s, t, c: expanding.common.empty_estimates())
    with pytest.raises(RuntimeError, match="engine broke"):
        expanding.run_expanding(_inputs(_months(4)), [(spec, {})], min_train=3)


# --- pooling ----------------------------------------------------------------------------------

def test_pooled_weights_and_se_follow_the_formula_on_two_months():
    # Test months 04, 05 contribute; 06 has no se and is excluded from the pool.
    rows = {
        "2025-04": [_row(0.02, 0.01, 12, n_entries=30)],
        "2025-05": [_row(0.06, 0.02, 8, n_entries=20)],
        "2025-06": [_row(0.50, None, 50, n_entries=99)],
    }
    out = expanding.run_expanding(_inputs(_months(6)), [(_scripted(rows), {"variant": "v"})],
                                  min_train=3)
    (p,) = out["pooled"].to_dicts()
    assert p["months_n"] == 2
    assert p["n_matches"] == 20 and p["n_entries"] == 50
    assert p["edge"] == pytest.approx((12 * 0.02 + 8 * 0.06) / 20)
    assert p["se"] == pytest.approx(np.sqrt(12**2 * 0.01**2 + 8**2 * 0.02**2) / 20)
    assert p["ci_lo"] == pytest.approx(p["edge"] - 1.96 * p["se"])
    assert p["ci_hi"] == pytest.approx(p["edge"] + 1.96 * p["se"])
    assert p["p_value"] == pytest.approx(common.one_sided_p(p["edge"], p["se"]))
    assert p["eligible"] is True
    assert p["qualifying_months"] == 1  # only 04 has >= MIN_MATCHES matches
    assert p["stable"] is False


def _stable_run(edges_ns: dict[str, tuple[float, int]], n_months: int) -> dict:
    rows = {m: [_row(e, 0.01, n)] for m, (e, n) in edges_ns.items()}
    return expanding.run_expanding(_inputs(_months(n_months)), [(_scripted(rows), {"variant": "s"})],
                                   min_train=3)["pooled"].to_dicts()[0]


def test_stable_requires_three_qualifying_months_with_two_thirds_same_sign():
    assert STABLE_SHARE == pytest.approx(2 / 3)
    # Three qualifying months, two positive and one negative, pooled positive: share 2/3.
    three = _stable_run({"2025-04": (0.03, 10), "2025-05": (0.03, 10), "2025-06": (-0.01, 10)}, 6)
    assert three["qualifying_months"] == 3
    assert three["same_sign_share"] == pytest.approx(2 / 3)
    assert three["stable"] is True
    # Four qualifying months, two of each sign: share 1/2, not stable.
    four = _stable_run({"2025-04": (0.03, 10), "2025-05": (0.03, 10), "2025-06": (-0.01, 10),
                        "2025-07": (-0.01, 10)}, 7)
    assert four["qualifying_months"] == 4
    assert four["same_sign_share"] == pytest.approx(0.5)
    assert four["stable"] is False
    # Only two qualifying months (third has 5 matches): not stable whatever the sign share.
    two = _stable_run({"2025-04": (0.03, 10), "2025-05": (0.03, 10), "2025-06": (-0.01, 5)}, 6)
    assert two["qualifying_months"] == 2
    assert two["stable"] is False


def test_bh_flags_only_eligible_cells_within_a_variant():
    p_eligible = common.one_sided_p(0.0134, 0.01)
    assert 0.05 < p_eligible <= FDR_Q  # the eligible cell alone is flagged at q = 0.10
    rows = {"2025-04": [
        _row(0.0134, 0.01, 50, band="0.25-0.35"),         # eligible, p ~ 0.09
        _row(0.0, 0.1, MIN_MATCHES - 1, band="0.35-0.50"),  # ineligible, p = 0.5
    ]}
    out = expanding.run_expanding(_inputs(_months(4)), [(_scripted(rows), {"variant": "b"})],
                                  min_train=3)
    flags = {r["price_band"]: (r["eligible"], r["bh_flag"]) for r in out["pooled"].to_dicts()}
    assert flags["0.25-0.35"] == (True, True)
    assert flags["0.35-0.50"] == (False, False)


def test_score_min_month_is_2025_01_and_2024_months_are_never_scored():
    assert expanding.SCORE_MIN_MONTH == "2025-01"
    months = ["2024-10", "2024-11", "2024-12", "2025-01", "2025-02"]
    rows = {m: [_row(0.02, 0.01, 12)] for m in months}
    out = expanding.run_expanding(_inputs(months), [(_scripted(rows), {"variant": "s"})],
                                  min_train=2)
    assert sorted(out["monthly"]["month"].unique().to_list()) == ["2025-01", "2025-02"]
    assert all(m >= "2025-01" for m in out["calibration"]["month"].to_list())
    sk = out["skips"].to_dicts()
    assert {"variant": "s", "month": "2024-12", "reason": "before_score_min_month"} in sk
    assert {"variant": "calibration", "month": "2024-12",
            "reason": "before_score_min_month"} in sk


def test_2024_test_month_is_not_scored_but_still_trains_later_months():
    months = ["2024-10", "2024-11", "2024-12", "2025-01", "2025-02"]
    calls: list = []
    expanding.run_expanding(_inputs(months), [(_spy(calls), {"variant": "spy"})], min_train=2)
    fits = [c for c in calls if c[0] == "fit"]
    ests = [c for c in calls if c[0] == "est"]
    # 2024-12 is a test month only in the expanding schedule: it is skipped before fit or estimate.
    assert [c[1] for c in fits] == ["2025-01", "2025-02"]
    assert [c[1] for c in ests] == ["2025-01", "2025-02"]
    # The 2025-01 fit sees the 2024 training months, which are not test months.
    assert [c for c in fits if c[1] == "2025-01"][0][2] == ["2024-10", "2024-11", "2024-12"]


def test_estimand_kind_classification():
    k = expanding.estimand_kind
    assert k("consensus_a02_realised") == "outcome"
    assert k("maker_realised") == "outcome"
    assert k("settle_edge_match_weighted") == "outcome"
    assert k("poisson_selected_realised") == "outcome"
    assert k("consensus_a02_predicted") == "predicted"
    assert k("poisson_predicted") == "predicted"
    assert k("clv_plus_calibration") == "price_path"
    assert k("markout_5m_plus_calibration") == "price_path"
    assert k("maker_clv_identity") == "price_path"
    assert k("popular_side_clv_identity") == "price_path"
    assert k("halftime_drift_scorer_yes") == "efficiency"
    assert set(expanding.ESTIMAND_KINDS) == {"outcome", "price_path", "predicted", "efficiency"}


def test_pooled_carries_estimand_kind_and_flags_are_unchanged_per_estimand():
    def named(est, band, edge=0.02):
        return {**_row(edge, 0.01, 12, band=band), "estimand": est}

    rows = {"2025-04": [
        named("consensus_a02_realised", "0.25-0.35"),
        named("consensus_a02_predicted", "0.35-0.50"),
        named("halftime_drift_scorer_yes", "0.50-0.65"),
        named("clv_plus_calibration", "0.65-0.75"),
    ]}
    out = expanding.run_expanding(_inputs(_months(4)), [(_scripted(rows), {"variant": "k"})],
                                  min_train=3)
    kinds = {r["estimand"]: r["estimand_kind"] for r in out["pooled"].to_dicts()}
    assert kinds == {"consensus_a02_realised": "outcome", "consensus_a02_predicted": "predicted",
                     "halftime_drift_scorer_yes": "efficiency", "clv_plus_calibration": "price_path"}
    assert out["pooled"].schema["estimand_kind"] == pl.Utf8
    # Classification is a label only: the outcome-based row is still eligible and flagged.
    by_est = {r["estimand"]: r for r in out["pooled"].to_dicts()}
    assert by_est["consensus_a02_realised"]["eligible"] is True
    assert by_est["consensus_a02_predicted"]["eligible"] is False
    # flaggable() is unchanged: a price_path estimand is still eligible here (RES-001 was downgraded;
    # the kind label is descriptive, not a flag gate).
    assert by_est["clv_plus_calibration"]["eligible"] is True
    assert all(r["estimand_kind"] is not None for r in out["pooled"].to_dicts())


def test_empty_run_returns_typed_empty_frames():
    out = expanding.run_expanding(_inputs(_months(3)), [], min_train=3)
    assert out["monthly"].height == 0 and out["pooled"].height == 0
    assert out["skips"].height == 0 and out["calibration"].height == 0


# --- calibration table ------------------------------------------------------------------------

def test_calibration_table_has_one_row_per_month_and_kind():
    out = expanding.run_expanding(_inputs(_months(5), n=60), [], min_train=3)
    cal = out["calibration"]
    assert out["skips"].height == 0, out["skips"].to_dicts()
    assert cal.height == 2 * len(FACTORIES)
    assert set(zip(cal["month"].to_list(), cal["kind"].to_list())) == {
        (m, k) for m in ("2025-04", "2025-05") for k in FACTORIES}
    assert cal["n_train_matches"].to_list()[0] == 60 * 3
    assert cal["n_matches"].to_list()[0] == 60
    assert cal["kz_p_calibrated"].null_count() == 0
    assert cal["kz_p_covariates"].null_count() == 0
    assert cal["logloss_mean"].is_finite().all()


# --- build_variants (CLI module) --------------------------------------------------------------

def _load_cli():
    spec = importlib.util.spec_from_file_location("htf_challenge_edge2", CLI_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_build_variants_labels_are_unique_and_complete():
    cli = _load_cli()
    variants = cli.build_variants(["identity", "logistic", "beta", "spline"], [2, 5, 10],
                                  ["pinnacle", "betfair_exchange"])
    labels = [cfg["variant"] for _, cfg in variants]
    assert len(labels) == len(set(labels))
    expected = {"settle_match", "settle_fill", "goal_surprise", "halftime_drift"}
    expected |= {f"clv_pooled:{c}" for c in ("identity", "logistic", "beta", "spline")}
    expected |= {f"outside_close:{s}:{c}" for s in ("pinnacle", "betfair_exchange")
                 for c in ("identity", "logistic")}
    expected |= {f"inplay_markout:{h}m:{c}" for h in (2, 5, 10) for c in ("identity", "logistic")}
    expected |= {f"poisson_cv:{c}" for c in ("identity", "logistic")}
    expected |= {"r1:side_split", "r1:leg_split", "r1:trend_fade", "r1:late_favourite", "r2:consensus_select", "r2:maker_settle", "r2:maker_clv", "r3:ofi_split", "r3:trend_split", "r4:popular_side"}
    assert set(labels) == expected
    assert len(labels) == 30
    assert all(cfg.get("needs_maker_entries") for _, cfg in variants
               if cfg["variant"].startswith("r2:maker"))
    by_label = {cfg["variant"]: cfg for _, cfg in variants}
    assert by_label["inplay_markout:5m:identity"]["horizon_min"] == 5
    assert by_label["outside_close:pinnacle:logistic"]["outside_source"] == "pinnacle"
    assert by_label["clv_pooled:spline"]["calibrator"] is FACTORIES["spline"]


def test_build_variants_restricts_the_identity_logistic_pair_and_validates():
    cli = _load_cli()
    variants = cli.build_variants(["beta"], [2], ["pinnacle"])
    labels = {cfg["variant"] for _, cfg in variants}
    assert labels == {"settle_match", "settle_fill", "goal_surprise", "halftime_drift",
                      "clv_pooled:beta"} | {"r1:side_split", "r1:leg_split", "r1:trend_fade", "r1:late_favourite", "r2:consensus_select", "r2:maker_settle", "r2:maker_clv", "r3:ofi_split", "r3:trend_split", "r4:popular_side"}
    with pytest.raises(ValueError):
        cli.build_variants(["nope"], [2], ["pinnacle"])
    with pytest.raises(ValueError):
        cli.build_variants(["identity"], [7], ["pinnacle"])


# --- CLI end to end ---------------------------------------------------------------------------

_K0 = int(datetime(2025, 1, 15, 12, 0, tzinfo=UTC).timestamp())


def _tape_rows() -> list[dict]:
    rows = []
    for mi, month in enumerate(["01", "02", "03", "04"]):
        for i in range(4):
            kick = _K0 + mi * 31 * 86400 + i * 3600
            end = kick + 7200
            cond = f"c{month}{i}"
            # match_key ends with the kickoff date, as the lifecycle plausibility check requires.
            kick_date = datetime.fromtimestamp(kick, UTC).date().isoformat()
            match = f"epl-k{month}{i}-{kick_date}"
            yes = float(i % 2 == 0)
            price = 0.30 + 0.10 * i
            base = {"condition_id": cond, "match_key": match, "leg": ["home", "draw", "away"][i % 3],
                    "league": "EPL", "role": "taker", "side": "BUY", "actual_kickoff_utc": kick,
                    "actual_end_utc": end, "close_price_yes": price, "yes_settlement": yes,
                    "settlement_known": True}
            t_pre, t_in = kick - 600, kick + 60
            rows += [
                {**base, "timestamp": t_pre, "log_index": 0, "token_symbol": "YES",
                 "exec_price": price, "price_yes": price, "phase": "pre_match",
                 "token_settlement": yes},
                {**base, "timestamp": t_pre, "log_index": 1, "token_symbol": "NO",
                 "exec_price": 1 - price, "price_yes": price, "phase": "pre_match",
                 "token_settlement": 1 - yes},
                {**base, "timestamp": t_in, "log_index": 2, "token_symbol": "YES",
                 "exec_price": price + 0.02, "price_yes": price + 0.02, "phase": "in_play",
                 "token_settlement": yes},
            ]
    return rows


def _write_tape(path: Path, rows: list[dict]) -> Path:
    schema = {
        "condition_id": pl.Utf8, "match_key": pl.Utf8, "leg": pl.Utf8, "league": pl.Utf8,
        "timestamp": pl.Int64, "log_index": pl.Int32, "role": pl.Utf8, "side": pl.Utf8,
        "token_symbol": pl.Utf8, "exec_price": pl.Float64, "price_yes": pl.Float64,
        "phase": pl.Utf8, "actual_kickoff_utc": pl.Int64, "actual_end_utc": pl.Int64,
        "close_price_yes": pl.Float64, "token_settlement": pl.Float64,
        "yes_settlement": pl.Float64, "settlement_known": pl.Boolean,
    }
    frame = pl.DataFrame({c: [r[c] for r in rows] for c in schema}, schema=schema)
    frame = frame.with_columns(
        pl.from_epoch(pl.col("actual_kickoff_utc"), time_unit="s").dt.replace_time_zone("UTC")
        .cast(pl.Datetime("us", "UTC")),
        pl.from_epoch(pl.col("actual_end_utc"), time_unit="s").dt.replace_time_zone("UTC")
        .cast(pl.Datetime("us", "UTC")),
    )
    if rows and "tx_fingerprint" in rows[0]:  # only the clock tests carry fingerprints
        frame = frame.with_columns(
            pl.Series("tx_fingerprint", [r["tx_fingerprint"] for r in rows], dtype=pl.UInt64))
    frame.write_parquet(path)
    return path


def _write_lifecycle(path: Path, rows: list[dict]) -> Path:
    """One plausible lifecycle row per tape match: kickoff as on the tape, end 115 minutes later,
    so the duration is inside the plausible range and the kickoff date equals the key date."""
    seen: dict[str, int] = {}
    for r in rows:
        seen.setdefault(r["match_key"], r["actual_kickoff_utc"])
    frame = pl.DataFrame({
        "match_key": list(seen),
        "actual_kickoff_utc": [seen[k] for k in seen],
        "actual_end_utc": [seen[k] + 115 * 60 for k in seen],
    })
    frame = frame.with_columns(
        pl.from_epoch(pl.col("actual_kickoff_utc"), time_unit="s").dt.replace_time_zone("UTC")
        .cast(pl.Datetime("us", "UTC")),
        pl.from_epoch(pl.col("actual_end_utc"), time_unit="s").dt.replace_time_zone("UTC")
        .cast(pl.Datetime("us", "UTC")),
    )
    frame.write_parquet(path)
    return path


def _cli_args(tmp_path: Path, months: str) -> list[str]:
    rows = _tape_rows()
    tape = _write_tape(tmp_path / "tape.parquet", rows)
    lifecycle = _write_lifecycle(tmp_path / "lifecycle.parquet", rows)
    missing = tmp_path / "absent.parquet"
    return ["--months", months, "--tape", str(tape), "--lifecycle", str(lifecycle),
            "--events", str(missing), "--outside", str(missing),
            "--outside-history", str(missing), "--clock", str(missing), "--min-train", "3",
            "--out-root", str(tmp_path / "out"), "--calibrators", "identity,logistic",
            "--horizons", "2,5"]


def _set_flag(argv: list[str], flag: str, value: str) -> list[str]:
    i = argv.index(flag)
    return [*argv[:i], flag, value, *argv[i + 2:]]


def test_cli_end_to_end_writes_all_outputs_and_manifest(tmp_path):
    cli = _load_cli()
    rc = cli.main(_cli_args(tmp_path, "2025-01..2025-04"))
    assert rc == 0
    (run_dir,) = [p for p in (tmp_path / "out").iterdir() if p.is_dir()]
    head, _, suffix = run_dir.name.partition("-")
    assert len(head) == 12 and set(head) <= set("0123456789abcdef")
    assert suffix in ("", "dirty")
    for name in ("monthly", "pooled", "calibration", "skips"):
        assert (run_dir / f"{name}.parquet").exists()
    assert (run_dir / "summary.md").exists()
    manifest = json.loads((run_dir / "manifest.json").read_text())
    assert (suffix == "dirty") == bool(manifest["git"]["dirty"])  # the key records the dirty flag
    assert manifest["reveals"] == 0
    assert manifest["statement"] == "2025 kickoff months only; no holdout reveal"
    assert manifest["edge2_version"]
    assert manifest["test_months"] == ["2025-04"]
    assert set(manifest["omitted_optional_inputs"]) == {"events", "outside", "outside_history",
                                                        "clock"}
    assert manifest["input_stats"]["clock_used"] is False
    assert set(manifest["outputs"]) == {"monthly.parquet", "pooled.parquet",
                                        "calibration.parquet", "skips.parquet", "summary.md"}
    for name, info in manifest["outputs"].items():
        assert len(info["sha256"]) == 64
        if name.endswith(".parquet"):
            assert pl.read_parquet(run_dir / name).height == info["rows"]
    summary = (run_dir / "summary.md").read_text()
    assert "holdout reveals: 0" in summary
    assert "profit" not in summary.lower()
    skips = pl.read_parquet(run_dir / "skips.parquet")
    assert "missing input: outside, outside_history" in skips["reason"].to_list()
    assert "missing input: events" in skips["reason"].to_list()


def _assert_same_frame(a: pl.DataFrame, b: pl.DataFrame, label: str) -> None:
    """Same columns and values: floats within 1e-9 relative (two plain runs already differ at
    1e-16 in clv_pooled se, which is not a clock effect), everything else exactly; NaN == NaN."""
    assert a.columns == b.columns and a.shape == b.shape, label
    for col in a.columns:
        x, y = a[col], b[col]
        if x.dtype in (pl.Float32, pl.Float64):
            np.testing.assert_allclose(x.to_numpy(), y.to_numpy(), rtol=1e-9, atol=1e-12,
                                       equal_nan=True, err_msg=f"{label}.{col}")
        else:
            assert x.equals(y), f"{label}.{col}"


def test_cli_clock_is_applied_recorded_and_changes_the_run_key(tmp_path):
    cli = _load_cli()
    rows = _tape_rows()
    for i, r in enumerate(rows):
        r["tx_fingerprint"] = 10_000 + i
    # Own filename: _cli_args writes tape.parquet without fingerprints.
    tape = _write_tape(tmp_path / "tx_tape.parquet", rows)
    clock = tmp_path / "clock.parquet"
    # An identity clock: every row matches and the API time equals the tape time, so the outputs
    # must be the same as without a clock.
    pl.DataFrame({
        "tx_fingerprint": pl.Series([r["tx_fingerprint"] for r in rows], dtype=pl.UInt64),
        "api_ts": pl.Series([r["timestamp"] for r in rows], dtype=pl.Int64),
        "n_api_rows": pl.Series([1] * len(rows), dtype=pl.Int64),
        "conflict": pl.Series([False] * len(rows), dtype=pl.Boolean),
    }).write_parquet(clock)

    base = _cli_args(tmp_path, "2025-01..2025-04")
    base = _set_flag(base, "--tape", str(tape))
    with_clock = _set_flag(_set_flag(base, "--clock", str(clock)), "--out-root",
                           str(tmp_path / "out_clock"))
    assert cli.main(base) == 0
    assert cli.main(with_clock) == 0

    (plain_dir,) = [p for p in (tmp_path / "out").iterdir() if p.is_dir()]
    (clock_dir,) = [p for p in (tmp_path / "out_clock").iterdir() if p.is_dir()]
    assert plain_dir.name.partition("-")[0] != clock_dir.name.partition("-")[0]

    manifest = json.loads((clock_dir / "manifest.json").read_text())
    assert "clock" not in manifest["omitted_optional_inputs"]
    assert manifest["inputs"]["clock"]["path"] == str(clock)
    assert manifest["params"]["paths"]["clock"] == str(clock)
    stats = manifest["input_stats"]
    assert stats["clock_used"] is True
    assert stats["rows_in"] == len(rows)
    assert stats["rows_matched"] == len(rows)
    assert stats["rows_unmatched"] == 0
    assert stats["matches_dropped_low_coverage"] == 0
    plain = json.loads((plain_dir / "manifest.json").read_text())
    assert plain["input_stats"]["clock_used"] is False
    for name in ("monthly", "pooled", "calibration", "skips"):
        _assert_same_frame(pl.read_parquet(clock_dir / f"{name}.parquet"),
                           pl.read_parquet(plain_dir / f"{name}.parquet"), name)


def test_cli_rejects_months_after_2025_12_before_writing(tmp_path):
    cli = _load_cli()
    rc = cli.main(_cli_args(tmp_path, "2025-11..2026-01"))
    assert rc != 0
    assert not (tmp_path / "out").exists()


def test_parse_months_ranges_and_lists():
    cli = _load_cli()
    assert cli.parse_months("2025-11..2026-01") == ["2025-11", "2025-12", "2026-01"]
    assert cli.parse_months("2025-03,2025-01") == ["2025-03", "2025-01"]
    with pytest.raises(Exception):
        cli.parse_months("2025-13")


def test_predicted_and_halftime_estimands_never_flagged_or_stable():
    from backend.data.challenge.edge2 import expanding as X

    assert X.flaggable("settle_edge_match_weighted") and X.flaggable("poisson_selected_realised")
    assert not X.flaggable("poisson_predicted") and not X.flaggable("halftime_drift_scorer_yes")
    rows = [{"variant": "v", "method": "m", "estimand": "poisson_predicted", "price_band": "b",
             "timing": "t", "n_entries": 50, "n_matches": 20, "edge": 0.05, "se": 0.001,
             "month": m} for m in ("2025-01", "2025-02", "2025-03")]
    g = X._pool_group(rows)
    assert g["eligible"] is False and g["stable"] is False and g["edge"] is not None


# --- F5-CAL: pooled decomposition, YES-only calibration rows, code-aware run key ---------------

def _row_cc(clv_v, calib_v, n, *, band="0.35-0.50", timing="pre:15-60") -> dict:
    return {"method": "scripted", "estimand": "clv_plus_calibration", "price_band": band,
            "timing": timing, "n_entries": 2 * n, "n_matches": n, "edge": clv_v + calib_v,
            "se": 0.01, "clv": clv_v, "calib": calib_v, "note": ""}


def test_pooled_clv_and_calib_use_edge_weights_and_decompose_edge():
    rows = {"2025-04": [_row_cc(0.02, 0.01, 12)], "2025-05": [_row_cc(0.06, -0.02, 8)]}
    out = expanding.run_expanding(_inputs(_months(6)), [(_scripted(rows), {"variant": "v"})],
                                  min_train=3)
    assert set(out["pooled"].columns) >= {"clv", "calib"}
    (p,) = out["pooled"].to_dicts()
    assert p["clv"] == pytest.approx((12 * 0.02 + 8 * 0.06) / 20, abs=1e-12)
    assert p["calib"] == pytest.approx((12 * 0.01 + 8 * -0.02) / 20, abs=1e-12)
    assert abs(p["edge"] - (p["clv"] + p["calib"])) <= 1e-12


def test_pooled_clv_and_calib_are_null_when_every_month_is_null():
    rows = {"2025-04": [_row(0.02, 0.01, 12)], "2025-05": [_row(0.06, 0.02, 8)]}
    out = expanding.run_expanding(_inputs(_months(6)), [(_scripted(rows), {"variant": "v"})],
                                  min_train=3)
    (p,) = out["pooled"].to_dicts()
    assert p["edge"] is not None
    assert p["clv"] is None and p["calib"] is None


def test_calibration_rows_use_yes_tokens_only():
    tokens = pl.DataFrame([
        {"match_key": "a", "condition_id": "c", "token": "YES", "leg": "home", "league": "L",
         "month": "2025-01", "kickoff_price": 0.30, "outcome": 0.0},
        {"match_key": "a", "condition_id": "c", "token": "NO", "leg": "home", "league": "L",
         "month": "2025-01", "kickoff_price": 0.70, "outcome": 1.0},
        {"match_key": "b", "condition_id": "d", "token": "YES", "leg": "draw", "league": "L",
         "month": "2025-01", "kickoff_price": 0.50, "outcome": 1.0},
    ], schema=TOKEN_SCHEMA)
    kept = expanding._tokens_for_calibration(tokens)
    assert kept["token"].to_list() == ["YES", "YES"]
    assert kept["kickoff_price"].to_list() == [0.30, 0.50]
    assert expanding._leg_covariates(kept).tolist() == [[0.0, 0.0], [1.0, 0.0]]


def _run_key_module():
    return _load_cli()


def test_run_key_changes_with_git_sha_and_adds_dirty_suffix():
    cli = _run_key_module()
    params = {"months": ["2025-01"], "variants": ["settle_match"]}
    fp = {"tape": None}
    k_a = cli.run_key(params, fp, "v1", "a" * 40, False)
    k_b = cli.run_key(params, fp, "v1", "b" * 40, False)
    assert k_a != k_b  # a different HEAD is a different run directory
    assert k_a == cli.run_key(params, fp, "v1", "a" * 40, False)  # deterministic
    assert len(k_a) == 12 and "-" not in k_a
    k_dirty = cli.run_key(params, fp, "v1", "a" * 40, True)
    assert k_dirty.endswith("-dirty") and k_dirty != k_a
    assert k_dirty[:-len("-dirty")] != k_a
    assert cli.run_key(params, fp, "v1", None, None) != k_a  # unknown git state is a distinct key
