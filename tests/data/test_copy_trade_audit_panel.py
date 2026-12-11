"""Audit regression tests for the copy-trade event panel (copy-trade audit A14).

Synthetic, in-process frames only: no ``var/`` access, no network.
"""

from __future__ import annotations

import hashlib
import json
import random
from typing import Any

import polars as pl

from backend.data.copy_trade import model, panel

WALLET_A = "0x" + "aa" * 20
CONDITION = "0x" + "01" * 32

# ---------------------------------------------------------------------------
# Output pins for build_panel / forward_marks / stateless_walk.
#
# The fixture is seeded and hand-shaped (ties on a 5 s grid, duplicate fill
# identities, SELL legs, null phase/settlement fields, a mixed-case wallet
# string, an outsider wallet, a cohort wallet with no fills, a token with no
# prints, a zero-notional row).  The digests are SHA-256 over the exact values,
# dtypes, column order and row order of the output, recorded from the base code.
# ---------------------------------------------------------------------------

PIN_SEED = 20261211
PIN_CONDITIONS = tuple("0x" + f"{n:02x}" * 32 for n in (0x11, 0x22, 0x33))
PIN_COHORT = ("0x" + "a1" * 20, "0x" + "b2" * 20, "0x" + "d4" * 20)
PIN_COHORT_UPPER = "0x" + "B2" * 20
PIN_OUTSIDER = "0x" + "c3" * 20
PIN_BUILD_HEIGHT = 63
PIN_BUILD_SHA = "f972358fe84d21de27a10b2683d7711d8ea506c1cc86360471245e7c2ebaa615"
PIN_MARKS_SHA = "b30ee111f4e2f7f5a882df3127a58a8701b21e0f178cd720b88df09ddd716ca8"
PIN_WALK_SHA = "51222a301e433f21686863bcc88c0804c968a0f85d036e6c91d24df65fcb5609"


def _pin_events() -> pl.DataFrame:
    rng = random.Random(PIN_SEED)
    wallets = (PIN_COHORT[0], PIN_COHORT[1], PIN_OUTSIDER)
    rows: list[dict[str, Any]] = []
    for index in range(120):
        wallet = rng.choice(wallets)
        if wallet == PIN_COHORT[1] and rng.random() < 0.3:
            wallet = PIN_COHORT_UPPER
        price = rng.choice((0.0, 0.01, 0.25, 0.4, 0.4, 0.5, 0.75, 0.99, 1.0))
        if rng.random() < 0.5:
            price = round(rng.uniform(0.05, 0.95), 3)
        rows.append(
            _fill(
                wallet=wallet,
                condition_id=rng.choice(PIN_CONDITIONS),
                token_symbol=rng.choice(("YES", "NO")),
                side="SELL" if rng.random() < 0.1 else "BUY",
                timestamp=1_700_000_000 + 5 * rng.randrange(0, 180),
                exec_price=price,
                cost_usd=rng.choice((2.5, 5.0, 10.0, round(rng.uniform(0.5, 20.0), 2))),
                signed_tokens=round(rng.uniform(1.0, 30.0), 3) if rng.random() < 0.5 else None,
                role=rng.choice(("maker", "taker")),
                log_index=index % 4,
                tx_fingerprint=1 + index // 3,
                league=rng.choice(("epl", "football")),
                phase=rng.choice(("pre_match", "in_play", None)),
                time_to_kickoff_s=rng.choice((3600, -120, None)),
                resolved_ts=rng.choice((1_700_100_000, None)),
                token_settlement=rng.choice((1.0, 0.0, None)),
                settlement_known=rng.random() < 0.7,
                yes_settlement=rng.choice((1.0, 0.0, None)),
            )
        )
    rows.extend(dict(rows[i]) for i in (3, 17, 40, 77))  # exact duplicate source rows
    return _events(rows)


def _digest(frame: pl.DataFrame) -> str:
    payload = {
        "columns": frame.columns,
        "dtypes": [str(dtype) for dtype in frame.dtypes],
        "rows": [list(row) for row in frame.rows()],
    }
    text = json.dumps(payload, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(text.encode()).hexdigest()


def test_pin_build_panel_outputs_before_optimising():
    built = panel.build_panel(
        _pin_events(),
        wallets=[PIN_COHORT[0], PIN_COHORT[1], PIN_COHORT[2]],
        condition_ids=PIN_CONDITIONS[:2],
    )

    assert built.columns == list(panel.PANEL_COLUMNS)
    assert built.height == PIN_BUILD_HEIGHT
    assert _digest(built) == PIN_BUILD_SHA


def test_pin_forward_marks_and_walk_outputs_before_optimising():
    buys = _pin_events().filter(pl.col("side") == "BUY").with_row_index("fill_uid")
    prints = model.add_token_ids(
        model.prepare_events(buys), condition_ids=list(PIN_CONDITIONS)
    ).select(["token_id", "timestamp", "exec_price", "cost_usd"])
    head = prints.head(40)
    no_print = pl.DataFrame(
        {"token_id": [999], "timestamp": [1_700_000_100], "exec_price": [0.5], "cost_usd": [5.0]},
        schema={
            "token_id": pl.Int32,
            "timestamp": pl.Int64,
            "exec_price": pl.Float64,
            "cost_usd": pl.Float64,
        },
    )
    zero_notional = head.head(1).with_columns(pl.lit(0.0).alias("cost_usd"))
    rows = pl.concat([head, no_print, zero_notional], how="vertical")

    marks = panel.forward_marks(prints, rows)
    walks = panel.stateless_walk(prints, rows)

    assert _digest(marks) == PIN_MARKS_SHA
    assert _digest(walks) == PIN_WALK_SHA

EVENT_SCHEMA = {
    "wallet": pl.String,
    "role": pl.String,
    "condition_id": pl.String,
    "league": pl.String,
    "timestamp": pl.Int64,
    "log_index": pl.Int64,
    "tx_fingerprint": pl.UInt64,
    "token_symbol": pl.String,
    "side": pl.String,
    "exec_price": pl.Float64,
    "signed_tokens": pl.Float64,
    "cost_usd": pl.Float64,
    "phase": pl.String,
    "time_to_kickoff_s": pl.Int64,
    "resolved_ts": pl.Int64,
    "token_settlement": pl.Float64,
    "settlement_known": pl.Boolean,
    "yes_settlement": pl.Float64,
}


def _fill(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "wallet": WALLET_A,
        "role": "taker",
        "condition_id": CONDITION,
        "league": "epl",
        "timestamp": 1_700_000_000,
        "log_index": 0,
        "tx_fingerprint": 1,
        "token_symbol": "YES",
        "side": "BUY",
        "exec_price": 0.40,
        "signed_tokens": None,
        "cost_usd": 10.0,
        "phase": "pre_match",
        "time_to_kickoff_s": 3600,
        "resolved_ts": 1_700_100_000,
        "token_settlement": 1.0,
        "settlement_known": True,
        "yes_settlement": 1.0,
    }
    row.update(overrides)
    return row


def _events(rows: list[dict[str, Any]]) -> pl.DataFrame:
    return pl.DataFrame(
        {name: [row[name] for row in rows] for name in panel.EVENT_COLUMNS},
        schema=EVENT_SCHEMA,
        strict=True,
    )


def _state_at(built: pl.DataFrame, timestamp: int) -> dict[str, Any]:
    matched = built.filter(pl.col("timestamp") == timestamp)
    assert matched.height == 1
    return matched.row(0, named=True)


def test_wallet_state_ignores_an_exact_duplicate_source_row():
    # Three distinct BUY fills by one wallet. The 1020 s fill's 60 s window
    # holds the 1000 s and 1010 s fills; a duplicated 1010 s row must not
    # inflate its flow or count.
    first = _fill(timestamp=1_000, log_index=0, tx_fingerprint=1, cost_usd=10.0)
    second = _fill(timestamp=1_010, log_index=1, tx_fingerprint=2, cost_usd=5.0)
    third = _fill(timestamp=1_020, log_index=2, tx_fingerprint=3, cost_usd=3.0)
    kwargs = {"wallets": [WALLET_A], "condition_ids": [CONDITION]}

    clean = panel.build_panel(_events([first, second, third]), **kwargs)
    duplicated = panel.build_panel(_events([first, second, second, third]), **kwargs)

    clean_row = _state_at(clean, 1_020)
    dup_row = _state_at(duplicated, 1_020)
    assert clean_row["flow_60s_usd"] == 15.0
    assert clean_row["fills_60s"] == 2
    assert dup_row["flow_60s_usd"] == clean_row["flow_60s_usd"]
    assert dup_row["fills_60s"] == clean_row["fills_60s"]


WALLET_B = "0x" + "bb" * 20


def test_null_condition_buy_from_a_non_cohort_wallet_is_ignored():
    # WALLET_B is outside the cohort and its BUY has a null condition.  It never
    # feeds wallet state, so the refusal must not fire and the output must equal
    # the output of the same frame without that row.
    cohort_fill = _fill(timestamp=1_000, log_index=0, tx_fingerprint=1)
    stray = _fill(
        wallet=WALLET_B, timestamp=1_010, log_index=1, tx_fingerprint=2, condition_id=None
    )
    kwargs = {"wallets": [WALLET_A], "condition_ids": [CONDITION]}

    with_stray = panel.build_panel(_events([cohort_fill, stray]), **kwargs)
    without_stray = panel.build_panel(_events([cohort_fill]), **kwargs)

    assert with_stray.height == 1
    assert with_stray.equals(without_stray)


def test_null_condition_buy_from_a_cohort_wallet_is_refused():
    # The same null-condition BUY from a cohort wallet feeds wallet state and
    # must be refused rather than kept with token_id -1.
    cohort_fill = _fill(timestamp=1_000, log_index=0, tx_fingerprint=1)
    stray = _fill(
        wallet=WALLET_A, timestamp=1_010, log_index=1, tx_fingerprint=2, condition_id=None
    )
    kwargs = {"wallets": [WALLET_A], "condition_ids": [CONDITION]}

    try:
        panel.build_panel(_events([cohort_fill, stray]), **kwargs)
    except ValueError as exc:
        assert "outside the token mapping" in str(exc)
    else:
        raise AssertionError("expected the unmapped cohort-wallet BUY to be refused")
