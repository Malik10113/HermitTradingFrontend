"""Frozen contracts for the entry-attribution study (skeleton smoke test).

Pins the public names, dataclass fields and call signatures that the wave-1
modules and the wave-2 runner share.  Behaviour is covered by the per-module
tests; this file must stay import-only and data-free.
"""

from __future__ import annotations

import inspect

from backend.data.copy_trade import attribution, wallet_history


def test_attribution_constants_and_signatures() -> None:
    assert attribution.LOGIT_CLAMP == 1e-6
    assert attribution.DECILE_COUNT == 10
    assert attribution.PRICE_BUCKET_EDGES == (0.0, 0.1, 0.25, 0.5, 0.75, 0.9, 1.0)
    assert attribution.RESOLVED_EXIT_KINDS == ("settlement", "wallet_sell")

    assert list(inspect.signature(attribution.logit).parameters) == ["price", "clamp"]
    assert list(inspect.signature(attribution.logit_change).parameters) == [
        "entry_price",
        "signal_price",
    ]
    assert list(
        inspect.signature(attribution.price_deterioration_bps).parameters
    ) == ["entry_price", "signal_price"]
    assert list(inspect.signature(attribution.price_bucket).parameters) == [
        "price",
        "edges",
    ]
    assert list(inspect.signature(attribution.rank_deciles).parameters) == ["values"]
    assert list(inspect.signature(attribution.summarise_rows).parameters) == ["rows"]
    assert list(inspect.signature(attribution.group_by).parameters) == [
        "rows",
        "key",
        "order",
    ]


def test_wallet_history_contract() -> None:
    spec = wallet_history.HistorySpec()
    assert spec.min_settled_lots == 20
    assert spec.shrink_lots == 20.0
    assert spec.price_buckets == (0.0, 0.2, 0.4, 0.6, 0.8, 1.0)
    assert spec.window_seconds is None

    lot = wallet_history.WalletLot(
        wallet="w",
        resolved_ts=10,
        cost_usd=5.0,
        price=0.5,
        outcome=1.0,
        league="epl",
        condition_id="c",
        token_id=1,
        holding_seconds=60,
    )
    assert lot.outcome == 1.0

    sell = wallet_history.WalletSell(
        wallet="w",
        resolved_ts=10,
        shares=10.0,
        price=0.6,
        outcome=0.0,
        condition_id="c",
    )
    assert sell.shares == 10.0

    assert [field for field in wallet_history.WalletHistory.__dataclass_fields__] == [
        "settled_lots",
        "settlement_roi",
        "settlement_roi_shrunk",
        "brier",
        "calibration_error",
        "avg_holding_seconds",
        "sell_count",
        "sell_edge_per_share",
        "insufficient_history",
    ]
    assert list(inspect.signature(wallet_history.build_lots).parameters) == [
        "buys",
        "sells",
    ]
    assert list(
        inspect.signature(wallet_history.ExpandingWalletLedger.__init__).parameters
    ) == ["self", "lots", "sells", "spec"]
    assert list(
        inspect.signature(wallet_history.ExpandingWalletLedger.history).parameters
    ) == ["self", "wallet", "as_of_ts"]
