"""Offline tests for wallet-level markout persistence (v2, 300 s).

Hand-built frames and ``tmp_path`` fixtures only: no real tape, no ``var/``
access, no network, no wall clock.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import random
import sys
from pathlib import Path

import numpy as np
import polars as pl
import pytest

from backend import config
from backend.data.copy_trade import wallet_skill

DAY = 86_400


def _load_script():
    path = Path(config.ROOT) / "scripts" / "copy_trade_wallet_skill.py"
    spec = importlib.util.spec_from_file_location("htf_wallet_skill", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def script():
    return _load_script()


def _fill(
    timestamp: int,
    markout: float | None,
    *,
    wallet: str = "0xabc",
    cost: float = 10.0,
    role: str = "taker",
) -> dict[str, object]:
    return {
        "wallet": wallet,
        "token_id": 1,
        "timestamp": timestamp,
        "role": role,
        "cost_usd": cost,
        "markout_bp_300s": markout,
        "league": "epl",
    }


def _panel(rows: list[dict[str, object]]) -> pl.DataFrame:
    return pl.DataFrame(rows, schema_overrides={"markout_bp_300s": pl.Float64})


def _with_min(monkeypatch, minimum: int) -> None:
    monkeypatch.setattr(wallet_skill, "MIN_PRIOR_FILLS", minimum)


# ---------------------------------------------------------------------------
# trailing_score
# ---------------------------------------------------------------------------


def test_hand_computed_two_fill(monkeypatch):
    _with_min(monkeypatch, 1)
    frame = _panel(
        [
            _fill(0, 100.0, cost=10.0),
            _fill(wallet_skill.HORIZON_S, 300.0, cost=30.0),
        ]
    )
    scored = wallet_skill.trailing_score(frame)
    rows = scored.sort("timestamp").to_dicts()
    assert rows[0]["trailing_score"] is None
    assert rows[0]["prior_fills"] == 0
    assert rows[1]["trailing_score"] == 100.0
    assert rows[1]["prior_fills"] == 1


def test_notional_weighting(monkeypatch):
    _with_min(monkeypatch, 2)
    frame = _panel(
        [
            _fill(0, 1_000.0, cost=10.0),
            _fill(10, -1_000.0, cost=30.0),
            _fill(10 + wallet_skill.HORIZON_S, 0.0, cost=1.0),
        ]
    )
    scored = wallet_skill.trailing_score(frame).sort("timestamp")
    # (10*1000 + 30*-1000) / 40 = -500
    assert scored["trailing_score"].to_list()[2] == pytest.approx(-500.0)
    assert scored["prior_fills"].to_list()[2] == 2


def test_clip_is_plus_minus_5000(monkeypatch):
    _with_min(monkeypatch, 2)
    frame = _panel(
        [
            _fill(0, 9_000.0, cost=1.0),
            _fill(10, -9_000.0, cost=3.0),
            _fill(10 + wallet_skill.HORIZON_S, 0.0),
        ]
    )
    scored = wallet_skill.trailing_score(frame).sort("timestamp")
    # (5000 + 3 * -5000) / 4 = -2500
    assert scored["trailing_score"].to_list()[2] == pytest.approx(-2_500.0)


def test_window_boundary_is_inclusive_at_30_days(monkeypatch):
    _with_min(monkeypatch, 1)
    now = 90 * DAY
    frame = _panel(
        [
            _fill(now - wallet_skill.LOOKBACK_S - 1, 900.0),  # too old
            _fill(now - wallet_skill.LOOKBACK_S, 200.0),  # exactly 30 days
            _fill(now, 0.0),
        ]
    )
    scored = wallet_skill.trailing_score(frame).sort("timestamp")
    rows = scored.to_dicts()
    assert rows[-1]["prior_fills"] == 1
    assert rows[-1]["trailing_score"] == pytest.approx(200.0)


def test_causality_later_fill_does_not_change_earlier_row(monkeypatch):
    _with_min(monkeypatch, 1)
    early = [
        _fill(0, 100.0),
        _fill(10, 200.0),
        _fill(wallet_skill.HORIZON_S + 10, 50.0),
    ]
    before = wallet_skill.trailing_score(_panel(early)).sort("timestamp")
    after = wallet_skill.trailing_score(
        _panel(early + [_fill(wallet_skill.HORIZON_S + 20, -5_000.0)])
    ).sort("timestamp")
    # The third row sees the two realised priors (mean 150) and must keep it.
    assert before["trailing_score"].to_list()[2] == pytest.approx(150.0)
    assert before["trailing_score"].to_list()[:3] == after[
        "trailing_score"
    ].to_list()[:3]


def test_same_timestamp_rows_do_not_see_each_other(monkeypatch):
    _with_min(monkeypatch, 1)
    frame = _panel(
        [_fill(5, 100.0), _fill(5, 200.0), _fill(5 + wallet_skill.HORIZON_S, 0.0)]
    )
    scored = wallet_skill.trailing_score(frame).sort(
        ["timestamp", "markout_bp_300s"]
    )
    by_mark = {row["markout_bp_300s"]: row for row in scored.to_dicts()}
    assert by_mark[100.0]["prior_fills"] == 0
    assert by_mark[200.0]["prior_fills"] == 0
    assert by_mark[0.0]["prior_fills"] == 2
    assert by_mark[0.0]["trailing_score"] == pytest.approx(150.0)


def test_min_prior_fills_and_null_markout_are_unscoreable(monkeypatch):
    _with_min(monkeypatch, 3)
    frame = _panel(
        [
            _fill(0, 100.0),
            _fill(1, 100.0),
            _fill(wallet_skill.HORIZON_S + 2, None),
            _fill(wallet_skill.HORIZON_S + 3, 100.0),
        ]
    )
    scored = wallet_skill.trailing_score(frame).sort("timestamp").to_dicts()
    # Row 3 has two non-null priors, below the minimum.
    assert scored[3]["trailing_score"] is None
    assert scored[3]["prior_fills"] == 2
    # The null-markout row is unscoreable even though it has two priors.
    assert scored[2]["trailing_score"] is None
    assert scored[2]["prior_fills"] == 2


def test_wallets_are_scored_independently(monkeypatch):
    _with_min(monkeypatch, 1)
    frame = _panel(
        [
            _fill(0, 100.0, wallet="0xa"),
            _fill(0, -100.0, wallet="0xb"),
            _fill(wallet_skill.HORIZON_S, 0.0, wallet="0xa"),
            _fill(wallet_skill.HORIZON_S, 0.0, wallet="0xb"),
        ]
    )
    scored = wallet_skill.trailing_score(frame)
    later = (
        scored.filter(pl.col("timestamp") == wallet_skill.HORIZON_S)
        .sort("wallet")
        .to_dicts()
    )
    assert later[0]["trailing_score"] == pytest.approx(100.0)
    assert later[1]["trailing_score"] == pytest.approx(-100.0)


def test_unrealised_markout_is_excluded(monkeypatch):
    _with_min(monkeypatch, 1)
    now = 90 * DAY
    frame = _panel(
        [
            # Realises at now + 1: must not be visible at now.
            _fill(now - wallet_skill.HORIZON_S + 1, 900.0),
            # Realises exactly at now: counts.
            _fill(now - wallet_skill.HORIZON_S, 200.0),
            _fill(now, 0.0),
        ]
    )
    scored = wallet_skill.trailing_score(frame).filter(pl.col("timestamp") == now)
    row = scored.to_dicts()[0]
    assert row["prior_fills"] == 1
    assert row["trailing_score"] == 200.0


def test_fill_inside_horizon_cannot_change_score(monkeypatch):
    _with_min(monkeypatch, 1)
    now = 90 * DAY

    def row_at_now(rows: list[dict[str, object]]) -> dict:
        scored = wallet_skill.trailing_score(_panel(rows))
        return scored.filter(pl.col("timestamp") == now).to_dicts()[0]

    realised = [_fill(now - wallet_skill.HORIZON_S, 200.0), _fill(now, 0.0)]
    before = row_at_now(realised)
    after = row_at_now(
        realised
        + [
            _fill(now - 1, -5_000.0),
            _fill(now - wallet_skill.HORIZON_S + 1, -5_000.0),
        ]
    )
    assert before["prior_fills"] == after["prior_fills"] == 1
    assert before["trailing_score"] == after["trailing_score"] == 200.0


def test_empty_frame_keeps_columns():
    empty = pl.DataFrame(
        schema={
            "wallet": pl.String,
            "timestamp": pl.Int64,
            "cost_usd": pl.Float64,
            "markout_bp_300s": pl.Float64,
        }
    )
    scored = wallet_skill.trailing_score(empty)
    assert scored.height == 0
    assert {"trailing_score", "prior_fills"} <= set(scored.columns)


def test_v2_requires_the_300s_markout_column():
    frame = pl.DataFrame(
        {
            "wallet": ["0xa"],
            "timestamp": [0],
            "cost_usd": [1.0],
            "markout_bp_30s": [10.0],
        }
    )
    with pytest.raises(ValueError, match="markout_bp_300s"):
        wallet_skill.trailing_score(frame)


# ---------------------------------------------------------------------------
# decile_table
# ---------------------------------------------------------------------------


def _scored(rows: list[tuple[float, float, str, int]]) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "wallet": [row[2] for row in rows],
            "timestamp": [row[3] for row in rows],
            "trailing_score": [row[0] for row in rows],
            "markout_bp_300s": [row[1] for row in rows],
        }
    )


def test_deciles_have_equal_counts_and_are_ordered():
    rows = [(float(index), float(index), "0xa", index) for index in range(100)]
    table = wallet_skill.decile_table(_scored(rows))
    assert [cell["decile"] for cell in table] == list(range(1, 11))
    assert [cell["n"] for cell in table] == [10] * 10
    assert [cell["median_markout_bp"] for cell in table] == [
        float(index * 10 + 4.5) for index in range(10)
    ]


def test_tie_breaking_is_deterministic_and_order_independent():
    rows = [(1.0, 1.0, f"0x{index:02d}", index) for index in range(40)]
    forward = wallet_skill.decile_table(_scored(rows))
    shuffled = wallet_skill.decile_table(_scored(list(reversed(rows))))
    assert forward == shuffled
    # Wallet then timestamp order, so 0x00..0x03 land in decile 1.
    assert forward[0]["n"] == 4
    assert forward[0]["score_lo"] == forward[0]["score_hi"] == 1.0


def test_null_scores_are_dropped():
    frame = _scored([(1.0, 1.0, "0xa", 0)] * 10)
    frame = pl.concat(
        [
            frame,
            pl.DataFrame(
                {
                    "wallet": ["0xb"],
                    "timestamp": [0],
                    "trailing_score": pl.Series([None], dtype=pl.Float64),
                    "markout_bp_300s": [5.0],
                }
            ),
        ]
    )
    table = wallet_skill.decile_table(frame, bins=5)
    assert sum(cell["n"] for cell in table) == 10


def test_median_survives_skew_but_winsorised_mean_does_not():
    # 99 zeroes and one 1,000,000 bp fill in the same decile.
    rows = [(1.0, 0.0, f"0x{index:03d}", index) for index in range(99)]
    rows.append((1.0, 1_000_000.0, "0x999", 99))
    table = wallet_skill.decile_table(_scored(rows), bins=1)
    cell = table[0]
    assert cell["median_markout_bp"] == 0.0
    assert cell["winsorised_mean_markout_bp"] < 50_000.0
    assert cell["hit_rate"] == pytest.approx(0.01)
    # The single non-zero fill is a mover and it is positive.
    assert cell["hit_rate_movers"] == pytest.approx(1.0)


def test_winsorised_mean_can_flip_sign_against_the_median():
    # 51 * +1, 48 * 0 and one -1,000,000: the median is +1 but the
    # winsorised mean is negative, so the headline and the reference disagree.
    rows = [(1.0, 0.0, f"0x{index:03d}", index) for index in range(48)]
    rows += [(1.0, 1.0, f"0x1{index:03d}", 100 + index) for index in range(51)]
    rows.append((1.0, -1_000_000.0, "0x999", 999))
    table = wallet_skill.decile_table(_scored(rows), bins=1)
    cell = table[0]
    assert cell["median_markout_bp"] == pytest.approx(1.0)
    assert cell["winsorised_mean_markout_bp"] < 0.0


def test_hit_rate_counts_strictly_positive():
    rows = [(-1.0, -5.0, "0xa", 0), (0.0, 0.0, "0xa", 1), (1.0, 7.0, "0xa", 2)]
    table = wallet_skill.decile_table(_scored(rows), bins=1)
    assert table[0]["hit_rate"] == pytest.approx(1 / 3)
    assert table[0]["hit_rate_movers"] == pytest.approx(1 / 2)


def test_hit_rate_movers_ignores_zeros():
    # Two positive movers, one negative mover, three zeros: the share of
    # non-zero markouts that are positive is 2/3, not 2/6.
    rows = [
        (-3.0, -5.0, "0xa", 0),
        (-2.0, 7.0, "0xa", 1),
        (-1.0, 3.0, "0xa", 2),
        (0.0, 0.0, "0xa", 3),
        (1.0, 0.0, "0xa", 4),
        (2.0, 0.0, "0xa", 5),
    ]
    cell = wallet_skill.decile_table(_scored(rows), bins=1)[0]
    assert cell["hit_rate"] == pytest.approx(2 / 6)
    assert cell["hit_rate_movers"] == pytest.approx(2 / 3)


def test_hit_rate_movers_is_null_when_every_markout_is_zero():
    rows = [(float(index), 0.0, "0xa", index) for index in range(10)]
    cell = wallet_skill.decile_table(_scored(rows), bins=1)[0]
    assert cell["hit_rate_movers"] is None


# ---------------------------------------------------------------------------
# verdict
# ---------------------------------------------------------------------------


def _summary(**overrides) -> dict:
    summary = {
        "zero_share": 0.41,
        "spearman": 0.9,
        "top_minus_bottom": {
            "winsorised_mean_bp": 12.0,
            "median_bp": 3.0,
            "ci": [4.0, 20.0],
        },
        "hit_rate_movers": [
            0.30,
            0.32,
            0.35,
            0.38,
            0.40,
            0.43,
            0.46,
            0.49,
            0.52,
            0.55,
        ],
    }
    summary.update(overrides)
    return summary


def test_verdict_persistent():
    assert wallet_skill.verdict(_summary()) == "persistent"


def test_verdict_allows_equal_hit_rates_but_not_a_drop():
    flat = [0.4] * 10
    assert wallet_skill.verdict(_summary(hit_rate_movers=flat)) == "persistent"
    dropped = [0.4] * 9 + [0.39]
    assert wallet_skill.verdict(_summary(hit_rate_movers=dropped)) == "not_persistent"


def test_verdict_flat_is_not_persistent():
    summary = _summary(
        spearman=0.1,
        top_minus_bottom={
            "winsorised_mean_bp": 0.5,
            "median_bp": 0.5,
            "ci": [-2.0, 3.0],
        },
    )
    assert wallet_skill.verdict(summary) == "not_persistent"


def test_verdict_interval_including_zero_fails():
    summary = _summary(
        top_minus_bottom={
            "winsorised_mean_bp": 3.0,
            "median_bp": 3.0,
            "ci": [-0.5, 6.0],
        }
    )
    assert wallet_skill.verdict(summary) == "not_persistent"


def test_verdict_missing_interval_fails():
    assert (
        wallet_skill.verdict(
            _summary(
                top_minus_bottom={
                    "winsorised_mean_bp": 5.0,
                    "median_bp": 5.0,
                    "ci": None,
                }
            )
        )
        == "not_persistent"
    )


def test_verdict_missing_mover_hit_rate_fails():
    summary = _summary()
    del summary["hit_rate_movers"]
    assert wallet_skill.verdict(summary) == "not_persistent"


def test_verdict_metric_unusable_above_sixty_percent_zeros():
    summary = _summary(zero_share=0.65)
    assert wallet_skill.verdict(summary) == "metric_unusable"


def test_verdict_sixty_percent_zeros_is_still_usable():
    assert wallet_skill.verdict(_summary(zero_share=0.60)) == "persistent"


def test_bootstrap_interval_detects_separated_sides():
    bottom = [float((index * 37) % 101) for index in range(400)]
    top = [100.0 + float((index * 53) % 101) for index in range(400)]
    low, high = wallet_skill.top_minus_bottom_interval(bottom, top)
    assert low > 0.0
    assert high > low


def test_bootstrap_interval_is_seed_deterministic():
    bottom = [float(index % 7) for index in range(300)]
    top = [10.0 + float(index % 7) for index in range(300)]
    first = wallet_skill.top_minus_bottom_interval(bottom, top)
    second = wallet_skill.top_minus_bottom_interval(bottom, top)
    assert first == second


# ---------------------------------------------------------------------------
# runner
# ---------------------------------------------------------------------------


def _write_fixture(tmp_path: Path, *, months: int = 2) -> tuple[Path, Path]:
    rows: list[dict[str, object]] = []
    wallet = "0x" + "11" * 20
    for month in range(months):
        base = 1_700_000_000 + month * 30 * DAY
        for index in range(40):
            rows.append(
                _fill(
                    base + index * 60,
                    float(100 + index),
                    wallet=wallet,
                    cost=10.0 + index,
                )
            )
    panel = _panel(rows)
    panel_path = tmp_path / "panel.parquet"
    panel.write_parquet(panel_path)
    membership_path = tmp_path / "membership.json"
    membership_path.write_text(
        json.dumps(
            {
                "memberships": {
                    # Windows [2023-10-08, 2023-12-01) and [2023-11-08,
                    # 2024-01-01) cover the fixture's fills in both months.
                    "consistency_primary": {
                        "2023-09": [wallet],
                        "2023-10": [wallet],
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    return panel_path, membership_path


def test_runner_writes_deterministic_artifact(script, tmp_path):
    panel_path, membership_path = _write_fixture(tmp_path)
    out_a = tmp_path / "a.json"
    out_b = tmp_path / "b.json"
    note = tmp_path / "note.md"
    argv = [
        "--panel",
        str(panel_path),
        "--membership",
        str(membership_path),
        "--note",
        str(note),
    ]
    assert script.main(argv + ["--out", str(out_a)]) == 0
    assert script.main(argv + ["--out", str(out_b)]) == 0
    assert out_a.read_bytes() == out_b.read_bytes()
    artifact = json.loads(out_a.read_text(encoding="utf-8"))
    assert artifact["schema"] == "copy_trade_wallet_skill_v2"
    assert artifact["registration"] == "v2"
    assert set(artifact) >= {
        "schema",
        "registration",
        "preregistration",
        "panel",
        "universe",
        "zero_share",
        "deciles",
        "monthly",
        "spearman",
        "hit_rate_movers",
        "top_minus_bottom",
        "verdict",
        "limitations",
    }
    assert artifact["universe"]["scoreable_fills"] > 0
    assert artifact["zero_share"] == 0.0
    assert artifact["verdict"] in {"persistent", "not_persistent"}
    assert set(artifact["deciles"][0]) >= {
        "winsorised_mean_markout_bp",
        "median_markout_bp",
        "hit_rate_movers",
    }
    assert set(artifact["top_minus_bottom"]) >= {
        "winsorised_mean_bp",
        "median_bp",
        "ci",
    }
    text = note.read_text(encoding="utf-8")
    assert artifact["verdict"] in text
    assert "| 1 |" in text
    assert "winsorised mean" in text


def test_runner_zero_inflated_is_metric_unusable(script, tmp_path):
    wallet = "0x" + "22" * 20
    rows = [
        _fill(1_700_000_000 + index * 60, 0.0, wallet=wallet)
        for index in range(60)
    ]
    panel_path = tmp_path / "panel.parquet"
    _panel(rows).write_parquet(panel_path)
    membership_path = tmp_path / "membership.json"
    membership_path.write_text(
        json.dumps({"memberships": {"consistency_primary": {"2023-09": [wallet]}}}),
        encoding="utf-8",
    )
    out = tmp_path / "out.json"
    note = tmp_path / "note.md"
    assert (
        script.main(
            [
                "--panel",
                str(panel_path),
                "--membership",
                str(membership_path),
                "--out",
                str(out),
                "--note",
                str(note),
            ]
        )
        == 0
    )
    artifact = json.loads(out.read_text(encoding="utf-8"))
    assert artifact["zero_share"] == 1.0
    assert artifact["verdict"] == "metric_unusable"
    assert "metric_unusable" in note.read_text(encoding="utf-8")


def test_runner_missing_panel_exits_two(script, tmp_path, capsys):
    _, membership_path = _write_fixture(tmp_path)
    code = script.main(
        [
            "--panel",
            str(tmp_path / "missing.parquet"),
            "--membership",
            str(membership_path),
            "--out",
            str(tmp_path / "out.json"),
        ]
    )
    assert code == 2
    captured = capsys.readouterr()
    assert len(captured.err.strip().splitlines()) == 1
    assert "missing panel input" in captured.err


def test_runner_missing_membership_exits_two(script, tmp_path):
    panel_path, _ = _write_fixture(tmp_path)
    assert (
        script.main(
            [
                "--panel",
                str(panel_path),
                "--membership",
                str(tmp_path / "absent.json"),
                "--out",
                str(tmp_path / "out.json"),
            ]
        )
        == 2
    )


def test_build_universe_filters_role_and_missing_markout():
    frame = _panel(
        [
            _fill(0, 100.0, wallet="0xaa"),
            _fill(1, 100.0, wallet="0xaa", role="maker"),
            _fill(2, None, wallet="0xaa"),
            _fill(3, 100.0, wallet="0xbb"),
        ]
    )
    universe = _load_script().build_universe(frame, {"0xaa"})
    assert universe.height == 1
    assert universe["wallet"].to_list() == ["0xaa"]


def test_build_artifact_scores_full_history_and_evaluates_cohort_only(
    monkeypatch, script, tmp_path
):
    from backend.data.copy_trade import model

    _with_min(monkeypatch, 2)
    wallet = "0x" + "22" * 20
    start, _end = model.decision_windows(["2023-09"])["2023-09"]
    pre_window = [
        _fill(start - 2 * DAY, 100.0, wallet=wallet),
        _fill(start - DAY, 100.0, wallet=wallet),
    ]
    in_window = _fill(start + 60, 200.0, wallet=wallet)
    panel_path = tmp_path / "panel.parquet"
    _panel(pre_window + [in_window]).write_parquet(panel_path)
    membership_path = tmp_path / "membership.json"
    membership_path.write_text(
        json.dumps(
            {"memberships": {"consistency_primary": {"2023-09": [wallet]}}}
        ),
        encoding="utf-8",
    )
    preregistration_path = tmp_path / "prereg.md"
    preregistration_path.write_text("frozen\n", encoding="utf-8")

    captured: list[pl.DataFrame] = []
    original = wallet_skill.trailing_score

    def spy(fills):
        result = original(fills)
        captured.append(result)
        return result

    monkeypatch.setattr(wallet_skill, "trailing_score", spy)
    artifact = script.build_artifact(
        panel_path=panel_path,
        membership_path=membership_path,
        preregistration_path=preregistration_path,
    )

    # Every candidate fill, pre-window included, is in the history frame.
    scored = captured[0].sort("timestamp").to_dicts()
    assert [row["timestamp"] for row in scored] == [
        start - 2 * DAY,
        start - DAY,
        start + 60,
    ]
    # In-window fill uses both earlier fills: (10*100 + 10*100) / 20 = 100.
    assert scored[2]["trailing_score"] == 100.0
    assert scored[2]["prior_fills"] == 2
    # Only the Cohort A (in-window) fill is evaluated.
    assert artifact["universe"]["fills"] == 1
    assert artifact["universe"]["scoreable_fills"] == 1
    assert artifact["universe"]["wallets"] == 1


# ---------------------------------------------------------------------------
# performance pins: outputs must stay bit-identical while the code is optimised
# ---------------------------------------------------------------------------

PIN_SEED: int = 20261211
PIN_TRAILING_DIGEST: str = "f88cb0fd2f98c743e93c79f317e701db6f40246eca935ba56ae80581ccba0fbd"
PIN_INDEX_DIGEST: str = "23f67f5927a0ed34b874349f44d8a72b2d7f63c6e0fafeb8e39ef85a025319ce"
PIN_INTERVAL: tuple[float, float] = (8.062327426666668, 24.643438745128204)
PIN_SMALL_INTERVAL: tuple[float, float] = (-2736.3796666666667, -1629.692)


def _pin_fixture() -> pl.DataFrame:
    """Seeded, shuffled, multi-wallet panel with ties, nulls and empty groups.

    Wallet ``0x08`` has only null markouts (an empty scoring group), wallet
    ``0x09`` has a single fill, wallet ``0x07`` is dense with zero-cost fills,
    and wallet ``0x06`` reuses six timestamps so many rows tie on
    ``(wallet, timestamp)``.  Rows are shuffled, so the input is unsorted.
    """

    rng = random.Random(PIN_SEED)
    markouts = [
        0.0,
        0.0,
        0.0,
        1.0,
        -1.0,
        2.5,
        -7.25,
        300.0,
        -4_999.5,
        5_000.0,
        9_000.0,
        -12_000.0,
        None,
        None,
    ]
    costs = [0.0, 1.0, 2.5, 10.0, 10.0, 1_000.0]
    boundary = [
        0,
        wallet_skill.HORIZON_S,
        wallet_skill.LOOKBACK_S,
        wallet_skill.LOOKBACK_S + wallet_skill.HORIZON_S,
        wallet_skill.LOOKBACK_S + wallet_skill.HORIZON_S + 1,
        wallet_skill.LOOKBACK_S + 1,
    ]
    rows: list[dict[str, object]] = []
    for position, wallet in enumerate(
        ["0x01", "0x02", "0x03", "0x04", "0x05", "0x06", "0x07", "0x08", "0x09"]
    ):
        if wallet == "0x09":
            count = 1
        elif wallet == "0x08":
            count = 25
        else:
            count = 40 + 3 * position
        for index in range(count):
            if wallet == "0x02":
                ts = boundary[index % len(boundary)] + 10 * (index // len(boundary))
            elif wallet == "0x06":
                ts = 1_700_000_000 + 300 * rng.randrange(6)
            elif wallet == "0x07":
                ts = 1_700_000_000 + rng.randrange(0, 2 * DAY)
            else:
                ts = 1_700_000_000 + rng.randrange(0, 120 * DAY, 60)
            mark = None if wallet == "0x08" else rng.choice(markouts)
            cost = 0.0 if wallet == "0x07" and index % 4 == 0 else rng.choice(costs)
            rows.append(_fill(ts, mark, wallet=wallet, cost=cost))
    rng.shuffle(rows)
    return _panel(rows)


def _digest_frame(frame: pl.DataFrame) -> str:
    """Exact digest of column names, dtypes, row order and every value."""

    payload = {
        "schema": [[name, str(dtype)] for name, dtype in frame.schema.items()],
        "values": {name: frame[name].to_list() for name in frame.columns},
    }
    text = json.dumps(payload, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _reference_trailing(frame: pl.DataFrame) -> list[tuple[float | None, int]]:
    """Plain-Python O(N^2) restatement of the trailing-score contract."""

    rows = frame.to_dicts()
    expected: list[tuple[float | None, int]] = []
    for row in rows:
        priors = [
            other
            for other in rows
            if other["wallet"] == row["wallet"]
            and other["markout_bp_300s"] is not None
            and row["timestamp"] - wallet_skill.LOOKBACK_S
            <= other["timestamp"]
            <= row["timestamp"] - wallet_skill.HORIZON_S
        ]
        count = len(priors)
        if row["markout_bp_300s"] is None or count < wallet_skill.MIN_PRIOR_FILLS:
            expected.append((None, count))
            continue
        total_w = sum(float(other["cost_usd"] or 0.0) for other in priors)
        total_wm = sum(
            float(other["cost_usd"] or 0.0)
            * float(np.clip(other["markout_bp_300s"], -wallet_skill.CLIP_BP, wallet_skill.CLIP_BP))
            for other in priors
        )
        if total_w <= 0.0:
            expected.append((None, count))
        else:
            expected.append((total_wm / total_w, count))
    return expected


def test_pin_trailing_score_outputs_are_bit_identical():
    scored = wallet_skill.trailing_score(_pin_fixture())
    assert scored.height == 369
    assert scored.columns[-2:] == ["trailing_score", "prior_fills"]
    assert _digest_frame(scored) == PIN_TRAILING_DIGEST


def test_pin_trailing_score_matches_plain_python_reference():
    scored = wallet_skill.trailing_score(_pin_fixture())
    expected = _reference_trailing(scored)
    actual = list(zip(scored["trailing_score"].to_list(), scored["prior_fills"].to_list()))
    assert [count for _, count in actual] == [count for _, count in expected]
    for (score, _), (want, _) in zip(actual, expected):
        if want is None:
            assert score is None
        else:
            assert score == pytest.approx(want, rel=1e-9, abs=1e-9)
    assert any(score is None for score, _ in actual)
    assert any(score is not None for score, _ in actual)


def test_pin_stationary_indices_consume_rng_in_order():
    rng = np.random.default_rng(7)
    chunks = []
    for n, block in [(1, 1), (5, 20), (20, 20), (57, 20), (400, 20), (400, 1), (1000, 7)]:
        chunks.append(wallet_skill._stationary_indices(rng, n, block))
    digest = hashlib.sha256()
    for chunk in chunks:
        assert chunk.dtype == np.int64
        digest.update(chunk.tobytes())
    digest.update(str(int(rng.integers(0, 10**9))).encode("ascii"))
    assert digest.hexdigest() == PIN_INDEX_DIGEST


def test_pin_bootstrap_interval_is_bit_identical():
    rng = random.Random(PIN_SEED)
    bottom = [round(rng.gauss(0.0, 40.0), 3) for _ in range(150)]
    top = [round(rng.gauss(8.0, 35.0), 3) for _ in range(130)]
    bottom[::17] = [0.0] * len(bottom[::17])
    assert wallet_skill.top_minus_bottom_interval(bottom, top) == PIN_INTERVAL


def test_pin_bootstrap_interval_small_resample_count_and_block_one():
    rng = random.Random(PIN_SEED + 1)
    bottom = [rng.choice([0.0, 0.0, 1.0, -3.0, 4_000.0]) for _ in range(90)]
    top = [rng.choice([0.0, 2.0, 5.0, -6_000.0]) for _ in range(75)]
    interval = wallet_skill.top_minus_bottom_interval(
        bottom, top, block=1, resamples=60, seed=99, level=0.9
    )
    assert interval == PIN_SMALL_INTERVAL
