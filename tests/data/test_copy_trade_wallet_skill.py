"""Offline tests for wallet-level markout persistence.

Hand-built frames and ``tmp_path`` fixtures only: no real tape, no ``var/``
access, no network, no wall clock.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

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
        "markout_bp_30s": markout,
        "league": "epl",
    }


def _panel(rows: list[dict[str, object]]) -> pl.DataFrame:
    return pl.DataFrame(rows, schema_overrides={"markout_bp_30s": pl.Float64})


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
            _fill(100, 300.0, cost=30.0),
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
            _fill(20, 0.0, cost=1.0),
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
            _fill(20, 0.0),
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
    early = [_fill(0, 100.0), _fill(10, 200.0)]
    before = wallet_skill.trailing_score(_panel(early)).sort("timestamp")
    after = wallet_skill.trailing_score(
        _panel(early + [_fill(20, -5_000.0)])
    ).sort("timestamp")
    assert before["trailing_score"].to_list()[:2] == after[
        "trailing_score"
    ].to_list()[:2]


def test_same_timestamp_rows_do_not_see_each_other(monkeypatch):
    _with_min(monkeypatch, 1)
    frame = _panel([_fill(5, 100.0), _fill(5, 200.0), _fill(6, 0.0)])
    scored = wallet_skill.trailing_score(frame).sort(["timestamp", "markout_bp_30s"])
    by_mark = {row["markout_bp_30s"]: row for row in scored.to_dicts()}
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
            _fill(2, None),
            _fill(3, 100.0),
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
            _fill(10, 0.0, wallet="0xa"),
            _fill(10, 0.0, wallet="0xb"),
        ]
    )
    scored = wallet_skill.trailing_score(frame)
    later = scored.filter(pl.col("timestamp") == 10).sort("wallet").to_dicts()
    assert later[0]["trailing_score"] == pytest.approx(100.0)
    assert later[1]["trailing_score"] == pytest.approx(-100.0)


def test_empty_frame_keeps_columns():
    empty = pl.DataFrame(
        schema={
            "wallet": pl.String,
            "timestamp": pl.Int64,
            "cost_usd": pl.Float64,
            "markout_bp_30s": pl.Float64,
        }
    )
    scored = wallet_skill.trailing_score(empty)
    assert scored.height == 0
    assert {"trailing_score", "prior_fills"} <= set(scored.columns)


# ---------------------------------------------------------------------------
# decile_table
# ---------------------------------------------------------------------------


def _scored(rows: list[tuple[float, float, str, int]]) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "wallet": [row[2] for row in rows],
            "timestamp": [row[3] for row in rows],
            "trailing_score": [row[0] for row in rows],
            "markout_bp_30s": [row[1] for row in rows],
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
                    "markout_bp_30s": [5.0],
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


def test_hit_rate_counts_strictly_positive():
    rows = [(-1.0, -5.0, "0xa", 0), (0.0, 0.0, "0xa", 1), (1.0, 7.0, "0xa", 2)]
    table = wallet_skill.decile_table(_scored(rows), bins=1)
    assert table[0]["hit_rate"] == pytest.approx(1 / 3)


# ---------------------------------------------------------------------------
# verdict
# ---------------------------------------------------------------------------


def test_verdict_persistent():
    summary = {
        "spearman": 0.9,
        "top_minus_bottom": {"median_bp": 12.0, "ci": [4.0, 20.0]},
    }
    assert wallet_skill.verdict(summary) == "persistent"


def test_verdict_flat_is_not_persistent():
    summary = {
        "spearman": 0.1,
        "top_minus_bottom": {"median_bp": 0.5, "ci": [-2.0, 3.0]},
    }
    assert wallet_skill.verdict(summary) == "not_persistent"


def test_verdict_interval_including_zero_fails():
    summary = {
        "spearman": 0.95,
        "top_minus_bottom": {"median_bp": 3.0, "ci": [-0.5, 6.0]},
    }
    assert wallet_skill.verdict(summary) == "not_persistent"


def test_verdict_missing_interval_fails():
    assert (
        wallet_skill.verdict(
            {"spearman": 0.9, "top_minus_bottom": {"median_bp": 5.0, "ci": None}}
        )
        == "not_persistent"
    )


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
                    "consistency_primary": {"2025-01": [wallet]},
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
    assert artifact["schema"] == "copy_trade_wallet_skill_v1"
    assert set(artifact) >= {
        "schema",
        "preregistration",
        "panel",
        "universe",
        "deciles",
        "monthly",
        "spearman",
        "top_minus_bottom",
        "verdict",
        "limitations",
    }
    assert artifact["universe"]["scoreable_fills"] > 0
    assert artifact["verdict"] in {"persistent", "not_persistent"}
    text = note.read_text(encoding="utf-8")
    assert artifact["verdict"] in text
    assert "| 1 |" in text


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
