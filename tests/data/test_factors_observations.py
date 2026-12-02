"""Stage seams, the observations cache and the builder's ``--timings``.

The observations frame is the expensive middle of the builder: it joins every
checkpoint's factors to the wallet's later trades.  Once the panel exists its
identity is ``sha256`` of the panel Parquet bytes, so a rebuild that only
changes execution parameters (a new target, a new ridge strength) can reuse the
frame instead of reconstructing it -- and a *different* panel must miss.

These tests drive the real builder and the real CLI entry point on the checked-in
synthetic ``wallet_factor_fixture``; the only substitution is a counting or
forbidding wrapper around ``_observation_rows``, which is the seam the cache
exists to skip.

Note on byte identity: DuckDB emits grouped rows in an unstable order and the
factor means are float sums over those rows, so a rebuild used to differ from
its predecessor in the last bits (and therefore in its panel hash, which would
have made the observations cache miss).  ``_point_in_time_stats`` now gives
every summary frame its canonical order, so the two full builds compared below
are byte-identical; the successful rebuild is what keeps the cache key stable.
"""

from __future__ import annotations

import hashlib
import json
import os
import runpy
import shutil
from datetime import datetime, timezone
from pathlib import Path

import polars as pl
import pytest
from polars.testing import assert_frame_equal

from backend import config
from backend.data.factors import build_factor_artifacts
from backend.data.factors import store as store_module
from tests.data.conftest import WALLET_FACTOR_BUILD_PARAMS

REPO_ROOT = Path(__file__).resolve().parents[2]


def _build(**overrides):
    params = dict(WALLET_FACTOR_BUILD_PARAMS)
    params.update(overrides)
    return build_factor_artifacts(**params)


def _count_extractions(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    calls: list[int] = []
    real = store_module.extract_wallet_events_to_parquet

    def counting(*args, **kwargs):
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(store_module, "extract_wallet_events_to_parquet", counting)
    return calls


def _sha(path: str | Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def test_an_events_only_stage_then_a_full_build_reproduces_the_artifacts(
    wallet_factor_fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    baseline = _build()
    base_panel = pl.read_parquet(baseline["panel_path"])
    panel_sha = _sha(baseline["panel_path"])
    fit_sha = _sha(baseline["model_fit_path"])
    Path(baseline["panel_path"]).unlink()
    Path(baseline["model_fit_path"]).unlink()
    calls = _count_extractions(monkeypatch)

    events = _build(stages=["events"])

    assert events["completed_stage"] == "events"
    assert [item["stage"] for item in events["stage_timings"]] == ["events"]
    assert events["panel_path"] is None
    assert events["model_fit_path"] is None
    assert events["observation_count"] is None
    assert not Path(config.TRADER_FACTOR_PANEL_PATH).exists()
    assert Path(events["events_path"]).exists()
    # The stage is a checkpoint, not a rebuild: the cache is reused.
    assert calls == []

    full = _build()

    assert full["completed_stage"] == "fit"
    assert calls == []
    assert full["data_version"] == baseline["data_version"]
    # The summary frames are canonically ordered inside ``_point_in_time_stats``
    # precisely so this holds: a rebuild is byte-identical, not just close.
    assert _sha(full["panel_path"]) == panel_sha
    assert _sha(full["model_fit_path"]) == fit_sha
    assert_frame_equal(pl.read_parquet(full["panel_path"]), base_panel)


def test_a_second_fit_reuses_the_cached_observations(
    wallet_factor_fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = _build()
    observations = pl.read_parquet(first["observations_path"])
    assert first["observations_cached"] is False
    assert first["observation_count"] == observations.height
    fit_bytes = Path(first["model_fit_path"]).read_bytes()
    coefficients = json.loads(fit_bytes)["coefficients"]
    assert coefficients

    def forbidden(*args, **kwargs):
        raise AssertionError(
            "an unchanged panel must reuse the cached observations frame"
        )

    monkeypatch.setattr(store_module, "_observation_rows", forbidden)

    second = _build()
    assert second["observations_cached"] is True
    assert second["panel_hash"] == first["panel_hash"]
    assert second["observation_count"] == observations.height
    assert_frame_equal(observations, pl.read_parquet(second["observations_path"]))
    # Same inputs, cached frame: the fit is reproduced byte for byte.
    assert Path(second["model_fit_path"]).read_bytes() == fit_bytes

    # A changed estimator still reads the cache; only the fit differs.
    refit = _build(l2_alpha=20.0)
    assert refit["observations_cached"] is True
    payload = json.loads(Path(refit["model_fit_path"]).read_text())
    assert payload["data_version"] == first["data_version"]
    assert [row["factor_id"] for row in payload["coefficients"]] == [
        row["factor_id"] for row in coefficients
    ]


def test_a_changed_panel_hash_misses_the_cache(
    wallet_factor_fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[int] = []
    real = store_module._observation_rows

    def counting(*args, **kwargs):
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(store_module, "_observation_rows", counting)

    # The cohort size is the cheapest honest way to move the panel's bytes: a
    # smaller cohort writes a different panel, which is a different key.
    first = _build(top_k=6)
    assert first["observations_cached"] is False

    second = _build(top_k=6)
    assert second["observations_cached"] is True
    assert second["panel_hash"] == first["panel_hash"]
    assert len(calls) == 1

    third = _build(top_k=5)
    assert third["panel_hash"] != first["panel_hash"]
    assert third["observations_cached"] is False
    assert len(calls) == 2
    assert Path(third["observations_path"]).exists()
    assert Path(third["observations_path"]) != Path(first["observations_path"])
    assert Path(first["observations_path"]).exists()


def test_the_cli_prints_one_wall_s_and_rss_mb_line_per_stage(
    wallet_factor_fixture, capsys
) -> None:
    module = runpy.run_path(str(REPO_ROOT / "scripts/build_trader_factors.py"))
    code = module["main"](
        [
            "--min-resolved-markets",
            "1",
            "--min-notional-usd",
            "0",
            "--timings",
        ]
    )
    assert code == 0
    output = capsys.readouterr().out
    stage_lines = [line for line in output.splitlines() if line.startswith("stage=")]
    assert [line.split()[0] for line in stage_lines] == [
        "stage=events",
        "stage=panel",
        "stage=observations",
        "stage=fit",
    ]
    for line in stage_lines:
        assert "wall_s=" in line
        assert "rss_mb=" in line


def test_the_cli_rejects_an_unknown_stage(wallet_factor_fixture, capsys) -> None:
    module = runpy.run_path(str(REPO_ROOT / "scripts/build_trader_factors.py"))
    with pytest.raises(SystemExit) as raised:
        module["main"](["--stages", "bogus"])
    assert raised.value.code != 0
    assert "unknown stage" in capsys.readouterr().err


def test_the_cli_rejects_an_inverted_sample_window(wallet_factor_fixture) -> None:
    module = runpy.run_path(str(REPO_ROOT / "scripts/build_trader_factors.py"))
    with pytest.raises(SystemExit) as raised:
        module["main"](
            [
                "--sample-from",
                "2025-03-09T00:00:00Z",
                "--sample-to",
                "2025-03-01T00:00:00Z",
            ]
        )
    assert raised.value.code != 0


def _write_plan(index: int, *, frame: pl.DataFrame, mtime_s: int) -> Path:
    """Write one plan and pin its mtime, so eviction order is deterministic."""
    panel_hash = f"{index:064x}"
    store_module._write_observations_cache(
        frame,
        panel_hash=panel_hash,
        data_version="dv-eviction",
        moments=[datetime(2026, 1, 1, tzinfo=timezone.utc)],
    )
    frame_path, meta_path = store_module._observations_cache_paths(panel_hash)
    stamp = mtime_s * 1_000_000_000
    os.utime(frame_path, ns=(stamp, stamp))
    os.utime(meta_path, ns=(stamp, stamp))
    return frame_path


def test_the_observations_cache_keeps_the_newest_eight_plans(
    wallet_factor_fixture,
) -> None:
    cache_dir = Path(config.VAR_DIR) / "cache" / "factors"
    shutil.rmtree(cache_dir, ignore_errors=True)
    frame = pl.DataFrame({"wallet": ["w"], "forward_return": [0.25]})

    for index in range(10):
        _write_plan(index, frame=frame, mtime_s=1_700_000_000 + index)

    frames = sorted(cache_dir.glob("observations-*.parquet"))
    assert len(frames) == store_module.MAX_OBSERVATIONS_PLANS == 8
    assert {path.stem.split("-", 1)[1] for path in frames} == {
        f"{index:064x}" for index in range(2, 10)
    }
    # The evicted plans lose both the frame and its descriptor.
    for index in (0, 1):
        frame_path, meta_path = store_module._observations_cache_paths(
            f"{index:064x}"
        )
        assert not frame_path.exists()
        assert not meta_path.exists()
    # The newest plan is still a valid hit.
    newest = pl.read_parquet(frames[-1])
    assert_frame_equal(newest, frame)


def test_a_failed_eviction_unlink_does_not_raise(
    wallet_factor_fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_dir = Path(config.VAR_DIR) / "cache" / "factors"
    shutil.rmtree(cache_dir, ignore_errors=True)
    frame = pl.DataFrame({"wallet": ["w"], "forward_return": [0.5]})
    real_unlink = Path.unlink

    def failing_unlink(self: Path, *args, **kwargs):
        name = self.name
        if name.startswith("observations-") and (
            name.endswith(".parquet") or name.endswith(".meta.json")
        ):
            raise OSError("cache directory is read-only")
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", failing_unlink)

    for index in range(10):
        _write_plan(index, frame=frame, mtime_s=1_700_000_000 + index)

    # Eviction is best-effort: the write path completes and the surplus stays.
    assert len(list(cache_dir.glob("observations-*.parquet"))) == 10
