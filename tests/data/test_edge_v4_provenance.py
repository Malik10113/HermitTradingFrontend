"""v4 variant provenance in the R5 and R6 drivers (review finding S3-008).

``r5_gmodel_bfdr`` must read the R4 ``r4_skill_v4_gmodel`` skill with ``selection='bfdr'``, and
``r6_gmodel_bfdr`` must read the R5 ``r5_gmodel_bfdr`` output.  The driver checks the input
``manifest.json`` (beside the skill for R5, under ``r5_dir`` for R6) before any reveal or ledger write.

Synthetic files under ``tmp_path`` only; nothing reads ``var/``, the network or the sibling repository.
"""

from __future__ import annotations

import json
from pathlib import Path

import polars as pl
import pytest

from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import run_r5 as R5
from backend.data.copy_trade.edge import run_r6 as R6

NOW = "2026-12-16T10:00:00+00:00"
MONTHS = ("2026-01", "2026-02")


class _Sentinel(Exception):
    """Raised by an injected function to stop a run right after the validation under test."""


def _boom(*args, **kwargs):
    raise _Sentinel("reached past validation")


def _write_json(path: Path, obj: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj), encoding="utf-8")


def _skill_frame() -> pl.DataFrame:
    return pl.DataFrame(
        [
            {"month": m, "wallet": f"0x{m}0", "n_lots": 1, "n_matches": 1, "own_edge_mean": 0.0,
             "own_edge_se": 0.0, "own_edge_shrunk": 0.0, "p_skilled": 0.9, "maker_share": 0.0,
             "wash_share": 0.0}
            for m in MONTHS
        ],
        schema=C.SKILL_V2_SCHEMA,
    )


# ---------------------------------------------------------------------------
# run_r5: r5_gmodel_bfdr needs selection 'bfdr' and skill_v2.parquet beside a manifest with
# variant 'r4_skill_v4_gmodel'.
# ---------------------------------------------------------------------------


@pytest.fixture()
def r5_env(tmp_path: Path) -> dict:
    skill_dir = tmp_path / "skill"
    skill_dir.mkdir()
    skill = skill_dir / "skill_v2.parquet"
    _skill_frame().write_parquet(skill)
    reg = tmp_path / "R5_registration.json"
    reg.write_text(json.dumps({"name": "R5 provenance test", "delays_s": list(C.PICTURE_DELAYS_S)}), encoding="utf-8")
    return {"skill": skill, "manifest": skill_dir / "manifest.json", "reg": reg,
            "ledger": tmp_path / "ledger.jsonl", "out": tmp_path / "out"}


def _run_r5(env: dict, **kw) -> dict:
    args = dict(
        skill_v2_path=env["skill"],
        registration_path=env["reg"],
        out_root=env["out"],
        ledger_path=env["ledger"],
        variant="r5_gmodel_bfdr",
        selection="bfdr",
        lag_s=0,
        months=MONTHS,
        now_utc=NOW,
    )
    args.update(kw)
    return R5.run_r5(**args)


def test_r5_wrong_input_variant_raises_before_ledger(r5_env: dict) -> None:
    _write_json(r5_env["manifest"], {"variant": "r5_picture"})
    with pytest.raises(ValueError, match="expected 'r4_skill_v4_gmodel', found 'r5_picture'"):
        _run_r5(r5_env, events_fn=_boom)
    assert not r5_env["ledger"].exists(), "no reveal may be written before provenance passes"
    assert not r5_env["out"].exists()


def test_r5_missing_manifest_raises_before_ledger(r5_env: dict) -> None:
    with pytest.raises(ValueError, match="input provenance not available"):
        _run_r5(r5_env, events_fn=_boom)
    assert not r5_env["ledger"].exists()
    assert not r5_env["out"].exists()


def test_r5_floor_selection_rejected_before_ledger(r5_env: dict) -> None:
    _write_json(r5_env["manifest"], {"variant": "r4_skill_v4_gmodel"})
    with pytest.raises(ValueError, match="requires selection 'bfdr'"):
        _run_r5(r5_env, selection="floor", events_fn=_boom)
    assert not r5_env["ledger"].exists()


def test_r5_correct_provenance_passes_validation(r5_env: dict) -> None:
    _write_json(r5_env["manifest"], {"variant": "r4_skill_v4_gmodel"})
    with pytest.raises(_Sentinel):
        _run_r5(r5_env, events_fn=_boom)


def test_r5_other_variant_needs_no_input_manifest(r5_env: dict) -> None:
    with pytest.raises(_Sentinel):
        _run_r5(r5_env, variant="r5_picture", selection="floor", events_fn=_boom)


# ---------------------------------------------------------------------------
# run_r6: r6_gmodel_bfdr needs r5_dir/manifest.json with variant 'r5_gmodel_bfdr'.
# ---------------------------------------------------------------------------


@pytest.fixture()
def r6_env(tmp_path: Path) -> dict:
    reg = tmp_path / "R6_registration.json"
    reg.write_text(json.dumps({"registration": "R6 provenance test"}), encoding="utf-8")
    r5 = tmp_path / "r5"
    r5.mkdir()
    return {"reg": reg, "r5": r5, "ledger": tmp_path / "holdout.jsonl", "out": tmp_path / "out"}


def _run_r6(env: dict, **kw) -> dict:
    args = dict(
        r5_dir=env["r5"],
        registration_path=env["reg"],
        out_root=env["out"],
        ledger_path=env["ledger"],
        variant="r6_gmodel_bfdr",
        now_utc=NOW,
    )
    args.update(kw)
    return R6.run_r6(**args)


def test_r6_wrong_input_variant_raises_before_ledger(r6_env: dict) -> None:
    _write_json(r6_env["r5"] / "manifest.json", {"variant": "r5_picture"})
    with pytest.raises(ValueError, match="expected 'r5_gmodel_bfdr', found 'r5_picture'"):
        _run_r6(r6_env)
    assert not r6_env["ledger"].exists(), "no reveal may be written before provenance passes"
    assert not r6_env["out"].exists()


def test_r6_missing_manifest_raises_before_ledger(r6_env: dict) -> None:
    with pytest.raises(ValueError, match="input provenance not available"):
        _run_r6(r6_env)
    assert not r6_env["ledger"].exists()
    assert not r6_env["out"].exists()


def test_r6_correct_provenance_passes_validation(r6_env: dict) -> None:
    _write_json(r6_env["r5"] / "manifest.json", {"variant": "r5_gmodel_bfdr"})
    # The R5 directory has no month files, so the first read after validation fails with this message.
    with pytest.raises(FileNotFoundError, match="R5 dataset missing"):
        _run_r6(r6_env)


def test_r6_other_variant_needs_no_input_manifest(r6_env: dict) -> None:
    with pytest.raises(FileNotFoundError, match="R5 dataset missing"):
        _run_r6(r6_env, variant="r6_response")
