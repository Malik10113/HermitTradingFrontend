"""R5 driver: ``selection`` (floor | bfdr) reaches the default events builder; layer hash and manifest.

Synthetic frames only.  The default ``events.build_events_month`` is replaced by a recorder via
monkeypatch, so the test proves what the driver passes; the picture, fit, predict and calibration
functions are injected stubs.  Everything is under ``tmp_path``; nothing reads ``var/`` or the
sibling data repository.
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
from backend.data.copy_trade.edge import events as EV
from backend.data.copy_trade.edge import run_r5 as R5
from backend.data.copy_trade.edge import run_skill as R
from backend.data.copy_trade.research.io import sha256_file

REPO = Path(__file__).resolve().parents[2]
NOW = "2026-12-16T10:00:00+00:00"
MONTHS = ("2026-01", "2026-02")
DELAY_LABELS = tuple(str(d) for d in C.PICTURE_DELAYS_S) + (C.PICTURE_KICKOFF_LABEL,)


def _event_frame(month: str, n: int) -> pl.DataFrame:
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


def _picture_rows(events: pl.DataFrame) -> pl.DataFrame:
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
                    "gap_left": ev["y"] - price_at,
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


def _picture_fn(events: pl.DataFrame, month: str, *, lag_s: int) -> pl.DataFrame:
    return _picture_rows(events)


def _fit_fn(train: pl.DataFrame) -> D.DistortionFit:
    return D.DistortionFit(
        kappa_s={m: 1.0 for m in C.MOMENT_TYPES},
        gamma=0.0,
        rho_s=1.0,
        sigma=0.1,
        n_train=train.height,
        prior_sd=0.0,
    )


def _predict_fn(fit: D.DistortionFit, rows: pl.DataFrame) -> pl.DataFrame:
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


def _calibration_fn(pred: pl.DataFrame, picture: pl.DataFrame) -> dict:
    return {"n_pred": pred.height, "n_picture": picture.height}


class _Recorder:
    """Stands in for ``events.build_events_month`` and records the arguments the driver passed."""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def __call__(self, month, skill_v2, *, floor=C.P_SKILLED_FLOOR, selection="floor", q=C.SKILL_BFDR_Q, **kw):
        self.calls.append({"month": month, "selection": selection, "q": q})
        return _event_frame(month, 12)


@pytest.fixture(autouse=True)
def stub_events(monkeypatch):
    """Every run uses the recorder as the default events builder; the real one needs the sibling tape."""
    rec = _Recorder()
    monkeypatch.setattr(EV, "build_events_month", rec)
    return rec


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
    reg.write_text(json.dumps({"name": "R5 selection test", "delays_s": list(C.PICTURE_DELAYS_S)}), encoding="utf-8")
    return {"skill": skill, "reg": reg, "ledger": tmp_path / "ledger.jsonl", "out": tmp_path / "out"}


def _run(env, **kw) -> dict:
    args = dict(
        skill_v2_path=env["skill"],
        registration_path=env["reg"],
        out_root=env["out"],
        ledger_path=env["ledger"],
        variant="r5_picture",
        lag_s=0,
        months=MONTHS,
        now_utc=NOW,
        picture_fn=_picture_fn,
        fit_fn=_fit_fn,
        predict_fn=_predict_fn,
        calibration_fn=_calibration_fn,
    )
    args.update(kw)
    return R5.run_r5(**args)


def test_default_builder_receives_bfdr_and_q(env, stub_events):
    _run(env, selection="bfdr")
    assert [c["month"] for c in stub_events.calls] == list(MONTHS)
    assert all(c["selection"] == "bfdr" for c in stub_events.calls)
    assert all(c["q"] == 0.2 for c in stub_events.calls)


def test_default_builder_receives_floor_by_default(env, stub_events):
    _run(env)
    assert stub_events.calls and all(c["selection"] == "floor" for c in stub_events.calls)


def test_injected_events_fn_is_used_as_given(env, stub_events):
    injected: list[str] = []

    def events_fn(month, skill_v2):
        injected.append(month)
        return _event_frame(month, 12)

    _run(env, selection="bfdr", events_fn=events_fn)
    assert injected == list(MONTHS)
    assert stub_events.calls == []


@pytest.mark.parametrize("bad", ["top5", "BFDR", "", None])
def test_bad_selection_raises_before_any_read(env, bad):
    with pytest.raises(ValueError, match="selection"):
        _run(env, selection=bad)
    assert not env["out"].exists()


def test_floor_layer_version_keeps_pre_selection_params(env):
    manifest = _run(env)
    reg = R.registration_hash(env["reg"])
    legacy_params = {
        "variant": "r5_picture",
        "lag_s": 0,
        "months": list(MONTHS),
        "max_events_per_month": None,
        "delays_s": list(C.PICTURE_DELAYS_S),
        "kickoff_label": C.PICTURE_KICKOFF_LABEL,
        "seed": C.SEED,
        "moment_types": list(C.MOMENT_TYPES),
    }
    expected = C.layer_version(
        "r5",
        builder_version=R5.BUILDER_VERSION,
        inputs={"skill_v2": sha256_file(env["skill"]), "registration": reg},
        params=legacy_params,
    )
    assert manifest["layer_version"] == expected


def test_bfdr_layer_version_differs_from_floor(env):
    floor = _run(env, out_root=env["out"] / "floor", ledger_path=env["ledger"])
    bfdr = _run(env, selection="bfdr", out_root=env["out"] / "bfdr", ledger_path=env["ledger"].with_name("b.jsonl"))
    assert floor["layer_version"] != bfdr["layer_version"]


def test_manifest_records_selection_fields(env):
    floor = _run(env, out_root=env["out"] / "floor")
    assert floor["selection"] == "floor"
    assert floor["bfdr_q"] is None
    assert floor["contracts_v4_version"] == C.CONTRACTS_V4_VERSION

    bfdr = _run(env, selection="bfdr", out_root=env["out"] / "bfdr", ledger_path=env["ledger"].with_name("b.jsonl"))
    assert bfdr["selection"] == "bfdr"
    assert bfdr["bfdr_q"] == 0.2
    assert bfdr["contracts_v4_version"] == C.CONTRACTS_V4_VERSION

    note = (env["out"] / "bfdr" / "note.md").read_text(encoding="utf-8")
    assert "Selection: `bfdr` (bfdr_q 0.2)" in note
    persisted = json.loads((env["out"] / "bfdr" / "manifest.json").read_text(encoding="utf-8"))
    assert persisted["selection"] == "bfdr"


def test_cli_rejects_unknown_selection():
    result = subprocess.run(
        [sys.executable, str(REPO / "scripts" / "edge_r5.py"), "--skill-v2", str(REPO / "README.md"), "--selection", "top5"],
        capture_output=True,
        text=True,
        cwd=REPO,
        check=False,
    )
    assert result.returncode == 2
    assert "invalid choice" in result.stderr
