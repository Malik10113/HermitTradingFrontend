"""Tests for the R5 driver (edge/run_r5.py) and its CLI (scripts/edge_r5.py).

Only synthetic frames.  The per-month builders (events, picture) and the distortion functions are
injected, because ``market_picture`` and ``distortion`` are facades still being implemented; the
real ``match_placebos``, ``DistortionFit`` and ``run_skill`` reveal/registration code are used.
The holdout ledger and the registration JSON are always under ``tmp_path``.  Nothing reads ``var/``
or the sibling data repository, and nothing is run on real data.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import polars as pl
import pytest

from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import distortion as D
from backend.data.copy_trade.edge import ledger as L
from backend.data.copy_trade.edge import run_r5 as R5

REPO = Path(__file__).resolve().parents[2]
NOW = "2026-12-15T10:00:00+00:00"
MONTHS = ("2026-01", "2026-02", "2026-03")
DELAY_LABELS = tuple(str(d) for d in C.PICTURE_DELAYS_S) + (C.PICTURE_KICKOFF_LABEL,)


def _event_frame(month: str, n: int) -> pl.DataFrame:
    """Synthetic SKILL_EVENT rows of one month; half skilled; deterministic per month."""

    rng = np.random.default_rng(int(month.replace("-", "")))
    skilled = rng.random(n) < 0.5
    price = rng.uniform(0.2, 0.8, n)
    size = rng.uniform(10.0, 500.0, n)
    y = (rng.random(n) < price).astype(float)
    base_ts = 1_767_225_600 + 86_400 * (int(month[-2:]) - 1)
    rows = []
    for i in range(n):
        rows.append(
            {
                "event_id": hashlib.sha256(f"{month}|{i}".encode()).hexdigest()[:16],
                "month": month,
                "wallet": f"0x{month}{i % 4}",
                "token_key": f"tok-{month}-{i}",
                "match_key": f"m-{month}-{i // 3}",
                "league": "epl",
                "t0_s": base_ts + i * 60,
                "entry_price": float(price[i]),
                "size_usd": float(size[i]),
                "p_skilled": 0.9 if skilled[i] else 0.1,
                "own_edge_shrunk": 0.03 if skilled[i] else 0.0,
                "is_skilled": bool(skilled[i]),
                "is_placebo": False,
                "phase": "in_play",
                "secs_to_kickoff": -600,
                "goal_diff": 0,
                "price_band": "20c-25c",
                "y": float(y[i]),
            }
        )
    return pl.DataFrame(rows, schema=C.SKILL_EVENT_SCHEMA)


def _picture_rows(events: pl.DataFrame, month: str, lag_s: int) -> pl.DataFrame:
    rows = []
    for ev in events.iter_rows(named=True):
        for idx, label in enumerate(DELAY_LABELS):
            delay = C.PICTURE_DELAYS_S[idx] if idx < len(C.PICTURE_DELAYS_S) else 0
            price_at = min(max(ev["entry_price"] + 0.001 * delay, 0.01), 0.99)
            rows.append(
                {
                    "event_id": ev["event_id"],
                    "delay_label": label,
                    "delay_s": delay,
                    "t_s": ev["t0_s"] + delay,
                    "price_before": ev["entry_price"],
                    "price_at": price_at,
                    "price_source": "book_mid",
                    "book_age_s": None,
                    "fair_before": None,
                    "fair_at": None,
                    "clock_drift": None,
                    "news_jump": None,
                    "footprint": None,
                    "residual": None,
                    "gap_left": (ev["y"] - price_at) if ev["y"] is not None else None,
                    "fair_gap": None,
                    "spread": None,
                    "ask_depth_usd": None,
                    "ofi": None,
                    "micro_minus_mid": None,
                    "intensity_ratio": None,
                    "moment_type": "quiet",
                    "n_news_events": 0,
                }
            )
    return pl.DataFrame(rows, schema=C.PICTURE_SCHEMA)


class _Harness:
    """Injected builders that record what the driver showed them."""

    def __init__(self, ledger: Path, n_events: int = 12) -> None:
        self.ledger = ledger
        self.n_events = n_events
        self.reveal_seen_at_events: dict[str, list[tuple[str, str]]] = {}
        self.fit_train_ids: list[set[str]] = []
        self.picture_lag: list[int] = []

    def events_fn(self, month: str, skill_v2: pl.DataFrame) -> pl.DataFrame:
        self.reveal_seen_at_events[month] = [(r.split, r.variant) for r in L.read_ledger(self.ledger)]
        return _event_frame(month, self.n_events)

    def picture_fn(self, events: pl.DataFrame, month: str, *, lag_s: int) -> pl.DataFrame:
        self.picture_lag.append(lag_s)
        return _picture_rows(events, month, lag_s)

    def fit_fn(self, train: pl.DataFrame) -> D.DistortionFit:
        self.fit_train_ids.append(set(train["event_id"].to_list()))
        return D.DistortionFit(
            kappa_s={m: 1.0 for m in C.MOMENT_TYPES},
            gamma=0.0,
            rho_s=1.0,
            sigma=0.1,
            n_train=train.height,
            prior_sd=0.0,
        )

    def predict_fn(self, fit: D.DistortionFit, rows: pl.DataFrame) -> pl.DataFrame:
        return rows.select(
            pl.col("event_id"),
            pl.col("delay_label"),
            pl.col("own_edge_shrunk").alias("pred_gap_mean"),
            (pl.col("own_edge_shrunk") - 0.1).alias("pred_gap_lo90"),
            (pl.col("own_edge_shrunk") + 0.1).alias("pred_gap_hi90"),
            pl.lit(None, dtype=pl.Float64).alias("pit"),
            pl.lit(0.5).alias("absorption"),
            pl.col("moment_type"),
        )

    def calibration_fn(self, pred: pl.DataFrame, picture: pl.DataFrame) -> dict:
        return {"n_pred": pred.height, "n_picture": picture.height}


@pytest.fixture()
def env(tmp_path):
    skill = tmp_path / "skill_v2.parquet"
    pl.DataFrame(
        [
            {"month": m, "wallet": f"0x{m}0", "n_lots": 1, "n_matches": 1, "own_edge_mean": 0.0,
             "own_edge_se": 0.0, "own_edge_shrunk": 0.0, "p_skilled": 0.9, "maker_share": 0.0,
             "wash_share": 0.0}
            for m in MONTHS
        ],
        schema=C.SKILL_V2_SCHEMA,
    ).write_parquet(skill)
    reg = tmp_path / "R5_registration.json"
    reg.write_text(json.dumps({"name": "R5 test registration", "delays_s": list(C.PICTURE_DELAYS_S)}), encoding="utf-8")
    ledger = tmp_path / "ledger.jsonl"
    return {"skill": skill, "reg": reg, "ledger": ledger, "out": tmp_path / "out", "tmp": tmp_path}


def _run(env, harness: _Harness, **kw) -> dict:
    args = dict(
        skill_v2_path=env["skill"],
        registration_path=env["reg"],
        out_root=env["out"],
        ledger_path=env["ledger"],
        variant="r5_picture",
        lag_s=0,
        months=MONTHS,
        now_utc=NOW,
        events_fn=harness.events_fn,
        picture_fn=harness.picture_fn,
        fit_fn=harness.fit_fn,
        predict_fn=harness.predict_fn,
        calibration_fn=harness.calibration_fn,
    )
    args.update(kw)
    return R5.run_r5(**args)


def test_files_written_for_each_month(env):
    harness = _Harness(env["ledger"])
    manifest = _run(env, harness)
    out = env["out"]
    for m in MONTHS:
        assert (out / "events" / f"{m}.parquet").is_file()
        assert (out / "picture" / f"{m}.parquet").is_file()
        C.check_schema(pl.read_parquet(out / "picture" / f"{m}.parquet"), C.PICTURE_SCHEMA)
        C.check_schema(pl.read_parquet(out / "events" / f"{m}.parquet"), C.SKILL_EVENT_SCHEMA)
    assert not (out / "distortion" / f"{MONTHS[0]}.parquet").exists()
    for m in MONTHS[1:]:
        dist = pl.read_parquet(out / "distortion" / f"{m}.parquet")
        C.check_schema(dist, C.DISTORTION_SCHEMA)
        assert dist.height > 0
    for name in ("manifest.json", "calibration.json", "gap_curve.json", "note.md"):
        assert (out / name).is_file()
    assert manifest["calibration_status"] == "evaluated"
    assert json.loads((out / "manifest.json").read_text())["variant"] == "r5_picture"


def test_kept_rows_are_skilled_or_placebo_and_counts_add_up(env):
    harness = _Harness(env["ledger"], n_events=12)
    manifest = _run(env, harness)
    for m in MONTHS:
        counts = manifest["per_month"][m]["counts"]
        assert counts["all"] == 12
        assert counts["kept"] == counts["all"] - counts["unmatched"]
        kept = pl.read_parquet(env["out"] / "events" / f"{m}.parquet")
        assert kept.height == counts["kept"]
        assert (kept["is_skilled"] | kept["is_placebo"]).all()
        assert counts["skilled"] == kept.filter(pl.col("is_skilled")).height


def test_walk_forward_never_fits_on_the_predicted_month(env):
    harness = _Harness(env["ledger"])
    manifest = _run(env, harness)
    # one fit per month after the first, none for the first month
    assert len(harness.fit_train_ids) == len(MONTHS) - 1
    ids_by_month = {
        m: set(pl.read_parquet(env["out"] / "events" / f"{m}.parquet")["event_id"].to_list()) for m in MONTHS
    }
    for step, m in enumerate(MONTHS[1:], start=1):
        train_ids = harness.fit_train_ids[step - 1]
        earlier = set().union(*(ids_by_month[p] for p in MONTHS[:step]))
        assert train_ids <= earlier
        assert not (train_ids & ids_by_month[m])
        fit = manifest["fits"][m]
        assert fit["status"] == "fitted"
        assert fit["train_months"] == list(MONTHS[:step])
        assert fit["n_train_rows"] == len(train_ids) * len(DELAY_LABELS)
        assert fit["n_train"] == fit["n_train_rows"]
    assert manifest["fits"][MONTHS[0]]["status"] == "first_month_no_training"


def test_reveal_recorded_per_month_and_variant_before_events_read(env):
    harness = _Harness(env["ledger"])
    _run(env, harness)
    records = L.read_ledger(env["ledger"])
    assert sorted((r.split, r.variant) for r in records) == sorted((m, "r5_picture") for m in MONTHS)
    # each month's reveal already existed when its outcomes were read
    for m in MONTHS:
        assert (m, "r5_picture") in harness.reveal_seen_at_events[m]

    # a re-run of the same variant appends nothing
    _run(env, _Harness(env["ledger"]))
    assert len(L.read_ledger(env["ledger"])) == len(MONTHS)

    # a new variant on the same registration and months is a further reveal
    _run(env, _Harness(env["ledger"]), variant="r5_picture_lag12", lag_s=12)
    records = L.read_ledger(env["ledger"])
    assert len(records) == 2 * len(MONTHS)
    assert sum(1 for r in records if r.variant == "r5_picture_lag12") == len(MONTHS)


def test_manifest_fields(env):
    harness = _Harness(env["ledger"])
    manifest = _run(env, harness, lag_s=12, variant="r5_picture_lag12", max_events_per_month=None)
    assert manifest["registration_hash"].startswith("sha256:")
    assert manifest["variant"] == "r5_picture_lag12"
    assert manifest["lag_s"] == 12
    assert harness.picture_lag == [12, 12, 12]
    assert manifest["months"] == list(MONTHS)
    assert set(manifest["reveals"]) == set(MONTHS)
    assert manifest["layer_version"].startswith("sha256:")
    assert manifest["contracts_version"] == C.CONTRACTS_VERSION
    assert set(manifest["code"]) == {"sha", "dirty"}
    assert manifest["data_versions"]["skill_v2_sha256"]
    assert set(manifest["per_month"]) == set(MONTHS)
    for m in MONTHS:
        assert {"events_digest", "picture_digest", "counts", "picture_rows", "reveal"} <= set(manifest["per_month"][m])
    for m in MONTHS[1:]:
        fit = manifest["fits"][m]
        assert {"kappa_s", "gamma", "rho_s", "sigma", "prior_sd", "beta", "kappa_at_edge", "n_train", "train_months"} <= set(fit)
        assert set(fit["kappa_s"]) == set(C.MOMENT_TYPES)
    assert "events/2026-01.parquet" in manifest["outputs"]
    assert "distortion/2026-03.parquet" in manifest["outputs"]
    note = (env["out"] / "note.md").read_text(encoding="utf-8")
    assert "Checks only" in note and "r5_picture_lag12" in note


def test_gap_curve_keys(env):
    harness = _Harness(env["ledger"])
    _run(env, harness)
    curve = json.loads((env["out"] / "gap_curve.json").read_text())
    assert curve["delay_labels"] == list(DELAY_LABELS)
    assert set(curve["by_delay"]) == set(DELAY_LABELS)  # JSON writer sorts keys; order is in delay_labels
    for label in DELAY_LABELS:
        for group in ("skilled", "placebo"):
            entry = curve["by_delay"][label][group]
            assert set(entry) == {"n", "mean_predicted", "mean_realised"}
            assert isinstance(entry["n"], int)
    total = sum(curve["by_delay"][DELAY_LABELS[0]][g]["n"] for g in ("skilled", "placebo"))
    assert total > 0


def test_max_events_cap_is_deterministic(env):
    manifest_a = _run(env, _Harness(env["ledger"], n_events=12), max_events_per_month=5)
    kept_a = pl.read_parquet(env["out"] / "events" / f"{MONTHS[0]}.parquet")["event_id"].to_list()
    manifest_b = _run(env, _Harness(env["ledger"], n_events=12), max_events_per_month=5,
                      out_root=env["tmp"] / "out_b")
    kept_b = pl.read_parquet(env["tmp"] / "out_b" / "events" / f"{MONTHS[0]}.parquet")["event_id"].to_list()
    assert kept_a == kept_b
    assert manifest_a["per_month"][MONTHS[0]]["counts"]["after_cap"] == 5
    assert manifest_b["per_month"][MONTHS[0]]["counts"]["all"] == 12


def test_excluded_month_is_refused_before_any_read(env):
    harness = _Harness(env["ledger"])
    with pytest.raises(ValueError, match="excluded"):
        _run(env, harness, months=(C.EXCLUDED_MONTHS[0],))
    assert harness.reveal_seen_at_events == {}
    assert not env["ledger"].exists()


def test_missing_registration_fails_clearly(env):
    with pytest.raises(FileNotFoundError):
        _run(env, _Harness(env["ledger"]), registration_path=env["tmp"] / "absent.json")


def test_cli_help_smoke():
    proc = subprocess.run(
        [sys.executable, str(REPO / "scripts" / "edge_r5.py"), "--help"],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    assert "--skill-v2" in proc.stdout
    assert "--max-events-per-month" in proc.stdout
    assert "--lag-s" in proc.stdout


def test_walk_forward_excludes_rows_without_moment_type(tmp_path):
    """Rows with a null moment_type (no ESPN coverage) are counted and kept out of fit/predict."""

    import polars as pl

    from backend.data.copy_trade.edge import run_r5 as R5

    seen: dict[str, int] = {}

    def fit_fn(train):
        assert train.filter(pl.col("moment_type").is_null()).height == 0
        seen["train"] = train.height
        from backend.data.copy_trade.edge.distortion import DistortionFit

        return DistortionFit(kappa_s={"quiet": 60.0}, gamma=0.0, rho_s=60.0, sigma=0.1, n_train=train.height)

    def predict_fn(fit, rows):
        assert rows.filter(pl.col("moment_type").is_null()).height == 0
        return pl.DataFrame(
            {
                "event_id": rows["event_id"],
                "delay_label": rows["delay_label"],
                "pred_gap_mean": [0.0] * rows.height,
                "pred_gap_lo90": [0.0] * rows.height,
                "pred_gap_hi90": [0.0] * rows.height,
                "pit": [None] * rows.height,
                "absorption": [0.0] * rows.height,
                "moment_type": rows["moment_type"],
            }
        )

    for m in ("2026-01", "2026-02"):
        pic = pl.DataFrame(
            {
                "event_id": ["a", "b"],
                "delay_label": ["5", "5"],
                "moment_type": ["quiet", None],
                "gap_left": [0.1, 0.2],
            }
        )
        ev = pl.DataFrame(
            {
                "event_id": ["a", "b"],
                "is_skilled": [True, False],
                "own_edge_shrunk": [0.01, None],
                "p_skilled": [0.9, 0.1],
                "size_usd": [10.0, 10.0],
                "phase": ["in_play", "in_play"],
                "y": [1.0, 0.0],
            }
        )
        (tmp_path / "picture").mkdir(exist_ok=True)
        (tmp_path / "events").mkdir(exist_ok=True)
        pic.write_parquet(tmp_path / "picture" / f"{m}.parquet")
        ev.write_parquet(tmp_path / "events" / f"{m}.parquet")

    walk = R5._walk_forward(
        ["2026-01", "2026-02"],
        out=tmp_path,
        fit_fn=fit_fn,
        predict_fn=predict_fn,
        calibration_fn=lambda pred, pic: {"status": "evaluated"},
        outputs={},
    )
    f = walk["fits"]["2026-02"]
    assert f["n_train_rows_no_moment_type"] == 1
    assert f["n_predict_rows_no_moment_type"] == 1
