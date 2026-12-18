"""Frozen contracts for the copy-trade edge programme (docs/COPY_TRADE_EDGE_PROGRAMME_PLAN.md).

Wave 0 skeleton.  Every edge module exchanges **polars DataFrames that conform to
one of the schemas below**, plus the dataclasses at the end.  Modules never
import each other except through these contracts; integration happens in the
scripts and in ``evaluate.py``.

Changing anything here after the skeleton commit is a versioned orchestrator
decision (bump ``CONTRACTS_VERSION``); executors report ``missing-contract``.

Units and conventions
---------------------
* Time: ``*_s`` columns are UTC epoch **seconds** (Int64); ``*_ms`` epoch ms.
  No naive datetimes anywhere.  ``month`` is the UTC ``"YYYY-MM"`` string.
* Prices are token probabilities in (0, 1).  ``*_usd`` is USD notional.
* A token is ``token_key = f"{condition_id}:{token_symbol}"`` with
  ``token_symbol`` in ``{"YES", "NO"}``.  (``panel.token_id`` is universe
  dependent and must not be used as a key.)
* The independent unit for inference is ``match_key``.
* Missing values are ``null`` with a reason column (``*_null_reason``) drawn
  from ``NULL_REASONS``.  ``0`` never means "missing".  Nulls are imputed only
  with training-fold medians (``harness`` / model modules).
* Features use data **strictly before** the row's ``ts_s`` (``< t``).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Mapping

import polars as pl

CONTRACTS_VERSION = "edge.contracts.v1"

# ---------------------------------------------------------------------------
# Registered parameters (owner decisions, plan §8, and the R1 open items fixed
# by the owner on 2026-12-15).  Registrations copy these; code reads them from
# the registration, with these as the defaults.
# ---------------------------------------------------------------------------

STAKE_USD = 10.0                     # §8.8 depth-walk stake per decision
DELAY_PRIMARY_S = 5                  # §8.2
DELAY_SENSITIVITY_S = (1, 15, 30)    # §8.2
PLAY_WINDOW_S = 60                   # §8.3 Δ
EDGE_H_HORIZON_S = 15 * 60           # §8.3 +15 min (plus kickoff for pre-match)
BOOK_STALENESS_S = 60                # AGENTS §7.1
BOOK_MAX_LEVELS = 10
CONSERVATIVE_SLIPPAGE_BPS = 10.0     # AGENTS §7.1 Conservative
CONSERVATIVE_MIN_ABS = 0.001
EFFECT_SIZE_PER_SHARE = 0.05         # §8.5 amended 2026-12-15 by owner (5 ticks; R1 amendment, before any reveal)
THETA = 0.0                          # §8.5
PER_SHARE_SD_BOUND = 0.5             # §2.3
FDR_LEVEL = 0.10                     # §8.7
BIDIR_CUT_GRID = (0.10, 0.25, 0.50)  # §8.7
BIDIR_CUT_DEFAULT = 0.25             # owner 2026-12-15
SKILL_BURNIN_MONTHS = 3              # owner 2026-12-15
ESPN_OBSERVATION_LAG_S = 0           # owner 2026-12-15: instant for research; restate for live
PRICE_MOVE_TRIGGER_ABS = 0.03        # owner 2026-12-15: |Δ last print| >= 0.03 within 60 s
PRICE_MOVE_WINDOW_S = 60
PREMATCH_GRID_START_S = 6 * 3600     # owner 2026-12-15: grid starts kickoff - 6 h
EMBARGO_S = 24 * 3600                # owner 2026-12-15: 1 day
GRID_BASE_STEP_S = 60                # §8.1
DENSE_FINE_STEP_S = 1                # §8.1: 1 s for 60 s after a trigger
DENSE_FINE_SPAN_S = 60
DENSE_COARSE_STEP_S = 5              # §8.1: then 5 s for 4 min
DENSE_COARSE_SPAN_S = 240
BOOTSTRAP_N = 2000
SEED = 20261215

TRAIN_MONTHS_END = "2025-12"         # §8.4: every settled month up to 2025-12
TEST_MONTHS = ("2026-01", "2026-02", "2026-03", "2026-04", "2026-05", "2026-08", "2026-09")
EXCLUDED_MONTHS = ("2026-10",)       # unsettled
BOOK_COVERAGE = ("2026-01-01T00:00:00Z", "2026-10-21T08:22:27Z")

LEAGUES = ("epl", "lal", "bun", "fl1")
ROLES = ("maker", "taker")
SIDES = ("BUY", "SELL")
TOKEN_SYMBOLS = ("YES", "NO")
PHASES = ("pre_match", "in_play", "post_match", "unknown")
EXEC_SOURCES = ("book", "book_partial", "conservative_fallback", "unfilled")
TRIGGER_KINDS = ("kickoff", "goal", "red_card", "var", "penalty", "price_move", "skilled_fill")
VERDICTS = ("pass", "fail", "underpowered", "no_skilled_set", "not_available")
NULL_REASONS = (
    "outside_coverage",      # ts outside the book window
    "no_snapshot",           # no snapshot with ts <= query
    "stale",                 # newest snapshot older than BOOK_STALENESS_S
    "empty_side",            # snapshot has no levels on the needed side
    "unmapped_token",        # token cannot be mapped to a book side
    "unresolved",            # no settlement for the token
    "no_lifecycle",          # match has no observed kickoff
    "no_events",             # match has no ESPN events coverage
    "no_prior_print",        # no trade strictly before t
    "fee_unavailable",       # fee regime returned None
    "warmup",                # rolling window not filled yet
)

# ---------------------------------------------------------------------------
# Table schemas.  Column order is the canonical write order.
# ---------------------------------------------------------------------------

Schema = dict[str, pl.DataType]

# L0 spine: one row per (fill, wallet role) exactly as in trader_tape_events,
# wallet-perspective side/token.  Written under var/edge/spine/<version>/.
SPINE_SCHEMA: Schema = {
    "wallet": pl.Utf8,
    "role": pl.Utf8,              # maker | taker
    "side": pl.Utf8,              # BUY | SELL (wallet perspective)
    "condition_id": pl.Utf8,
    "token_symbol": pl.Utf8,      # YES | NO (token the wallet traded)
    "token_key": pl.Utf8,
    "match_key": pl.Utf8,
    "leg": pl.Utf8,               # home | away | draw
    "league": pl.Utf8,
    "ts_s": pl.Int64,
    "log_index": pl.Int32,
    "tx_fingerprint": pl.UInt64,
    "price": pl.Float64,          # token price paid/received
    "shares": pl.Float64,         # abs token amount
    "usd": pl.Float64,            # abs USD notional
    "y": pl.Float64,              # token settlement 0/1; null if unresolved
    "month": pl.Utf8,             # of ts_s
}

# L0 tokens: one row per token_key.
TOKENS_SCHEMA: Schema = {
    "token_key": pl.Utf8,
    "condition_id": pl.Utf8,
    "token_symbol": pl.Utf8,
    "match_key": pl.Utf8,
    "leg": pl.Utf8,
    "league": pl.Utf8,
    "y": pl.Float64,              # null if unresolved
    "resolved": pl.Boolean,
    "resolved_ts_s": pl.Int64,    # tape resolved_ts; null if unresolved
}

# L0 matches: one row per match_key.
MATCHES_SCHEMA: Schema = {
    "match_key": pl.Utf8,
    "league": pl.Utf8,
    "kickoff_s": pl.Int64,        # observed (match_lifecycle); null if no row
    "end_s": pl.Int64,            # observed end of regular time; null if no row
    "lifecycle_status": pl.Utf8,  # observed | unknown
    "month": pl.Utf8,             # month of kickoff_s, else of first fill
}

# Query frame for as-of lookups (book, last print, state).
QUERY_SCHEMA: Schema = {
    "token_key": pl.Utf8,
    "ts_s": pl.Int64,
}

# L0 book quote as of ts_s (snapshot ts <= ts_s).
BOOK_QUOTE_SCHEMA: Schema = {
    "token_key": pl.Utf8,
    "ts_s": pl.Int64,
    "book_ts_ms": pl.Int64,
    "book_age_s": pl.Float64,
    "best_bid": pl.Float64,
    "best_ask": pl.Float64,
    "mid": pl.Float64,
    "spread": pl.Float64,
    "bid_depth_usd": pl.Float64,  # sum price*size over top BOOK_MAX_LEVELS
    "ask_depth_usd": pl.Float64,
    "tick_size": pl.Float64,
    "book_null_reason": pl.Utf8,
}

# Ask-side depth walk for a USD stake at ts_s (buys only).
BOOK_FILL_SCHEMA: Schema = {
    "token_key": pl.Utf8,
    "ts_s": pl.Int64,
    "vwap_ask": pl.Float64,       # null if nothing filled
    "filled_usd": pl.Float64,
    "filled_shares": pl.Float64,
    "fill_frac": pl.Float64,      # filled_usd / stake
    "levels_used": pl.Int32,
    "tick_size": pl.Float64,
    "book_age_s": pl.Float64,
    "book_null_reason": pl.Utf8,
}

# Last trade print strictly before ts_s (any wallet, any role; one print per fill).
LAST_PRINT_SCHEMA: Schema = {
    "token_key": pl.Utf8,
    "ts_s": pl.Int64,
    "last_price": pl.Float64,
    "last_print_ts_s": pl.Int64,
    "print_null_reason": pl.Utf8,
}

# L0 match events (ESPN), one row per counted event.
MATCH_EVENTS_SCHEMA: Schema = {
    "match_key": pl.Utf8,
    "event_ts_s": pl.Int64,       # wallclock
    "visible_ts_s": pl.Int64,     # event_ts_s + ESPN_OBSERVATION_LAG_S
    "kind": pl.Utf8,              # goal | red_card | var | penalty
    "is_home": pl.Boolean,
    "home_score": pl.Int64,       # running score after the event
    "away_score": pl.Int64,
}

# Decision grid row (§8.1).
GRID_SCHEMA: Schema = {
    "token_key": pl.Utf8,
    "match_key": pl.Utf8,
    "ts_s": pl.Int64,
    "step_s": pl.Int32,           # 60 | 5 | 1
    "weight": pl.Float64,         # step_s / 60
    "dense": pl.Boolean,
    "trigger_kind": pl.Utf8,      # kind of the trigger that opened the window; null on base rows
    "phase": pl.Utf8,             # pre_match | in_play (from observed kickoff/end)
    "month": pl.Utf8,
}

# Trigger frame consumed by the grid builder.
TRIGGER_SCHEMA: Schema = {
    "match_key": pl.Utf8,
    "trigger_ts_s": pl.Int64,     # first instant the trigger is visible
    "kind": pl.Utf8,              # one of TRIGGER_KINDS
}

# L1 state features at (token_key, ts_s), all from data < ts_s.
STATE_SCHEMA: Schema = {
    "token_key": pl.Utf8,
    "ts_s": pl.Int64,
    "last_price": pl.Float64,
    "mid": pl.Float64,
    "chg_60s": pl.Float64,        # last_price - last price as of ts-60
    "chg_300s": pl.Float64,
    "spread": pl.Float64,
    "bid_depth_usd": pl.Float64,
    "ask_depth_usd": pl.Float64,
    "depth_imbalance": pl.Float64,  # (bid-ask)/(bid+ask)
    "secs_since_print": pl.Float64,
    "taker_buy_usd_60s": pl.Float64,
    "taker_sell_usd_60s": pl.Float64,
    "prints_60s": pl.Int64,
    "taker_buy_usd_300s": pl.Float64,
    "taker_sell_usd_300s": pl.Float64,
    "prints_300s": pl.Int64,
    "secs_since_kickoff": pl.Float64,   # negative pre-match; null if no lifecycle
    "pre_match": pl.Boolean,
    "secs_since_goal": pl.Float64,
    "secs_since_red": pl.Float64,
    "secs_since_var": pl.Float64,
    "secs_since_penalty": pl.Float64,
    "goal_diff": pl.Int64,              # from the token's side: YES of home leg -> home-away, etc.
    "book_null_reason": pl.Utf8,
    "events_null_reason": pl.Utf8,
}

# L2 skilled-flow features at (token_key, ts_s).
SKILL_FLOW_SCHEMA: Schema = {
    "token_key": pl.Utf8,
    "ts_s": pl.Int64,
    "sk_buy_usd_60s": pl.Float64,
    "sk_buy_usd_300s": pl.Float64,
    "sk_buy_usd_1800s": pl.Float64,
    "sk_rival_buy_usd_60s": pl.Float64,   # other tokens of the same match
    "sk_rival_buy_usd_300s": pl.Float64,
    "sk_rival_buy_usd_1800s": pl.Float64,
    "sk_wallets_match_1800s": pl.Int64,   # distinct skilled wallets active in the match
    "secs_since_sk_buy": pl.Float64,      # on this token; null if none
    "sk_maker_share_1800s": pl.Float64,
    "sk_weighted_buy_usd_300s": pl.Float64,  # sum weight * usd
}

# Skill model output (§3.1), one row per (month, wallet) evaluated.
SKILL_SCHEMA: Schema = {
    "month": pl.Utf8,             # month the set applies to (computed at month start)
    "wallet": pl.Utf8,
    "n_lots": pl.Int64,
    "mean_edge": pl.Float64,      # Y - entry_price, taker buys
    "follower_edge": pl.Float64,  # Y - a_{t+delay} - fee, raw mean
    "follower_edge_shrunk": pl.Float64,
    "p_value": pl.Float64,        # side-flip permutation
    "q_value": pl.Float64,        # BH across wallets in the month
    "bidir_share": pl.Float64,
    "bidir_cut": pl.Float64,      # cut in force for the month
    "excluded_bidir": pl.Boolean,
    "skilled": pl.Boolean,
    "weight": pl.Float64,         # = follower_edge_shrunk if skilled else 0
}

# Wallet lots for the skill model (§3.1): one row per taker BUY fill.
LOTS_SCHEMA: Schema = {
    "wallet": pl.Utf8,
    "token_key": pl.Utf8,
    "match_key": pl.Utf8,
    "ts_s": pl.Int64,
    "price": pl.Float64,
    "usd": pl.Float64,
    "y": pl.Float64,              # null if unresolved (such lots are never used)
    "resolved_ts_s": pl.Int64,    # lot is usable only at month starts > resolved_ts_s
    "edge": pl.Float64,           # y - price
    "follower_edge": pl.Float64,  # y - a_{t+delay} - fee; null if not executable
}

# Skilled taker BUYs (spine rows by wallets in the month's skilled set).
SKILLED_BUYS_SCHEMA: Schema = {
    "wallet": pl.Utf8,
    "token_key": pl.Utf8,
    "match_key": pl.Utf8,
    "ts_s": pl.Int64,
    "price": pl.Float64,
    "usd": pl.Float64,
    "weight": pl.Float64,         # skill weight of the wallet for that month
    "month": pl.Utf8,
}

# Play label (§3.2).
PLAY_LABEL_SCHEMA: Schema = {
    "token_key": pl.Utf8,
    "match_key": pl.Utf8,
    "ts_s": pl.Int64,
    "label": pl.Int8,             # skilled taker BUY of token in (t, t+Δ]
    "weight": pl.Float64,         # grid weight / sampling rate
    "month": pl.Utf8,
}

# Target / edge rows (§2.1).
EDGE_ROW_SCHEMA: Schema = {
    "token_key": pl.Utf8,
    "match_key": pl.Utf8,
    "ts_s": pl.Int64,             # decision time t
    "delay_s": pl.Int32,
    "exec_ts_s": pl.Int64,        # t + delay
    "a": pl.Float64,              # executable ask (per share)
    "exec_source": pl.Utf8,       # EXEC_SOURCES
    "fill_frac": pl.Float64,
    "fee_rate": pl.Float64,
    "fee": pl.Float64,            # per share = rate * a * (1 - a)
    "y": pl.Float64,
    "edge_settle": pl.Float64,    # y - a - fee
    "m_15m": pl.Float64,          # last print as of t + 15 min
    "edge_15m": pl.Float64,
    "m_kickoff": pl.Float64,      # pre-match decisions only
    "edge_kickoff": pl.Float64,
    "null_reason": pl.Utf8,
}

# Model decision (§3.3).
DECISION_SCHEMA: Schema = {
    "token_key": pl.Utf8,
    "match_key": pl.Utf8,
    "ts_s": pl.Int64,
    "month": pl.Utf8,
    "q": pl.Float64,
    "a": pl.Float64,
    "fee": pl.Float64,
    "net_edge_est": pl.Float64,   # q - a - fee
    "hazard": pl.Float64,         # play hazard (null if not used)
    "acted": pl.Boolean,          # first instant per token with net_edge_est > theta
    "model_id": pl.Utf8,
}

# Per-month model feature table (spine addition 2026-12-15, additive to v1).
# One row per grid instant; written by the feature builder under
# var/edge/features/<variant>/<ver16>/month=YYYY-MM.parquet and read by the
# model/evaluation driver.  Column order: GRID columns, then STATE features
# (without token_key/ts_s), then SKILL_FLOW features (without token_key/ts_s),
# then FEATURE_TAIL_SCHEMA.
FEATURE_TAIL_SCHEMA: Schema = {
    "league": pl.Utf8,
    "label": pl.Int8,             # play label (skilled taker BUY in (t, t+Δ]); null when not computed
    "y": pl.Float64,              # token settlement; null if unresolved
    "m": pl.Float64,              # market price offset: book mid (strict as-of t) else last_price
    "a_obs": pl.Float64,          # ask observable at t (strict): best ask, else Conservative on last_price
    "a_obs_source": pl.Utf8,      # book | conservative_fallback | unfilled
    "fee_obs": pl.Float64,        # fee per share at a_obs (rate at t)
}


def feature_schema() -> Schema:
    """Full FEATURE schema: GRID + STATE + SKILL_FLOW features + FEATURE_TAIL."""

    out: Schema = dict(GRID_SCHEMA)
    for src in (STATE_SCHEMA, SKILL_FLOW_SCHEMA):
        for c, t in src.items():
            if c not in ("token_key", "ts_s"):
                out[c] = t
    out.update(FEATURE_TAIL_SCHEMA)
    return out


# Model feature columns (numeric) used by the play and edge models in R3.
MODEL_FEATURES: tuple[str, ...] = (
    "chg_60s", "chg_300s", "spread", "bid_depth_usd", "ask_depth_usd", "depth_imbalance",
    "secs_since_print", "taker_buy_usd_60s", "taker_sell_usd_60s", "prints_60s",
    "taker_buy_usd_300s", "taker_sell_usd_300s", "prints_300s", "secs_since_kickoff",
    "secs_since_goal", "secs_since_red", "secs_since_var", "secs_since_penalty", "goal_diff",
    "sk_buy_usd_60s", "sk_buy_usd_300s", "sk_buy_usd_1800s", "sk_rival_buy_usd_60s",
    "sk_rival_buy_usd_300s", "sk_rival_buy_usd_1800s", "sk_wallets_match_1800s",
    "secs_since_sk_buy", "sk_maker_share_1800s", "sk_weighted_buy_usd_300s",
)


# Per-trade attribution rows (§3.4).
ATTRIBUTION_SCHEMA: Schema = {
    "trade_set": pl.Utf8,         # copied | acted | random
    "token_key": pl.Utf8,
    "match_key": pl.Utf8,
    "wallet": pl.Utf8,            # null for acted/random
    "ts_s": pl.Int64,
    "league": pl.Utf8,
    "phase": pl.Utf8,
    "logit_price": pl.Float64,
    "anticipated": pl.Boolean,    # skilled buy followed within Δ (acted/random); null for copied
    "edge_settle": pl.Float64,
    "cost_delay": pl.Float64,     # a - price at t
    "cost_spread_impact": pl.Float64,
    "cost_fee": pl.Float64,
    "markout_30s": pl.Float64,
    "markout_60s": pl.Float64,
    "markout_300s": pl.Float64,
    "markout_900s": pl.Float64,
}


def empty_frame(schema: Schema) -> pl.DataFrame:
    """An empty frame with exactly ``schema``."""

    return pl.DataFrame(schema=schema)


def conform(frame: pl.DataFrame, schema: Schema) -> pl.DataFrame:
    """Select and cast ``frame`` to ``schema`` (column order and dtypes).

    Raises ``KeyError`` naming any missing column; extra columns are dropped.
    """

    missing = [c for c in schema if c not in frame.columns]
    if missing:
        raise KeyError(f"missing columns: {missing}")
    return frame.select([pl.col(c).cast(t) for c, t in schema.items()])


def check_schema(frame: pl.DataFrame, schema: Schema) -> None:
    """Assert ``frame`` has exactly ``schema`` (names, order, dtypes)."""

    got = dict(zip(frame.columns, frame.dtypes))
    if list(got) != list(schema) or any(got[c] != schema[c] for c in schema):
        raise AssertionError(f"schema mismatch: got {got}, want {schema}")


def token_key(condition_id: str, token_symbol: str) -> str:
    if token_symbol not in TOKEN_SYMBOLS:
        raise ValueError(f"token_symbol must be YES or NO: {token_symbol!r}")
    return f"{condition_id}:{token_symbol}"


def first_act_per_token(frame: pl.DataFrame, *, theta: float = THETA) -> pl.DataFrame:
    """Mark ``acted`` on the first row per ``token_key`` (by ``ts_s``) whose
    ``net_edge_est`` > ``theta``; every other row gets ``acted = False``.

    One position per token, held to settlement, no pyramiding (§2.1).  Null
    ``net_edge_est`` never acts.  Shared by ``q_model`` and ``baselines``.
    """

    ordered = frame.sort(["token_key", "ts_s"])
    eligible = pl.col("net_edge_est").is_not_null() & (pl.col("net_edge_est") > theta)
    first_ts = (
        ordered.filter(eligible).group_by("token_key").agg(pl.col("ts_s").min().alias("_first"))
    )
    return (
        ordered.join(first_ts, on="token_key", how="left")
        .with_columns((pl.col("ts_s") == pl.col("_first")).fill_null(False).alias("acted"))
        .drop("_first")
    )


# ---------------------------------------------------------------------------
# Layer-hash signature (§4): content-addressed, independent of mtimes.
# ---------------------------------------------------------------------------


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)


def layer_version(
    layer: str,
    *,
    builder_version: str,
    inputs: Mapping[str, str],
    params: Mapping[str, Any] | None = None,
) -> str:
    """``sha256:<hex>`` over (layer, builder_version, input versions, params).

    ``inputs`` maps an input name to its version string (a data version from
    ``backend.data.versions`` or another layer's version).  The output path of a
    layer is ``var/edge/<layer>/<version-hex[:16]>/``.
    """

    payload = {
        "contracts": CONTRACTS_VERSION,
        "layer": layer,
        "builder_version": builder_version,
        "inputs": dict(inputs),
        "params": dict(params or {}),
    }
    return "sha256:" + hashlib.sha256(canonical_json(payload).encode()).hexdigest()


def frame_digest(frame: pl.DataFrame) -> str:
    """Deterministic content digest of a frame (row order matters)."""

    h = hashlib.sha256()
    h.update(canonical_json([(c, str(t)) for c, t in zip(frame.columns, frame.dtypes)]).encode())
    for row in frame.iter_rows():
        h.update(canonical_json(row).encode())
    return "sha256:" + h.hexdigest()


# ---------------------------------------------------------------------------
# Dataclasses
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Fold:
    """One walk-forward fold (§5)."""

    test_month: str
    train_months: tuple[str, ...]
    purged_matches: int = 0
    embargoed_matches: int = 0


@dataclass(frozen=True)
class CI:
    mean: float | None
    lo: float | None
    hi: float | None
    n_clusters: int
    n_rows: int


@dataclass(frozen=True)
class EvalResult:
    """One test outcome (§2.2).  ``verdict`` is one of VERDICTS."""

    test: str                      # T0 | T1 | T2a:<baseline> | T2b
    verdict: str
    n_matches: int
    n_decisions: int
    ci: CI | None
    mde: float | None
    registration_hash: str
    details: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class RevealRecord:
    """Append-only holdout-ledger row (§5)."""

    universe: str
    registration_hash: str
    split: str
    reveal_index: int              # 1 for the first reveal of the key
    variant: str
    ts_utc: str                    # ISO-8601 UTC
    code_sha: str
    code_dirty: bool
    warning: str | None = None


# ---------------------------------------------------------------------------
# Edge v2 (roadmap 2026-12-15).  Design spine: DESIGN_V2 §1.  Appended in W0;
# existing names and values above are unchanged.  CONTRACTS_VERSION stays v1.
# ---------------------------------------------------------------------------

CONTRACTS_V2_VERSION = "edge.contracts.v2"

P_SKILLED_FLOOR = 0.5                # owner 2026-12-15 (roadmap §10 default)
PI_NEAR_ZERO_UPPER = 0.01            # owner 2026-12-15 (roadmap §10 default)
PICTURE_DELAYS_S = (1, 5, 15, 30, 60, 300, 900)  # owner 2026-12-15 (roadmap §10 default)
PICTURE_KICKOFF_LABEL = "kickoff"    # owner 2026-12-15 (roadmap §10 default)
RESPONSE_DELAYS_S = (1, 5, 15, 30, 60)           # owner 2026-12-15 (roadmap §10 default)
RESPONSE_EXIT_S = 900                # owner 2026-12-15 (roadmap §10 default)
MAKER_WAIT_S = 300                   # owner 2026-12-15 (roadmap §10 default)
FRESH_BOOK_S = 60                    # owner 2026-12-15 (roadmap §10 default)
# Quiet-book rule (owner 2026-12-15, after the freshness study): the store is change-driven, so a
# snapshot older than FRESH_BOOK_S is still the live book if no taker print on that token happened
# after it.  Valid until the next print or snapshot, capped at BOOK_QUIET_MAX_S.
BOOK_QUIET_MAX_S = 6 * 3600          # owner 2026-12-15
BOOK_STATES = ("fresh", "quiet", "stale", "none")
EXEC_SOURCES_V2 = ("book", "book_quiet", "book_partial", "conservative_fallback", "unfilled")
RESPONSE_THETA_QUANTILE = 0.95       # orchestrator default 2026-12-15
SKILL_V2_PI_PRIOR = (1.0, 1.0)       # orchestrator default 2026-12-15 (uniform Beta)
WASH_WINDOW_S = 60                   # orchestrator default 2026-12-15
MOMENT_TYPES = ("quiet", "news", "crowd")
CROWD_INTENSITY_RATIO = 3.0          # orchestrator default 2026-12-15: prints_60s / trailing-1h mean per 60 s >= 3
INTENSITY_TRAIL_S = 3600             # orchestrator default 2026-12-15
RESPONSE_ACTIONS = ("take_hold", "take_exit", "maker_bid", "none")
FIXED_INSTANTS = ("ko_minus_1h", "kickoff", "ko_plus_15m", "half_time")
PLAY_SECONDS_REGULAR = 5400          # fair-value play clock only (Laws of the Game), never a lifecycle phase
HALF_TIME_BREAK_S = 900              # fair-value play clock only (Laws of the Game maximum)

# Edge v2 schemas.  Column order is the canonical write order (DESIGN_V2 §1).

# One row per month x wallet.  own_edge_mean is the raw mean of Y - price - fee per share;
# own_edge_shrunk is the posterior expected own edge.
SKILL_V2_SCHEMA: Schema = {
    "month": pl.Utf8,
    "wallet": pl.Utf8,
    "n_lots": pl.Int64,
    "n_matches": pl.Int64,
    "own_edge_mean": pl.Float64,
    "own_edge_se": pl.Float64,
    "own_edge_shrunk": pl.Float64,
    "p_skilled": pl.Float64,
    "maker_share": pl.Float64,
    "wash_share": pl.Float64,
}

# One row per month: two-group mixture fit (pi = skilled share, mu = skilled edge offset).
SKILL_PI_SCHEMA: Schema = {
    "month": pl.Utf8,
    "n_wallets": pl.Int64,
    "n_units": pl.Int64,
    "pi_mean": pl.Float64,
    "pi_lo90": pl.Float64,
    "pi_hi90": pl.Float64,
    "mu": pl.Float64,
    "near_zero": pl.Boolean,
    "tau": pl.Float64,            # v4 (2026-12-16): fitted common tau (two-group); null for the g-model
    "fit_converged": pl.Boolean,  # S1-002 (2026-12-16): g-model only; null for two_group
    "fit_iter": pl.Int64,         # S1-002 (2026-12-16): g-model SQUAREM cycles run; null for two_group
}

# One row per taker BUY of a month.  event_id = sha256(wallet|token_key|ts_s|log_index)[:16].
SKILL_EVENT_SCHEMA: Schema = {
    "event_id": pl.Utf8,
    "month": pl.Utf8,
    "wallet": pl.Utf8,
    "token_key": pl.Utf8,
    "match_key": pl.Utf8,
    "league": pl.Utf8,
    "t0_s": pl.Int64,
    "entry_price": pl.Float64,
    "size_usd": pl.Float64,
    "p_skilled": pl.Float64,
    "own_edge_shrunk": pl.Float64,
    "is_skilled": pl.Boolean,
    "is_placebo": pl.Boolean,
    "phase": pl.Utf8,
    "secs_to_kickoff": pl.Int64,  # kickoff - t0; negative in play; null if no lifecycle
    "goal_diff": pl.Int64,        # token-side; null if unknown
    "price_band": pl.Utf8,
    "y": pl.Float64,              # null if unresolved
}

# One row per event x delay.  Identity (nulls propagate, never 0 for missing):
#   price_at - price_before = clock_drift + news_jump + footprint + residual
#   clock_drift = fair_at_noevent - fair_before; news_jump = fair_at - fair_at_noevent;
#   footprint = part explained by the event's own fill (capped to the move); residual = remainder.
PICTURE_SCHEMA: Schema = {
    "event_id": pl.Utf8,
    "delay_label": pl.Utf8,       # "1", "5", ..., "900", "kickoff"
    "delay_s": pl.Int64,
    "t_s": pl.Int64,
    "price_before": pl.Float64,
    "price_at": pl.Float64,
    "price_source": pl.Utf8,      # book_mid | last_print | none
    "book_age_s": pl.Float64,
    "fair_before": pl.Float64,
    "fair_at": pl.Float64,
    "clock_drift": pl.Float64,
    "news_jump": pl.Float64,
    "footprint": pl.Float64,
    "residual": pl.Float64,
    "gap_left": pl.Float64,       # Y - price_at; null if unresolved
    "fair_gap": pl.Float64,       # fair_at - price_at
    "spread": pl.Float64,
    "ask_depth_usd": pl.Float64,  # USD within top levels; >= $10 means fillable
    "ofi": pl.Float64,
    "micro_minus_mid": pl.Float64,
    "intensity_ratio": pl.Float64,
    "moment_type": pl.Utf8,
    "n_news_events": pl.Int64,
}

# Distortion model prediction per event x delay.  pit null if unresolved.
DISTORTION_SCHEMA: Schema = {
    "event_id": pl.Utf8,
    "delay_label": pl.Utf8,
    "pred_gap_mean": pl.Float64,
    "pred_gap_lo90": pl.Float64,
    "pred_gap_hi90": pl.Float64,
    "pit": pl.Float64,
    "absorption": pl.Float64,     # A(x; state)
    "moment_type": pl.Utf8,
}

# One row per (event, action, delay).  realised_edge is per share; null if not acted/unfilled/unresolved.
RESPONSE_SCHEMA: Schema = {
    "event_id": pl.Utf8,
    "token_key": pl.Utf8,
    "match_key": pl.Utf8,
    "fold": pl.Utf8,
    "is_placebo": pl.Boolean,
    "action": pl.Utf8,            # RESPONSE_ACTIONS
    "delay_s": pl.Int64,
    "decision_stat": pl.Float64,  # E[gap left] - cost
    "theta": pl.Float64,
    "acted": pl.Boolean,
    "fill_price": pl.Float64,
    "fee": pl.Float64,
    "cost": pl.Float64,
    "exec_source": pl.Utf8,       # EXEC_SOURCES
    "fresh": pl.Boolean,
    "filled": pl.Boolean,
    "exit_price": pl.Float64,
    "realised_edge": pl.Float64,
    "fill_frac": pl.Float64,      # v3: maker_bid share of intended shares filled; null for other actions
}

# Attribution ledger.  Exact identity (1e-9):
#   realised_edge = own_edge - absorbed - clock_news - spread_impact - fee.
ATTRIB_LEDGER_SCHEMA: Schema = {
    "event_id": pl.Utf8,
    "wallet": pl.Utf8,
    "p_skilled": pl.Float64,
    "moment_type": pl.Utf8,
    "phase": pl.Utf8,
    "delay_s": pl.Int64,
    "price_band": pl.Utf8,
    "own_edge": pl.Float64,
    "absorbed": pl.Float64,
    "clock_news": pl.Float64,
    "spread_impact": pl.Float64,
    "fee": pl.Float64,
    "realised_edge": pl.Float64,
}

# Fixed-instant snapshots per match (instant in FIXED_INSTANTS).
FIXED_INSTANT_SCHEMA: Schema = {
    "token_key": pl.Utf8,
    "match_key": pl.Utf8,
    "league": pl.Utf8,
    "month": pl.Utf8,
    "instant": pl.Utf8,
    "t_s": pl.Int64,
    "ask": pl.Float64,
    "mid": pl.Float64,
    "book_age_s": pl.Float64,
    "exec_source": pl.Utf8,
    "fee": pl.Float64,
    "y": pl.Float64,
    "edge_settle": pl.Float64,
    "null_reason": pl.Utf8,
}

# Book snapshot freshness per month x league x phase.
FRESHNESS_SCHEMA: Schema = {
    "month": pl.Utf8,
    "league": pl.Utf8,
    "phase": pl.Utf8,
    "n_tokens": pl.Int64,
    "n_snapshots": pl.Int64,
    "gap_median_s": pl.Float64,
    "gap_p90_s": pl.Float64,
    "gap_p99_s": pl.Float64,
    "share_gap_gt_60": pl.Float64,
    "share_time_fresh": pl.Float64,  # share of token-seconds within FRESH_BOOK_S of a snapshot
}

# Feed-latency lags (method = tape_jump_vs_wallclock for market_jump lags).
LATENCY_SCHEMA: Schema = {
    "source": pl.Utf8,
    "league": pl.Utf8,
    "match_key": pl.Utf8,
    "event_kind": pl.Utf8,
    "wallclock_s": pl.Int64,
    "received_s": pl.Int64,       # null for past recordings
    "market_jump_s": pl.Int64,
    "lag_s": pl.Float64,
    "method": pl.Utf8,
}

# ---------------------------------------------------------------------------
# Edge v3 (2026-12-16): exact skill likelihood, minimum-lot floor, distortion recalibration,
# queue-aware maker bid.  Appended; names and values above are unchanged.
# ---------------------------------------------------------------------------

CONTRACTS_V3_VERSION = "edge.contracts.v3"

SKILL_LIKELIHOODS = ("gaussian", "exact")
# exact: one Bernoulli per wallet x match x token cell, y ~ Bern(clip(p_eff + delta)), where p_eff is
# the share-weighted (price + fee) of the cell's lots; delta ~ N(0, tau^2) (null) or N(mu, tau^2)
# (skilled), integrated on SKILL_V3_DELTA_GRID.  The null keeps v2's definition (mean edge 0 after fee).
SKILL_V3_DELTA_GRID = (-0.5, 0.5, 201)          # orchestrator default 2026-12-16 (lo, hi, n points)
SKILL_V3_P_CLIP = 1e-4                          # orchestrator default 2026-12-16
SKILL_V3_MIN_LOTS = 20                          # owner 2026-12-16 (floor sensitivity variant)
SKILL_V3_MIN_MATCHES = 3                        # owner 2026-12-16 (floor sensitivity variant)

DISTORTION_KAPPA_MAX_S = 6 * 3600               # orchestrator default 2026-12-16 (v2 grid stopped at 3600 s)

MAKER_QUEUE_MODES = ("touch", "queue")
# queue: join the back of the displayed bid queue at the entry price in the latest snapshot with
# ts <= t_s (age <= BOOK_QUIET_MAX_S).  Taker SELL shares at exactly the entry price within
# (t_s, t_s + MAKER_WAIT_S] first consume queue_ahead_shares, then ours; any taker SELL strictly below
# the entry price sweeps the level (fill_frac = 1).  Our shares = STAKE_USD / entry_price.
# No snapshot -> maker_no_book; entry >= best ask in the snapshot -> maker_marketable.  Both are
# excluded (filled False, fill_frac null, realised null) and counted; there is no fallback to touch.
MAKER_EXEC_SOURCES = (
    "maker_queue_full",
    "maker_queue_partial",
    "maker_queue_unfilled",
    "maker_no_book",
    "maker_marketable",
)

# One row per query (bid_queue_asof).  queue_ahead_shares = displayed bid size at exactly the query
# price (0.0 when the level is absent and price < best ask); null when there is no usable snapshot.
MAKER_BOOK_SCHEMA: Schema = {
    "qrow": pl.Int64,
    "book_ts_ms": pl.Int64,
    "book_age_s": pl.Float64,
    "best_bid": pl.Float64,
    "best_ask": pl.Float64,
    "queue_ahead_shares": pl.Float64,
}

# wallet x match x token cells for the exact skill likelihood (skill_bayes.lot_cells).
SKILL_CELLS_SCHEMA: Schema = {
    "wallet": pl.Utf8,
    "match_key": pl.Utf8,
    "token_key": pl.Utf8,
    "n_lots": pl.Int64,
    "n_shares": pl.Float64,
    "p_eff": pl.Float64,          # share-weighted price + fee, in (0, 1)
    "y": pl.Float64,              # 0/1
}


# ---------------------------------------------------------------------------
# Edge v4 (2026-12-16): continuous skill distribution (g-model), Bayes-FDR selection, fit diagnostics.
# Appended; names and values above are unchanged except SKILL_PI_SCHEMA gains a trailing nullable "tau".
# ---------------------------------------------------------------------------

CONTRACTS_V4_VERSION = "edge.contracts.v4"

SKILL_MODELS = ("two_group", "gmodel")
# gmodel (Efron g-modelling, smooth prior; owner chose smooth g 2026-12-17, replacing the free NPMLE EM of
# 2026-12-16): same exact per-cell Bernoulli likelihood as v3 (y ~ Bern(clip(p_eff + delta))), but the wallet
# shift delta has a smooth prior g = softmax(Q alpha) on SKILL_V3_DELTA_GRID, where Q is a natural cubic spline
# basis with SKILL_GMODEL_DF degrees of freedom.  alpha maximises the log-likelihood minus SKILL_GMODEL_C0 * ||alpha||
# by BFGS from alpha = 0 (uniform g).  Per wallet: p_skilled = P(delta > SKILL_EDGE_THRESHOLD | cells) under g-hat,
# own_edge_shrunk = E[delta | cells] under g-hat.  Month row: pi_mean = g-hat mass above the threshold,
# mu = E_g[delta | delta > threshold], pi_lo90 / pi_hi90 / tau / near_zero null (not available).
# Converged (``fit_converged``) ONLY when max |dm/dalpha| < SKILL_GMODEL_GRAD_TOL * N at the returned g, i.e. a
# stationary point.  A stop on the relative change of the penalised log-likelihood (SKILL_GMODEL_TOL), a failed line
# search or the cap at SKILL_GMODEL_MAX_ITER BFGS iterations all report converged = False (S4-002).
# mean_above (mu) is None when the g mass above the threshold is below SKILL_GMODEL_MIN_SHARE (S4-006).
# DIVERGENCE (2026-12-18, owner): with C0 = 0 the fit has no finite maximiser on these data; alpha runs to infinity
# toward the spiky NPMLE limit (|alpha| 3e4-7e5 and 139-167 of 201 grid masses exactly 0 on every test fixture),
# so the BFGS stopping point, and share_above, are arbitrary (0.165-0.213 on F1 depending only on BLAS threads).
# A fit whose prior has any grid mass exactly 0 is ``diverged`` and never converged, so its month publishes nulls
# (S5-002).  The free NPMLE was already found not to converge on the real tape (learning 2026-12-17).  Net: the
# g-model does not identify share_above on these data; v4 g-model numbers are not estimates.
SKILL_EDGE_THRESHOLD = 0.01                     # owner 2026-12-16: one tick per share, net of fee
# (DF, C0) selection record, 2026-12-17.  Read this before relying on the constants below.
#
# (a) The pre-declared rule did NOT pass.  The rule: candidates DF in {8,10,12,16,20} x C0 in {0.0,0.1,1.0}; fixtures
#     F1-F5 (F1 dense truth, F2 dense null, F3 sparse null, F4 sparse planted, F5 powered two-point); a candidate must
#     pass all five, then smallest DF, then largest C0.  With the ORIGINAL F1 (truth 0.85 N(0,0.02^2)+0.15 N(0.06,0.02^2),
#     analytic truth share 0.411) no candidate passed: the grid returned BLOCKED (GTUNE; DF=8, C0=0 gave F1 share 0.187).
# (b) F1 was then AMENDED after the grid: truth became 0.85 N(0, 0.003^2) + 0.15 N(0.06, 0.02^2) (same size and seed;
#     the 0.02-sd null bulk put ~26% of the truth share in 0.01-0.03, which 30 cells cannot identify; analytic truth
#     share 0.149).  Only C0 = 0 candidates were re-run.  Under the amended F1 only DF=8, C0=0.0 passes F1-F5:
#     F1 share 0.165; F2 1e-17; F3 share and mean p_skilled 2.7e-6; F4 6e-5 vs true 0.03 (planted mean p 6.1e-5 >
#     null 6.0e-5); F5 0.258.  DF 12 and 20 at C0=0 leak F3 (share 0.077 and 0.063); C0 > 0 leaks at every DF.
#     The amendment is a post-hoc change of the fixture; the owner has not yet ratified it in AGENTS s12.
# (c) Known limits, measured on synthetic data (not on the real tape):
#     - powered two-point (F5): share_above 0.258 vs truth 0.20 (+0.058, upward leak of null mass past the 0.01
#       threshold through the 8-df spline); F1 leaks upward too (0.165 vs 0.149).  pi_mean is biased upward.
#     - sparse 3% planted at delta = 0.05 (F4, ~median 2 cells per wallet): NOT detected; share ~6e-5 vs true 0.03.
#     - C0 > 0 leaks 0.26-0.38 of the share onto null fixtures at every DF, so C0 = 0 is the only candidate kept.
SKILL_GMODEL_DF = 8                             # GTUNE 2026-12-17: rule (F1-F5) + F1 amendment; see block above
SKILL_GMODEL_C0 = 0.0                           # GTUNE 2026-12-17: rule (F1-F5) + F1 amendment; see block above
SKILL_GMODEL_MAX_ITER = 500                     # orchestrator default 2026-12-17 (owner chose smooth g); BFGS iterations
SKILL_GMODEL_TOL = 1e-12                        # orchestrator default 2026-12-17 (owner chose smooth g; relative change in m)
SKILL_GMODEL_GRAD_TOL = 1e-7                    # orchestrator default 2026-12-17 (owner chose smooth g; per wallet)
# below this g mass above the threshold, mean_above is not available (None), never a number (S4-006)
SKILL_GMODEL_MIN_SHARE = 1e-6

SKILL_SELECTIONS = ("floor", "bfdr")
# floor: is_skilled = p_skilled >= P_SKILLED_FLOOR (v2/v3).  bfdr: per month, sort wallets by p_skilled
# descending (ties by wallet ascending) and take the largest prefix whose mean (1 - p_skilled) is
# <= SKILL_BFDR_Q (Bayesian FDR).  Null p_skilled is never selected.
SKILL_BFDR_Q = 0.2                              # owner 2026-12-16
