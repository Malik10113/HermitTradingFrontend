"""Offline tests for the capture curve.

Hand-built frames and ``tmp_path`` parquet fixtures only: no real panel, no
``var/`` writes, no network, no wall clock.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
import polars as pl
import pytest

from backend.data.copy_trade import capture, model
from tests.data._helpers import load_script as _load_script

WALLET_A = "0x" + "11" * 20
WALLET_B = model.COHORT_B_WALLETS[0]
BASE_TS = 1_746_057_600  # 2025-05-01T00:00:00Z


@pytest.fixture(scope="module")
def script():
    return _load_script("copy_trade_capture")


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


# ---------------------------------------------------------------------------
# Capture v2: split-sample delay choice (registration V2, 2026-12-11)
# ---------------------------------------------------------------------------

MAY_01 = BASE_TS  # 2025-05-01T00:00:00Z, an odd calendar month
JUN_01 = BASE_TS + 31 * 86_400  # 2025-06-01T00:00:00Z, an even calendar month
JUL_01 = JUN_01 + 30 * 86_400  # 2025-07-01T00:00:00Z
AUG_01 = JUL_01 + 31 * 86_400  # 2025-08-01T00:00:00Z

# With vwap_0s = 0.5 and mark = 0.6 the per-signal ratio is constant:
# capture/raw = (0.6 - v) / 0.1, so 0.55 -> 0.5, 0.50 -> 1.0, 0.52 -> 0.8.
FLAT_VW = {5: 0.5, 15: 0.5, 30: 0.5}
CHOOSE_VW = {5: 0.55, 15: 0.5, 30: 0.52}  # best delay in CHOOSE months: 15 s
REPORT_VW = {5: 0.5, 15: 0.55, 30: 0.52}  # 15 s ratio is 0.5 in REPORT months


def _month_rows(
    *,
    start: int,
    vwaps: dict[int, float],
    count: int = 210,
    role: str = "taker",
) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for offset in range(count):
        row = _row(role=role, timestamp=start + offset)
        for delay, value in vwaps.items():
            row[f"vwap_{delay}s"] = value
        rows.append(row)
    return rows


def _assignment_triples(panel: pl.DataFrame) -> list[tuple[str, int, str]]:
    return [
        (row["month"], row["position"], row["role"])
        for row in capture.month_assignment(panel)
    ]


def test_month_assignment_starts_in_an_odd_calendar_month():
    panel = _frame(
        _month_rows(start=MAY_01, vwaps=FLAT_VW, count=1)
        + _month_rows(start=JUN_01, vwaps=FLAT_VW, count=1)
        + _month_rows(start=JUL_01, vwaps=FLAT_VW, count=1)
    )
    assert _assignment_triples(panel) == [
        ("2025-05", 1, "report"),
        ("2025-06", 2, "choose"),
        ("2025-07", 3, "report"),
    ]


def test_month_assignment_starts_in_an_even_calendar_month():
    panel = _frame(
        _month_rows(start=JUN_01, vwaps=FLAT_VW, count=1)
        + _month_rows(start=JUL_01, vwaps=FLAT_VW, count=1)
        + _month_rows(start=AUG_01, vwaps=FLAT_VW, count=1)
    )
    # Numbering starts at the first sample month, not at a calendar parity.
    assert _assignment_triples(panel) == [
        ("2025-06", 1, "report"),
        ("2025-07", 2, "choose"),
        ("2025-08", 3, "report"),
    ]


def test_gap_months_take_no_number_and_partial_month_counts():
    sep_01 = AUG_01 + 31 * 86_400  # 2025-09-01T00:00:00Z (no rows: a gap)
    oct_01 = sep_01 + 30 * 86_400  # 2025-10-01T00:00:00Z
    oct_15 = oct_01 + 14 * 86_400  # a partial October with one signal
    panel = _frame(
        _month_rows(start=MAY_01, vwaps=REPORT_VW, count=1)
        + _month_rows(start=AUG_01, vwaps=CHOOSE_VW, count=1)
        + _month_rows(start=oct_15, vwaps=REPORT_VW, count=1)
    )
    # June and July (no rows) and September take no number; August is 2nd.
    assert _assignment_triples(panel) == [
        ("2025-05", 1, "report"),
        ("2025-08", 2, "choose"),
        ("2025-10", 3, "report"),
    ]


def test_month_boundary_is_utc_midnight():
    panel = _frame(
        [_row(timestamp=JUN_01 - 1), _row(timestamp=JUN_01)]
    )
    assert _assignment_triples(panel) == [
        ("2025-05", 1, "report"),
        ("2025-06", 2, "choose"),
    ]


def test_v2_never_chooses_the_zero_delay_anchor():
    # v1's rule ranks d = 0 first (ratio one, zero width); v2 must not.
    table = _choice_table([(0, 0.9), (5, 0.6), (15, 0.6), (30, 0.2)])
    assert capture.choose_delay(table, cohort="A")["chosen_delay_s"] == 0
    choice = capture.choose_delay_v2(table, cohort="A", role="taker")
    assert choice["chosen_delay_s"] == 5  # tie between 5 and 15 -> smaller
    # The synthetic (30 s, 30 s) row is not a cell ratio_table can produce;
    # 30 s is never a candidate at the 30 s horizon because h > d.
    assert choice["candidate_delays_s"] == [5, 15]
    assert choice["excluded_delays_s"] == [0]


def test_candidate_set_excludes_30_with_taker_rows_at_all_delays():
    panel = _frame(
        _month_rows(start=MAY_01, vwaps=REPORT_VW)  # report
        + _month_rows(start=JUN_01, vwaps=CHOOSE_VW)  # choose: taker rows at 5, 15, 30
    )
    assignment = capture.month_assignment(panel)
    choose_table = capture.ratio_table(
        capture.restrict_to_months(
            panel, capture.months_in_role(assignment, capture.V2_CHOOSE)
        )
    )
    # Taker rows exist at every delay, yet no (30 s, 30 s) cell is produced.
    assert choose_table.filter(
        (pl.col("delay") == 30) & (pl.col("horizon") == 30)
    ).height == 0
    choice = capture.choose_delay_v2(choose_table, cohort="A", role="taker")
    assert choice["candidate_delays_s"] == [5, 15]
    assert {
        "delay_s": 30,
        "reason": capture.V2_REASON_NOT_BELOW_HORIZON,
    } in choice["not_evaluable_delays"]
    assert choice["chosen_delay_s"] == 15


def test_registered_delay_without_reportable_choose_cell_is_listed_not_dropped():
    panel = _frame(
        _month_rows(start=JUN_01, vwaps=CHOOSE_VW, count=199)  # below 200 signals
        + _month_rows(start=MAY_01, vwaps=REPORT_VW)
    )
    assignment = capture.month_assignment(panel)
    choose_table = capture.ratio_table(
        capture.restrict_to_months(
            panel, capture.months_in_role(assignment, capture.V2_CHOOSE)
        )
    )
    choice = capture.choose_delay_v2(choose_table, cohort="A", role="taker")
    assert choice["candidate_delays_s"] == []
    assert choice["chosen_delay_s"] is None
    assert choice["reason"] == capture.V2_REASON_NO_CHOICE
    assert [item["delay_s"] for item in choice["not_evaluable_delays"]] == [5, 15, 30]
    assert {
        "delay_s": 5,
        "reason": capture.V2_REASON_NO_CHOOSE_CELL,
    } in choice["not_evaluable_delays"]


def test_choice_and_report_use_only_their_own_months():
    panel = _frame(
        _month_rows(start=MAY_01, vwaps=REPORT_VW)  # position 1: report
        + _month_rows(start=JUN_01, vwaps=CHOOSE_VW)  # position 2: choose
    )
    assignment = capture.month_assignment(panel)
    choose_table = capture.ratio_table(
        capture.restrict_to_months(
            panel, capture.months_in_role(assignment, capture.V2_CHOOSE)
        )
    )
    report_table = capture.ratio_table(
        capture.restrict_to_months(
            panel, capture.months_in_role(assignment, capture.V2_REPORT)
        )
    )
    assert set(choose_table["month"].to_list()) <= {capture.ALL, "2025-06"}
    assert set(report_table["month"].to_list()) <= {capture.ALL, "2025-05"}

    choice = capture.choose_delay_v2(choose_table, cohort="A", role="taker")
    assert choice["chosen_delay_s"] == 15
    report = capture.report_delay_v2(
        report_table,
        cohort="A",
        role="taker",
        chosen_delay_s=choice["chosen_delay_s"],
    )
    # Only the 210 REPORT-month signals; pooling both months would give 420
    # signals and a ratio of 0.75 instead of 0.5.
    assert report["n"] == 210
    assert report["ratio"] == pytest.approx(0.5)
    assert report["ci_lo"] == pytest.approx(0.5)
    assert report["usable"] is False
    assert report["reason"] is None
    assert report["ci_selection"] == capture.V2_CI_SAMPLE


def test_empty_choose_role_gives_none_with_reason():
    panel = _frame(_month_rows(start=MAY_01, vwaps=REPORT_VW))
    assignment = capture.month_assignment(panel)
    assert _assignment_triples(panel) == [("2025-05", 1, "report")]
    choose_table = capture.ratio_table(
        capture.restrict_to_months(
            panel, capture.months_in_role(assignment, capture.V2_CHOOSE)
        )
    )
    assert choose_table.height == 0
    choice = capture.choose_delay_v2(choose_table, cohort="A", role="taker")
    assert choice["chosen_delay_s"] is None
    assert choice["reason"] == capture.V2_REASON_NO_CHOICE

    report_table = capture.ratio_table(
        capture.restrict_to_months(
            panel, capture.months_in_role(assignment, capture.V2_REPORT)
        )
    )
    report = capture.report_delay_v2(
        report_table,
        cohort="A",
        role="taker",
        chosen_delay_s=choice["chosen_delay_s"],
    )
    assert report["delay_s"] is None
    assert report["ratio"] is None and report["ci_lo"] is None
    assert report["ci_hi"] is None and report["usable"] is None
    assert report["reason"] == capture.V2_REASON_NO_DELAY


def test_chosen_delay_without_report_data_is_none_with_reason():
    # REPORT month holds only maker rows, so there is no taker REPORT cell.
    panel = _frame(
        _month_rows(start=JUN_01, vwaps=CHOOSE_VW)
        + _month_rows(start=MAY_01, vwaps=REPORT_VW, role="maker")
    )
    assignment = capture.month_assignment(panel)
    choose_table = capture.ratio_table(
        capture.restrict_to_months(
            panel, capture.months_in_role(assignment, capture.V2_CHOOSE)
        )
    )
    choice = capture.choose_delay_v2(choose_table, cohort="A", role="taker")
    assert choice["chosen_delay_s"] == 15
    report_table = capture.ratio_table(
        capture.restrict_to_months(
            panel, capture.months_in_role(assignment, capture.V2_REPORT)
        )
    )
    report = capture.report_delay_v2(
        report_table, cohort="A", role="taker", chosen_delay_s=15
    )
    assert report["delay_s"] == 15
    assert report["n"] is None and report["ratio"] is None
    assert report["usable"] is None
    assert report["reason"] == capture.V2_REASON_NO_REPORT_CELL


def test_report_cell_below_minimum_is_none_with_reason():
    panel = _frame(
        _month_rows(start=JUN_01, vwaps=CHOOSE_VW)
        + _month_rows(start=MAY_01, vwaps=REPORT_VW, count=199)
    )
    assignment = capture.month_assignment(panel)
    choose_table = capture.ratio_table(
        capture.restrict_to_months(
            panel, capture.months_in_role(assignment, capture.V2_CHOOSE)
        )
    )
    choice = capture.choose_delay_v2(choose_table, cohort="A", role="taker")
    report_table = capture.ratio_table(
        capture.restrict_to_months(
            panel, capture.months_in_role(assignment, capture.V2_REPORT)
        )
    )
    report = capture.report_delay_v2(
        report_table, cohort="A", role="taker", chosen_delay_s=choice["chosen_delay_s"]
    )
    assert report["n"] == 199
    assert report["ratio"] is None and report["ci_lo"] is None
    assert report["usable"] is None
    assert report["reason"] == capture.V2_REASON_NOT_REPORTABLE


def test_null_timestamp_is_an_error_not_a_month():
    panel = _frame([_row(timestamp=BASE_TS), _row(timestamp=None)])
    with pytest.raises(ValueError):
        capture.month_assignment(panel)


def _write_v2_inputs(tmp_path: Path) -> tuple[Path, Path]:
    rows = _month_rows(start=MAY_01, vwaps=REPORT_VW)
    rows += _month_rows(start=MAY_01, vwaps=REPORT_VW, role="maker")
    rows += _month_rows(start=JUN_01, vwaps=CHOOSE_VW)
    rows += _month_rows(start=JUN_01, vwaps=CHOOSE_VW, role="maker")
    panel_path = tmp_path / "panel.parquet"
    _frame(rows).write_parquet(panel_path)
    membership_path = tmp_path / "membership.json"
    # Decision months 2025-03 and 2025-04 together cover the May and June fills.
    membership_path.write_text(
        json.dumps(
            {
                "memberships": {
                    "consistency_primary": {
                        "2025-03": [WALLET_A],
                        "2025-04": [WALLET_A],
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    return panel_path, membership_path


def test_v2_artifact_splits_choice_and_report_by_month(tmp_path, script):
    panel_path, membership_path = _write_v2_inputs(tmp_path)
    artifact = script.build_artifact(
        panel_path=panel_path,
        membership_path=membership_path,
        preregistration_path=script.PREREGISTRATION_V2,
        spec="v2",
    )
    assert artifact["schema"] == "copy_trade_capture_curve_v2"
    assert artifact["preregistration"]["path"].endswith(
        "COPY_TRADE_CAPTURE_CURVE_PREREGISTRATION_V2_2026-12-11.md"
    )
    assert artifact["preregistration"]["sha256"]
    assert artifact["month_assignment"] == [
        {"month": "2025-05", "position": 1, "role": "report"},
        {"month": "2025-06", "position": 2, "role": "choose"},
    ]
    assert artifact["registered_delays_s"] == [5, 15, 30]
    assert artifact["candidate_delays_s"] == [5, 15]
    assert {"delay_s": 30, "reason": capture.V2_REASON_NOT_BELOW_HORIZON} in (
        artifact["not_evaluable_delays"]
    )
    assert artifact["excluded_delays_s"] == [0]
    assert artifact["choose"]["months"] == ["2025-06"]
    assert artifact["report"]["months"] == ["2025-05"]
    assert {cell["month"] for cell in artifact["choose"]["cells"]} <= {
        capture.ALL,
        "2025-06",
    }
    assert {cell["month"] for cell in artifact["report"]["cells"]} <= {
        capture.ALL,
        "2025-05",
    }
    assert artifact["choose"]["primary"]["chosen_delay_s"] == 15
    report = artifact["report"]["primary"]
    assert report["delay_s"] == 15
    assert report["n"] == 210
    assert report["ratio"] == pytest.approx(0.5)
    assert report["usable"] is False


def test_artifact_inputs_carry_full_sha256_of_fixture_files(tmp_path, script):
    panel_path, membership_path = _write_v2_inputs(tmp_path)
    artifact = script.build_artifact(
        panel_path=panel_path,
        membership_path=membership_path,
        preregistration_path=script.PREREGISTRATION_V2,
        spec="v2",
    )
    inputs = artifact["inputs"]
    assert inputs["panel"]["sha256"] == hashlib.sha256(panel_path.read_bytes()).hexdigest()
    assert inputs["membership"]["sha256"] == hashlib.sha256(
        membership_path.read_bytes()
    ).hexdigest()
    assert inputs["preregistration"]["sha256"] == hashlib.sha256(
        script.PREREGISTRATION_V2.read_bytes()
    ).hexdigest()
    assert len(inputs["panel"]["sha256"]) == 64
    # Existing fields keep their meaning: the 16-character prefix is the same digest.
    assert artifact["panel"]["sha256_16"] == inputs["panel"]["sha256"][:16]
    assert artifact["preregistration"]["sha256"] == inputs["preregistration"]["sha256"]


def test_v2_note_without_a_choose_cell_states_status_not_none(tmp_path, script):
    rows = _month_rows(start=MAY_01, vwaps=REPORT_VW)
    rows += _month_rows(start=MAY_01, vwaps=REPORT_VW, role="maker")
    panel_path = tmp_path / "panel.parquet"
    _frame(rows).write_parquet(panel_path)
    membership_path = tmp_path / "membership.json"
    membership_path.write_text(
        json.dumps(
            {"memberships": {"consistency_primary": {"2025-03": [WALLET_A]}}}
        ),
        encoding="utf-8",
    )
    artifact = script.build_artifact(
        panel_path=panel_path,
        membership_path=membership_path,
        preregistration_path=script.PREREGISTRATION_V2,
        spec="v2",
    )
    assert artifact["choose"]["months"] == []
    assert artifact["choose"]["primary"]["chosen_delay_s"] is None
    note = script.render_note_v2(artifact)
    assert "None" not in note
    assert (
        "No delay could be chosen: no CHOOSE-month cell is reportable "
        "for a candidate delay."
    ) in note
    assert "No usable verdict" not in note


def test_v2_main_writes_v2_paths_reproducibly(tmp_path, script):
    panel_path, membership_path = _write_v2_inputs(tmp_path)
    out = tmp_path / "v2.json"
    note = tmp_path / "v2_note.md"
    args = [
        "--spec",
        "v2",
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
    first, first_note = out.read_bytes(), note.read_bytes()
    assert script.main(args) == 0
    assert out.read_bytes() == first and note.read_bytes() == first_note
    assert json.loads(first)["schema"] == "copy_trade_capture_curve_v2"
    assert b"Capture curve v2" in first_note


def test_v2_defaults_never_use_v1_paths(script):
    assert script.DEFAULT_OUT.name == "copy_trade_capture_curve.json"
    assert script.DEFAULT_NOTE.name == "copy_trade_capture_curve_note.md"
    assert script.SPEC_PATHS["v1"]["out"] == script.DEFAULT_OUT
    assert script.SPEC_PATHS["v1"]["preregistration"] == script.PREREGISTRATION
    assert script.SPEC_PATHS["v2"]["out"].name == "copy_trade_capture_curve_v2.json"
    assert script.SPEC_PATHS["v2"]["note"].name == "copy_trade_capture_curve_v2_note.md"
    assert script.SPEC_PATHS["v2"]["out"] != script.DEFAULT_OUT
    assert script.SPEC_PATHS["v2"]["preregistration"] == script.PREREGISTRATION_V2


def test_build_artifact_without_spec_is_v1(tmp_path, script):
    panel_path, membership_path = _write_inputs(tmp_path)
    default = script.build_artifact(
        panel_path=panel_path,
        membership_path=membership_path,
        preregistration_path=script.PREREGISTRATION,
    )
    explicit = script.build_artifact(
        panel_path=panel_path,
        membership_path=membership_path,
        preregistration_path=script.PREREGISTRATION,
        spec="v1",
    )
    assert default == explicit
    assert default["schema"] == "copy_trade_capture_curve_v1"
    with pytest.raises(ValueError):
        script.build_artifact(
            panel_path=panel_path,
            membership_path=membership_path,
            preregistration_path=script.PREREGISTRATION,
            spec="v3",
        )
