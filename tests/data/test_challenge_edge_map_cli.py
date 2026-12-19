"""C3 edge-map CLI: tape mapping, trailing liquidity, estimate split and the gated check split.

Every input is a synthetic parquet written into ``tmp_path`` with the real column
names of ``trader_tape_events``. Nothing reads ``var/``, the sibling repository or the
network; the holdout ledger and the output directory are always under ``tmp_path``.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import polars as pl
import pytest

from backend.data.challenge import edge_map as E
from backend.data.copy_trade.edge import ledger as L

REPO = Path(__file__).resolve().parents[2]
CLI_PATH = REPO / "scripts" / "challenge_edge_map.py"
REG_PATH = REPO / "docs" / "challenge" / "edge_map_registration.json"
UNIVERSE = "polymarket_football_edge_map_c3"

KICK_2025 = datetime(2025, 1, 5, 15, 0, tzinfo=timezone.utc)
KICK_2025_B = datetime(2025, 1, 7, 20, 0, tzinfo=timezone.utc)
KICK_2026 = datetime(2026, 1, 10, 18, 0, tzinfo=timezone.utc)
ALL_TAPE_COLUMNS = (
    "wallet", "role", "condition_id", "match_key", "leg", "league", "timestamp", "log_index",
    "token_symbol", "side", "exec_price", "signed_tokens", "cost_usd", "usd_amount", "token_amount",
    "price_yes", "phase", "time_to_kickoff_s", "actual_kickoff_utc", "yes_settlement", "settlement_known",
)


def _load_cli():
    spec = importlib.util.spec_from_file_location("htf_challenge_edge_map", CLI_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


CLI = _load_cli()


def _epoch(ts: datetime) -> int:
    return int(ts.timestamp())


def _fill(
    ts: datetime,
    *,
    cond: str = "0xc1",
    token: str = "YES",
    side: str = "BUY",
    price_yes: float = 0.40,
    tokens: float = 100.0,
    usd: float | None = None,
    match: str = "epl-a-b-2025-01-05",
    league: str = "epl",
    kickoff: datetime | None = KICK_2025,
    phase: str | None = None,
    settle: float | None = 1.0,
) -> list[dict]:
    """A taker row and its maker counterpart for one fill."""
    if usd is None:
        usd = round(tokens * (price_yes if token == "YES" else 1 - price_yes), 6)
    if phase is None:
        if kickoff is None:
            phase = "unknown"
        else:
            phase = "pre_match" if _epoch(kickoff) - _epoch(ts) >= 0 else "in_play"
    tta = None if (kickoff is None or phase == "unknown") else _epoch(kickoff) - _epoch(ts)
    base = {
        "condition_id": cond,
        "match_key": match,
        "leg": "home",
        "league": league,
        "timestamp": _epoch(ts),
        "log_index": 0,
        "token_symbol": token,
        "exec_price": price_yes if token == "YES" else 1 - price_yes,
        "signed_tokens": tokens if side == "BUY" else -tokens,
        "cost_usd": usd,
        "usd_amount": usd,
        "token_amount": tokens,
        "price_yes": price_yes,
        "phase": phase,
        "time_to_kickoff_s": tta,
        "actual_kickoff_utc": kickoff,
        "yes_settlement": settle,
        "settlement_known": settle is not None,
    }
    maker_side = "SELL" if side == "BUY" else "BUY"
    taker = {**base, "wallet": "0xtaker", "role": "taker", "side": side}
    maker = {**base, "wallet": "0xmaker", "role": "maker", "side": maker_side}
    return [taker, maker]


def _write_tape(path: Path, rows: list[dict]) -> Path:
    frame = pl.DataFrame(rows, schema={
        "wallet": pl.String, "role": pl.String, "condition_id": pl.String, "match_key": pl.String,
        "leg": pl.String, "league": pl.String, "timestamp": pl.Int64, "log_index": pl.Int32,
        "token_symbol": pl.String, "side": pl.String, "exec_price": pl.Float64, "signed_tokens": pl.Float64,
        "cost_usd": pl.Float64, "usd_amount": pl.Float64, "token_amount": pl.Float64,
        "price_yes": pl.Float64, "phase": pl.String, "time_to_kickoff_s": pl.Int64,
        "actual_kickoff_utc": pl.Datetime("us", "UTC"), "yes_settlement": pl.Float64,
        "settlement_known": pl.Boolean,
    })
    frame.write_parquet(path)
    return path


def _synthetic_rows() -> list[dict]:
    t0 = datetime(2025, 1, 5, 10, 0, 0, tzinfo=timezone.utc)
    rows: list[dict] = []
    # Pre-roll on another market so the tape starts an hour before fill A (trailing is covered).
    rows += _fill(datetime(2025, 1, 5, 8, 0, tzinfo=timezone.utc), cond="0xc9", match="epl-z-z-2025-01-05", token="YES", price_yes=0.20, tokens=5, usd=1)
    rows += _fill(t0, token="YES", price_yes=0.40, tokens=100, usd=40)  # A
    rows += _fill(t0, token="YES", price_yes=0.42, tokens=50, usd=21)  # B, same second as A
    rows += _fill(datetime(2025, 1, 5, 10, 30, tzinfo=timezone.utc), token="YES", price_yes=0.45, tokens=80, usd=36)  # C
    rows += _fill(datetime(2025, 1, 5, 11, 0, tzinfo=timezone.utc), token="NO", price_yes=0.70, tokens=40, usd=12)  # D
    rows += _fill(datetime(2025, 1, 5, 11, 0, tzinfo=timezone.utc), token="YES", side="SELL", price_yes=0.50, tokens=10, usd=5)  # E
    rows += _fill(datetime(2025, 1, 5, 15, 30, tzinfo=timezone.utc), token="YES", price_yes=0.80, tokens=20, usd=16)  # F in-play
    rows += _fill(datetime(2025, 1, 6, 9, 0, tzinfo=timezone.utc), match="epl-x-y-2025-01-06", kickoff=None, token="YES", price_yes=0.50, tokens=10, usd=5)  # unknown phase
    rows += _fill(datetime(2025, 1, 7, 9, 0, tzinfo=timezone.utc), match="epl-c-d-2025-01-07", kickoff=KICK_2025_B, token="YES", price_yes=0.50, tokens=0, usd=0)  # zero size
    rows += _fill(datetime(2025, 1, 7, 9, 0, tzinfo=timezone.utc), match="epl-c-d-2025-01-07", kickoff=KICK_2025_B, token="YES", price_yes=0.97, tokens=10, usd=9.7)  # out of grid
    rows += _fill(datetime(2026, 1, 10, 9, 0, tzinfo=timezone.utc), match="epl-p-q-2026-01-10", kickoff=KICK_2026, cond="0xc2", token="YES", price_yes=0.30, tokens=10, usd=3)  # check month
    return rows


@pytest.fixture()
def tape(tmp_path: Path) -> Path:
    return _write_tape(tmp_path / "tape.parquet", _synthetic_rows())


def _argv(tmp_path: Path, tape: Path, *, split: str, out: str = "out", ledger: str = "ledger.jsonl", reveal: bool = False) -> list[str]:
    argv = [
        "--registration", str(REG_PATH), "--split", split,
        "--tape", str(tape), "--ledger", str(tmp_path / ledger), "--out", str(tmp_path / out),
    ]
    if reveal:
        argv.append("--reveal")
    return argv


def _fills_frame(tape: Path) -> pl.DataFrame:
    return CLI.load_taker_fills(tape)


# ------------------------------------------------------------------ mapping


def test_maker_rows_dropped_and_columns_mapped(tape: Path) -> None:
    fills = _fills_frame(tape)
    assert fills.height == 11  # one taker row per fill, maker rows gone
    assert set(E.INPUT_COLUMNS) <= set(fills.columns)
    no_fill = fills.filter(pl.col("token_id").str.ends_with(":NO")).row(0, named=True)
    assert no_fill["is_yes"] is False
    assert no_fill["taker_buy"] is True
    assert no_fill["price_yes"] == pytest.approx(0.70)
    assert no_fill["phase"] == "pre_match"
    assert no_fill["seconds_to_kickoff"] == pytest.approx(
        (KICK_2025 - datetime(2025, 1, 5, 11, 0, tzinfo=timezone.utc)).total_seconds()
    )


def test_no_side_buyer_entry_prices_and_outcome(tape: Path) -> None:
    entries, counts = E.buyer_entries(_fills_frame(tape), E.EdgeMapParams())
    no = entries.filter(pl.col("side") == "NO")
    assert no.height == 1
    row = no.row(0, named=True)
    assert row["price"] == pytest.approx(0.30)  # token bought is NO at 1 - price_yes
    assert row["outcome"] == pytest.approx(0.0)  # YES settled 1.0, so the NO token pays 0
    assert row["fee_per_share"] == pytest.approx(0.05 * 0.30 * 0.70)
    assert counts["not_taker_buy"] == 1  # the YES SELL (fill E)
    assert counts["phase_unknown"] == 1
    assert counts["phase_post"] == 0
    assert counts["price_out_of_grid"] == 1  # price 0.97


def test_trailing_excludes_self_other_tokens_and_same_second(tape: Path) -> None:
    fills = _fills_frame(tape).sort("ts")
    same_second = fills.filter(
        pl.col("token_id").str.ends_with(":YES")
        & (pl.col("ts").dt.strftime("%H:%M:%S") == "10:00:00")
        & (pl.col("match_id") == "epl-a-b-2025-01-05")
    )
    assert same_second.height == 2
    assert same_second["trailing_usd_1h"].to_list() == [0.0, 0.0]  # A and B share a second: neither sees the other
    c = fills.filter(pl.col("ts").dt.strftime("%H:%M:%S") == "10:30:00").row(0, named=True)
    assert c["trailing_usd_1h"] == pytest.approx(40.0 + 21.0)  # A and B, not C itself
    d = fills.filter(pl.col("token_id").str.ends_with(":NO")).row(0, named=True)
    assert d["trailing_usd_1h"] == pytest.approx(0.0)  # YES fills are another token
    f = fills.filter(pl.col("phase") == "in_play").row(0, named=True)
    assert f["trailing_usd_1h"] == pytest.approx(0.0)  # 14:30-15:30 holds no YES fill (C is 10:30, E is a sell)


def test_trailing_window_is_open_and_drops_old_fills() -> None:
    base = 1_735_000_000
    ts = np.array([base, base, base + 1800, base + 3600, base + 7200], dtype=np.int64)
    usd = np.array([10.0, 20.0, 5.0, 7.0, 3.0])
    token = np.zeros(5, dtype=np.int64)
    trailing, covered = CLI.trailing_usd_1h(ts, usd, token)
    # (t-1h, t) is open: the fill at t-1h is outside, the fill at t is outside.
    assert trailing.tolist() == pytest.approx([0.0, 0.0, 30.0, 5.0, 0.0])
    # Coverage starts at the first row, so only fills an hour or more after it are covered.
    assert covered.tolist() == [False, False, False, True, True]


def test_trailing_null_when_window_starts_before_tape(tape: Path) -> None:
    ts = np.array([0, 1800, 3600], dtype=np.int64) + 1_735_000_000
    trailing, covered = CLI.trailing_usd_1h(ts, np.ones(3), np.zeros(3, dtype=np.int64))
    assert covered.tolist() == [False, False, True]


def test_unknown_league_fails_and_names_it(tmp_path: Path) -> None:
    rows = _synthetic_rows() + _fill(datetime(2025, 1, 5, 9, 0, tzinfo=timezone.utc), league="ita1", match="ita1-x-y-2025-01-05")
    bad = _write_tape(tmp_path / "bad.parquet", rows)
    with pytest.raises(CLI.CliError, match="ita1"):
        CLI.load_taker_fills(bad)
    assert CLI.main(_argv(tmp_path, bad, split="estimate")) == 2


def test_dated_fee_is_zero_across_2025() -> None:
    assert CLI.dated_fee_rate(datetime(2025, 3, 1, tzinfo=timezone.utc)) == 0.0


# ------------------------------------------------------------------ gating


def test_check_without_reveal_exits_2_and_writes_nothing(tmp_path: Path, tape: Path) -> None:
    assert CLI.main(_argv(tmp_path, tape, split="check")) == 2
    assert not (tmp_path / "out").exists()
    assert not (tmp_path / "ledger.jsonl").exists()


def test_check_with_reveal_appends_one_row_before_outputs(tmp_path: Path, tape: Path, monkeypatch, capsys) -> None:
    calls: list[dict] = []
    real = CLI.L.record_reveal
    ledger_path = tmp_path / "ledger.jsonl"
    out_dir = tmp_path / "out"

    def spy(*args, **kwargs):
        state = {
            "out_exists": out_dir.exists(),
            "ledger_lines": len(ledger_path.read_text().splitlines()) if ledger_path.exists() else 0,
        }
        calls.append(state)
        return real(*args, **kwargs)

    monkeypatch.setattr(CLI.L, "record_reveal", spy)
    assert CLI.main(_argv(tmp_path, tape, split="check", reveal=True)) == 0
    assert len(calls) == 1
    assert calls[0] == {"out_exists": False, "ledger_lines": 0}
    lines = ledger_path.read_text().splitlines()
    assert len(lines) == 1
    row = json.loads(lines[0])
    assert row["universe"] == UNIVERSE
    assert row["split"] == "check"
    assert row["reveal_index"] == 1
    assert row["registration_hash"] == hashlib.sha256(REG_PATH.read_bytes()).hexdigest()
    manifest = json.loads((out_dir / "manifest.json").read_text())
    assert manifest["reveal"]["reveal_index"] == 1
    assert manifest["months"] == json.loads(REG_PATH.read_text())["check_months"]


def test_check_second_reveal_warns(tmp_path: Path, tape: Path, capsys) -> None:
    assert CLI.main(_argv(tmp_path, tape, split="check", out="o1", reveal=True)) == 0
    assert CLI.main(_argv(tmp_path, tape, split="check", out="o2", reveal=True)) == 0
    lines = (tmp_path / "ledger.jsonl").read_text().splitlines()
    assert len(lines) == 2
    assert json.loads(lines[1])["reveal_index"] == 2
    assert "WARNING" in capsys.readouterr().err


def test_estimate_never_touches_ledger(tmp_path: Path, tape: Path, monkeypatch) -> None:
    def boom(*_args, **_kwargs):
        raise AssertionError("estimate must not reveal")

    monkeypatch.setattr(CLI.L, "record_reveal", boom)
    assert CLI.main(_argv(tmp_path, tape, split="estimate")) == 0
    assert not (tmp_path / "ledger.jsonl").exists()


def test_own_universe_not_shared_with_moneyline_universe() -> None:
    reg = json.loads(REG_PATH.read_text())
    assert reg["universe"] == UNIVERSE
    assert reg["universe"] != "polymarket_football_moneyline_big4"


# ------------------------------------------------------------------ outputs


EXPECTED_FILES = {
    "primary.parquet", "oneway_league.parquet", "oneway_liquidity.parquet", "monthly_primary.parquet",
    "stability_primary.parquet", "sens_fee_dated.parquet", "sens_half_spread_0005.parquet",
    "sens_shares_weight.parquet", "manifest.json",
}
MANIFEST_KEYS = {
    "schema", "edge_map_version", "split", "months", "registration", "params_hash", "params",
    "primary_dims", "data_version", "inputs", "git", "exclusions", "unknown_phase_share_by_month",
    "matches_in_split_kicking_off_outside_split_year", "entries", "matches", "outputs", "exploratory",
    "sensitivities", "reveal", "statement", "generated_at", "wall_s", "peak_rss_mb", "argv",
}


def test_estimate_writes_all_outputs_and_manifest(tmp_path: Path, tape: Path) -> None:
    assert CLI.main(_argv(tmp_path, tape, split="estimate")) == 0
    out = tmp_path / "out"
    assert {p.name for p in out.iterdir()} == EXPECTED_FILES
    manifest = json.loads((out / "manifest.json").read_text())
    assert MANIFEST_KEYS <= set(manifest)
    assert manifest["statement"] == "historical simulation; no profitability claim"
    assert manifest["reveal"] is None
    assert manifest["exclusions"]["month_outside_split"] == 1  # the 2026 fill
    assert manifest["exclusions"]["zero_token_amount"] == 1
    assert manifest["exclusions"]["phase_unknown"] == 1
    assert manifest["unknown_phase_share_by_month"]["2025-01"] is not None
    assert manifest["matches_in_split_kicking_off_outside_split_year"] == 0
    primary = pl.read_parquet(out / "primary.parquet")
    for col in ("price_band", "timing", "n_entries", "eligible", "candidate_estimate", "stable"):
        assert col in primary.columns
    assert "candidate_check" not in primary.columns


def test_rerun_is_byte_identical_for_parquet(tmp_path: Path, tape: Path) -> None:
    assert CLI.main(_argv(tmp_path, tape, split="estimate", out="a")) == 0
    assert CLI.main(_argv(tmp_path, tape, split="estimate", out="b")) == 0
    for name in sorted(EXPECTED_FILES - {"manifest.json"}):
        assert (tmp_path / "a" / name).read_bytes() == (tmp_path / "b" / name).read_bytes(), name


def test_shares_weight_sensitivity_runs_with_zero_size_excluded(tmp_path: Path, tape: Path) -> None:
    assert CLI.main(_argv(tmp_path, tape, split="estimate")) == 0
    manifest = json.loads((tmp_path / "out" / "manifest.json").read_text())
    shares = manifest["sensitivities"]["shares_weight"]
    assert shares["entries"] == manifest["sensitivities"]["fee_dated"]["entries"]
    half = manifest["sensitivities"]["half_spread_0005"]
    assert half["params_hash"] != manifest["params_hash"]


def test_missing_tape_column_is_reported(tmp_path: Path) -> None:
    rows = _synthetic_rows()
    frame = pl.DataFrame(rows).drop("time_to_kickoff_s")
    path = tmp_path / "missing.parquet"
    frame.write_parquet(path)
    with pytest.raises(CLI.CliError, match="time_to_kickoff_s"):
        CLI.load_taker_fills(path)


def test_registration_version_mismatch_exits_2(tmp_path: Path, tape: Path) -> None:
    bad = tmp_path / "reg.json"
    reg = json.loads(REG_PATH.read_text())
    reg["version"] = "wrong"
    bad.write_text(json.dumps(reg))
    argv = ["--registration", str(bad), "--split", "estimate", "--tape", str(tape), "--out", str(tmp_path / "out")]
    assert CLI.main(argv) == 2
    assert not (tmp_path / "out").exists()
