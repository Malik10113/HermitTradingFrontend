"""Offline tests for the capture curve.

Hand-built frames and ``tmp_path`` parquet fixtures only: no real panel, no
``var/`` writes, no network, no wall clock.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import numpy as np
import polars as pl
import pytest

from backend import config
from backend.data.copy_trade import capture, model

WALLET_A = "0x" + "11" * 20
WALLET_B = model.COHORT_B_WALLETS[0]
BASE_TS = 1_746_057_600  # 2025-05-01T00:00:00Z


def _load_script():
    path = Path(config.ROOT) / "scripts" / "copy_trade_capture.py"
    spec = importlib.util.spec_from_file_location("htf_capture", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def script():
    return _load_script()


def _row(
    *,
    wallet: str = WALLET_A,
    role: str = "taker",
    cohort: str = "A",
    timestamp: int = BASE_TS,
    exec_price: float = 0.5,
    vwap_0s: float = 0.5,
    delayed: float = 0.55,
    marks: float = 0.6,
    league: str = "epl",
) -> dict[str, object]:
    row: dict[str, object] = {
        "wallet": wallet,
        "cohort": cohort,
        "role": role,
        "timestamp": timestamp,
        "exec_price": exec_price,
        "league": league,
        "vwap_0s": vwap_0s,
    }
    for delay in capture.DELAYS:
        row[f"vwap_{delay}s"] = vwap_0s if delay == 0 else delayed
    for horizon in capture.HORIZONS:
        row[f"mark_{horizon}s"] = marks
    return row


def _frame(rows: list[dict[str, object]]) -> pl.DataFrame:
    return pl.DataFrame(rows, infer_schema_length=None)


def _tile(rows: list[dict[str, object]], times: int) -> pl.DataFrame:
    """Repeat a small template so a cell clears the 200-signal minimum."""

    tiled = [
        {**row, "timestamp": int(row["timestamp"]) + second}
        for second in range(times)
        for row in rows
    ]
    return _frame(tiled)


def _pooled(
    table: pl.DataFrame,
    *,
    cohort: str = "A",
    role: str = "taker",
    delay: int,
    horizon: int,
) -> dict[str, object]:
    subset = table.filter(
        (pl.col("cohort") == cohort)
        & (pl.col("role") == role)
        & (pl.col("delay") == delay)
        & (pl.col("horizon") == horizon)
        & (pl.col("month") == capture.ALL)
        & (pl.col("league") == capture.ALL)
        & (pl.col("price_band") == capture.ALL)
    )
    assert subset.height == 1, subset
    return subset.row(0, named=True)


# ---------------------------------------------------------------------------
# Ratio cells
# ---------------------------------------------------------------------------


def test_ratio_is_exact_when_capture_is_half_of_raw():
    # Four distinct rows (the brief's hand-built case), tiled to clear the
    # frozen 200-signal minimum: raw = 10,000*(0.60-0.50)/0.50 = 2,000 bp and
    # capture = 10,000*(0.60-0.55)/0.50 = 1,000 bp at every non-zero delay.
    template = [
        _row(timestamp=BASE_TS + offset, league=league)
        for offset in range(4)
        for league in ("epl",)
    ]
    table = capture.ratio_table(_tile(template, 50))

    for delay in (5, 15):
        cell = _pooled(table, delay=delay, horizon=30)
        assert cell["n"] == 200
        assert cell["mean_raw_bp"] == pytest.approx(2_000.0)
        assert cell["mean_capture_bp"] == pytest.approx(1_000.0)
        assert cell["ratio"] == pytest.approx(0.5)

    # d = 0 enters at the same walk as raw, so the ratio is one by definition.
    anchor = _pooled(table, delay=0, horizon=30)
    assert anchor["ratio"] == pytest.approx(1.0)


def test_four_rows_alone_are_below_the_cell_minimum():
    template = [_row(timestamp=BASE_TS + offset) for offset in range(4)]
    cell = _pooled(capture.ratio_table(_frame(template)), delay=5, horizon=30)
    assert cell["n"] == 4
    assert cell["ratio"] is None
    assert cell["ci_lo"] is None and cell["ci_hi"] is None


def test_ratio_above_one_is_reported_not_clipped():
    # The delayed walk (0.45) is better than the zero-delay walk (0.50) while
    # the mark is 0.60: raw = 2,000 bp, capture = 3,000 bp, ratio = 1.5.
    template = [_row(delayed=0.45, timestamp=BASE_TS + offset) for offset in range(4)]
    table = capture.ratio_table(_tile(template, 50))
    cell = _pooled(table, delay=5, horizon=30)
    assert cell["ratio"] == pytest.approx(1.5)
    assert cell["ratio"] > 1.0


def test_cell_minimum_of_199_is_null():
    template = [_row(timestamp=BASE_TS + offset) for offset in range(199)]
    cell = _pooled(capture.ratio_table(_frame(template)), delay=5, horizon=30)
    assert cell["n"] == 199
    assert cell["ratio"] is None
    assert cell["mean_raw_bp"] is None
    assert cell["mean_capture_bp"] is None


@pytest.mark.parametrize("marks", [0.5, 0.45])
def test_non_positive_raw_mean_is_null(marks: float):
    template = [_row(marks=marks, timestamp=BASE_TS + offset) for offset in range(4)]
    table = capture.ratio_table(_tile(template, 50))
    cell = _pooled(table, delay=5, horizon=30)
    assert cell["n"] == 200
    assert cell["ratio"] is None
    assert cell["ci_lo"] is None


def test_only_horizons_above_the_delay_are_measured():
    template = [_row(timestamp=BASE_TS + offset) for offset in range(4)]
    table = capture.ratio_table(_tile(template, 50))
    assert table.height > 0
    assert table.filter(pl.col("horizon") <= pl.col("delay")).height == 0
    for delay in capture.DELAYS:
        measured = set(
            table.filter(pl.col("delay") == delay)["horizon"].to_list()
        )
        assert measured == {h for h in capture.HORIZONS if h > delay}


def test_rows_without_a_positive_vwap_are_unusable():
    good = [_row(timestamp=BASE_TS + offset) for offset in range(4)]
    broken = [
        _row(timestamp=BASE_TS + 10 + offset, delayed=0.0) for offset in range(4)
    ]
    table = capture.ratio_table(_tile(good + broken, 50))
    # 400 rows exist, but the zero delayed walk drops half of them per delay.
    cell = _pooled(table, delay=5, horizon=30)
    assert cell["n"] == 200


def test_price_band_comes_from_the_exec_price():
    template = [
        _row(timestamp=BASE_TS + offset, exec_price=price)
        for offset, price in enumerate((0.1, 0.5, 0.9))
    ]
    table = capture.ratio_table(_tile(template, 100))
    bands = set(
        table.filter(pl.col("delay") == 5)["price_band"].to_list()
    )
    assert {"<0.2", "0.2-0.8", ">0.8"} <= bands


def test_role_filter_excludes_maker_rows():
    template = [
        _row(role=role, timestamp=BASE_TS + offset)
        for role in ("maker", "taker")
        for offset in range(4)
    ]
    taker_only = capture.ratio_table(_tile(template, 50), role="taker")
    assert set(taker_only["role"].to_list()) == {"taker"}
    both = capture.ratio_table(_tile(template, 50))
    assert set(both["role"].to_list()) == {"maker", "taker"}


# ---------------------------------------------------------------------------
# Bootstrap
# ---------------------------------------------------------------------------


def test_bootstrap_interval_is_reproducible_with_a_seed():
    rng = np.random.default_rng(7)
    raw = rng.uniform(0.5, 2.0, 500)
    capture_values = raw * rng.uniform(0.2, 0.9, 500)
    first = capture.bootstrap_ratio_interval(capture_values, raw)
    second = capture.bootstrap_ratio_interval(capture_values, raw)
    assert first == second
    assert first[0] <= first[1]


def test_constant_ratio_has_a_zero_width_interval():
    rng = np.random.default_rng(11)
    raw = rng.uniform(0.25, 4.0, 1_000)
    capture_values = 0.37 * raw
    low, high = capture.bootstrap_ratio_interval(capture_values, raw)
    assert abs(low - 0.37) < 1e-9
    assert abs(high - 0.37) < 1e-9
    assert high - low < 1e-9


def test_bootstrap_rejects_too_few_pairs():
    with pytest.raises(ValueError):
        capture.bootstrap_ratio_interval([1.0] * 19, [1.0] * 19)


# ---------------------------------------------------------------------------
# Delay choice
# ---------------------------------------------------------------------------


def _choice_table(rows: list[tuple[int, float]]) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "cohort": ["A"] * len(rows),
            "role": ["taker"] * len(rows),
            "month": [capture.ALL] * len(rows),
            "league": [capture.ALL] * len(rows),
            "price_band": [capture.ALL] * len(rows),
            "delay": [delay for delay, _ in rows],
            "horizon": [30] * len(rows),
            "n": [1_000] * len(rows),
            "mean_raw_bp": [100.0] * len(rows),
            "mean_capture_bp": [50.0] * len(rows),
            "ratio": [0.5] * len(rows),
            "ci_lo": [bound for _, bound in rows],
            "ci_hi": [bound + 0.1 for _, bound in rows],
        }
    )


def test_choose_delay_takes_the_highest_lower_bound():
    table = _choice_table([(0, 0.4), (5, 0.62), (15, 0.7), (30, 0.2)])
    choice = capture.choose_delay(table, cohort="A")
    assert choice["chosen_delay_s"] == 15
    assert choice["usable"] is True


def test_choose_delay_breaks_ties_to_the_smaller_delay():
    table = _choice_table([(0, 0.4), (5, 0.7), (15, 0.7), (30, 0.2)])
    choice = capture.choose_delay(table, cohort="A")
    assert choice["chosen_delay_s"] == 5


def test_choose_delay_marks_a_bound_of_exactly_half_unusable():
    table = _choice_table([(0, 0.5), (5, 0.4)])
    choice = capture.choose_delay(table, cohort="A")
    assert choice["chosen_delay_s"] == 0
    assert choice["usable"] is False


def test_choose_delay_reads_only_pooled_rows():
    table = _choice_table([(0, 0.4), (5, 0.6)])
    # A segmented row with a higher bound must not win over the pooled cells.
    segmented = pl.concat(
        [
            table,
            table.filter(pl.col("delay") == 5).with_columns(
                pl.lit("<0.2").alias("price_band"),
                pl.lit(0.99).alias("ci_lo"),
                pl.lit(1.09).alias("ci_hi"),
            ),
        ]
    )
    choice = capture.choose_delay(segmented, cohort="A")
    assert choice["chosen_delay_s"] == 5
    assert choice["ci_lo"] == pytest.approx(0.6)


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


def _write_inputs(tmp_path: Path, rows: int = 210) -> tuple[Path, Path]:
    template = [_row(timestamp=BASE_TS + offset) for offset in range(rows)]
    makers = [
        _row(role="maker", timestamp=BASE_TS + offset) for offset in range(rows)
    ]
    panel_path = tmp_path / "panel.parquet"
    _frame(template + makers).write_parquet(panel_path)
    membership_path = tmp_path / "membership.json"
    membership_path.write_text(
        # Window [2025-04-08, 2025-06-01) covers the fixture's 2025-05-01 fills.
        json.dumps({"memberships": {"consistency_primary": {"2025-03": [WALLET_A]}}}),
        encoding="utf-8",
    )
    return panel_path, membership_path


def test_missing_panel_exits_2_with_one_stderr_line(tmp_path, capsys, script):
    code = script.main(
        [
            "--panel",
            str(tmp_path / "absent.parquet"),
            "--membership",
            str(tmp_path / "absent.json"),
            "--out",
            str(tmp_path / "out.json"),
            "--note",
            str(tmp_path / "note.md"),
        ]
    )
    captured = capsys.readouterr()
    assert code == 2
    assert captured.err.count("\n") == 1
    assert "missing panel input" in captured.err
    assert not (tmp_path / "out.json").exists()


def test_rerun_produces_identical_artifact_bytes(tmp_path, script):
    panel_path, membership_path = _write_inputs(tmp_path)
    out = tmp_path / "artifact.json"
    note = tmp_path / "note.md"
    args = [
        "--panel",
        str(panel_path),
        "--membership",
        str(membership_path),
        "--out",
        str(out),
        "--note",
        str(note),
    ]
    assert script.main(args) == 0
    first = out.read_bytes()
    first_note = note.read_bytes()
    assert script.main(args) == 0
    assert out.read_bytes() == first
    assert note.read_bytes() == first_note

    artifact = json.loads(first)
    assert artifact["schema"] == "copy_trade_capture_curve_v1"
    assert artifact["primary"]["cohort"] == "A"
    assert artifact["primary"]["role"] == "taker"
    assert artifact["preregistration"]["sha256"]
    assert artifact["panel"]["rows"] == 420
    assert artifact["cells"]


def test_artifact_marks_cohort_b_wallets_separately(tmp_path, script):
    panel_path, membership_path = _write_inputs(tmp_path)
    extra = [_row(wallet=WALLET_B, role="taker", cohort="B") for _ in range(210)]
    frame = pl.concat([pl.read_parquet(panel_path), _frame(extra)])
    frame.write_parquet(panel_path)

    out = tmp_path / "artifact.json"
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
                str(tmp_path / "note.md"),
            ]
        )
        == 0
    )
    artifact = json.loads(out.read_bytes())
    assert artifact["primary"]["cohort"] == "A"
    assert {cell["cohort"] for cell in artifact["cells"]} == {"A", "B"}


def test_choose_delay_labels_its_interval_as_in_sample_selected():
    table = _choice_table([(0, 0.4), (5, 0.45), (15, 0.6)])
    choice = capture.choose_delay(table, cohort="A")
    assert choice["ci_selection"] == capture.CI_SELECTION
    empty = capture.choose_delay(table.head(0), cohort="A")
    assert empty["ci_selection"] == capture.CI_SELECTION


DECISION_WALLET = "0x" + "aa" * 20
OTHER_VARIANT_WALLET = "0x" + "bb" * 20
# Decision month 2025-05 -> window [2025-06-08, 2025-10-01) UTC.
MAY_20 = 1_747_699_200  # 2025-05-20T00:00:00Z, before the window
JUN_20 = 1_750_377_600  # 2025-06-20T00:00:00Z, inside the window
OCT_02 = 1_759_363_200  # 2025-10-02T00:00:00Z, after the window


def test_runner_tags_cohort_a_only_inside_the_decision_window(
    tmp_path, script, monkeypatch
):
    rows = [_row(wallet=DECISION_WALLET, timestamp=JUN_20) for _ in range(210)]
    rows += [
        _row(wallet=DECISION_WALLET, timestamp=MAY_20),
        _row(wallet=DECISION_WALLET, timestamp=OCT_02),
        _row(wallet=OTHER_VARIANT_WALLET, timestamp=JUN_20),
    ]
    rows += [
        _row(wallet=DECISION_WALLET, role="maker", timestamp=JUN_20)
        for _ in range(210)
    ]
    panel_path = tmp_path / "panel.parquet"
    _frame(rows).write_parquet(panel_path)
    membership_path = tmp_path / "membership.json"
    membership_path.write_text(
        json.dumps(
            {
                "memberships": {
                    "consistency_primary": {"2025-05": [DECISION_WALLET]},
                    "consistency_secondary": {"2025-05": [OTHER_VARIANT_WALLET]},
                }
            }
        ),
        encoding="utf-8",
    )

    tagged_rows: list[pl.DataFrame] = []
    real_tag_cohorts = script.tag_cohorts

    def record(panel, cohort_a, cohort_b):
        tagged = real_tag_cohorts(panel, cohort_a, cohort_b)
        tagged_rows.append(tagged)
        return tagged

    monkeypatch.setattr(script, "tag_cohorts", record)
    script.build_artifact(
        panel_path=panel_path,
        membership_path=membership_path,
        preregistration_path=script.PREREGISTRATION,
    )

    cohort_a = tagged_rows[0].filter(pl.col("cohort") == "A")
    timestamps = cohort_a.get_column("timestamp").to_list()
    assert set(timestamps) == {JUN_20}
    assert MAY_20 not in timestamps and OCT_02 not in timestamps
    assert OTHER_VARIANT_WALLET not in cohort_a.get_column("wallet").to_list()


# ---------------------------------------------------------------------------
# Output pin for ratio_table / choose_delay (performance refactors must keep
# these bytes-for-bytes identical: values, dtypes, row order, column order).
# ---------------------------------------------------------------------------

PIN_WALLETS: tuple[tuple[str, str], ...] = (
    (WALLET_A, "A"),
    (WALLET_B, "B"),
    ("0x" + "cc" * 20, "A"),
    ("0x" + "dd" * 20, "B"),
    ("0x" + "ee" * 20, "B"),
)
PIN_LEAGUES: tuple[str, ...] = ("epl", "football", "sii")
PIN_ROWS: int = 1_500
PIN_TABLE_DIGEST: str = "2536793ba2015af81b41ca1f325a88a1e3fc5fcbbad520f3d6edfd41a19c1940"
PIN_MAKER_DIGEST: str = "048a4265c26c1596dd8a0d5ef69ac8266e873094e5a660ccfe42e672799dfe66"
PIN_CHOICE_DIGEST: str = "ec973dda09e9526fd1f2fc3b00ea390a2d2f308ea52119c650a7c512590d1e8c"


def _pin_panel() -> pl.DataFrame:
    """Seeded, deliberately awkward panel: ties, nulls, boundaries, empty groups."""

    rng = np.random.default_rng(20261211)
    rows: list[dict[str, object]] = []
    for index in range(PIN_ROWS):
        wallet, cohort = PIN_WALLETS[int(rng.integers(0, len(PIN_WALLETS)))]
        # Maker rows only for the last two wallets, so the maker table has
        # cohort/role groups that are empty for the taker table and vice versa.
        maker_wallets = (PIN_WALLETS[3][0], PIN_WALLETS[4][0])
        role = "maker" if wallet in maker_wallets and index % 2 else "taker"
        if rng.random() < 0.3:
            # Coarse timestamps: many rows share every sort key, with different values.
            timestamp = BASE_TS + 300 * int(rng.integers(-8, 24))
        else:
            timestamp = BASE_TS + int(rng.integers(-2 * 86_400, 2 * 86_400))
        league = PIN_LEAGUES[int(rng.integers(0, len(PIN_LEAGUES)))]
        if rng.random() < 0.04:
            exec_price = None
        else:
            exec_price = float(
                rng.choice(
                    [0.0, 0.05, 0.2, 0.5, 0.8, 0.85, 0.95, float(round(rng.random(), 4))]
                )
            )
        base = float(round(rng.uniform(0.05, 0.95), 4))
        if rng.random() < 0.05:
            base = 0.0
        row: dict[str, object] = {
            "wallet": wallet,
            "cohort": cohort,
            "role": role,
            "timestamp": timestamp,
            "exec_price": exec_price,
            "league": league,
            "vwap_0s": None if rng.random() < 0.03 else base,
        }
        for delay in capture.DELAYS:
            if delay == 0:
                continue
            draw = rng.random()
            if draw < 0.04:
                value: float | None = None
            elif draw < 0.07:
                value = 0.0
            else:
                value = float(round(base + rng.normal(0.0, 0.03), 4))
            row[f"vwap_{delay}s"] = value
        for horizon in capture.HORIZONS:
            draw = rng.random()
            if draw < 0.04:
                value = None
            elif draw < 0.06:
                value = -0.01
            else:
                value = float(round(base + rng.normal(0.01, 0.05), 4))
            row[f"mark_{horizon}s"] = value
        rows.append(row)
    # Exact duplicates of a few rows: ties in every column, identical values.
    rows.extend(dict(rows[k]) for k in (0, 7, 42, 99))
    return pl.DataFrame(rows, infer_schema_length=None)


def _pin_digest(payload: object) -> str:
    import hashlib

    if isinstance(payload, pl.DataFrame):
        text = str(payload.schema) + "\n" + payload.write_csv()
    else:
        text = repr(payload)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_ratio_table_outputs_are_pinned_before_optimising():
    panel = _pin_panel()
    table = capture.ratio_table(panel)
    maker = capture.ratio_table(panel, role="maker")

    assert table.columns == list(capture.CELL_SCHEMA)
    assert table.schema == pl.Schema(capture.CELL_SCHEMA)
    assert maker.schema == pl.Schema(capture.CELL_SCHEMA)
    assert _pin_digest(table) == PIN_TABLE_DIGEST
    assert _pin_digest(maker) == PIN_MAKER_DIGEST


def test_choose_delay_outputs_are_pinned_before_optimising():
    panel = _pin_panel()
    taker = capture.ratio_table(panel, role="taker")
    choices = {
        cohort: capture.choose_delay(taker, cohort=cohort) for cohort in ("A", "B")
    }
    assert _pin_digest(choices) == PIN_CHOICE_DIGEST
