"""C3 edge-map CLI: tape mapping, trailing liquidity, estimate split and the gated check split.

Every input is a synthetic parquet written into ``tmp_path`` with the real column
names of ``trader_tape_events``. Nothing reads ``var/``, the sibling repository or the
network; the holdout ledger and the output directory are always under ``tmp_path``.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
from datetime import datetime, timedelta, timezone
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


def _argv(
    tmp_path: Path,
    tape: Path,
    *,
    split: str,
    out: str = "out",
    ledger: str = "ledger.jsonl",
    reveal: bool = False,
    registration: Path = REG_PATH,
) -> list[str]:
    argv = [
        "--registration", str(registration), "--split", split,
        "--tape", str(tape), "--ledger", str(tmp_path / ledger), "--out", str(tmp_path / out),
    ]
    if reveal:
        argv.append("--reveal")
    return argv


def _registered(tmp_path: Path, name: str = "reg.json", *, overrides: dict | None = None, drop: tuple = ()) -> Path:
    """A copy of the registration with status ``registered``: the only form the check split accepts."""
    reg = json.loads(REG_PATH.read_text())
    reg["status"] = "registered"
    reg["registered_at"] = "2026-12-20"
    reg.update(overrides or {})
    for key in drop:
        reg["params"].pop(key)
    path = tmp_path / name
    path.write_text(json.dumps(reg))
    return path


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
    reg_path = _registered(tmp_path)

    def spy(*args, **kwargs):
        state = {
            "out_exists": out_dir.exists(),
            "ledger_lines": len(ledger_path.read_text().splitlines()) if ledger_path.exists() else 0,
        }
        calls.append(state)
        return real(*args, **kwargs)

    monkeypatch.setattr(CLI.L, "record_reveal", spy)
    assert CLI.main(_argv(tmp_path, tape, split="check", reveal=True, registration=reg_path)) == 0
    assert len(calls) == 1
    assert calls[0] == {"out_exists": False, "ledger_lines": 0}
    lines = ledger_path.read_text().splitlines()
    assert len(lines) == 1
    row = json.loads(lines[0])
    assert row["universe"] == UNIVERSE
    assert row["split"] == "check"
    assert row["reveal_index"] == 1
    assert row["registration_hash"] == CLI.registration_hash(json.loads(reg_path.read_text()))
    manifest = json.loads((out_dir / "manifest.json").read_text())
    assert manifest["reveal"]["reveal_index"] == 1
    assert manifest["months"] == json.loads(REG_PATH.read_text())["check_months"]


def test_check_second_reveal_warns(tmp_path: Path, tape: Path, capsys) -> None:
    reg_path = _registered(tmp_path)
    assert CLI.main(_argv(tmp_path, tape, split="check", out="o1", reveal=True, registration=reg_path)) == 0
    assert CLI.main(_argv(tmp_path, tape, split="check", out="o2", reveal=True, registration=reg_path)) == 0
    lines = (tmp_path / "ledger.jsonl").read_text().splitlines()
    assert len(lines) == 2
    assert json.loads(lines[1])["reveal_index"] == 2
    assert "WARNING" in capsys.readouterr().err


def test_second_reveal_survives_status_and_date_edits(tmp_path: Path, tape: Path, capsys) -> None:
    """F3-002: editing only status/dates keeps the ledger key, so the second reveal warns."""
    first = _registered(tmp_path, "a.json")
    second = _registered(tmp_path, "b.json", overrides={"registered_at": "2026-12-21", "proposed_at": "2026-12-18"})
    assert CLI.registration_hash(json.loads(first.read_text())) == CLI.registration_hash(json.loads(second.read_text()))
    assert CLI.main(_argv(tmp_path, tape, split="check", out="o1", reveal=True, registration=first)) == 0
    assert CLI.main(_argv(tmp_path, tape, split="check", out="o2", reveal=True, registration=second)) == 0
    rows = [json.loads(x) for x in (tmp_path / "ledger.jsonl").read_text().splitlines()]
    assert [r["reveal_index"] for r in rows] == [1, 2]
    assert rows[0]["registration_hash"] == rows[1]["registration_hash"]
    assert "WARNING" in capsys.readouterr().err


def test_registration_hash_changes_with_registered_content(tmp_path: Path) -> None:
    reg = json.loads(_registered(tmp_path).read_text())
    changed = dict(reg, primary_dims=["price_band"])
    assert CLI.registration_hash(reg) != CLI.registration_hash(changed)


def test_check_unregistered_exits_2_and_no_ledger(tmp_path: Path, tape: Path) -> None:
    """F3-003: a proposed registration cannot spend a reveal, even with --reveal."""
    assert CLI.main(_argv(tmp_path, tape, split="check", reveal=True)) == 2
    assert not (tmp_path / "ledger.jsonl").exists()
    assert not (tmp_path / "out").exists()


def test_check_bad_tape_exits_2_before_reveal(tmp_path: Path, monkeypatch) -> None:
    """F3-004: a tape that fails validation never reaches record_reveal."""
    rows = _synthetic_rows()
    bad = tmp_path / "bad.parquet"
    pl.DataFrame(rows).drop("time_to_kickoff_s").write_parquet(bad)

    def boom(*_args, **_kwargs):
        raise AssertionError("validation must run before the reveal")

    monkeypatch.setattr(CLI.L, "record_reveal", boom)
    reg_path = _registered(tmp_path)
    assert CLI.main(_argv(tmp_path, bad, split="check", reveal=True, registration=reg_path)) == 2
    assert not (tmp_path / "ledger.jsonl").exists()
    assert not (tmp_path / "out").exists()


def test_check_dated_fee_error_exits_2_before_reveal(tmp_path: Path, tape: Path, monkeypatch) -> None:
    """F3-004: a dated-fee failure is raised before the reveal is recorded."""

    def no_rate(_ts):
        raise ValueError("edge_map: no dated fee rate for test")

    monkeypatch.setattr(CLI, "dated_fee_rate", no_rate)
    monkeypatch.setattr(CLI.L, "record_reveal", lambda *a, **k: pytest.fail("reveal recorded"))
    reg_path = _registered(tmp_path)
    assert CLI.main(_argv(tmp_path, tape, split="check", reveal=True, registration=reg_path)) == 2
    assert not (tmp_path / "ledger.jsonl").exists()


def test_registration_missing_params_key_exits_2_and_names_it(tmp_path: Path, tape: Path, capsys) -> None:
    """F3-014: a missing params subkey is a refused run with the key named, not a traceback."""
    reg_path = _registered(tmp_path, drop=("fee_rate",))
    assert CLI.main(_argv(tmp_path, tape, split="estimate", registration=reg_path)) == 2
    assert "fee_rate" in capsys.readouterr().err
    assert not (tmp_path / "out").exists()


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
    assert manifest["exclusions"]["kickoff_unknown_fills"] == 1  # no kickoff, so no split: counted, not entered
    assert manifest["split_by"] == "kickoff_month"
    assert manifest["matches_in_both_splits"] == 0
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


def _block(kick: datetime, prefix: str, n_matches: int, per_match: int, price_yes: float, yes_settlement: float) -> list[dict]:
    """n_matches matches kicking off at ``kick``; each fill 5 h before kickoff (pre:60-360)."""
    rows: list[dict] = []
    for m in range(n_matches):
        match = f"{prefix}{m:03d}-{kick:%Y-%m-%d}"
        for j in range(per_match):
            ts = kick - timedelta(hours=5) + timedelta(seconds=m * per_match + j)
            rows += _fill(
                ts, cond=f"0x{prefix}{m:03d}", match=match, kickoff=kick, token="YES",
                price_yes=price_yes, tokens=10.0, settle=yes_settlement,
            )
    return rows


# F3-001: candidate_check is the estimate-split candidacy AND check-month stability.
def test_check_candidacy_comes_from_estimate_split(tmp_path: Path) -> None:
    est_a = datetime(2025, 1, 5, 15, tzinfo=timezone.utc)
    chk_k = datetime(2026, 1, 10, 18, tzinfo=timezone.utc)
    chk_feb = datetime(2026, 2, 10, 18, tzinfo=timezone.utc)
    chk_mar = datetime(2026, 3, 10, 18, tzinfo=timezone.utc)
    # stable_min_months = 3: cell B needs three qualifying check months (Jan, Feb, Mar) to be stable.
    rows = (
        _block(est_a, "ea", 40, 15, price_yes=0.50, yes_settlement=1.0)  # estimate: winning, cell A
        + _block(est_a, "eb", 40, 15, price_yes=0.30, yes_settlement=1.0)  # estimate: winning, cell B
        + _block(chk_k, "ca", 40, 15, price_yes=0.50, yes_settlement=0.0)  # check Jan: losing -> A unstable
        + _block(chk_feb, "ca2", 40, 15, price_yes=0.50, yes_settlement=0.0)  # check Feb: losing
        + _block(chk_mar, "ca3", 40, 15, price_yes=0.50, yes_settlement=0.0)  # check Mar: losing
        + _block(chk_k, "cb", 40, 15, price_yes=0.30, yes_settlement=1.0)  # check Jan: winning -> B
        + _block(chk_feb, "cb2", 40, 15, price_yes=0.30, yes_settlement=1.0)  # check Feb: winning
        + _block(chk_mar, "cb3", 40, 15, price_yes=0.30, yes_settlement=1.0)  # check Mar: winning -> B stable
        + _block(chk_k, "cc", 40, 15, price_yes=0.80, yes_settlement=1.0)  # check only -> C not estimated
    )
    tape = _write_tape(tmp_path / "edge.parquet", rows)
    reg = _registered(tmp_path)
    assert CLI.main(_argv(tmp_path, tape, split="estimate", out="est")) == 0
    assert CLI.main(_argv(tmp_path, tape, split="check", out="chk", reveal=True, registration=reg)) == 0
    est = pl.read_parquet(tmp_path / "est" / "primary.parquet")
    chk = pl.read_parquet(tmp_path / "chk" / "primary.parquet")
    est_cand = pl.read_parquet(tmp_path / "chk" / "estimate_primary.parquet")
    assert est_cand.filter(pl.col("candidate_estimate")).height == 2  # A and B are estimate candidates
    assert est.filter(pl.col("candidate_estimate")).height == 2
    for name in ("candidate_check", "stable", "candidate_estimate"):
        assert name in chk.columns
    by = {r["price_band"]: r for r in chk.to_dicts()}
    assert by["0.50-0.65"]["candidate_estimate"] is True and by["0.50-0.65"]["stable"] is False
    assert by["0.50-0.65"]["candidate_check"] is False  # estimate candidate, unstable on check months
    assert by["0.25-0.35"]["candidate_estimate"] is True and by["0.25-0.35"]["stable"] is True
    assert by["0.25-0.35"]["candidate_check"] is True
    assert by["0.75-0.85"]["candidate_estimate"] is False  # not in the estimate split
    assert by["0.75-0.85"]["candidate_check"] is False  # so a check-only cell cannot be a candidate
    for row in chk.to_dicts():
        expected = bool(row["candidate_estimate"]) and bool(row["stable"])
        assert row["candidate_check"] is expected
    months = set(pl.read_parquet(tmp_path / "chk" / "monthly_primary.parquet")["month"].unique().to_list())
    assert months == {"2026-01", "2026-02", "2026-03"}
    assert "bh_reject" not in chk.columns  # no BH family is built on check-month data


def test_one_qualifying_check_month_is_not_stable(tmp_path: Path) -> None:
    """stable_min_months = 3: an estimate candidate with one qualifying check month is not stable."""
    est_a = datetime(2025, 1, 5, 15, tzinfo=timezone.utc)
    chk_k = datetime(2026, 1, 10, 18, tzinfo=timezone.utc)
    rows = (
        _block(est_a, "ed", 40, 15, price_yes=0.20, yes_settlement=1.0)  # estimate: winning, cell 0.15-0.25
        + _block(chk_k, "cd", 40, 15, price_yes=0.20, yes_settlement=1.0)  # check Jan only: winning
    )
    tape = _write_tape(tmp_path / "one_month.parquet", rows)
    reg = _registered(tmp_path)
    assert CLI.main(_argv(tmp_path, tape, split="estimate", out="est")) == 0
    assert CLI.main(_argv(tmp_path, tape, split="check", out="chk", reveal=True, registration=reg)) == 0
    by = {r["price_band"]: r for r in pl.read_parquet(tmp_path / "chk" / "primary.parquet").to_dicts()}
    cell = by["0.15-0.25"]
    assert cell["candidate_estimate"] is True
    assert cell["n_months_qualifying"] == 1
    assert cell["stable"] is False
    assert cell["candidate_check"] is False


# F3-007: a match is split by kickoff month, and its fills across months travel with it.
def test_split_by_kickoff_month_keeps_match_fills_together(tmp_path: Path) -> None:
    rows = _synthetic_rows()
    kick = datetime(2026, 1, 2, 15, tzinfo=timezone.utc)
    rows += _fill(datetime(2025, 12, 31, 12, tzinfo=timezone.utc), cond="0xk1", match="epl-k-2026-01-02", kickoff=kick, price_yes=0.40, tokens=10, usd=4)
    rows += _fill(datetime(2026, 1, 2, 10, tzinfo=timezone.utc), cond="0xk1", match="epl-k-2026-01-02", kickoff=kick, price_yes=0.40, tokens=10, usd=4)
    tape = _write_tape(tmp_path / "split.parquet", rows)
    reg = _registered(tmp_path)
    assert CLI.main(_argv(tmp_path, tape, split="estimate", out="est")) == 0
    est_manifest = json.loads((tmp_path / "est" / "manifest.json").read_text())
    assert est_manifest["matches_in_both_splits"] == 0
    assert est_manifest["exclusions"]["month_outside_split"] >= 2  # both fills of the 2026 match
    assert CLI.main(_argv(tmp_path, tape, split="check", out="chk", reveal=True, registration=reg)) == 0
    chk_manifest = json.loads((tmp_path / "chk" / "manifest.json").read_text())
    assert chk_manifest["matches_in_both_splits"] == 0
    assert chk_manifest["fills_outside_kickoff_month"] == 1  # the 2025-12-31 fill rides with its 2026-01-02 match
    assert chk_manifest["matches"] == 2  # the 2026-01-10 match and the new one
    assert chk_manifest["split_by"] == "kickoff_month"
    # estimate keeps the synthetic 2025 buys (pre-roll, A, B, C, D, F); the new match adds none
    assert est_manifest["entries"] == 6


# F3-008: a payoff is used only when settlement_known is True.
def test_settlement_known_false_gives_null_outcome_and_no_entry(tmp_path: Path) -> None:
    when = datetime(2025, 1, 5, 10, tzinfo=timezone.utc)
    rows = _fill(when, cond="0xs1", match="epl-s-known-2025-01-05", price_yes=0.40, tokens=10, usd=4, settle=1.0)
    unsettled = _fill(when, cond="0xs2", match="epl-s-unknown-2025-01-05", price_yes=0.40, tokens=10, usd=4, settle=1.0)
    for row in unsettled:
        row["settlement_known"] = False  # YES published as 1.0, but the gate is not satisfied
    tape = _write_tape(tmp_path / "settle.parquet", rows + unsettled)
    entries, counts = E.buyer_entries(CLI.load_taker_fills(tape), E.EdgeMapParams(fee_rate=0.0))
    assert counts["null_outcome"] == 1
    assert counts["kept"] == 1
    assert entries["match_id"].to_list() == ["epl-s-known-2025-01-05"]


# F3-013: runs that differ only in their dimensions do not share an output directory.
def test_default_out_dir_changes_with_primary_dims() -> None:
    reg = json.loads(REG_PATH.read_text())
    other = dict(reg, primary_dims=["price_band"])
    assert CLI.layout_digest(reg) != CLI.layout_digest(other)
    digest = "d" * 64
    a = CLI.default_out_dir("estimate", "p" * 64, CLI.layout_digest(reg), digest)
    b = CLI.default_out_dir("estimate", "p" * 64, CLI.layout_digest(other), digest)
    assert a != b


# ------------------------------------------------------- re-review F3R-001..008


def test_default_out_dir_separates_registrations_with_different_check_months(tmp_path: Path, monkeypatch) -> None:
    """F3R-001: registrations that differ only in check_months get different default directories,
    and a second run leaves the first run's manifest.json untouched."""
    monkeypatch.setattr(CLI.config, "VAR_DIR", tmp_path / "var")
    tape = _write_tape(tmp_path / "t.parquet", _synthetic_rows())
    reg_a = _registered(tmp_path, "a.json")
    reg_b = _registered(tmp_path, "b.json", overrides={"check_months": ["2026-01", "2026-02"]})

    def run_default(reg_path: Path) -> Path:
        args = CLI.build_parser().parse_args(
            ["--registration", str(reg_path), "--split", "estimate", "--tape", str(tape),
             "--ledger", str(tmp_path / "ledger.jsonl")]
        )
        return CLI.run(args)["out_dir"]

    out_a = run_default(reg_a)
    before = (out_a / "manifest.json").read_bytes()
    out_b = run_default(reg_b)
    assert out_a != out_b
    assert (out_a / "manifest.json").read_bytes() == before
    hash_a = json.loads(before)["registration"]["registration_hash"]
    hash_b = json.loads((out_b / "manifest.json").read_text())["registration"]["registration_hash"]
    assert hash_a != hash_b


def test_kickoff_in_non_utc_zone_is_converted_before_the_month_split(tmp_path: Path) -> None:
    """F3R-002: 2026-02-01 00:30 UTC is 2026-01-31 19:30 in New York. The fill belongs to 2026-02."""
    kick = datetime(2026, 2, 1, 0, 30, tzinfo=timezone.utc)
    raw = _write_tape(
        tmp_path / "ny_raw.parquet",
        _fill(datetime(2026, 1, 31, 12, tzinfo=timezone.utc), cond="0xny", match="epl-ny-2026-02-01", kickoff=kick, price_yes=0.40, tokens=10, usd=4),
    )
    ny = tmp_path / "ny.parquet"
    pl.read_parquet(raw).with_columns(
        pl.col("actual_kickoff_utc").dt.convert_time_zone("America/New_York")
    ).write_parquet(ny)
    assert pl.scan_parquet(ny).collect_schema()["actual_kickoff_utc"].time_zone == "America/New_York"
    in_feb = CLI.load_taker_fills(ny, ["2026-02"])
    assert in_feb.height == 1
    assert in_feb["kickoff_utc"].dt.hour().to_list() == [0]  # converted to UTC
    assert CLI.load_taker_fills(ny, ["2026-01"]).height == 0


def _settlement_tape(tmp_path: Path, value: float, name: str) -> Path:
    when = datetime(2025, 1, 5, 10, tzinfo=timezone.utc)
    rows = _fill(when, cond="0xy5", match="epl-y5-2025-01-05", price_yes=0.40, tokens=10, usd=4, settle=value)
    return _write_tape(tmp_path / name, rows)


def test_yes_settlement_outside_zero_one_is_refused(tmp_path: Path, capsys) -> None:
    """F3R-003: a settled row whose payoff is not 0 or 1 is a refused run, naming the column."""
    bad = _settlement_tape(tmp_path, 0.5, "bad.parquet")
    with pytest.raises(CLI.CliError, match="yes_settlement has 1 taker value"):
        CLI.load_taker_fills(bad)
    assert CLI.main(_argv(tmp_path, bad, split="estimate")) == 2
    assert "yes_settlement" in capsys.readouterr().err
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("value", [0.0, 1.0])
def test_yes_settlement_zero_and_one_are_accepted(tmp_path: Path, value: float) -> None:
    good = _settlement_tape(tmp_path, value, f"good_{int(value)}.parquet")
    assert CLI.load_taker_fills(good)["yes_outcome"].to_list() == [value]


@pytest.mark.parametrize("bad_usd", [float("nan"), -1.0, None])
def test_non_finite_or_negative_usd_is_refused_with_count(tmp_path: Path, bad_usd: float | None) -> None:
    """F3R-004: a bad USD notional on one fill refuses the run; it cannot reach the trailing sums."""
    when = datetime(2025, 1, 5, 10, tzinfo=timezone.utc)
    rows = _fill(when, cond="0xbad", match="epl-bad-2025-01-05", price_yes=0.40, tokens=10, usd=1.0)
    rows += _fill(when + timedelta(minutes=5), cond="0xgood", match="epl-good-2025-01-05", price_yes=0.40, tokens=10, usd=4.0)
    rows[0]["usd_amount"] = bad_usd  # the taker row of the first fill
    bad = _write_tape(tmp_path / "usd.parquet", rows)
    with pytest.raises(CLI.CliError, match=r"usd_amount has 1 "):
        CLI.load_taker_fills(bad)
    assert CLI.main(_argv(tmp_path, bad, split="estimate")) == 2
    assert not (tmp_path / "out").exists()


def test_check_with_no_entries_in_check_months_exits_2_before_reveal(tmp_path: Path, monkeypatch, capsys) -> None:
    """F3R-005: an empty holdout is refused before the reveal; the ledger is never created."""
    rows = [r for r in _synthetic_rows() if "-2026-" not in r["match_key"]]
    tape = _write_tape(tmp_path / "no2026.parquet", rows)
    monkeypatch.setattr(CLI.L, "record_reveal", lambda *a, **k: pytest.fail("reveal recorded on an empty holdout"))
    reg = _registered(tmp_path)
    assert CLI.main(_argv(tmp_path, tape, split="check", reveal=True, registration=reg)) == 2
    assert "hold no entries" in capsys.readouterr().err
    assert not (tmp_path / "ledger.jsonl").exists()
    assert not (tmp_path / "out").exists()


def test_reveal_is_recorded_before_metrics_and_a_later_failure_still_counts(tmp_path: Path, tape: Path, monkeypatch) -> None:
    """F3R-006: the registered order (reveal before metrics) holds. A failure after the reveal still
    consumes it, and the help text says so."""

    def boom(*_args, **_kwargs):
        raise RuntimeError("injected failure after the reveal")

    monkeypatch.setattr(CLI.E, "bucket_table", boom)
    reg = _registered(tmp_path)
    with pytest.raises(RuntimeError, match="injected"):
        CLI.main(_argv(tmp_path, tape, split="check", reveal=True, registration=reg))
    assert len((tmp_path / "ledger.jsonl").read_text().splitlines()) == 1
    assert "consumes" in CLI.build_parser().format_help()


def test_reveal_with_estimate_split_exits_2_and_touches_nothing(tmp_path: Path, tape: Path, monkeypatch, capsys) -> None:
    """F3R-008: --reveal with --split estimate is refused, not silently ignored."""
    monkeypatch.setattr(CLI.L, "record_reveal", lambda *a, **k: pytest.fail("estimate must not reveal"))
    assert CLI.main(_argv(tmp_path, tape, split="estimate", reveal=True)) == 2
    assert "--reveal" in capsys.readouterr().err
    assert not (tmp_path / "ledger.jsonl").exists()
    assert not (tmp_path / "out").exists()


def test_check_manifest_labels_fresh_and_previously_revealed_months(tmp_path: Path, tape: Path) -> None:
    """docs-002: fresh_months and previously_revealed_months come from the ledger before the reveal."""
    reg = _registered(tmp_path)
    chk = json.loads(REG_PATH.read_text())["check_months"]
    assert CLI.main(_argv(tmp_path, tape, split="check", out="o1", reveal=True, registration=reg)) == 0
    first = json.loads((tmp_path / "o1" / "manifest.json").read_text())
    assert first["fresh_months"] == chk
    assert first["previously_revealed_months"] == []
    assert first["prior_check_reveals_any_universe"] == 0
    assert first["reveal"]["crash_policy"]
    assert CLI.main(_argv(tmp_path, tape, split="check", out="o2", reveal=True, registration=reg)) == 0
    second = json.loads((tmp_path / "o2" / "manifest.json").read_text())
    assert second["fresh_months"] == []
    assert second["previously_revealed_months"] == chk


def test_check_labels_count_a_reveal_from_any_universe_as_previous(tmp_path: Path, tape: Path) -> None:
    """docs-002: a prior check reveal in the ledger for another universe means no month is fresh."""
    ledger = tmp_path / "ledger.jsonl"
    L.record_reveal(
        "some_other_universe", "f" * 64, "check", variant="v", code_sha="abc", code_dirty=False,
        now_utc="2026-12-19T00:00:00Z", path=ledger,
    )
    reg = _registered(tmp_path)
    assert CLI.main(_argv(tmp_path, tape, split="check", out="o3", reveal=True, registration=reg)) == 0
    manifest = json.loads((tmp_path / "o3" / "manifest.json").read_text())
    assert manifest["fresh_months"] == []
    assert manifest["previously_revealed_months"] == json.loads(REG_PATH.read_text())["check_months"]
    assert manifest["prior_check_reveals_any_universe"] == 1
