"""Deterministic synthetic fixtures for edge v2 (DESIGN_V2 §3).

Pure numpy/polars; no network, no sibling repo, no var/.  Every draw comes from
``numpy.random.default_rng(seed)``, so a fixed seed gives identical frames.
"""

from __future__ import annotations

import numpy as np
import polars as pl

from backend.data.copy_trade.edge import contracts as C

# 2026-01-01T00:00:00Z and the length of January in seconds.
_EPOCH_2026_01 = 1767225600
_JANUARY_S = 31 * 86400


def synthetic_lots(
    pi: float,
    mu: float,
    n_wallets: int,
    lots_per_wallet: int,
    seed: int,
) -> pl.DataFrame:
    """Wallet lots with a planted two-group structure.

    Each wallet is skilled with probability ``pi``.  A skilled wallet's lot has
    ``y ~ Bernoulli(clip(price + mu, 0.01, 0.99))``; any other wallet's lot has
    ``y ~ Bernoulli(price)``.  ``price ~ Uniform(0.1, 0.9)``.  A wallet's lots are split
    into matches of 1-3 lots each.  All timestamps fall inside January 2026 and each lot
    resolves one hour after it is placed.

    Returns LOTS_SCHEMA columns plus ``fee`` (0.0) and ``planted_skilled`` (Boolean, per lot).
    """

    rng = np.random.default_rng(seed)
    skilled_by_wallet = rng.random(n_wallets) < pi
    cols: dict[str, list] = {name: [] for name in [*C.LOTS_SCHEMA, "fee", "planted_skilled"]}
    for w in range(n_wallets):
        wallet = f"0xw{w:05d}"
        skilled = bool(skilled_by_wallet[w])
        remaining = lots_per_wallet
        m = 0
        while remaining > 0:
            k = min(int(rng.integers(1, 4)), remaining)
            remaining -= k
            match_key = f"match-{w:05d}-{m:03d}"
            m += 1
            for _ in range(k):
                price = float(rng.uniform(0.1, 0.9))
                p_true = min(max(price + mu, 0.01), 0.99) if skilled else price
                y = float(rng.random() < p_true)
                ts = _EPOCH_2026_01 + int(rng.integers(0, _JANUARY_S - 3600))
                cols["wallet"].append(wallet)
                cols["token_key"].append(f"cond-{match_key}:YES")
                cols["match_key"].append(match_key)
                cols["ts_s"].append(ts)
                cols["price"].append(price)
                cols["usd"].append(10.0)
                cols["y"].append(y)
                cols["resolved_ts_s"].append(ts + 3600)
                cols["edge"].append(y - price)
                cols["follower_edge"].append(y - price)  # fee 0, delay 0 in the fixture
                cols["fee"].append(0.0)
                cols["planted_skilled"].append(skilled)
    schema = {**C.LOTS_SCHEMA, "fee": pl.Float64, "planted_skilled": pl.Boolean}
    return pl.DataFrame(cols, schema=schema)


def synthetic_picture(
    kappa_s: dict[str, float],
    gamma: float,
    rho_s: float,
    n_events: int,
    seed: int,
) -> pl.DataFrame:
    """Event x delay rows generated from the DESIGN_V2 distortion model.

    Per event: ``price_before = p0 ~ Uniform(0.1, 0.9)``, ``size_usd ~ Uniform(10, 500)``,
    ``own_edge_shrunk ~ Uniform(0, 0.05)``, moment type drawn from C.MOMENT_TYPES with
    probabilities (0.6, 0.2, 0.2).  True edge ``delta ~ N(own_edge_shrunk, 0.02^2)``.
    Absorption ``A = 1 - exp(-x / kappa_s[moment])``; ripple ``gamma * size * exp(-x / rho_s)``;
    ``price_at = clip(p0 + A * delta + ripple, 0.01, 0.99)``.  The outcome is
    ``y ~ Bernoulli(clip(p0 + delta, 0.01, 0.99))`` and ``gap_left = y - price_at``.
    Delays are C.PICTURE_DELAYS_S (seconds).  ``kappa_s`` must contain every moment type.

    Returns columns: event_id, delay_s, moment_type, own_edge_shrunk, size_usd,
    price_before, price_at, gap_left, y.  Event-major row order.
    """

    rng = np.random.default_rng(seed)
    n = int(n_events)
    delays = np.asarray(C.PICTURE_DELAYS_S, dtype=float)
    n_d = delays.size

    p0 = rng.uniform(0.1, 0.9, n)
    size = rng.uniform(10.0, 500.0, n)
    own = rng.uniform(0.0, 0.05, n)
    moment_idx = rng.choice(len(C.MOMENT_TYPES), size=n, p=[0.6, 0.2, 0.2])
    delta = own + rng.normal(0.0, 0.02, n)
    y = (rng.random(n) < np.clip(p0 + delta, 0.01, 0.99)).astype(float)

    kappa_arr = np.array([kappa_s[m] for m in C.MOMENT_TYPES], dtype=float)
    kappa_e = kappa_arr[moment_idx][:, None]
    x = np.broadcast_to(delays[None, :], (n, n_d))
    absorbed = 1.0 - np.exp(-x / kappa_e)
    ripple = gamma * size[:, None] * np.exp(-x / rho_s)
    price_at = np.clip(p0[:, None] + absorbed * delta[:, None] + ripple, 0.01, 0.99)
    gap_left = y[:, None] - price_at

    event_ids = np.repeat(np.array([f"ev{i:06d}" for i in range(n)]), n_d)
    return pl.DataFrame(
        {
            "event_id": event_ids,
            "delay_s": x.reshape(-1).astype(np.int64),
            "moment_type": np.repeat(np.array(C.MOMENT_TYPES)[moment_idx], n_d),
            "own_edge_shrunk": np.repeat(own, n_d),
            "size_usd": np.repeat(size, n_d),
            "price_before": np.repeat(p0, n_d),
            "price_at": price_at.reshape(-1),
            "gap_left": gap_left.reshape(-1),
            "y": np.repeat(y, n_d),
        },
        schema={
            "event_id": pl.Utf8,
            "delay_s": pl.Int64,
            "moment_type": pl.Utf8,
            "own_edge_shrunk": pl.Float64,
            "size_usd": pl.Float64,
            "price_before": pl.Float64,
            "price_at": pl.Float64,
            "gap_left": pl.Float64,
            "y": pl.Float64,
        },
    )
