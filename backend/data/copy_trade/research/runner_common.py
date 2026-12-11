"""Shared runner plumbing for the copy-trade research scripts.

Frozen-spec loading, data-version gates, the prepared-event loader and the
cohort builder. Moved verbatim from ``scripts/copy_trade_feasibility.py`` and
``scripts/copy_trade_sizing_sltp.py`` so that sibling scripts no longer load
each other through ``spec_from_file_location``. No CLI code lives here.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Sequence

import polars as pl

from backend import config
from backend.data import versions
from backend.data.copy_trade import model, sltp
from backend.data.copy_trade.research import cache
from backend.data.factors.preregistration import preregistration_hash
from backend.data.versions import factor_data_version


PREREGISTRATION_SCHEMA = "copy_trade_feasibility_preregistration_v1"


def load_preregistration(path: Path) -> tuple[dict[str, Any], str]:
    """Load the frozen JSON and assert every value the module mirrors."""

    try:
        spec = json.loads(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise ValueError(f"cannot read preregistration {path}: {error}") from error
    if not isinstance(spec, dict):
        raise ValueError("preregistration must be a JSON object")
    if spec.get("schema") != PREREGISTRATION_SCHEMA:
        raise ValueError(
            f"preregistration schema must be {PREREGISTRATION_SCHEMA!r}, "
            f"got {spec.get('schema')!r}"
        )

    delays = spec["delays"]
    if tuple(delays["ladder_seconds"]) != (0, 30, 300, 3600):
        raise ValueError("preregistration delay ladder changed")
    if delays["search_window_seconds"] != model.SEARCH_WINDOW_SECONDS:
        raise ValueError("preregistration search window changed")
    if spec["fill_model"]["max_walk_prints"] != model.MAX_WALK_PRINTS:
        raise ValueError("preregistration max walk prints changed")

    sizing = spec["sizing"]
    frozen_sizing = {
        "paper_bankroll_usd": model.PAPER_BANKROLL_USD,
        "fixed_stake_usd": model.FIXED_STAKE_USD,
        "cap_fraction": model.CAP_FRACTION,
        "token_cap_usd": model.TOKEN_CAP_USD,
        "market_cap_usd": model.MARKET_CAP_USD,
        "total_open_cost_cap_usd": model.TOTAL_OPEN_COST_CAP_USD,
        "max_concurrent_positions": model.MAX_CONCURRENT_POSITIONS,
    }
    for key, expected in frozen_sizing.items():
        if float(sizing[key]) != float(expected):
            raise ValueError(f"preregistration sizing.{key} changed")

    if tuple(spec["cohorts"]["B"]["wallets"]) != model.COHORT_B_WALLETS:
        raise ValueError("preregistration Cohort B wallets changed")
    if spec["cohorts"]["B"]["entry_window"]["start_utc"] != model.COHORT_B_START_UTC:
        raise ValueError("preregistration Cohort B start changed")
    if spec["cohorts"]["B"]["entry_window"]["end_utc"] != model.COHORT_B_END_UTC:
        raise ValueError("preregistration Cohort B end changed")

    try:
        exits = spec["exits"]
        if exits["no_sell"] != "hold to settlement":
            raise ValueError("preregistration no-sell policy changed")
        if "missed close" not in exits["missed_close"].lower():
            raise ValueError("preregistration missed-close policy changed")
        if "missed exit" not in exits["unfillable_sell"].lower():
            raise ValueError("preregistration unfillable-sell policy changed")
        if "copy entry time" not in exits["mirror_sell"]:
            raise ValueError("preregistration mirrored-sell timing changed")
    except KeyError as error:
        raise ValueError(f"preregistration: missing field {error}") from error

    gate = spec["gate"]
    if gate["primary_delay_seconds"] != model.PRIMARY_DELAY_SECONDS:
        raise ValueError("preregistration primary delay changed")
    thresholds = spec["gate"]["thresholds"]
    frozen_thresholds = {
        "min_months": model.GATE_MIN_MONTHS,
        "min_filled_signals": model.GATE_MIN_SIGNALS,
        "max_capacity_capped_fraction": model.GATE_MAX_CAPACITY_FRACTION,
        "max_concentration": model.GATE_MAX_CONCENTRATION,
        "alpha": model.GATE_ALPHA,
    }
    for key, expected in frozen_thresholds.items():
        if float(thresholds[key]) != float(expected):
            raise ValueError(f"preregistration gate.thresholds.{key} changed")

    return spec, preregistration_hash(spec)


def _event_sidecar(event_frame: Path) -> Path:
    return event_frame.with_name(event_frame.name.replace(".parquet", ".meta.json"))


def _tape_rows(path: Path) -> int:
    import pyarrow.parquet as pq

    try:
        return int(pq.ParquetFile(path).metadata.num_rows)
    except OSError as error:
        raise ValueError(f"cannot read tape metadata {path}: {error}") from error


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return "sha256:" + digest.hexdigest()


def validate_versions(
    *,
    spec: dict[str, Any],
    event_frame: Path,
    membership_path: Path,
    panel_path: Path,
    tape_path: Path,
    current_factor: str | None = None,
) -> dict[str, Any]:
    """Fail loudly on a stale cache, a foreign panel or a missing settlement."""

    expected_event = spec["data"]["event_frame_expected_data_version"]
    expected_rows = int(spec["data"]["event_frame_expected_row_count"])
    if current_factor is None:
        current_factor = factor_data_version()
    if current_factor != expected_event:
        raise ValueError(
            "current factor data version does not match the frozen registration: "
            f"{current_factor} vs {expected_event}; a new tape needs a new registration"
        )
    sidecar_path = _event_sidecar(event_frame)
    if not sidecar_path.exists():
        raise ValueError(f"event cache sidecar is missing: {sidecar_path}; rebuild the cache")
    sidecar = json.loads(sidecar_path.read_text(encoding="utf-8"))
    if sidecar.get("data_version") != expected_event:
        raise ValueError(
            "event cache is stale: sidecar data_version "
            f"{sidecar.get('data_version')!r} != current {expected_event!r}; "
            "rebuild var/factors/trader_tape_events.parquet before running"
        )
    tape_rows = _tape_rows(tape_path)
    if int(sidecar.get("row_count", -1)) != expected_rows:
        raise ValueError(
            f"event cache row_count {sidecar.get('row_count')!r} != frozen {expected_rows}; "
            "rebuild the event cache"
        )
    if expected_rows != 2 * tape_rows:
        raise ValueError(
            f"event cache row_count {expected_rows} != 2 x tape fills {tape_rows}"
        )

    membership = json.loads(membership_path.read_text(encoding="utf-8"))
    membership_version = membership.get("data_version")
    if membership_version != spec["data"]["membership_artifact_data_version"]:
        raise ValueError(
            "membership artifact data_version changed: "
            f"{membership_version!r} != frozen "
            f"{spec['data']['membership_artifact_data_version']!r}"
        )
    panel_versions = (
        pl.scan_parquet(panel_path).select("data_version").unique().collect()["data_version"].drop_nulls().to_list()
    )
    if panel_versions != [spec["data"]["panel_data_version"]]:
        raise ValueError(
            f"panel data_version {panel_versions!r} != frozen "
            f"{spec['data']['panel_data_version']!r}"
        )
    settlement = Path(config.SETTLEMENT_PATH)
    if not settlement.exists():
        raise ValueError(
            f"settlement dataset is missing: {settlement}; see docs/DATA_REGISTER.md"
        )

    return {
        "event_frame_data_version": expected_event,
        "event_frame_row_count": expected_rows,
        "factor_data_version": current_factor,
        "tape_rows": tape_rows,
        "panel_data_version": panel_versions[0],
        "membership_data_version": membership_version,
        "membership_panel_match": membership_version == panel_versions[0],
        "tape_vs_membership_versions_differ": current_factor != membership_version,
        "tape_path": str(tape_path),
        "settlement_path": str(settlement),
        "settlement_sha256": _file_sha256(settlement),
        "panel_path": str(panel_path),
        "membership_path": str(membership_path),
        "event_frame_path": str(event_frame),
    }


LOADER_VERSION = "copy_trade_load_events_v1"


CACHE_ROOT = Path(config.VAR_DIR) / "cache" / "copy_trade"


_DISABLED_CACHE_VALUES = {"0", "false", "off", "no"}


def _cache_root() -> Path:
    override = os.environ.get("HTF_COPY_TRADE_CACHE_ROOT")
    return Path(override) if override else CACHE_ROOT


def _cache_enabled() -> bool:
    value = os.environ.get("HTF_COPY_TRADE_CACHE", "")
    return value.strip().lower() not in _DISABLED_CACHE_VALUES


def _load_events_key(
    *, event_frame: Path, wallets: list[str]
) -> tuple[str, str]:
    """The cache key and the dataset version it was derived from."""

    dataset_version = versions.compute_version(
        [(event_frame, None)], builder_version=LOADER_VERSION
    )
    key = cache.cache_key(
        namespace="feasibility.load_events",
        dataset_version=dataset_version,
        schema_version=LOADER_VERSION,
        inputs={"columns": list(model.EVENT_COLUMNS), "wallets": sorted(wallets)},
    )
    return key, dataset_version


def _counts_frame(n_conditions: int, unusable_buys: int, unusable_sells: int) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "n_conditions": [int(n_conditions)],
            "unusable_buys": [int(unusable_buys)],
            "unusable_sells": [int(unusable_sells)],
        },
        schema={
            "n_conditions": pl.Int64,
            "unusable_buys": pl.Int64,
            "unusable_sells": pl.Int64,
        },
    )


def _read_cached_events(root: Path, key: str) -> tuple[pl.DataFrame, pl.DataFrame, int, int, int] | None:
    """Unpack a cache entry, treating anything unexpected as a plain miss."""

    frames = cache.read_prepared(root, key)
    if frames is None or set(frames) != {"buys", "sells", "counts"}:
        return None
    counts = frames["counts"]
    if counts.height != 1 or list(counts.columns) != [
        "n_conditions",
        "unusable_buys",
        "unusable_sells",
    ]:
        return None
    row = counts.row(0)
    return (
        frames["buys"],
        frames["sells"],
        int(row[0]),
        int(row[1]),
        int(row[2]),
    )


def _compute_events(
    *,
    event_frame: Path,
    wallets: list[str],
) -> tuple[pl.DataFrame, pl.DataFrame, int, int, int]:
    columns = list(model.EVENT_COLUMNS)
    relevant = (
        pl.scan_parquet(event_frame)
        .select(columns)
        .filter(
            (pl.col("side") == "BUY")
            | ((pl.col("side") == "SELL") & pl.col("wallet").is_in(wallets))
        )
        .collect()
    )
    raw_buys = relevant.filter(pl.col("side") == "BUY")
    raw_sells = relevant.filter(pl.col("side") == "SELL")
    if raw_buys.height == 0:
        raise ValueError("event frame has no BUY rows")
    condition_ids = sorted(
        set(raw_buys["condition_id"].to_list())
        | set(raw_sells["condition_id"].to_list())
    )
    buys = model.add_token_ids(model.prepare_events(raw_buys), condition_ids=condition_ids)
    sells = model.add_token_ids(model.prepare_events(raw_sells), condition_ids=condition_ids)
    unusable_buys = int(raw_buys.height - buys.height)
    unusable_sells = int(raw_sells.height - sells.height)
    if buys.height and (buys["condition_code"] < 0).any():
        raise ValueError("a BUY print has a condition outside the token mapping")
    if sells.height and (sells["condition_code"] < 0).any():
        raise ValueError("a copied-wallet SELL has a condition outside the token mapping")
    return buys, sells, len(condition_ids), unusable_buys, unusable_sells


def load_events(
    *,
    event_frame: Path,
    wallets: list[str],
) -> tuple[pl.DataFrame, pl.DataFrame, int, int, int]:
    """Load BUY prints and the copied wallets' SELL legs, with token ids.

    Prepared frames are memoised by data version, column set and wallet list.
    The cache is an optimisation only: any read or write failure falls back to
    the uncached computation, so it can never fail a study.
    """

    if not _cache_enabled():
        return _compute_events(event_frame=event_frame, wallets=wallets)

    root = _cache_root()
    try:
        key, dataset_version = _load_events_key(
            event_frame=event_frame, wallets=wallets
        )
    except Exception:  # noqa: BLE001 - a broken key is only a missed shortcut
        return _compute_events(event_frame=event_frame, wallets=wallets)
    try:
        cached = _read_cached_events(root, key)
    except Exception:  # noqa: BLE001 - a broken entry is only a missed shortcut
        cached = None
    if cached is not None:
        return cached

    result = _compute_events(event_frame=event_frame, wallets=wallets)
    buys, sells, n_conditions, unusable_buys, unusable_sells = result
    try:
        cache.write_prepared(
            root,
            key,
            frames={
                "buys": buys,
                "sells": sells,
                "counts": _counts_frame(n_conditions, unusable_buys, unusable_sells),
            },
            meta={
                "event_frame": str(event_frame),
                "dataset_version": dataset_version,
            },
        )
    except Exception:  # noqa: BLE001 - a failed write costs a recomputation only
        return result
    try:
        cache.prune(root)
    except Exception:  # noqa: BLE001 - pruning is best-effort
        pass
    return result



COHORT_B_LABEL = "hindsight set, not a tradeable selector"


class Cohort:
    """Everything one cohort's configs share; forked into the workers."""

    def __init__(
        self,
        *,
        cohort_id: str,
        label: str,
        hindsight: bool,
        signals: pl.DataFrame,
        buys: pl.DataFrame,
        sells: pl.DataFrame,
        wallets: Sequence[str],
    ):
        self.cohort_id = cohort_id
        self.label = label
        self.hindsight = hindsight
        self.signals = signals
        self.wallets = list(wallets)
        self.signal_frame = sltp.build_signal_frame(signals)
        self.prints = model.PrintIndex(buys)
        self.paths = sltp.PricePathIndex(self.prints)
        self.sells = model.SellIndex(sells)

    def by_month(self) -> dict[str, int]:
        if self.signals.height == 0:
            return {}
        counts = (
            self.signals.group_by("decision_month")
            .len(name="signals")
            .sort("decision_month")
        )
        return {
            str(row["decision_month"]): int(row["signals"])
            for row in counts.iter_rows(named=True)
        }


def load_cohorts(
    *,
    event_frame: Path,
    membership_path: Path,
) -> tuple[dict[str, Cohort], dict[str, Any]]:
    membership = json.loads(membership_path.read_text(encoding="utf-8"))
    memberships = membership["memberships"]["consistency_primary"]
    windows = model.decision_windows(memberships)
    wallets = sorted(
        {wallet for group in memberships.values() for wallet in group}
        | set(model.COHORT_B_WALLETS)
    )
    buys, sells, _conditions, _unusable_buys, _unusable_sells = load_events(
        event_frame=event_frame, wallets=wallets
    )
    cohort_a = model.build_cohort_a_signals(
        buys, memberships=memberships, windows=windows
    )
    cohort_b = model.build_cohort_b_signals(buys)
    cohort_a_wallets = sorted(
        {wallet for group in memberships.values() for wallet in group}
    )
    cohort_b_wallets = list(model.COHORT_B_WALLETS)

    cohorts: dict[str, Cohort] = {}
    for cohort_id, signals, cohort_wallets, label, hindsight in (
        (
            "A",
            cohort_a,
            cohort_a_wallets,
            "Experiment C consistency cohort (point-in-time)",
            False,
        ),
        ("B", cohort_b, cohort_b_wallets, COHORT_B_LABEL, True),
    ):
        token_ids = sorted(set(int(value) for value in signals["token_id"].to_list()))
        buys_subset = buys.filter(pl.col("token_id").is_in(token_ids))
        sells_subset = sells.filter(
            pl.col("wallet").is_in(cohort_wallets)
            & pl.col("token_id").is_in(token_ids)
        )
        cohorts[cohort_id] = Cohort(
            cohort_id=cohort_id,
            label=label,
            hindsight=hindsight,
            signals=signals,
            buys=buys_subset,
            sells=sells_subset,
            wallets=cohort_wallets,
        )
    return cohorts, {
        "event_rows_used": int(buys.height + sells.height),
        "buy_prints": int(buys.height),
        "copied_wallet_sells": int(sells.height),
        "cohort_a_tokens": len(cohorts["A"].paths.token_ids()),
        "cohort_b_tokens": len(cohorts["B"].paths.token_ids()),
    }
