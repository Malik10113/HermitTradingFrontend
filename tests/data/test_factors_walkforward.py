"""Walk-forward cohort panel and forward returns on a synthetic fill tape.

Every price, timestamp, settlement and notional below is written out
explicitly; nothing is random, nothing reaches the network, the sibling
repository or a real ``var/``.  The fixture is deliberately small in shape but
complete in semantics: four traders over two month ends, one of them with no
observable CLV (only post-cutoff fills) and one with a losing forward month.
"""

from __future__ import annotations

import importlib.util
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import polars as pl
import pytest
from polars.testing import assert_frame_equal

from backend import config
from backend.data.factors import build_monthly_leaderboards
from backend.data.factors import walkforward as walkforward_module
from backend.data.factors.walkforward import (
    COHORT_NAMES,
    FORWARD_COLUMNS,
    PANEL_COLUMNS,
    RANDOM_SEED,
    _bucket_aggregates,
    _empty_forward_aggregates,
    _empty_forward_fill_part,
    _forward_aggregates,
    _load_events,
    _prepared_forward,
    build_wallet_month_panel,
    exclude_top_wallets,
    forward_returns,
)

JAN_FILL_TS = datetime(2025, 1, 10, 10, 0, tzinfo=timezone.utc)
JAN_ANCHOR_TS = datetime(2025, 1, 10, 12, 0, tzinfo=timezone.utc)
JAN_POST_CUTOFF_TS = datetime(2025, 1, 11, 6, 0, tzinfo=timezone.utc)
FEB_FILL_TS = datetime(2025, 2, 10, 10, 0, tzinfo=timezone.utc)
JAN_EVENT_DATE = date(2025, 1, 10)
FEB_EVENT_DATE = date(2025, 2, 10)

#: The month end whose one-month forward window contains the January fills.
DEC_MONTH_INDEX = 2024 * 12 + 12 - 1
DEC_MONTH_END = datetime(2024, 12, 31, 23, 59, 59, 999999, tzinfo=timezone.utc)

TAPE_SCHEMA = {
    "condition_id": pl.Utf8,
    "timestamp": pl.Int64,
    "log_index": pl.Int64,
    "transaction_hash": pl.Utf8,
    "price_yes": pl.Float64,
    "usd_amount": pl.Float64,
    "token_amount": pl.Float64,
    "match_key": pl.Utf8,
    "leg": pl.Utf8,
    "side_yes": pl.Int8,
    "maker": pl.Utf8,
    "taker": pl.Utf8,
    "maker_direction": pl.Utf8,
    "taker_direction": pl.Utf8,
    "nonusdc_side": pl.Utf8,
    "signed_usd": pl.Float64,
    "event_date": pl.Date,
}


def _fill(
    *,
    condition_id: str,
    moment: datetime,
    log_index: int,
    price_yes: float,
    usd_amount: float,
    token: str,
    taker: str,
    maker: str,
    event_date: date,
    direction: str = "BUY",
) -> dict:
    """One tape row: ``taker`` trades ``token``, ``maker`` is the counterparty."""
    token_price = price_yes if token == "YES" else 1.0 - price_yes
    assert token_price > 0.0
    assert direction in ("BUY", "SELL")
    token_sign = 1 if token == "YES" else -1
    return {
        "condition_id": condition_id,
        "timestamp": int(moment.timestamp()),
        "log_index": log_index,
        "transaction_hash": f"tx-{condition_id}-{log_index}",
        "price_yes": price_yes,
        "usd_amount": usd_amount,
        "token_amount": round(usd_amount / token_price, 6),
        "match_key": f"match-{condition_id}",
        "leg": "home",
        "side_yes": token_sign,
        "maker": maker,
        "taker": taker,
        "maker_direction": "SELL" if direction == "BUY" else "BUY",
        "taker_direction": direction,
        "nonusdc_side": token,
        "signed_usd": round(usd_amount, 6) if direction == "BUY" else round(-usd_amount, 6),
        "event_date": event_date,
    }


def _tape_rows() -> tuple[list[dict], list[dict]]:
    """Four traders, two month ends, plus single-condition counterparties.

    ``W1`` wins everywhere in January and loses everything in February;
    ``W2`` mirrors it (loses in January); ``W3`` breaks even; ``W4`` only ever
    trades after the closing-price cutoff, so no CLV can be observed for it.
    Every counterparty is a unique name seen in exactly one condition, so none
    of them can reach the eligibility floors.
    """
    rows: list[dict] = []
    settlements: list[dict] = []

    for index in range(1, 21):
        condition = f"c{index:02d}"
        # The first ten markets settle YES, the last ten settle NO.
        yes_settlement = 1.0 if index <= 10 else 0.0
        settlements.append(
            {
                "condition_id": condition,
                "yes_settlement": yes_settlement,
                "no_settlement": 1.0 - yes_settlement,
                "settled_ts_utc": datetime(2025, 1, 11, 0, 0, tzinfo=timezone.utc),
                "source": "synthetic_walkforward_fixture",
            }
        )
        winning_token = "YES" if yes_settlement else "NO"
        losing_token = "NO" if yes_settlement else "YES"
        # W1 takes the winning side of every January market, W2 the losing one.
        rows.append(
            _fill(
                condition_id=condition,
                moment=JAN_FILL_TS,
                log_index=0,
                price_yes=0.5,
                usd_amount=600.0,
                token=winning_token,
                taker="W1",
                maker=f"0xmm-{index}-w1",
                event_date=JAN_EVENT_DATE,
            )
        )
        rows.append(
            _fill(
                condition_id=condition,
                moment=JAN_FILL_TS,
                log_index=1,
                price_yes=0.5,
                usd_amount=600.0,
                token=losing_token,
                taker="W2",
                maker=f"0xmm-{index}-w2",
                event_date=JAN_EVENT_DATE,
            )
        )
        # W3 wins the first ten and loses the last ten: realised ROI of zero.
        rows.append(
            _fill(
                condition_id=condition,
                moment=JAN_FILL_TS,
                log_index=2,
                price_yes=0.5,
                usd_amount=600.0,
                token="YES",
                taker="W3",
                maker=f"0xmm-{index}-w3",
                event_date=JAN_EVENT_DATE,
            )
        )
        # The last pre-cutoff print pins the closing price: 0.60 when YES wins,
        # 0.40 when NO wins.  W1's CLV is therefore +0.10 on every January fill.
        rows.append(
            _fill(
                condition_id=condition,
                moment=JAN_ANCHOR_TS,
                log_index=3,
                price_yes=0.60 if yes_settlement else 0.40,
                usd_amount=1.0,
                token="YES",
                taker=f"0xanchor-{index}",
                maker=f"0xanchor-maker-{index}",
                event_date=JAN_EVENT_DATE,
            )
        )

    # W4: alone in its own twenty markets, trading only after the cutoff
    # (event_date + 24h), so no closing price and therefore no CLV exists.
    for index in range(21, 41):
        condition = f"c{index:02d}"
        settlements.append(
            {
                "condition_id": condition,
                "yes_settlement": 1.0,
                "no_settlement": 0.0,
                "settled_ts_utc": datetime(2025, 1, 11, 7, 0, tzinfo=timezone.utc),
                "source": "synthetic_walkforward_fixture",
            }
        )
        rows.append(
            _fill(
                condition_id=condition,
                moment=JAN_POST_CUTOFF_TS,
                log_index=0,
                price_yes=0.5,
                usd_amount=600.0,
                token="YES",
                taker="W4",
                maker=f"0xmm-{index}-w4",
                event_date=JAN_EVENT_DATE,
            )
        )

    # February: W1 keeps buying YES at 0.50 in twenty fresh losing markets.
    for index in range(41, 61):
        condition = f"c{index:02d}"
        settlements.append(
            {
                "condition_id": condition,
                "yes_settlement": 0.0,
                "no_settlement": 1.0,
                "settled_ts_utc": datetime(2025, 2, 11, 0, 0, tzinfo=timezone.utc),
                "source": "synthetic_walkforward_fixture",
            }
        )
        rows.append(
            _fill(
                condition_id=condition,
                moment=FEB_FILL_TS,
                log_index=0,
                price_yes=0.5,
                usd_amount=600.0,
                token="YES",
                taker="W1",
                maker=f"0xmm-{index}-feb",
                event_date=FEB_EVENT_DATE,
            )
        )
    return rows, settlements


@pytest.fixture()
def forward_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    rows, settlements = _tape_rows()
    tape = pl.DataFrame(rows, schema=TAPE_SCHEMA)
    settlement_path = tmp_path / "settlement.parquet"
    pl.DataFrame(settlements).write_parquet(settlement_path)

    var = tmp_path / "var"
    monkeypatch.setattr(config, "VAR_DIR", var)
    monkeypatch.setattr(config, "LIFECYCLE_PATH", tmp_path / "absent_lifecycle.parquet")
    # The markets table sets ``resolved_ts``; an absent one keeps the fallback
    # (``event_date + 1 day``) and keeps the tests off the real sibling data.
    monkeypatch.setattr(config, "MARKETS", tmp_path / "absent_markets.parquet")
    monkeypatch.setattr(
        config, "POLYMARKET_MARKETS", tmp_path / "absent_results.parquet"
    )
    monkeypatch.setattr(config, "FOOTBALL_TAPE", tmp_path / "absent_tape.parquet")
    return {"tape": tape, "settlement": settlement_path, "var": var, "tmp": tmp_path}


def _panel(fixture: dict) -> pl.DataFrame:
    return build_wallet_month_panel(
        tape_path=fixture["tape"], settlement_path=fixture["settlement"]
    )


def _forward(fixture: dict, panel: pl.DataFrame, **kwargs) -> pl.DataFrame:
    """Forward numbers from the panel's own sources, named explicitly."""
    return forward_returns(
        panel,
        fixture["tape"],
        settlement_path=fixture["settlement"],
        **kwargs,
    )


#: The 31 January month end the delay fixture's first window opens from.
JAN_MONTH_END = datetime(2025, 1, 31, 23, 59, 59, 999999, tzinfo=timezone.utc)
JAN_MONTH_END_EPOCH = int(JAN_MONTH_END.timestamp())
#: One, exactly seven and eight days after that month end (second precision).
DELAY_FILL_ONE_DAY = datetime(2025, 2, 1, 23, 59, 59, tzinfo=timezone.utc)
DELAY_FILL_SEVEN_DAYS = datetime.fromtimestamp(
    JAN_MONTH_END_EPOCH + 7 * 86_400, tz=timezone.utc
)
DELAY_FILL_EIGHT_DAYS = datetime.fromtimestamp(
    JAN_MONTH_END_EPOCH + 8 * 86_400, tz=timezone.utc
)


@pytest.fixture()
def delay_fixture(forward_fixture: dict) -> dict:
    """A tape whose post-cutoff fills straddle the decision-delay boundary.

    ``D1`` clears the eligibility floors with twenty January markets, then
    prints one buy one day after the 31 January month end, one exactly seven
    days after it and one eight days after it.  Nothing else trades after the
    month end, so the January window's ``forward_fills`` counts exactly the
    fills a given ``decision_delay_days`` admits.
    """
    rows: list[dict] = []
    settlements: list[dict] = []
    for index in range(1, 21):
        condition = f"d{index:02d}"
        settlements.append(
            {
                "condition_id": condition,
                "yes_settlement": 1.0,
                "no_settlement": 0.0,
                "settled_ts_utc": datetime(
                    2025, 1, 11, 0, 0, tzinfo=timezone.utc
                ),
                "source": "synthetic_walkforward_delay_fixture",
            }
        )
        rows.append(
            _fill(
                condition_id=condition,
                moment=JAN_FILL_TS,
                log_index=0,
                price_yes=0.5,
                usd_amount=600.0,
                token="YES",
                taker="D1",
                maker=f"0xmm-{index}-d1",
                event_date=JAN_EVENT_DATE,
            )
        )

    # Each boundary fill is its own market and every one resolves inside the
    # January window, so a fill's mark is never the reason it drops out.
    for code, moment in (
        ("d90", DELAY_FILL_ONE_DAY),
        ("d91", DELAY_FILL_SEVEN_DAYS),
        ("d92", DELAY_FILL_EIGHT_DAYS),
    ):
        settlements.append(
            {
                "condition_id": code,
                "yes_settlement": 0.0,
                "no_settlement": 1.0,
                "settled_ts_utc": datetime(
                    2025, 2, 20, 0, 0, tzinfo=timezone.utc
                ),
                "source": "synthetic_walkforward_delay_fixture",
            }
        )
        rows.append(
            _fill(
                condition_id=code,
                moment=moment,
                log_index=0,
                price_yes=0.5,
                usd_amount=600.0,
                token="YES",
                taker="D1",
                maker=f"0xmm-{code}-d1",
                event_date=date(2025, 2, 10),
            )
        )
    tape = pl.DataFrame(rows, schema=TAPE_SCHEMA)
    settlement_path = forward_fixture["tmp"] / "delay_settlement.parquet"
    pl.DataFrame(settlements).write_parquet(settlement_path)
    return {"tape": tape, "settlement": settlement_path}


def _delay_row(frame: pl.DataFrame, month_index: int) -> dict:
    """``D1``'s ordinary active cohort row for one month end."""
    rows = frame.filter(
        (pl.col("wallet") == "D1")
        & (pl.col("month_index") == month_index)
        & (pl.col("cohort") == "active_10k")
    ).to_dicts()
    assert len(rows) == 1, rows
    return rows[0]


def _delay_month_index(panel: pl.DataFrame) -> int:
    """The 2025-01 month index the delay fixture's fills fall after."""
    return int(panel.filter(pl.col("month") == "2025-01")["month_index"].item())


def _month_row(panel: pl.DataFrame, wallet: str, month: str) -> dict:
    rows = panel.filter(
        (pl.col("wallet") == wallet) & (pl.col("month") == month)
    ).to_dicts()
    assert len(rows) == 1, (wallet, month, len(rows))
    return rows[0]


def _month_row_or_none(panel: pl.DataFrame, wallet: str, month: str) -> dict | None:
    rows = panel.filter(
        (pl.col("wallet") == wallet) & (pl.col("month") == month)
    ).to_dicts()
    return rows[0] if rows else None


# ---------------------------------------------------------------------------
# Panel
# ---------------------------------------------------------------------------


def test_full_panel_keeps_a_cohort_member_the_top_k_slice_drops(
    forward_fixture: dict,
) -> None:
    panel = _panel(forward_fixture)
    assert panel.height == 8  # four wallets at two month ends
    assert panel.columns[-len(COHORT_NAMES) :] == list(COHORT_NAMES)

    w1 = _month_row(panel, "W1", "2025-01")
    assert w1["resolved_markets_count"] == 20
    assert w1["cum_notional_usd"] == pytest.approx(12_000.0)
    assert w1["active_within_31d"] is True
    assert w1["shrunk_roi"] == pytest.approx(0.55)
    assert w1["shrunk_clv"] == pytest.approx(0.04)
    assert w1["a2_scalable_sharp"] is True
    assert w1["a3_whale_sharp"] is False
    assert w1["roi_only"] is True
    assert w1["clv_only"] is True

    # W3 breaks even: it is active with $12k behind it, so it is a cohort
    # member the panel must carry even though it never reaches the top two.
    w3 = _month_row(panel, "W3", "2025-01")
    assert w3["active_10k"] is True
    assert w3["shrunk_roi"] == pytest.approx(0.15)

    payload = build_monthly_leaderboards(
        tape_path=forward_fixture["tape"],
        settlement_path=forward_fixture["settlement"],
        top_k=2,
        write=False,
    )
    january = next(
        month for month in payload["months"] if month["month"] == "2025-01"
    )
    board = [row["wallet"] for row in january["leaderboards"]["shrunk_roi"]]
    assert board == ["W1", "W4"]
    assert "W3" not in board
    assert w3["active_10k"] is True

    # And the same wallet's panel row agrees with the leaderboard exactly.
    board_w1 = next(
        row for row in january["leaderboards"]["shrunk_roi"] if row["wallet"] == "W1"
    )
    assert board_w1["shrunk_roi"] == pytest.approx(w1["shrunk_roi"])
    assert board_w1["shrunk_clv"] == pytest.approx(w1["shrunk_clv"])
    assert board_w1["total_notional_usd"] == pytest.approx(w1["cum_notional_usd"])
    assert board_w1["is_a2_scalable_sharp"] is True
    assert board_w1["active_within_31d"] is True


def test_panel_is_point_in_time_at_the_second_month_end(forward_fixture: dict) -> None:
    panel = _panel(forward_fixture)
    february = _month_row(panel, "W1", "2025-02")
    # The February losses are cumulative, not a reset.
    assert february["resolved_markets_count"] == 40
    assert february["cum_notional_usd"] == pytest.approx(24_000.0)
    assert february["cum_pnl_usd"] == pytest.approx(0.0)
    assert february["raw_roi"] == pytest.approx(0.0)
    assert february["active_within_31d"] is True

    # W2 last traded on 10 January: more than a month before 28 February.
    w2 = _month_row(panel, "W2", "2025-02")
    assert w2["active_within_31d"] is False
    assert w2["active_10k"] is False
    assert w2["a2_scalable_sharp"] is False


# ---------------------------------------------------------------------------
# Forward returns
# ---------------------------------------------------------------------------


def test_forward_roi_uses_only_fills_after_the_month_end(forward_fixture: dict) -> None:
    panel = _panel(forward_fixture)
    forward = _forward(forward_fixture, panel)

    row = forward.filter(
        (pl.col("wallet") == "W1")
        & (pl.col("month_index") == panel["month_index"].min())
        & (pl.col("cohort") == "a2_scalable_sharp")
    ).to_dicts()
    assert len(row) == 1
    entry = row[0]
    # Twenty February fills of $600 each, every one a total loss.  The twenty
    # January fills settle before the cutoff and must not enter the window.
    assert entry["forward_fills"] == 20
    assert entry["forward_notional_usd"] == pytest.approx(12_000.0)
    assert entry["forward_pnl_usd"] == pytest.approx(-12_000.0)
    assert entry["forward_roi"] == pytest.approx(-1.0)
    assert entry["forward_clv"] == pytest.approx(0.0)
    assert entry["forward_window_end"] == datetime(
        2025, 2, 28, 23, 59, 59, 999999, tzinfo=timezone.utc
    )


def test_empty_forward_window_stays_null(forward_fixture: dict) -> None:
    panel = _panel(forward_fixture)
    forward = _forward(forward_fixture, panel)

    last_month = panel["month_index"].max()
    rows = forward.filter(
        (pl.col("wallet") == "W1")
        & (pl.col("month_index") == last_month)
        & (pl.col("cohort") == "active_10k")
    ).to_dicts()
    assert len(rows) == 1
    entry = rows[0]
    assert entry["forward_fills"] == 0
    assert entry["forward_notional_usd"] is None
    assert entry["forward_pnl_usd"] is None
    assert entry["forward_roi"] is None
    assert entry["forward_clv"] is None
    assert entry["forward_window_end"] == datetime(
        2025, 3, 31, 23, 59, 59, 999999, tzinfo=timezone.utc
    )


def test_forward_frame_is_one_row_per_wallet_month_and_cohort(
    forward_fixture: dict,
) -> None:
    panel = _panel(forward_fixture)
    forward = _forward(forward_fixture, panel)

    keys = forward.select("wallet", "month_index", "cohort")
    assert keys.height == keys.unique().height
    assert set(forward["cohort"].unique().to_list()).issubset(set(COHORT_NAMES))

    # Cohort membership is exactly the panel's flags for the same month.
    january = panel.filter(pl.col("month_index") == panel["month_index"].min())
    expected = {
        (row["wallet"], name)
        for row in january.to_dicts()
        for name in COHORT_NAMES
        if row[name]
    }
    observed = {
        (row["wallet"], row["cohort"])
        for row in forward.filter(pl.col("month_index") == panel["month_index"].min())
        .to_dicts()
    }
    assert observed == expected


def test_a_two_month_horizon_widens_the_window(forward_fixture: dict) -> None:
    panel = _panel(forward_fixture)
    forward = _forward(forward_fixture, panel, horizon_months=2)
    entry = forward.filter(
        (pl.col("wallet") == "W1")
        & (pl.col("month_index") == panel["month_index"].min())
        & (pl.col("cohort") == "a2_scalable_sharp")
    ).to_dicts()
    assert len(entry) == 1
    assert entry[0]["forward_fills"] == 20
    assert entry[0]["forward_roi"] == pytest.approx(-1.0)
    assert entry[0]["forward_window_end"] == datetime(
        2025, 3, 31, 23, 59, 59, 999999, tzinfo=timezone.utc
    )
    keys = forward.select("wallet", "month_index", "cohort")
    assert keys.height == keys.unique().height


def test_no_eligible_wallet_keeps_the_frozen_schemas(forward_fixture: dict) -> None:
    thin_tape = forward_fixture["tape"].filter(
        pl.col("condition_id").is_in(["c01", "c02", "c03"])
    )
    panel = build_wallet_month_panel(
        tape_path=thin_tape, settlement_path=forward_fixture["settlement"]
    )
    assert panel.height == 0
    assert panel.columns == list(PANEL_COLUMNS)

    forward = forward_returns(
        panel, thin_tape, settlement_path=forward_fixture["settlement"]
    )
    assert forward.height == 0
    assert forward.columns == list(FORWARD_COLUMNS)


def test_a_wallet_without_observable_clv_is_never_sharp(forward_fixture: dict) -> None:
    panel = _panel(forward_fixture)
    w4 = _month_row(panel, "W4", "2025-01")
    assert w4["raw_clv"] is None
    assert w4["shrunk_clv"] is None
    assert w4["a2_scalable_sharp"] is False
    assert w4["a3_whale_sharp"] is False
    assert w4["clv_only"] is False
    # Positive ROI and enough notional still make it an ordinary active cohort
    # member — the missing CLV vetoes the sharp rules only.
    assert w4["roi_only"] is True
    assert w4["active_10k"] is True


# ---------------------------------------------------------------------------
# Determinism and ablation
# ---------------------------------------------------------------------------


def test_random_and_exclusion_ablations_are_deterministic(
    forward_fixture: dict,
) -> None:
    first = _panel(forward_fixture)
    second = _panel(forward_fixture)
    assert_frame_equal(first, second)

    january = first.filter(pl.col("month_index") == first["month_index"].min())
    sampled = january.filter(pl.col("random_active"))["wallet"].to_list()
    pool = january.filter(pl.col("active_10k"))["wallet"].to_list()
    assert set(sampled).issubset(set(pool))
    assert len(sampled) == 1  # 20% of four, at least one
    assert RANDOM_SEED == 20261201

    forward_a = _forward(forward_fixture, first)
    forward_b = _forward(forward_fixture, second)
    assert_frame_equal(forward_a, forward_b)

    dropped = exclude_top_wallets(forward_a, n=1)
    dropped_again = exclude_top_wallets(forward_b, n=1)
    assert_frame_equal(dropped, dropped_again)
    # W1 is the only member with a non-null forward PnL, and it is a loss of
    # -$12,000: the ranking is by value, never by magnitude.
    assert "W1" not in dropped["wallet"].unique().to_list()
    assert forward_a.filter(pl.col("wallet") == "W1").height > 0

    # n = 0 is a no-op and the frame is unchanged.
    assert_frame_equal(exclude_top_wallets(forward_a), forward_a)


def test_contiguous_forward_matches_the_frozen_base_fixture(
    forward_fixture: dict,
) -> None:
    """The contiguous path stays byte-identical to the pre-gap-aware build.

    The fixture was generated from commit ``00e046f`` (the build before the
    gap-aware window landed) and compared exactly on every data column before
    it was committed; the two provenance path columns and ``data_version`` are
    excluded because they encode the temporary fixture paths.
    """
    panel = _panel(forward_fixture)
    forward = _forward(forward_fixture, panel)
    expected = pl.read_parquet(
        Path(__file__).parent / "fixtures" / "walkforward_contiguous_v1.parquet"
    )
    drop = [
        column
        for column in forward.columns
        if column.endswith("_path") or column == "data_version"
    ]
    assert_frame_equal(forward.drop(drop), expected.drop(drop), check_exact=True)


def test_exclusion_ignores_null_forward_pnl(forward_fixture: dict) -> None:
    panel = _panel(forward_fixture)
    forward = _forward(forward_fixture, panel)
    # Dropping the only wallet with a real number must leave the nulls alone.
    dropped = exclude_top_wallets(forward, n=1)
    remaining = forward.filter(pl.col("wallet") != "W1")
    assert_frame_equal(dropped, remaining)
    # Every surviving row is still a member that has not scored anything yet.
    assert dropped["forward_pnl_usd"].null_count() == dropped.height
    assert dropped.height < forward.height


def test_horizon_and_input_validation(forward_fixture: dict) -> None:
    panel = _panel(forward_fixture)
    with pytest.raises(ValueError):
        _forward(forward_fixture, panel, horizon_months=0)
    with pytest.raises(ValueError):
        _forward(forward_fixture, panel.drop("active_10k"))
    with pytest.raises(ValueError):
        exclude_top_wallets(_forward(forward_fixture, panel), by="nope")
    with pytest.raises(ValueError):
        exclude_top_wallets(
            _forward(forward_fixture, panel), n=-1
        )
    assert _month_row_or_none(panel, "W1", "2024-12") is None


# ---------------------------------------------------------------------------
# Decision delay: the window opens later than the calendar month end
# ---------------------------------------------------------------------------


def test_decision_delay_excludes_fills_inside_the_delay(delay_fixture: dict) -> None:
    panel = _panel(delay_fixture)
    month_index = _delay_month_index(panel)
    immediate = _forward(delay_fixture, panel)
    delayed = _forward(delay_fixture, panel, decision_delay_days=7)

    # All three boundary fills print after the calendar month end, so the
    # undelayed window admits every one of them.
    assert _delay_row(immediate, month_index)["forward_fills"] == 3
    # Only the fill eight days out survives a seven-day decision delay: the
    # one-day fill prints inside the delay, and the fill exactly seven days out
    # is not *strictly* after the delayed start.
    assert _delay_row(delayed, month_index)["forward_fills"] == 1
    assert _delay_row(immediate, month_index)[
        "forward_notional_usd"
    ] == pytest.approx(1_800.0)
    assert _delay_row(delayed, month_index)[
        "forward_notional_usd"
    ] == pytest.approx(600.0)


def test_decision_delay_sets_the_window_start(delay_fixture: dict) -> None:
    panel = _panel(delay_fixture)
    month_index = _delay_month_index(panel)
    delayed = _forward(delay_fixture, panel, decision_delay_days=7)

    # The start is the calendar month end plus the delay, to the microsecond;
    # at horizon one the end is still the next calendar month end.
    assert _delay_row(delayed, month_index)["forward_window_start"] == (
        JAN_MONTH_END + timedelta(days=7)
    )
    assert _delay_row(delayed, month_index)["forward_window_end"] == datetime(
        2025, 2, 28, 23, 59, 59, 999999, tzinfo=timezone.utc
    )

    # The delay shifts only the start: a two-month horizon still ends on the
    # month end two calendar months out.
    wide = _forward(
        delay_fixture, panel, decision_delay_days=7, horizon_months=2
    )
    assert _delay_row(wide, month_index)["forward_window_start"] == (
        JAN_MONTH_END + timedelta(days=7)
    )
    assert _delay_row(wide, month_index)["forward_window_end"] == datetime(
        2025, 3, 31, 23, 59, 59, 999999, tzinfo=timezone.utc
    )


def test_forward_frame_orders_the_window_start_before_the_end(
    delay_fixture: dict,
) -> None:
    assert FORWARD_COLUMNS.index("forward_window_start") + 1 == (
        FORWARD_COLUMNS.index("forward_window_end")
    )
    panel = _panel(delay_fixture)
    frame = _forward(delay_fixture, panel, decision_delay_days=7)
    assert frame.columns == list(FORWARD_COLUMNS)
    assert frame.columns.index("forward_window_start") + 1 == (
        frame.columns.index("forward_window_end")
    )
    assert frame.schema["forward_window_start"] == pl.Datetime("us", "UTC")
    assert frame.schema["forward_window_start"] == frame.schema[
        "forward_window_end"
    ]


@pytest.mark.parametrize("invalid_delay", [-1, 1.5, True, 91])
def test_decision_delay_validation(
    delay_fixture: dict, invalid_delay: object
) -> None:
    panel = _panel(delay_fixture)
    with pytest.raises(
        ValueError,
        match="decision_delay_days must be an integer between 0 and 90",
    ):
        _forward(delay_fixture, panel, decision_delay_days=invalid_delay)

    # The ends of the accepted range stay usable.
    assert _forward(delay_fixture, panel, decision_delay_days=0).height > 0
    assert _forward(delay_fixture, panel, decision_delay_days=90).height > 0


def test_a_tape_with_no_resolvable_event_keeps_the_frozen_frame(
    forward_fixture: dict, tmp_path: Path
) -> None:
    """The empty-aggregate branch still carries the window start, never null."""
    tape = pl.DataFrame(
        [
            _fill(
                condition_id="c01",
                moment=JAN_FILL_TS,
                log_index=0,
                price_yes=0.5,
                usd_amount=100.0,
                token="YES",
                taker="W",
                maker="0xmm",
                event_date=JAN_EVENT_DATE,
            )
        ],
        schema=TAPE_SCHEMA,
    )
    settlement_path = tmp_path / "settlement_without_the_condition.parquet"
    pl.DataFrame(
        schema={
            "condition_id": pl.Utf8,
            "yes_settlement": pl.Float64,
            "no_settlement": pl.Float64,
            "settled_ts_utc": pl.Datetime("us", "UTC"),
            "source": pl.Utf8,
        }
    ).write_parquet(settlement_path)

    forward = forward_returns(
        _single_month_panel("W"),
        tape,
        settlement_path=settlement_path,
        decision_delay_days=7,
    )
    assert forward.height == len(COHORT_NAMES)
    assert forward.columns == list(FORWARD_COLUMNS)
    assert forward["forward_fills"].to_list() == [0] * len(COHORT_NAMES)
    assert forward["forward_notional_usd"].null_count() == forward.height
    assert forward["forward_window_start"].unique().to_list() == [
        DEC_MONTH_END + timedelta(days=7)
    ]


# ---------------------------------------------------------------------------
# Provenance: a panel and its forward frame name the same sources
# ---------------------------------------------------------------------------


def _other_settlement(fixture: dict, tmp_path: Path) -> Path:
    """A second settlement table at a different path, one row per condition."""
    other = tmp_path / "settlement_other.parquet"
    pl.read_parquet(fixture["settlement"]).write_parquet(other)
    return other


def test_panel_and_forward_record_the_sources_they_read(forward_fixture: dict) -> None:
    panel = _panel(forward_fixture)
    forward = _forward(forward_fixture, panel)

    settlement = str(forward_fixture["settlement"])
    lifecycle = str(config.LIFECYCLE_PATH)
    results = str(config.POLYMARKET_MARKETS)
    version = panel.get_column("data_version").unique().to_list()
    assert len(version) == 1 and version[0].startswith("sha256:")

    for frame in (panel, forward):
        assert frame.get_column("settlement_path").unique().to_list() == [settlement]
        assert frame.get_column("lifecycle_path").unique().to_list() == [lifecycle]
        # The results table is read by the settlement map and must be hashed
        # and recorded, not left implicit.
        assert frame.get_column("results_path").unique().to_list() == [results]
        # An in-memory tape names no path: there is nothing to fingerprint.
        assert frame.get_column("tape_path").unique().to_list() == [None]
        assert frame.get_column("data_version").unique().to_list() == version

    # The explicit fixture is recorded, never the configured default: this is
    # the regression the monkeypatched SETTLEMENT_PATH used to hide.
    assert settlement != str(config.SETTLEMENT_PATH)


def test_a_different_settlement_source_yields_a_different_data_version(
    forward_fixture: dict, tmp_path: Path
) -> None:
    baseline = _panel(forward_fixture)
    other = _other_settlement(forward_fixture, tmp_path)
    shifted = build_wallet_month_panel(
        tape_path=forward_fixture["tape"], settlement_path=other
    )
    assert shifted.height == baseline.height
    assert (
        shifted.get_column("data_version")[0]
        != baseline.get_column("data_version")[0]
    )
    assert shifted.get_column("settlement_path")[0] == str(other)


def test_forward_returns_refuses_a_panel_from_different_sources(
    forward_fixture: dict, tmp_path: Path
) -> None:
    other = _other_settlement(forward_fixture, tmp_path)
    panel = _panel(forward_fixture)
    with pytest.raises(ValueError) as error:
        forward_returns(panel, forward_fixture["tape"], settlement_path=other)
    message = str(error.value)
    assert str(forward_fixture["settlement"]) in message
    assert str(other) in message
    assert "settlement_path" in message

    # The same source passes and keeps the panel's version.
    same = _forward(forward_fixture, panel)
    assert same.get_column("data_version").unique().to_list() == (
        panel.get_column("data_version").unique().to_list()
    )


def test_a_different_tape_source_is_refused(
    forward_fixture: dict, tmp_path: Path
) -> None:
    """Finding 3: the panel names its tape, so two tapes can never be joined."""
    tape_a = tmp_path / "tape_a.parquet"
    forward_fixture["tape"].write_parquet(tape_a)
    panel = build_wallet_month_panel(
        tape_path=tape_a, settlement_path=forward_fixture["settlement"]
    )
    assert panel.get_column("tape_path").unique().to_list() == [str(tape_a)]

    tape_b = tmp_path / "tape_b.parquet"
    forward_fixture["tape"].filter(pl.col("condition_id") != "c20").write_parquet(
        tape_b
    )
    with pytest.raises(ValueError) as error:
        forward_returns(panel, tape_b, settlement_path=forward_fixture["settlement"])
    message = str(error.value)
    assert "tape_path" in message
    assert str(tape_a) in message
    assert str(tape_b) in message


def test_forward_returns_refuses_content_drift_at_the_same_path(
    forward_fixture: dict, tmp_path: Path
) -> None:
    """Finding 4: same path, changed content is still a different dataset."""
    tape = tmp_path / "tape_drift.parquet"
    forward_fixture["tape"].write_parquet(tape)
    panel = build_wallet_month_panel(
        tape_path=tape, settlement_path=forward_fixture["settlement"]
    )
    # Rewrite the same file with one row fewer: every path is unchanged, the
    # content version is not.
    forward_fixture["tape"].head(forward_fixture["tape"].height - 2).write_parquet(
        tape
    )
    with pytest.raises(ValueError) as error:
        forward_returns(panel, tape, settlement_path=forward_fixture["settlement"])
    message = str(error.value)
    assert "data_version" in message
    assert "refusing" in message


# ---------------------------------------------------------------------------
# Position clamp: an unmatched sell books no fabricated profit
# ---------------------------------------------------------------------------


def _single_month_panel(wallet: str) -> pl.DataFrame:
    """One member row at the 2024-12 month end, every cohort flag set.

    Hand-built on purpose: the clamp tests only need a member to attach the
    forward numbers to, not the eligibility floors of the full panel.
    """
    return pl.DataFrame(
        {
            "wallet": [wallet],
            "month_index": pl.Series([DEC_MONTH_INDEX], dtype=pl.Int32),
            "month_end": [DEC_MONTH_END],
            **{name: [True] for name in COHORT_NAMES},
        }
    )


def _naked_settlement(path: Path) -> Path:
    pl.DataFrame(
        [
            {
                "condition_id": "c01",
                "yes_settlement": 0.0,
                "no_settlement": 1.0,
                "settled_ts_utc": datetime(2025, 1, 25, 0, 0, tzinfo=timezone.utc),
                "source": "synthetic_walkforward_fixture",
            }
        ]
    ).write_parquet(path)
    return path


def test_naked_sell_books_no_fabricated_profit(
    forward_fixture: dict, tmp_path: Path
) -> None:
    """The reviewer's case: 500 YES sold at 0.60 that were never held.

    The naive formula books ``(0.0 - 0.60) * -500 = +300`` on a sale of tokens
    the wallet never owned.  The clamped ledger books nothing, counts the naked
    sell, and leaves the month with a null ROI.
    """
    settlement_path = _naked_settlement(tmp_path / "settlement_naked.parquet")
    tape = pl.DataFrame(
        [
            _fill(
                condition_id="c01",
                moment=JAN_FILL_TS,
                log_index=0,
                price_yes=0.60,
                usd_amount=300.0,
                token="YES",
                taker="W",
                maker="0xmm",
                event_date=JAN_EVENT_DATE,
                direction="SELL",
            )
        ],
        schema=TAPE_SCHEMA,
    )

    forward = forward_returns(
        _single_month_panel("W"), tape, settlement_path=settlement_path
    )
    row = forward.filter(pl.col("cohort") == "active_10k").row(0, named=True)

    assert row["forward_naked_sells"] == 1
    assert row["forward_fills"] == 0
    assert row["forward_notional_usd"] is None
    assert row["forward_pnl_usd"] is None
    assert row["forward_roi"] is None

    # Magnitude telemetry: 500 tokens, the whole sell flow naked, priced at the
    # fill's own 0.60 — no buy-side quantity is invented to absorb it.
    assert row["forward_naked_tokens"] == pytest.approx(500.0)
    assert row["forward_naked_notional_usd"] == pytest.approx(300.0)
    assert row["forward_naked_share"] == pytest.approx(1.0)
    assert row["forward_n_fully_naked_sells"] == row["forward_naked_sells"] == 1


def test_oversized_sell_only_realises_the_matched_part(
    forward_fixture: dict, tmp_path: Path
) -> None:
    """A sell larger than the position realises only what it could match."""
    settlement_path = _naked_settlement(tmp_path / "settlement_partial.parquet")
    tape = pl.DataFrame(
        [
            # Buy 100 tokens at 0.40 (40 USD), then sell 500 at 0.60 (300 USD).
            _fill(
                condition_id="c01",
                moment=JAN_FILL_TS,
                log_index=0,
                price_yes=0.40,
                usd_amount=40.0,
                token="YES",
                taker="W",
                maker="0xmm-a",
                event_date=JAN_EVENT_DATE,
            ),
            _fill(
                condition_id="c01",
                moment=datetime(2025, 1, 20, 10, 0, tzinfo=timezone.utc),
                log_index=1,
                price_yes=0.60,
                usd_amount=300.0,
                token="YES",
                taker="W",
                maker="0xmm-b",
                event_date=JAN_EVENT_DATE,
                direction="SELL",
            ),
        ],
        schema=TAPE_SCHEMA,
    )

    forward = forward_returns(
        _single_month_panel("W"), tape, settlement_path=settlement_path
    )
    row = forward.filter(pl.col("cohort") == "active_10k").row(0, named=True)

    # 400 of the 500 sold tokens found no inventory and are ignored.
    assert row["forward_naked_sells"] == 1
    # The buy and the matched part of the sell are the exposure base.
    assert row["forward_fills"] == 2
    assert row["forward_notional_usd"] == pytest.approx(40.0 + 100 * 0.60)
    # Realised: 100 * (0.60 - 0.40) = 20 USD, no open position left to mark.
    assert row["forward_pnl_usd"] == pytest.approx(20.0)
    assert row["forward_roi"] == pytest.approx(20.0 / 100.0)
    # Of the 500 sold tokens only the 400 with no inventory are naked, priced
    # at the sell's own 0.60; the 100 matched tokens are not.
    assert row["forward_naked_tokens"] == pytest.approx(400.0)
    assert row["forward_naked_notional_usd"] == pytest.approx(240.0)
    assert row["forward_naked_share"] == pytest.approx(240.0 / 300.0)
    # The position was not empty when the sell printed: not fully naked.
    assert row["forward_n_fully_naked_sells"] == 0


def test_a_fully_matched_sell_has_no_naked_magnitude(
    forward_fixture: dict, tmp_path: Path
) -> None:
    """Every sold token was held: zero magnitude, and a real 0.0 share."""
    settlement_path = _naked_settlement(tmp_path / "settlement_matched.parquet")
    tape = pl.DataFrame(
        [
            _fill(
                condition_id="c01",
                moment=JAN_FILL_TS,
                log_index=0,
                price_yes=0.40,
                usd_amount=40.0,
                token="YES",
                taker="W",
                maker="0xmm-a",
                event_date=JAN_EVENT_DATE,
            ),
            _fill(
                condition_id="c01",
                moment=datetime(2025, 1, 20, 10, 0, tzinfo=timezone.utc),
                log_index=1,
                price_yes=0.60,
                usd_amount=60.0,
                token="YES",
                taker="W",
                maker="0xmm-b",
                event_date=JAN_EVENT_DATE,
                direction="SELL",
            ),
        ],
        schema=TAPE_SCHEMA,
    )

    forward = forward_returns(
        _single_month_panel("W"), tape, settlement_path=settlement_path
    )
    row = forward.filter(pl.col("cohort") == "active_10k").row(0, named=True)

    assert row["forward_naked_sells"] == 0
    assert row["forward_n_fully_naked_sells"] == 0
    assert row["forward_naked_tokens"] == pytest.approx(0.0)
    assert row["forward_naked_notional_usd"] == pytest.approx(0.0)
    # Sell flow exists, so the share is a real 0.0 — not the null "no sells".
    assert row["forward_naked_share"] == pytest.approx(0.0)


def test_a_window_without_sells_reports_null_magnitudes_not_zero(
    forward_fixture: dict, tmp_path: Path
) -> None:
    """No sell flow in the window: the naked magnitude is null, never 0.0."""
    settlement_path = _naked_settlement(tmp_path / "settlement_buy_only.parquet")
    tape = pl.DataFrame(
        [
            _fill(
                condition_id="c01",
                moment=JAN_FILL_TS,
                log_index=0,
                price_yes=0.40,
                usd_amount=40.0,
                token="YES",
                taker="W",
                maker="0xmm-a",
                event_date=JAN_EVENT_DATE,
            )
        ],
        schema=TAPE_SCHEMA,
    )

    forward = forward_returns(
        _single_month_panel("W"), tape, settlement_path=settlement_path
    )
    row = forward.filter(pl.col("cohort") == "active_10k").row(0, named=True)

    assert row["forward_fills"] == 1
    assert row["forward_naked_sells"] == 0
    assert row["forward_naked_tokens"] is None
    assert row["forward_naked_notional_usd"] is None
    assert row["forward_naked_share"] is None


def test_an_empty_forward_window_keeps_naked_magnitudes_null(
    forward_fixture: dict, tmp_path: Path
) -> None:
    """A bucket with no fills at all: no naked magnitude, null not 0.0."""
    settlement_path = _naked_settlement(tmp_path / "settlement_empty.parquet")
    tape = pl.DataFrame(
        [
            # The only fill sits in February, outside the December window.
            _fill(
                condition_id="c01",
                moment=FEB_FILL_TS,
                log_index=0,
                price_yes=0.40,
                usd_amount=40.0,
                token="YES",
                taker="W",
                maker="0xmm-a",
                event_date=FEB_EVENT_DATE,
            )
        ],
        schema=TAPE_SCHEMA,
    )

    forward = forward_returns(
        _single_month_panel("W"), tape, settlement_path=settlement_path
    )
    row = forward.filter(pl.col("cohort") == "active_10k").row(0, named=True)

    assert row["forward_fills"] == 0
    assert row["forward_naked_sells"] == 0
    assert row["forward_naked_tokens"] is None
    assert row["forward_naked_notional_usd"] is None
    assert row["forward_naked_share"] is None



# ---------------------------------------------------------------------------
# Markets provenance: the resolution instant is a versioned, named input
# ---------------------------------------------------------------------------


def _markets_file(path: Path, rows: list[dict]) -> Path:
    """A markets table with the two columns the resolution rule reads."""
    pl.DataFrame(
        rows,
        schema={
            "condition_id": pl.Utf8,
            "end_date": pl.Datetime("us", "UTC"),
        },
    ).write_parquet(path)
    return path


def _one_resolving_buy() -> pl.DataFrame:
    """One January YES buy in ``c01`` that the settlement then resolves."""
    return pl.DataFrame(
        [
            _fill(
                condition_id="c01",
                moment=JAN_FILL_TS,
                log_index=0,
                price_yes=0.40,
                usd_amount=40.0,
                token="YES",
                taker="W",
                maker="0xmm-a",
                event_date=JAN_EVENT_DATE,
            )
        ],
        schema=TAPE_SCHEMA,
    )


def test_a_markets_edit_changes_the_data_version(
    forward_fixture: dict, tmp_path: Path
) -> None:
    """Blocker-1: ``resolved_ts`` comes from the markets table, so it is hashed.

    The same path rewritten with one more row is the same paths with different
    content — the version must move with it, or two different ``resolved_ts``
    outputs would share one version.
    """
    settlement_path = _naked_settlement(tmp_path / "settlement_markets.parquet")
    tape = _one_resolving_buy()
    markets = _markets_file(
        tmp_path / "markets.parquet",
        [
            {
                "condition_id": "c01",
                "end_date": datetime(2025, 1, 5, tzinfo=timezone.utc),
            }
        ],
    )

    first = forward_returns(
        _single_month_panel("W"),
        tape,
        settlement_path=settlement_path,
        markets_path=markets,
    )
    assert first.get_column("markets_path").unique().to_list() == [str(markets)]
    assert first.get_column("data_version").unique().to_list()[0].startswith(
        "sha256:"
    )

    _markets_file(
        markets,
        [
            {
                "condition_id": "c01",
                "end_date": datetime(2025, 1, 5, tzinfo=timezone.utc),
            },
            {
                "condition_id": "c99",
                "end_date": datetime(2025, 1, 6, tzinfo=timezone.utc),
            },
        ],
    )
    edited = forward_returns(
        _single_month_panel("W"),
        tape,
        settlement_path=settlement_path,
        markets_path=markets,
    )

    assert (
        edited.get_column("data_version")[0]
        != first.get_column("data_version")[0]
    )
    assert edited.get_column("markets_path").unique().to_list() == [str(markets)]

    # Omitted, the configured table is named — never an anonymous default.
    default = forward_returns(
        _single_month_panel("W"), tape, settlement_path=settlement_path
    )
    assert default.get_column("markets_path").unique().to_list() == [
        str(config.MARKETS)
    ]


def test_a_custom_markets_path_moves_the_resolution_instant(
    forward_fixture: dict, tmp_path: Path
) -> None:
    """Major-4: the caller's markets table decides when the outcome is known.

    ``end_date`` after the fill and after ``event_date + 1 day`` is the latest
    bound on knowability.  Early, the January window settles the position; late,
    the same fill's outcome is not knowable inside the window, so nothing is
    marked — the ambient table never overrides the one the caller passed.
    """
    settlement_path = _naked_settlement(tmp_path / "settlement_window.parquet")
    tape = tmp_path / "tape_window.parquet"
    _one_resolving_buy().write_parquet(tape)

    early = _markets_file(
        tmp_path / "markets_early.parquet",
        [
            {
                "condition_id": "c01",
                "end_date": datetime(2025, 1, 5, tzinfo=timezone.utc),
            }
        ],
    )
    late = _markets_file(
        tmp_path / "markets_late.parquet",
        [
            {
                "condition_id": "c01",
                "end_date": datetime(2025, 2, 20, tzinfo=timezone.utc),
            }
        ],
    )

    settled = forward_returns(
        _single_month_panel("W"),
        tape,
        settlement_path=settlement_path,
        markets_path=early,
    )
    assert settled.get_column("markets_path").unique().to_list() == [str(early)]
    settled_row = settled.filter(pl.col("cohort") == "active_10k").row(0, named=True)
    # 100 YES at 0.40 settling at 0.0: the position is marked at -40 USD.
    assert settled_row["forward_notional_usd"] == pytest.approx(40.0)
    assert settled_row["forward_pnl_usd"] == pytest.approx(-40.0)

    unresolved = forward_returns(
        _single_month_panel("W"),
        tape,
        settlement_path=settlement_path,
        markets_path=late,
    )
    assert unresolved.get_column("markets_path").unique().to_list() == [str(late)]
    unresolved_row = unresolved.filter(pl.col("cohort") == "active_10k").row(
        0, named=True
    )
    # The fill is still exposure inside the window, but its outcome is not
    # knowable until February, so there is no settlement mark to book.
    assert unresolved_row["forward_notional_usd"] == pytest.approx(40.0)
    assert unresolved_row["forward_pnl_usd"] == pytest.approx(0.0)


def test_the_empty_aggregate_declares_the_populated_schema(
    forward_fixture: dict, tmp_path: Path
) -> None:
    """Min-1: the empty aggregate and a real one must agree column for column.

    ``_forward_aggregates`` returns ``_empty_forward_aggregates()`` when nothing
    resolves and its own projection otherwise; downstream code joins either
    frame, so a column declared on one and not the other is a schema mismatch
    waiting for an empty input.  ``forward_window_start`` is intentionally not
    an aggregate column — ``forward_returns`` stamps it after the join — and it
    must still be present in the final frame.
    """
    settlement_path = _naked_settlement(tmp_path / "settlement_aggregate.parquet")
    events = _load_events(_one_resolving_buy(), settlement_path=settlement_path)
    populated = _forward_aggregates(
        events, horizon_months=1, decision_delay_days=0
    )
    empty = _empty_forward_aggregates()

    assert populated.height > 0, "the fixture must produce a real aggregate row"
    assert empty.height == 0
    assert set(empty.columns) == set(populated.columns)
    assert dict(empty.schema) == dict(populated.schema)
    assert "forward_window_start" not in empty.columns

    forward = forward_returns(
        _single_month_panel("W"),
        _one_resolving_buy(),
        settlement_path=settlement_path,
    )
    assert forward.columns == list(FORWARD_COLUMNS)
    assert {"forward_window_start", "forward_window_end"} <= set(forward.columns)
    assert forward["forward_window_start"].null_count() == 0


#: ``late01`` settles on 20 February; its last print is five weeks after that.
LATE_RESOLUTION_TS = datetime(2025, 2, 20, 12, 0, tzinfo=timezone.utc)

_LATE_EVENT_SCHEMA = {
    "wallet": pl.Utf8,
    "condition_id": pl.Utf8,
    "token_symbol": pl.Utf8,
    "timestamp": pl.Int64,
    "resolved_ts": pl.Int64,
    "clv": pl.Float64,
    "exec_price": pl.Float64,
    "signed_tokens": pl.Float64,
    "token_settlement": pl.Float64,
    "usd_amount": pl.Float64,
}


def _late_resolution_events() -> pl.DataFrame:
    """Two pairs: one printed after its own settlement, one inside the delay.

    ``L1`` buys 100 ``late01`` YES at 0.40 on 10 February (after the delayed
    January window opens on 5 February) and the market settles at 0.0 on 20
    February; a second 100-token buy prints on 25 March, *after* that
    settlement, so the pair's final state (200 tokens, 90 USD) is not the state
    at the January window end (100 tokens, 40 USD) and only the exact
    per-window replay books the right mark.  ``L2`` buys 50 ``late02`` YES at
    0.50 on 3 February — inside the calendar window, before the delayed start.
    """

    def event(wallet: str, condition: str, moment: datetime, *, price: float, tokens: float, resolved: datetime) -> dict:
        return {
            "wallet": wallet,
            "condition_id": condition,
            "token_symbol": "YES",
            "timestamp": int(moment.timestamp()),
            "resolved_ts": int(resolved.timestamp()),
            "clv": None,
            "exec_price": price,
            "signed_tokens": tokens,
            "token_settlement": 0.0,
            "usd_amount": tokens * price,
        }

    return pl.DataFrame(
        [
            event(
                "L1",
                "late01",
                datetime(2025, 2, 10, 10, 0, tzinfo=timezone.utc),
                price=0.40,
                tokens=100.0,
                resolved=LATE_RESOLUTION_TS,
            ),
            event(
                "L1",
                "late01",
                datetime(2025, 3, 25, 10, 0, tzinfo=timezone.utc),
                price=0.50,
                tokens=100.0,
                resolved=LATE_RESOLUTION_TS,
            ),
            event(
                "L2",
                "late02",
                datetime(2025, 2, 3, 10, 0, tzinfo=timezone.utc),
                price=0.50,
                tokens=50.0,
                resolved=datetime(2025, 2, 20, 12, 0, tzinfo=timezone.utc),
            ),
        ],
        schema=_LATE_EVENT_SCHEMA,
    )


def _marks_by_month(delay: int) -> dict[int, float]:
    prepared = _prepared_forward(_late_resolution_events())
    bucket = prepared.drop("wallet", "_bucket").rename({"_wallet_key": "wallet"})
    _, marks = _bucket_aggregates(
        bucket,
        horizon_months=1,
        decision_delay_days=delay,
        months=range(DEC_MONTH_INDEX, DEC_MONTH_INDEX + 4),
    )
    frames = marks or []
    totals: dict[int, float] = {}
    for frame in frames:
        for row in frame.select("month_index", "forward_mark_usd").to_dicts():
            # ``_forward_aggregates`` sums the per-month mark frames; do the
            # same so two pairs settling in one month are one number.
            month = int(row["month_index"])
            totals[month] = totals.get(month, 0.0) + float(row["forward_mark_usd"])
    return totals


def test_a_late_resolution_marks_only_the_window_that_holds_it() -> None:
    """The post-settlement print replays each window instead of the final state.

    The February settlement falls inside the January window, whose delayed start
    is 5 February: 100 tokens bought for 40 USD are held at its end, so January
    carries exactly -40 USD.  The final state — 200 tokens bought for 90 USD
    after the March re-buy — would book -90 USD in that window, so the value
    proves the per-window replay ran.  February opens after the settlement and
    has no settled position, and December has no trade at all: neither carries a
    mark.  Without the delay ``L2`` also marks -25 USD in January (-65 total),
    which is what makes the delay observable.
    """
    delayed = _marks_by_month(5)
    assert delayed == {DEC_MONTH_INDEX + 1: pytest.approx(-40.0)}

    undelayed = _marks_by_month(0)
    assert undelayed[DEC_MONTH_INDEX + 1] == pytest.approx(-65.0)
    assert DEC_MONTH_INDEX not in undelayed
    assert DEC_MONTH_INDEX + 2 not in undelayed


def test_the_empty_fill_part_declares_the_full_bucket_schema(
    forward_fixture: dict, tmp_path: Path
) -> None:
    """Minor-2: an empty bucket part must carry every column the join needs.

    ``_forward_aggregates`` concatenates the per-bucket fill parts and then
    joins them against the settlement marks; the empty part is the frame that
    stands in when no bucket produced rows, so its schema has to match a real
    bucket's column for column — a missing ``forward_notional_usd`` (or any of
    the forward columns) is a ``ColumnNotFoundError``, not an empty result.
    """
    settlement_path = _naked_settlement(tmp_path / "settlement_empty_part.parquet")
    events = _load_events(
        _one_resolving_buy(), settlement_path=settlement_path
    )
    prepared = _prepared_forward(events)
    bucket = prepared.drop("wallet", "_bucket").rename({"_wallet_key": "wallet"})
    fill_part, marks = _bucket_aggregates(
        bucket,
        horizon_months=1,
        decision_delay_days=0,
        months=range(DEC_MONTH_INDEX, DEC_MONTH_INDEX + 2),
    )
    assert fill_part.height > 0, "the bucket must produce a real fill row"
    assert marks, "the bucket must produce a settlement mark"

    empty = _empty_forward_fill_part()
    assert empty.height == 0
    assert empty.columns == fill_part.columns
    assert dict(empty.schema) == dict(fill_part.schema)
    # The columns the aggregate's own join/fill_null step reads by name.
    for column in (
        "forward_fills",
        "forward_naked_sells",
        "forward_n_fully_naked_sells",
        "forward_naked_tokens",
        "forward_naked_notional_usd",
        "_sell_notional_usd",
        "forward_notional_usd",
        "forward_realised_usd",
        "forward_clv_weighted",
        "forward_clv_notional",
    ):
        assert column in empty.columns


# ---------------------------------------------------------------------------
# A named markets table: panel round trip, projected read, cache basis
# ---------------------------------------------------------------------------


def _persisted_panel(fixture: dict, markets: Path, tmp_path: Path) -> pl.DataFrame:
    """Build the panel from a named markets table and read it back from disk.

    The runner's second phase reads the panel from parquet, so the provenance
    columns — ``markets_path`` included — have to survive the round trip for
    ``_check_panel_provenance`` to still see the table the panel was built on.
    """
    panel = build_wallet_month_panel(
        tape_path=fixture["tape"],
        settlement_path=fixture["settlement"],
        markets_path=markets,
    )
    path = tmp_path / "panel_round_trip.parquet"
    panel.write_parquet(path)
    return pl.read_parquet(path)


def test_a_persisted_panel_names_the_markets_table_it_was_built_on(
    forward_fixture: dict, tmp_path: Path
) -> None:
    """Major-1: the builder takes the markets table ``forward_returns`` takes.

    Before the fix the builder had no ``markets_path``, so a panel always
    recorded ``config.MARKETS`` and any other table was refused by
    ``_check_panel_provenance`` — the new input was unusable on a persisted
    panel.  Built and passed the same way, the round trip is accepted.
    """
    markets = _markets_file(
        tmp_path / "markets_panel.parquet",
        [
            {
                "condition_id": "c01",
                "end_date": datetime(2025, 1, 5, tzinfo=timezone.utc),
            }
        ],
    )
    panel = _persisted_panel(forward_fixture, markets, tmp_path)
    assert panel.get_column("markets_path").unique().to_list() == [str(markets)]

    forward = forward_returns(
        panel,
        forward_fixture["tape"],
        settlement_path=forward_fixture["settlement"],
        markets_path=markets,
    )
    assert forward.height > 0
    assert forward.get_column("markets_path").unique().to_list() == [str(markets)]
    # Provenance still agrees after the round trip, so the forward frame keeps
    # the panel's own version instead of being refused.
    assert forward.get_column("data_version").unique().to_list() == (
        panel.get_column("data_version").unique().to_list()
    )


def test_the_explicit_markets_read_projects_only_the_resolution_columns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Major-3: the markets table is read at two columns, never full width.

    The file carries only ``condition_id``/``end_date`` — the columns
    ``_resolution_times`` reads — so a full-width read of the real table is
    provably unnecessary, and the projection is asserted on the read itself.
    """
    markets = _markets_file(
        tmp_path / "markets_projected.parquet",
        [
            {
                "condition_id": "c01",
                "end_date": datetime(2025, 1, 5, tzinfo=timezone.utc),
            }
        ],
    )
    assert sorted(pl.read_parquet_schema(markets)) == ["condition_id", "end_date"]

    reads: list[tuple[str, list[str] | None]] = []
    real_read = pl.read_parquet

    def spy(path, *args, **kwargs):
        reads.append((str(path), kwargs.get("columns")))
        return real_read(path, *args, **kwargs)

    monkeypatch.setattr(pl, "read_parquet", spy)
    settlement_path = _naked_settlement(tmp_path / "settlement_projected.parquet")
    forward = forward_returns(
        _single_month_panel("W"),
        _one_resolving_buy(),
        settlement_path=settlement_path,
        markets_path=markets,
    )
    assert forward.height > 0, "the projected read must still resolve c01"
    markets_reads = [
        columns for path, columns in reads if path == str(markets)
    ]
    assert markets_reads == [["condition_id", "end_date"]]


def _sentinel_cache(path: Path) -> Path:
    """A wallet-event cache holding one row no tape in these tests contains."""
    pl.DataFrame(
        [
            {
                "wallet": "CACHE_ONLY",
                "condition_id": "c01",
                "timestamp": int(JAN_FILL_TS.timestamp()),
                "usd_amount": 10.0,
                "clv": 0.0,
                "token_settlement": 0.0,
                "exec_price": 0.5,
                "signed_tokens": 20.0,
                "resolved_ts": int(JAN_ANCHOR_TS.timestamp()),
                "token_symbol": "YES",
            }
        ],
        schema={
            "wallet": pl.Utf8,
            "condition_id": pl.Utf8,
            "timestamp": pl.Int64,
            "usd_amount": pl.Float64,
            "clv": pl.Float64,
            "token_settlement": pl.Float64,
            "exec_price": pl.Float64,
            "signed_tokens": pl.Float64,
            "resolved_ts": pl.Int64,
            "token_symbol": pl.Utf8,
        },
    ).write_parquet(path)
    return path


def test_naming_the_configured_markets_table_keeps_the_event_cache(
    forward_fixture: dict, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Major-3 b: only a *different* basis may invalidate the event cache.

    The cache already carries the ``resolved_ts`` the ambient table produced,
    so naming that same table — a path spelling of ``config.MARKETS`` — must
    not throw it away; naming another table must, because its rows would be
    labelled with a resolution instant it never derived.
    """
    cache = _sentinel_cache(tmp_path / "tape_events.parquet")
    monkeypatch.setattr(
        walkforward_module, "_event_cache_path", lambda **_: cache
    )
    tape = forward_fixture["tape"]
    settlement = forward_fixture["settlement"]

    def wallets(markets_path) -> list[str]:
        frame = _load_events(
            tape, settlement_path=settlement, markets_path=markets_path
        )
        return frame.get_column("wallet").unique().to_list()

    # Omitted: the cache is consulted, exactly as before.
    assert wallets(None) == ["CACHE_ONLY"]
    # Named, but the same table: still the cache.
    assert wallets(Path(config.MARKETS)) == ["CACHE_ONLY"]
    # Another table: recomputed from the tape, never the cached rows.
    other = _markets_file(
        tmp_path / "markets_other.parquet",
        [
            {
                "condition_id": "c01",
                "end_date": datetime(2025, 1, 5, tzinfo=timezone.utc),
            }
        ],
    )
    recomputed = wallets(other)
    assert "CACHE_ONLY" not in recomputed
    assert recomputed, "the tape path must still produce the real wallets"


def _load_walkforward_cli():
    path = Path(config.ROOT) / "scripts" / "build_trader_walkforward.py"
    spec = importlib.util.spec_from_file_location("htf_build_trader_walkforward", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_the_cli_accepts_a_markets_flag_and_forwards_it(
    forward_fixture: dict, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Major-1 b: ``--markets`` exists, defaults to the config, and is used.

    The panel phase is stubbed so the assertion is on the wiring only: the
    option's default, and the ``markets_path`` the builder is handed.
    """
    script = _load_walkforward_cli()
    parser = script.build_parser()
    assert parser.parse_args([]).markets is None

    markets = _markets_file(
        tmp_path / "markets_cli.parquet",
        [
            {
                "condition_id": "c01",
                "end_date": datetime(2025, 1, 5, tzinfo=timezone.utc),
            }
        ],
    )
    tape = tmp_path / "tape_cli.parquet"
    forward_fixture["tape"].write_parquet(tape)
    args = parser.parse_args(
        [
            "--tape",
            str(tape),
            "--settlement",
            str(forward_fixture["settlement"]),
            "--markets",
            str(markets),
            "--panel-cache",
            str(tmp_path / "panel.parquet"),
            "--panel-only",
        ]
    )
    assert args.markets == str(markets)

    captured: dict = {}

    def fake_panel(**kwargs) -> pl.DataFrame:
        captured.update(kwargs)
        return pl.DataFrame(
            {
                "wallet": ["W1"],
                "month": ["2024-12"],
                "data_version": ["sha256:cli-fixture"],
            }
        )

    monkeypatch.setattr(script, "build_wallet_month_panel", fake_panel)
    assert script.build_artifact(args) is None
    assert captured["markets_path"] == str(markets)
    assert captured["tape_path"] == str(tape)


# ---------------------------------------------------------------------------
# Gap-aware next-trading window mode
# ---------------------------------------------------------------------------

GAP_DECISION_LABEL = "2026-05"
GAP_DECISION_INDEX = 2026 * 12 + 5 - 1
GAP_DECISION_MONTH_END = datetime(
    2026, 5, 31, 23, 59, 59, 999999, tzinfo=timezone.utc
)
AUGUST_MONTH_END = datetime(2026, 8, 31, 23, 59, 59, 999999, tzinfo=timezone.utc)
SEPTEMBER_MONTH_END = datetime(
    2026, 9, 30, 23, 59, 59, 999999, tzinfo=timezone.utc
)


def _gap_panel(wallet: str = "G1") -> pl.DataFrame:
    """One hand-built member row at the 2026-05 month end.

    The gap tests need a decision month with a known forward window, not the
    eligibility floors, so every cohort flag is set and no source is named: a
    panel without provenance columns cannot disagree with the tape it is
    joined to.
    """
    return pl.DataFrame(
        {
            "wallet": [wallet],
            "month_index": pl.Series([GAP_DECISION_INDEX], dtype=pl.Int32),
            "month_end": [GAP_DECISION_MONTH_END],
            **{name: [True] for name in COHORT_NAMES},
        }
    )


def _gap_tape() -> tuple[pl.DataFrame, pl.DataFrame]:
    """One 2026 YES fill in each of June, July, August and September.

    Each fill is its own market, settles at 1.0 inside its own month, and is
    worth 100 USD of notional for 200 tokens bought at 0.50: a filled window
    therefore scores exactly +100 USD (ROI 1.0) per admitted fill.
    """
    rows: list[dict] = []
    settlements: list[dict] = []
    for offset, month in enumerate((6, 7, 8, 9)):
        moment = datetime(2026, month, 10, 10, 0, tzinfo=timezone.utc)
        condition = f"gap{offset:02d}"
        settlements.append(
            {
                "condition_id": condition,
                "yes_settlement": 1.0,
                "no_settlement": 0.0,
                "settled_ts_utc": moment + timedelta(days=1),
                "source": "synthetic_walkforward_gap_fixture",
            }
        )
        rows.append(
            _fill(
                condition_id=condition,
                moment=moment,
                log_index=0,
                price_yes=0.5,
                usd_amount=100.0,
                token="YES",
                taker="G1",
                maker=f"0xmm-{condition}",
                event_date=date(2026, month, 10),
            )
        )
    return pl.DataFrame(rows, schema=TAPE_SCHEMA), pl.DataFrame(settlements)


def _gap_forward(
    fixture: dict,
    *,
    horizon_months: int = 2,
    outcome_months: dict | None = None,
) -> pl.DataFrame:
    """``forward_returns`` on the gap tape, with the fixture's config pinned."""
    tape, settlements = _gap_tape()
    settlement_path = fixture["tmp"] / "gap_settlement.parquet"
    settlements.write_parquet(settlement_path)
    return forward_returns(
        _gap_panel(),
        tape,
        settlement_path=settlement_path,
        horizon_months=horizon_months,
        window_mode="next_trading",
        outcome_months=outcome_months
        if outcome_months is not None
        else {GAP_DECISION_LABEL: ["2026-08", "2026-09"]},
    )


def _gap_row(frame: pl.DataFrame) -> dict:
    rows = frame.filter(
        (pl.col("wallet") == "G1") & (pl.col("cohort") == "active_10k")
    ).to_dicts()
    assert len(rows) == 1, rows
    return rows[0]


def test_next_trading_maps_may_to_august_and_september(
    forward_fixture: dict,
) -> None:
    """A gap month is skipped: only the listed outcome months may score.

    The 2026-05 decision's contiguous window would be June and July; the
    mapping names August and September instead, so the June and July fills in
    the very same tape must not enter the window while the August and September
    fills must.
    """
    row = _gap_row(_gap_forward(forward_fixture))
    assert row["forward_fills"] == 2
    assert row["forward_notional_usd"] == pytest.approx(200.0)
    assert row["forward_roi"] == pytest.approx(1.0)
    assert row["forward_window_start"] == GAP_DECISION_MONTH_END
    assert row["forward_window_end"] == SEPTEMBER_MONTH_END


def test_next_trading_empty_outcome_month_is_censored(
    forward_fixture: dict,
) -> None:
    """Listed months without a fill stay null, never a fabricated zero.

    October and November hold no fill, so the window has no evidence: the fill
    count is 0 (a count of admitted fills is a real number) while notional, PnL,
    ROI and CLV stay null.
    """
    row = _gap_row(
        _gap_forward(
            forward_fixture,
            outcome_months={GAP_DECISION_LABEL: ["2026-10", "2026-11"]},
        )
    )
    assert row["forward_fills"] == 0
    assert row["forward_notional_usd"] is None
    assert row["forward_pnl_usd"] is None
    assert row["forward_roi"] is None
    assert row["forward_clv"] is None
    assert row["forward_window_start"] == GAP_DECISION_MONTH_END
    assert row["forward_window_end"] == datetime(
        2026, 11, 30, 23, 59, 59, 999999, tzinfo=timezone.utc
    )


def test_next_trading_is_deterministic(forward_fixture: dict) -> None:
    """Two calls on the same sources and mapping produce identical frames."""
    tape, settlements = _gap_tape()
    settlement_path = (
        forward_fixture["tmp"] / "gap_determinism_settlement.parquet"
    )
    settlements.write_parquet(settlement_path)
    panel = _gap_panel()
    kwargs = {
        "horizon_months": 2,
        "window_mode": "next_trading",
        "outcome_months": {GAP_DECISION_LABEL: ["2026-08", "2026-09"]},
    }
    assert_frame_equal(
        forward_returns(panel, tape, settlement_path=settlement_path, **kwargs),
        forward_returns(panel, tape, settlement_path=settlement_path, **kwargs),
    )


AUGUST_DECISION_INDEX = 2026 * 12 + 8 - 1


def test_next_trading_selects_the_cohort_at_the_decision_month(
    forward_fixture: dict,
) -> None:
    """A gap-aware window must not read the cohort flag at an outcome month.

    The member is in every cohort at 2026-08 but in none at 2026-05.  If the
    window selected members at the outcome month, the 2026-05 decision would
    wrongly acquire a row; selecting at the decision month leaves it absent.
    """
    tape, settlements = _gap_tape()
    settlement_path = forward_fixture["tmp"] / "gap_leakage_settlement.parquet"
    settlements.write_parquet(settlement_path)
    panel = pl.DataFrame(
        {
            "wallet": ["G1", "G1"],
            "month_index": [GAP_DECISION_INDEX, AUGUST_DECISION_INDEX],
            "month_end": [GAP_DECISION_MONTH_END, AUGUST_MONTH_END],
            **{name: [False, True] for name in COHORT_NAMES},
        }
    )
    frame = forward_returns(
        panel,
        tape,
        settlement_path=settlement_path,
        horizon_months=2,
        window_mode="next_trading",
        outcome_months={GAP_DECISION_LABEL: ["2026-08", "2026-09"]},
    )
    may = frame.filter(
        (pl.col("month_end") == GAP_DECISION_MONTH_END)
        & (pl.col("cohort") == "active_10k")
    )
    assert may.is_empty()
    august = frame.filter(
        (pl.col("month_end") == AUGUST_MONTH_END)
        & (pl.col("cohort") == "active_10k")
    )
    assert august.height == 1


def test_next_trading_rejects_bad_arguments(forward_fixture: dict) -> None:
    """Every malformed mapping is refused before a window is built."""
    tape, settlements = _gap_tape()
    settlement_path = forward_fixture["tmp"] / "gap_reject_settlement.parquet"
    settlements.write_parquet(settlement_path)
    panel = _gap_panel()

    def call(**kwargs) -> pl.DataFrame:
        return forward_returns(
            panel, tape, settlement_path=settlement_path, **kwargs
        )

    with pytest.raises(ValueError, match="window_mode"):
        call(window_mode="calendar")
    with pytest.raises(ValueError, match="outcome_months"):
        call(outcome_months={GAP_DECISION_LABEL: ["2026-08", "2026-09"]})
    with pytest.raises(ValueError, match="non-empty outcome_months"):
        call(window_mode="next_trading")
    with pytest.raises(ValueError, match="2026-13"):
        call(
            window_mode="next_trading",
            horizon_months=2,
            outcome_months={GAP_DECISION_LABEL: ["2026-13", "2026-09"]},
        )
    with pytest.raises(ValueError, match="2026-9"):
        call(
            window_mode="next_trading",
            horizon_months=2,
            outcome_months={
                GAP_DECISION_LABEL: ["2026-08", "2026-9"]
            },
        )
    with pytest.raises(ValueError, match="horizon_months"):
        call(
            window_mode="next_trading",
            horizon_months=2,
            outcome_months={GAP_DECISION_LABEL: ["2026-08"]},
        )
    with pytest.raises(ValueError, match="2026-04"):
        call(
            window_mode="next_trading",
            horizon_months=2,
            outcome_months={"2026-04": ["2026-08", "2026-09"]},
        )
    with pytest.raises(ValueError, match="2026-08"):
        call(
            window_mode="next_trading",
            horizon_months=2,
            outcome_months={
                GAP_DECISION_LABEL: ["2026-09", "2026-08"]
            },
        )
    with pytest.raises(ValueError, match="2026-05"):
        call(
            window_mode="next_trading",
            horizon_months=2,
            outcome_months={
                GAP_DECISION_LABEL: ["2026-05", "2026-09"]
            },
        )


# ---------------------------------------------------------------------------
# Custom cohort names (rolling cohort pilot)
# ---------------------------------------------------------------------------


def _gap_panel_with_rolling_member() -> pl.DataFrame:
    """Two members at the gap decision month plus a ``rolling_member`` flag.

    ``G1`` owns every fill on the gap tape; ``G2`` has no fill at all, so its
    forward window is empty and must stay null rather than scoring a zero.
    """
    return pl.DataFrame(
        {
            "wallet": ["G1", "G2"],
            "month_index": pl.Series(
                [GAP_DECISION_INDEX, GAP_DECISION_INDEX], dtype=pl.Int32
            ),
            "month_end": [GAP_DECISION_MONTH_END, GAP_DECISION_MONTH_END],
            **{name: [True, True] for name in COHORT_NAMES},
            "rolling_member": [True, True],
        }
    )


def _gap_sources(fixture: dict, name: str) -> tuple[pl.DataFrame, Path]:
    tape, settlements = _gap_tape()
    settlement_path = fixture["tmp"] / name
    settlements.write_parquet(settlement_path)
    return tape, settlement_path


def test_forward_returns_accepts_a_custom_cohort(
    forward_fixture: dict,
) -> None:
    """A supplied cohort name is unpivoted and a fillless member stays null."""
    tape, settlement_path = _gap_sources(
        forward_fixture, "gap_custom_cohort_settlement.parquet"
    )
    frame = forward_returns(
        _gap_panel_with_rolling_member(),
        tape,
        settlement_path=settlement_path,
        horizon_months=2,
        window_mode="next_trading",
        outcome_months={GAP_DECISION_LABEL: ["2026-08", "2026-09"]},
        cohort_names=("active_10k", "rolling_member"),
    )
    assert sorted(frame.get_column("cohort").unique().to_list()) == [
        "active_10k",
        "rolling_member",
    ]
    assert frame.height == 4
    g1 = frame.filter(
        (pl.col("wallet") == "G1") & (pl.col("cohort") == "rolling_member")
    ).to_dicts()
    assert len(g1) == 1, g1
    assert g1[0]["forward_fills"] == 2
    assert g1[0]["forward_roi"] == pytest.approx(1.0)
    g2 = frame.filter(
        (pl.col("wallet") == "G2") & (pl.col("cohort") == "rolling_member")
    ).to_dicts()
    assert len(g2) == 1, g2
    assert g2[0]["forward_fills"] == 0
    assert g2[0]["forward_roi"] is None
    assert g2[0]["forward_pnl_usd"] is None


def test_forward_returns_default_cohorts_are_unchanged(
    forward_fixture: dict,
) -> None:
    """An extra panel column changes nothing when ``cohort_names`` is omitted."""
    tape, settlement_path = _gap_sources(
        forward_fixture, "gap_default_cohort_settlement.parquet"
    )
    kwargs = {
        "settlement_path": settlement_path,
        "horizon_months": 2,
        "window_mode": "next_trading",
        "outcome_months": {GAP_DECISION_LABEL: ["2026-08", "2026-09"]},
    }
    panel = _gap_panel_with_rolling_member()
    assert_frame_equal(
        forward_returns(panel, tape, **kwargs),
        forward_returns(panel.drop("rolling_member"), tape, **kwargs),
    )


def test_forward_returns_rejects_bad_cohort_names(
    forward_fixture: dict,
) -> None:
    """Unknown and duplicated cohort names are refused before any load."""
    tape, settlement_path = _gap_sources(
        forward_fixture, "gap_bad_cohort_settlement.parquet"
    )
    panel = _gap_panel_with_rolling_member()

    def call(**kwargs) -> pl.DataFrame:
        return forward_returns(
            panel,
            tape,
            settlement_path=settlement_path,
            horizon_months=2,
            window_mode="next_trading",
            outcome_months={GAP_DECISION_LABEL: ["2026-08", "2026-09"]},
            **kwargs,
        )

    with pytest.raises(ValueError, match="not_a_cohort"):
        call(cohort_names=("active_10k", "not_a_cohort"))
    with pytest.raises(ValueError, match="duplicate"):
        call(cohort_names=("active_10k", "active_10k"))
