#!/usr/bin/env python3
"""C3 edge map: taker-buy entries from the trader tape, tables, estimate and check splits.

Reads the per-fill tape (``trader_tape_events``), keeps the taker row of each fill
(role = taker), maps it to ``backend.data.challenge.edge_map.INPUT_COLUMNS`` and assigns
each **match** to a split by its UTC **kickoff** month (``split_by = kickoff_month``).
A match's fills all travel with it, whatever month they were filled in. Then it builds
buyer entries and writes the primary, one-way, monthly, stability and sensitivity tables
plus ``manifest.json``.

Splits:

- ``estimate``: the registration's ``estimate_months``. Never touches the holdout ledger.
  Candidacy (``candidate_estimate``) is decided here.
- ``check``: the registration's ``check_months``. Requires ``--reveal``, a registration
  with ``status == "registered"`` and a valid tape. Without ``--reveal`` the run exits 2
  and writes nothing. The run validates the tape and builds entries for both splits
  first. Only then does it append one reveal row to the holdout ledger, and only after
  that does it compute check-month tables. ``candidate_check`` is
  ``candidate_estimate`` (from the estimate split, recomputed here on the same tape)
  AND ``stable`` (check months). The check-month bucket table is descriptive only.

Outputs are written atomically (temp file + replace) under the output directory. The
parquet bytes are deterministic for fixed inputs; ``manifest.json`` carries the
timestamps. Historical simulation only: nothing here is a profitability claim.

Refusals (exit 2, no reveal, nothing written): ``--reveal`` with ``--split estimate``; a
tape with a null, NaN, infinite or negative ``usd_amount`` (counted); a ``yes_settlement``
outside {0, 1} on a row with ``settlement_known`` true (counted); a kickoff column without
a timezone (naive); a check split whose months hold no entries.

Kickoff times in any timezone are converted to UTC before the kickoff month is taken.

Crash policy: the reveal is recorded before any check-month metric is computed, so a
failure after that point still consumes the reveal. ``manifest.reveal.crash_policy`` says so.

Default output directory: keyed by the registration's content hash (the ledger key, which
covers both month lists, ``split_by``, sensitivities, dimensions and params) plus the
split, params, layout and data digests. Registrations that differ in registered content
never share a directory.

Check manifests carry ``fresh_months`` and ``previously_revealed_months``, computed from
the ledger before the reveal. Ledger rows do not record months, so a check month is
labelled fresh only when the ledger holds no earlier check reveal for any universe.

Usage::

    uv run python scripts/challenge_edge_map.py --registration docs/challenge/edge_map_registration.json --split estimate --tape /path/to/trader_tape_events.parquet
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import math
import resource
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

import numpy as np  # noqa: E402
import polars as pl  # noqa: E402

from backend import config  # noqa: E402
from backend.data._parquet import write_metadata_file, write_table  # noqa: E402
from backend.data.challenge import edge_map as E  # noqa: E402
from backend.data.copy_trade.edge import ledger as L  # noqa: E402
from backend.data.copy_trade.fee_regime import historical_sports_rate  # noqa: E402
from backend.data.versions import compute_version, fingerprint  # noqa: E402

REGISTRATION_VERSION = "challenge.edge_map.registration.v1"
MANIFEST_SCHEMA = "challenge_edge_map_manifest_v1"
MANIFEST_FILE = "manifest.json"
STATEMENT = "historical simulation; no profitability claim"
SPLITS = ("estimate", "check")
SPLIT_BY = "kickoff_month"
BIG4_LEAGUES = ("epl", "bun", "lal", "fl1")
# All four big-4 codes share one all-sports schedule in fee_regime.historical_sports_rate
# (only Serie A and NCAAB differ), so one code is bound for the dated-fee sensitivity.
DATED_FEE_LEAGUE = "epl"
TRAILING_WINDOW_S = 3600
_SECOND_SPAN = 1 << 33  # key stride per token; the tape spans far less than this
REQUIRED_TAPE_COLUMNS = (
    "role",
    "timestamp",
    "condition_id",
    "match_key",
    "token_symbol",
    "side",
    "price_yes",
    "token_amount",
    "usd_amount",
    "phase",
    "time_to_kickoff_s",
    "actual_kickoff_utc",
    "league",
    "yes_settlement",
    "settlement_known",
)
RAW_PHASES = ("pre_match", "in_play", "post_match", "unknown")
PHASE_MAP = {"pre_match": "pre_match", "in_play": "in_play", "post_match": "post", "unknown": "unknown"}
PRIMARY_FILE = "primary.parquet"
ESTIMATE_PRIMARY_FILE = "estimate_primary.parquet"
MONTHLY_FILE = "monthly_primary.parquet"
STABILITY_FILE = "stability_primary.parquet"
ONEWAY_LEAGUE_FILE = "oneway_league.parquet"
ONEWAY_LIQUIDITY_FILE = "oneway_liquidity.parquet"


class CliError(Exception):
    pass


# ----------------------------------------------------------------- registration


def load_registration(path: Path) -> tuple[dict, str]:
    raw = path.read_bytes()
    reg = json.loads(raw)
    if reg.get("version") != REGISTRATION_VERSION:
        raise CliError(f"registration version must be {REGISTRATION_VERSION!r}, got {reg.get('version')!r}")
    for key in ("universe", "estimate_months", "check_months", "params", "primary_dims", "sensitivities", "ledger", "split_by"):
        if key not in reg:
            raise CliError(f"registration {path} is missing {key!r}")
    return reg, hashlib.sha256(raw).hexdigest()


def registration_hash(reg: dict) -> str:
    """Ledger key: SHA-256 of the canonical JSON of the registration minus its status and
    timestamps (``status`` and every ``*_at`` key). Editing the status or a date keeps the
    key, so the second-reveal warning still applies. Editing the registered content changes it.
    """
    body = {k: v for k, v in reg.items() if k != "status" and not k.endswith("_at")}
    payload = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def layout_digest(reg: dict) -> str:
    """Output-identity key for the dimensions and split rule, so runs that differ only in
    their dimensions do not share a default output directory."""
    layout = {
        "primary_dims": list(reg["primary_dims"]),
        "exploratory_dims": reg.get("exploratory_dims"),
        "split_by": reg.get("split_by"),
    }
    payload = json.dumps(layout, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _num(value: object) -> float:
    return math.inf if value == "inf" else float(value)


def build_params(reg: dict) -> E.EdgeMapParams:
    p = reg["params"]
    g = p["grid"]
    grid = E.BucketGrid(
        price_edges=tuple(_num(x) for x in g["price_edges"]),
        pre_minutes_edges=tuple(_num(x) for x in g["pre_minutes_edges"]),
        inplay_minutes_edges=tuple(_num(x) for x in g["inplay_minutes_edges"]),
        liquidity_edges_usd=tuple(_num(x) for x in g["liquidity_edges_usd"]),
    )
    return E.EdgeMapParams(
        grid=grid,
        fee_rate=float(p["fee_rate"]),
        fee_multiplier=float(p["fee_multiplier"]),
        half_spread=float(p["half_spread"]),
        weight=p["weight"],
        min_entries=int(p["min_entries"]),
        min_matches=int(p["min_matches"]),
        fdr_q=float(p["fdr_q"]),
        n_boot=int(p["n_boot"]),
        seed=int(p["seed"]),
        stable_share=float(p["stable_share"]),
        stable_min_entries=int(p["stable_min_entries"]),
        stable_min_months=int(p["stable_min_months"]),
    )


def dated_fee_rate(ts: datetime) -> float:
    rate = historical_sports_rate(ts, DATED_FEE_LEAGUE)
    if rate is None:
        raise ValueError(f"edge_map: no dated fee rate for {ts.isoformat()}")
    return float(rate)


# ------------------------------------------------------------------- tape input


def trailing_usd_1h(ts_s: np.ndarray, usd: np.ndarray, token: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """USD notional on the same token in the open window ``(t - 1h, t)``.

    Excludes the fill itself and any other fill in the same second. Returns
    ``(trailing, covered)``; ``covered`` is False when the window starts before the
    first tape row, in which case the caller records the value as unavailable.
    """
    n = ts_s.shape[0]
    if n == 0:
        return np.zeros(0, dtype=float), np.zeros(0, dtype=bool)
    base = int(ts_s.min())
    off = ts_s - base
    if int(off.max()) + TRAILING_WINDOW_S >= _SECOND_SPAN:
        raise ValueError("edge_map: tape spans too long for the trailing-window key")
    stride = token.astype(np.int64) * _SECOND_SPAN
    key = stride + off
    order = np.argsort(key, kind="stable")
    sorted_key = key[order]
    csum = np.concatenate([[0.0], np.cumsum(usd[order])])
    hi = np.searchsorted(sorted_key, key, side="left")  # keys strictly before this fill
    lo = np.searchsorted(sorted_key, stride + (off - TRAILING_WINDOW_S), side="right")  # keys <= t - 1h
    trailing = np.maximum(csum[hi] - csum[lo], 0.0)
    covered = off >= TRAILING_WINDOW_S
    return trailing, covered


def load_taker_fills(tape: Path, months: Sequence[str] | None = None) -> pl.DataFrame:
    """Taker rows of the tape, mapped to the core's input columns.

    ``months`` (kickoff months, UTC) keeps only those matches. Trailing liquidity is still
    computed over every taker row first, so the values do not depend on the scope.
    """
    schema = pl.scan_parquet(tape).collect_schema()
    names = schema.names()
    missing = [c for c in REQUIRED_TAPE_COLUMNS if c not in names]
    if missing:
        raise CliError(f"tape {tape} is missing column(s): {', '.join(missing)}")
    kick_dtype = schema["actual_kickoff_utc"]
    if not isinstance(kick_dtype, pl.Datetime) or kick_dtype.time_zone is None:
        raise CliError("tape column actual_kickoff_utc must be a timezone-aware UTC datetime")
    raw = (
        pl.scan_parquet(tape)
        .select(REQUIRED_TAPE_COLUMNS)
        .filter(pl.col("role") == "taker")
        .collect()
    )
    if raw.height == 0:
        raise CliError(f"tape {tape} has no taker rows")
    # F3R-002: every kickoff is read as UTC, whatever zone the tape stores it in.
    raw = raw.with_columns(pl.col("actual_kickoff_utc").dt.convert_time_zone("UTC"))
    for col in ("timestamp", "condition_id", "match_key", "token_symbol", "side", "price_yes", "league"):
        if raw[col].null_count():
            raise CliError(f"tape column {col} has nulls on taker rows")
    # F3R-004: a non-finite or negative USD notional would poison the trailing-liquidity sums.
    usd_values = raw["usd_amount"].cast(pl.Float64).fill_null(float("nan")).to_numpy()
    bad_usd = int((~np.isfinite(usd_values) | (usd_values < 0)).sum())
    if bad_usd:
        raise CliError(
            f"tape column usd_amount has {bad_usd} null, NaN, infinite or negative taker value(s)"
        )
    bad_league = sorted(set(raw["league"].unique().to_list()) - set(BIG4_LEAGUES))
    if bad_league:
        raise CliError(f"tape has league(s) outside the big-4 codes {list(BIG4_LEAGUES)}: {bad_league}")
    bad_token = sorted(set(raw["token_symbol"].unique().to_list()) - {"YES", "NO"})
    if bad_token:
        raise CliError(f"tape token_symbol must be YES or NO, got {bad_token}")
    bad_side = sorted(set(raw["side"].unique().to_list()) - {"BUY", "SELL"})
    if bad_side:
        raise CliError(f"tape side must be BUY or SELL, got {bad_side}")
    bad_phase = sorted(set(raw["phase"].drop_nulls().unique().to_list()) - set(RAW_PHASES))
    if bad_phase:
        raise CliError(f"tape phase value(s) not recognised: {bad_phase}")
    # F3R-003: a payoff is 0 or 1. Anything else on a settled row is refused, not kept or dropped.
    settled_gate = pl.col("settlement_known").fill_null(False) & pl.col("yes_settlement").is_not_null()
    bad_settle = raw.select(
        (settled_gate & ~pl.col("yes_settlement").cast(pl.Float64).is_in([0.0, 1.0])).sum()
    ).item()
    if bad_settle:
        raise CliError(
            f"tape column yes_settlement has {bad_settle} taker value(s) outside {{0, 1}} with settlement_known=True"
        )

    ts_s = raw["timestamp"].cast(pl.Int64).to_numpy()
    # One code per (condition, token): categorical code of the condition, then YES/NO.
    cond_code = raw["condition_id"].cast(pl.Categorical).to_physical().cast(pl.Int64).to_numpy()
    token_code = cond_code * 2 + (raw["token_symbol"] == "YES").cast(pl.Int64).to_numpy()
    usd = raw["usd_amount"].cast(pl.Float64).to_numpy()
    trailing, covered = trailing_usd_1h(ts_s, usd, token_code)
    trailing_col = np.where(covered, trailing, np.nan)
    if months is not None:
        keep = (
            raw.get_column("actual_kickoff_utc").dt.strftime("%Y-%m").is_in(list(months)).fill_null(False)
        )
        mask = keep.to_numpy()
        raw = raw.filter(keep)
        trailing_col = trailing_col[mask]
    phase = pl.col("phase")
    # Settlement gate (tape recon): the payoff is used only when settlement_known is True
    # and the value is non-null. Anything else is null, which the core counts as null_outcome.
    settled = pl.col("settlement_known").fill_null(False) & pl.col("yes_settlement").is_not_null()
    return raw.select(
        pl.from_epoch(pl.col("timestamp"), time_unit="s").dt.replace_time_zone("UTC").dt.cast_time_unit("us").alias("ts"),
        pl.col("match_key").alias("match_id"),
        (pl.col("condition_id") + pl.lit(":") + pl.col("token_symbol")).alias("token_id"),
        (pl.col("token_symbol") == "YES").alias("is_yes"),
        pl.col("price_yes").cast(pl.Float64),
        pl.col("token_amount").cast(pl.Float64).alias("shares"),
        pl.col("usd_amount").cast(pl.Float64).alias("usd"),
        (pl.col("side") == "BUY").alias("taker_buy"),
        pl.when(phase == "pre_match").then(pl.lit("pre_match"))
        .when(phase == "in_play").then(pl.lit("in_play"))
        .when(phase == "post_match").then(pl.lit("post"))
        .otherwise(pl.lit("unknown")).alias("phase"),
        pl.col("time_to_kickoff_s").cast(pl.Float64).alias("seconds_to_kickoff"),
        pl.col("league"),
        pl.when(settled).then(pl.col("yes_settlement").cast(pl.Float64)).otherwise(None).cast(pl.Float64).alias("yes_outcome"),
        pl.Series("trailing_usd_1h", trailing_col, dtype=pl.Float64, nan_to_null=True),
        pl.col("actual_kickoff_utc").dt.convert_time_zone("UTC").alias("kickoff_utc"),
    )


def kickoff_totals(tape: Path) -> dict[str, int]:
    """Tape-wide taker counts, computed on the kickoff column only."""
    row = (
        pl.scan_parquet(tape)
        .filter(pl.col("role") == "taker")
        .select(
            pl.len().alias("total"),
            pl.col("actual_kickoff_utc").is_null().sum().alias("unknown"),
        )
        .collect()
        .row(0, named=True)
    )
    return {"taker_rows_total": int(row["total"]), "kickoff_unknown_fills": int(row["unknown"])}


def _select_split(
    fills: pl.DataFrame, months: Sequence[str], totals: dict[str, int]
) -> tuple[pl.DataFrame, dict[str, int], int]:
    """Fills of the matches whose kickoff month (UTC) is in ``months``.

    ``fills`` is already scoped to the run's months; ``totals`` are tape-wide. Returns
    ``(in_split, exclusions, fills_outside_kickoff_month)``. The last count is the fills
    kept in this split whose fill month differs from the kickoff month: they travel with
    their match. Fills with no kickoff are in no split and are counted tape-wide.
    """
    tagged = fills.with_columns(
        pl.col("kickoff_utc").dt.strftime("%Y-%m").alias("_km"),
        pl.col("ts").dt.strftime("%Y-%m").alias("_fm"),
    )
    in_split = tagged.filter(pl.col("_km").is_in(list(months)))
    known_total = totals["taker_rows_total"] - totals["kickoff_unknown_fills"]
    exclusions = {
        "taker_rows_total": totals["taker_rows_total"],
        "kickoff_unknown_fills": totals["kickoff_unknown_fills"],
        "month_outside_split": known_total - in_split.height,
    }
    fills_outside = int((in_split["_fm"] != in_split["_km"]).sum()) if in_split.height else 0
    return in_split, exclusions, fills_outside


def _match_ids(tape: Path, months: Sequence[str]) -> set[str]:
    """Match ids with a kickoff in ``months``, read from the tape's kickoff and match columns."""
    lazy = (
        pl.scan_parquet(tape)
        .filter(pl.col("role") == "taker")
        .filter(
            pl.col("actual_kickoff_utc").dt.convert_time_zone("UTC").dt.strftime("%Y-%m").is_in(list(months))
        )
        .select(pl.col("match_key").unique())
    )
    return set(lazy.collect()["match_key"].to_list())


def _build_split(
    fills: pl.DataFrame,
    months: Sequence[str],
    params: E.EdgeMapParams,
    variants: Sequence[tuple[str, E.EdgeMapParams, bool]],
    totals: dict[str, int],
) -> dict:
    """Entries for one split, plus every sensitivity variant. Pure: writes nothing.

    Dated-fee variants are built here too, so a missing dated rate fails before any reveal.
    """
    in_split, exclusions, fills_outside = _select_split(fills, months, totals)
    short = pl.col("shares").is_null() | (pl.col("shares") <= 0)
    exclusions["zero_token_amount"] = in_split.filter(short).height
    in_split = in_split.filter(~short)

    unknown_share: dict[str, float | None] = {}
    for m in months:
        sub = in_split.filter(pl.col("_fm") == m)
        unknown_share[m] = (
            float(sub.filter(pl.col("phase") == "unknown").height) / sub.height if sub.height else None
        )

    split_years = sorted({m[:4] for m in months})
    kick = in_split.select(
        "match_id", pl.col("kickoff_utc").dt.year().cast(pl.String).alias("ky")
    ).unique()
    kickoff_outside = int(
        kick.filter(~pl.col("ky").is_in(split_years)).select(pl.col("match_id").n_unique()).item()
    ) if kick.height else 0

    inputs = in_split.select(list(E.INPUT_COLUMNS))
    entries, counts = E.buyer_entries(inputs, params)
    exclusions.update(counts)

    built: dict[str, dict] = {}
    for name, p_var, dated in variants:
        if dated:
            ent_var, counts_var = E.buyer_entries(inputs, p_var, fee_rate_fn=dated_fee_rate)
        else:
            ent_var, counts_var = E.buyer_entries(inputs, p_var)
        built[name] = {"params": p_var, "entries": ent_var, "counts": counts_var, "dated": dated}
    return {
        "months": list(months),
        "entries": entries,
        "exclusions": exclusions,
        "unknown_share": unknown_share,
        "kickoff_outside": kickoff_outside,
        "fills_outside_kickoff_month": fills_outside,
        "matches": int(entries["match_id"].n_unique()) if entries.height else 0,
        "variants": built,
    }


# ----------------------------------------------------------------- manifest bits


def _git(*args: str) -> str | None:
    try:
        out = subprocess.run(
            ["git", *args], cwd=REPO_ROOT, capture_output=True, text=True, timeout=30, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout if out.returncode == 0 else None


def git_state() -> tuple[str, bool]:
    sha = (_git("rev-parse", "HEAD") or "").strip() or "unknown"
    dirty = bool((_git("status", "--porcelain", "--untracked-files=no") or "").strip())
    return sha, dirty


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _peak_rss_mb() -> float:
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0, 1)  # KiB on Linux


def identity_digest(reg: dict) -> str:
    """Output-identity key (F3R-001, F3R-010): the registration's content hash, which is the
    ledger key, plus the month lists, ``split_by`` and sensitivities spelled out, so editing
    any of them moves the default output directory."""
    body = {
        "registration_hash": registration_hash(reg),
        "estimate_months": list(reg["estimate_months"]),
        "check_months": list(reg["check_months"]),
        "split_by": reg.get("split_by"),
        "sensitivities": reg.get("sensitivities"),
    }
    payload = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def default_out_dir(split: str, params_digest: str, layout: str, data_digest: str, identity: str = "") -> Path:
    suffix = f"_{identity[:12]}" if identity else ""
    return (
        Path(config.VAR_DIR)
        / "challenge"
        / "edge_map"
        / f"{split}_{params_digest[:12]}_{layout[:12]}_{data_digest[:12]}{suffix}"
    )


# ------------------------------------------------------------------------- run


def _variants(reg: dict, params: E.EdgeMapParams) -> list[tuple[str, E.EdgeMapParams, bool]]:
    """(name, params, dated_fee) for each sensitivity in the registration."""
    out: list[tuple[str, E.EdgeMapParams, bool]] = []
    for sens in reg["sensitivities"]:
        name = sens["name"]
        p = params
        dated = False
        if "fee" in sens:
            if sens["fee"] != "dated":
                raise CliError(f"sensitivity {name}: unsupported fee {sens['fee']!r}")
            dated = True
        if "half_spread" in sens:
            p = dataclasses.replace(p, half_spread=float(sens["half_spread"]))
        if "weight" in sens:
            p = dataclasses.replace(p, weight=sens["weight"])
        out.append((name, p, dated))
    return out


def _table(entries: pl.DataFrame, params: E.EdgeMapParams, dims: Sequence[str], *, split: str) -> pl.DataFrame:
    """Bucket table. Candidate flags come only from the estimate split."""
    table = E.bucket_table(entries, params, dims)
    return E.mark_candidates(table, params) if split == "estimate" else table


def run(args: argparse.Namespace) -> dict:
    started = time.monotonic()
    split = args.split
    if split not in SPLITS:
        raise CliError(f"--split must be one of {SPLITS}")
    if split == "estimate" and args.reveal:
        # F3R-008: a flag that would be a silent no-op is refused, not ignored.
        raise CliError("--reveal is only valid with --split check; the estimate split never reveals")
    if split == "check" and not args.reveal:
        raise CliError("the check split is gated: pass --reveal to record the holdout reveal and run it")
    reg_path = Path(args.registration)
    reg, reg_file_sha = load_registration(reg_path)
    if reg["split_by"] != SPLIT_BY:
        raise CliError(f"registration split_by must be {SPLIT_BY!r}, got {reg['split_by']!r}")
    if split == "check" and reg.get("status") != "registered":
        raise CliError(
            f"the check split needs a registration with status 'registered' (got {reg.get('status')!r}); "
            "the owner registers the file before any reveal"
        )
    try:
        params = build_params(reg)
        variants = _variants(reg, params)
    except KeyError as exc:
        raise CliError(f"registration is missing key {exc}") from exc
    params_digest = E.params_hash(params)
    reg_digest = registration_hash(reg)
    primary_dims = tuple(reg["primary_dims"])
    est_months = list(reg["estimate_months"])
    chk_months = list(reg["check_months"])
    if set(est_months) & set(chk_months):
        raise CliError("estimate_months and check_months overlap")
    months = est_months if split == "estimate" else chk_months
    tape = Path(args.tape) if args.tape else Path(config.TRADER_TAPE_EVENTS_PATH)
    if not tape.exists():
        raise FileNotFoundError(f"tape not found: {tape}")
    git_sha, git_dirty = git_state()

    # Everything that can refuse the run happens before the reveal is recorded.
    # Only the months this run uses are mapped to strings; the tape-wide counts and the
    # match-overlap check are read from the kickoff and match columns alone.
    scope = est_months + chk_months if split == "check" else est_months
    fills = load_taker_fills(tape, scope)
    totals = kickoff_totals(tape)
    matches_in_both = len(_match_ids(tape, est_months) & _match_ids(tape, chk_months))
    if matches_in_both:
        raise CliError(f"{matches_in_both} match(es) kick off in both splits; refusing to run")
    data_version = compute_version([(tape, "timestamp")], E.EDGE_MAP_VERSION)
    tape_fp = fingerprint(tape, "timestamp")
    split_data = _build_split(fills, months, params, variants, totals)
    est_data = _build_split(fills, est_months, params, [], totals) if split == "check" else None
    if split == "check" and split_data["entries"].height == 0:
        # F3R-005: an empty holdout is refused before the one-shot reveal is spent.
        raise CliError(f"check months {chk_months} hold no entries; refusing to spend the reveal on them")

    reveal_record = None
    label_fields: dict[str, object] | None = None
    if split == "check":
        ledger_path = Path(args.ledger) if args.ledger else REPO_ROOT / reg["ledger"]
        # docs-002: labels come from the ledger as it stands before this reveal is appended.
        prior_check = sum(1 for r in L.read_ledger(ledger_path) if r.split == "check")
        label_fields = {
            "fresh_months": [] if prior_check else list(chk_months),
            "previously_revealed_months": list(chk_months) if prior_check else [],
            "prior_check_reveals_any_universe": prior_check,
        }
        reveal = L.record_reveal(
            reg["universe"],
            reg_digest,
            "check",
            variant=params_digest,
            code_sha=git_sha,
            code_dirty=git_dirty,
            now_utc=datetime.now(timezone.utc).isoformat(),
            path=ledger_path,
        )
        reveal_record = dataclasses.asdict(reveal)
        reveal_record["ledger_path"] = str(ledger_path)
        # F3R-006: the registered order is reveal-before-metrics, so a later failure still counts.
        reveal_record["crash_policy"] = (
            "recorded before any check-month metric; a failure after this point still consumes the reveal"
        )
        if reveal.warning:
            print(f"challenge_edge_map: WARNING {reveal.warning}", file=sys.stderr)

    entries = split_data["entries"]
    digest_short = data_version.split(":", 1)[-1]
    destination = (
        Path(args.out)
        if args.out
        else default_out_dir(split, params_digest, layout_digest(reg), digest_short, identity_digest(reg))
    )
    destination.mkdir(parents=True, exist_ok=True)

    tables: dict[str, dict] = {}

    def emit(name: str, frame: pl.DataFrame, extra_meta: dict[str, str] | None = None) -> pl.DataFrame:
        path = destination / name
        meta = {"edge_map_version": E.EDGE_MAP_VERSION, "split": split, "params_hash": params_digest, "data_version": data_version}
        if extra_meta:
            meta.update(extra_meta)
        write_table(frame.to_arrow(), path, metadata=meta)
        tables[name] = {"rows": int(frame.height), "sha256": _sha256_file(path)}
        return frame

    monthly = E.monthly_table(entries, primary_dims, params)
    stab = E.stability(monthly, primary_dims, params)
    if split == "estimate":
        primary = _table(entries, params, primary_dims, split=split)
        primary = primary.join(stab, on=list(primary_dims), how="left", coalesce=True)
    else:
        est_primary = _table(est_data["entries"], params, primary_dims, split="estimate")
        emit(ESTIMATE_PRIMARY_FILE, est_primary, {"split": "estimate", "role": "candidate_source"})
        check_table = E.bucket_table(entries, params, primary_dims).join(
            stab, on=list(primary_dims), how="left", coalesce=True
        )
        cand = est_primary.select([*primary_dims, "candidate_estimate"])
        primary = (
            check_table.join(cand, on=list(primary_dims), how="left", coalesce=True)
            .with_columns(pl.col("candidate_estimate").fill_null(False))
            .with_columns(
                (pl.col("candidate_estimate") & pl.col("stable").fill_null(False)).alias("candidate_check")
            )
        )
    emit(PRIMARY_FILE, primary)
    emit(
        ONEWAY_LEAGUE_FILE,
        _table(entries, params, ("league",), split=split),
        {"label": "exploratory"},
    )
    emit(
        ONEWAY_LIQUIDITY_FILE,
        _table(entries, params, ("liquidity_band",), split=split),
        {"label": "exploratory"},
    )
    emit(MONTHLY_FILE, monthly)
    emit(STABILITY_FILE, stab)
    sensitivity_summary: dict[str, dict] = {}
    for name, built in split_data["variants"].items():
        ent_var = built["entries"]
        table = _table(ent_var, built["params"], primary_dims, split=split)
        emit(f"sens_{name}.parquet", table, {"sensitivity": name})
        sensitivity_summary[name] = {
            "params_hash": E.params_hash(built["params"]),
            "entries": int(ent_var.height),
            "kept": built["counts"]["kept"],
            "eligible_cells": int(table["eligible"].sum()),
            "candidate_cells": int(table["candidate_estimate"].sum()) if split == "estimate" else None,
        }

    manifest = {
        "schema": MANIFEST_SCHEMA,
        "edge_map_version": E.EDGE_MAP_VERSION,
        "split": split,
        "split_by": SPLIT_BY,
        "months": months,
        "registration": {
            "path": str(reg_path.resolve()),
            "sha256": reg_file_sha,
            "registration_hash": reg_digest,
            "status": reg.get("status"),
            "universe": reg["universe"],
            "version": reg["version"],
        },
        "layout_digest": layout_digest(reg),
        "params_hash": params_digest,
        "params": reg["params"],
        "primary_dims": list(primary_dims),
        "data_version": data_version,
        "inputs": {"tape": {"path": str(tape.resolve()), "fingerprint": tape_fp.as_list()}},
        "git": {"sha": git_sha, "dirty": git_dirty, "dirty_scope": "tracked files"},
        "exclusions": split_data["exclusions"],
        "matches_in_both_splits": matches_in_both,
        "fills_outside_kickoff_month": split_data["fills_outside_kickoff_month"],
        "unknown_phase_share_by_month": split_data["unknown_share"],
        "matches_in_split_kicking_off_outside_split_year": split_data["kickoff_outside"],
        "entries": int(entries.height),
        "matches": split_data["matches"],
        "outputs": tables,
        "candidate_source": (
            {"file": ESTIMATE_PRIMARY_FILE, "split": "estimate", "matches": est_data["matches"], "entries": int(est_data["entries"].height), "exclusions": est_data["exclusions"]}
            if split == "check"
            else None
        ),
        "exploratory": [ONEWAY_LEAGUE_FILE, ONEWAY_LIQUIDITY_FILE],
        "sensitivities": sensitivity_summary,
        "reveal": reveal_record,
        "fresh_months": label_fields["fresh_months"] if label_fields else None,
        "previously_revealed_months": label_fields["previously_revealed_months"] if label_fields else None,
        "prior_check_reveals_any_universe": label_fields["prior_check_reveals_any_universe"] if label_fields else None,
        "statement": STATEMENT,
        "generated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "wall_s": round(time.monotonic() - started, 1),
        "peak_rss_mb": _peak_rss_mb(),
        "argv": sys.argv,
    }
    write_metadata_file(destination / MANIFEST_FILE, manifest)
    return {"out_dir": destination, "manifest": manifest, "primary": primary}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--registration", type=Path, required=True, help="registration JSON")
    parser.add_argument("--split", choices=SPLITS, required=True)
    parser.add_argument(
        "--reveal",
        action="store_true",
        help=(
            "required for --split check, refused with --split estimate. Records the one-shot holdout "
            "reveal before any check metric is computed; a failure after that point still consumes the reveal."
        ),
    )
    parser.add_argument("--tape", type=Path, default=None, help="trader_tape_events parquet (default config.TRADER_TAPE_EVENTS_PATH)")
    parser.add_argument("--ledger", type=Path, default=None, help="holdout ledger (default: registration 'ledger' under the repo root)")
    parser.add_argument("--out", type=Path, default=None, help="output directory (default var/challenge/edge_map/<split>_<params>_<layout>_<data>)")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = run(args)
    except (CliError, ValueError, FileNotFoundError) as exc:
        print(f"challenge_edge_map: {exc}", file=sys.stderr)
        return 2
    except KeyError as exc:
        print(f"challenge_edge_map: missing key {exc}", file=sys.stderr)
        return 2
    print(f"wrote {result['out_dir'] / MANIFEST_FILE}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
