"""L0 ESPN match events (atom A3).

Reads the ESPN match-event tape (read-only), maps each event to the trigger
kinds the edge programme uses, nets the running score for VAR reviews, and
answers as-of state queries ("seconds since the last goal / red / VAR /
penalty, and the goal difference from the token's side") with a vectorised
``join_asof``.

Event-kind mapping (probed on the real ``match_events.parquet``, 7,678 rows,
1,006 matches, 14 distinct ``event_type`` values, 2026-12-15)::

    event_type                                 rows  kinds
    goal, goal---header|volley|free-kick     2,642  goal
    own-goal                                    86  goal      (credited to is_home, see below)
    penalty---scored                           249  goal + penalty
    penalty---missed|saved|hit-woodwork        79  penalty
    red-card (and second-yellow*)             188  red_card
    deleted-after-review                       136  var       (netting, see below)
    var---referee-decision-cancelled|confirmed 389  var
    yellow-card                              3,909  (none: not a trigger kind)

``is_goal_type`` (``backend.data.events``) decides the goal family, so the
mapping stays in step with the rest of the repository.

Score convention
----------------
* ``is_home`` on a goal-type row names the side **credited** with the goal,
  own-goals included.  Probe: against the final scores in
  ``results/big4_matches.parquet`` (775 joined matches), crediting the row's
  ``is_home`` side gives 763 exact scorelines; flipping own-goals gives 700.
* ESPN's ``home_score`` / ``away_score`` are **null on every row** of the real
  file, so the running score is computed here, never read.
* VAR netting (``NET_DISALLOWED_GOALS``): a ``deleted-after-review`` row cancels
  the latest earlier, not-yet-cancelled goal of the same side that was visible
  no later than the review.  The score drops by one on that side at the review's
  visible instant; the goal row stays as an event (its trigger still fires).
  **Probe caveat:** on the real file this netting scores *fewer* finals than no
  netting (no netting 763/775, sequence-linked netting 689/775, time-constrained
  netting 719/775).  Orchestrator decision 2026-12-15: netting is **off** by
  default because the real goal rows already omit disallowed goals; the netting
  path is kept (and tested) behind the switch.

Visibility
----------
``visible_ts_s = event_ts_s + lag_s`` with ``event_ts_s`` the ESPN ``wallclock_utc``
in UTC epoch seconds.  The real file's ``publication_bound_utc`` is exactly
``wallclock_utc + 30 s`` on every row; the default lag is the owner's
``ESPN_OBSERVATION_LAG_S`` (0, research) and is not second-guessed here.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Sequence

import polars as pl

from backend import config
from backend.data.copy_trade.edge import contracts as C
from backend.data.events import is_goal_type

BUILDER_VERSION = "edge.match_events.v1"

# Owner-facing switch for VAR netting.  True per the brief and the synthetic
# fixture; the real-data probe in the module docstring favours False.
NET_DISALLOWED_GOALS = False

DISALLOWED_EVENT_TYPE = "deleted-after-review"

EVENTS_STATE_SCHEMA: C.Schema = {
    "token_key": pl.Utf8,
    "ts_s": pl.Int64,
    "secs_since_goal": pl.Float64,
    "secs_since_red": pl.Float64,
    "secs_since_var": pl.Float64,
    "secs_since_penalty": pl.Float64,
    "goal_diff": pl.Int64,
    "events_null_reason": pl.Utf8,
}

_LEGS = ("home", "away", "draw")
_SOURCE_COLUMNS = ["match_key", "sequence", "event_type", "is_home", "wallclock_utc"]
_KIND_ORDER = ("goal", "red_card", "var", "penalty")


def event_kinds(event_type: object) -> tuple[str, ...]:
    """Trigger kinds an ESPN ``event_type`` contributes to (possibly several)."""

    if not isinstance(event_type, str):
        return ()
    et = event_type.strip().lower()
    kinds: list[str] = []
    if is_goal_type(et):
        kinds.append("goal")
    if et.startswith("red-card") or et.startswith("second-yellow"):
        kinds.append("red_card")
    if et == DISALLOWED_EVENT_TYPE or et.startswith("var---"):
        kinds.append("var")
    if et.startswith("penalty---") or et.startswith("penalty-"):
        kinds.append("penalty")
    return tuple(kinds)


def _require_columns(frame: pl.DataFrame, names: Sequence[str], label: str) -> None:
    missing = [c for c in names if c not in frame.columns]
    if missing:
        raise KeyError(f"{label} is missing columns: {missing}")


def _link_disallowed(rows: list[dict[str, Any]]) -> dict[tuple[str, int], int]:
    """Map (match_key, review sequence) -> cancelled goal sequence for one tape.

    ``rows`` are goal-kind and review rows as dicts with keys match_key,
    sequence, is_home, visible_ts_s, kind_goal, kind_review.  Deterministic:
    reviews are processed in sequence order; each takes the latest unused
    eligible goal.
    """

    links: dict[tuple[str, int], int] = {}
    by_match: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        by_match.setdefault(r["match_key"], []).append(r)
    for match_key, group in by_match.items():
        goals = sorted((r for r in group if r["kind_goal"]), key=lambda r: r["sequence"])
        reviews = sorted((r for r in group if r["kind_review"]), key=lambda r: r["sequence"])
        used: set[int] = set()
        for rv in reviews:
            eligible = [
                g
                for g in goals
                if g["sequence"] < rv["sequence"]
                and g["is_home"] == rv["is_home"]
                and g["visible_ts_s"] <= rv["visible_ts_s"]
                and g["sequence"] not in used
            ]
            if eligible:
                chosen = eligible[-1]["sequence"]
                used.add(chosen)
                links[(match_key, rv["sequence"])] = chosen
    return links


def load_match_events(path: Path | None = None, *, lag_s: int = C.ESPN_OBSERVATION_LAG_S) -> pl.DataFrame:
    """MATCH_EVENTS_SCHEMA from ESPN match_events.parquet (read-only); goals net of VAR
    'deleted-after-review'; running score after each event."""

    if not isinstance(lag_s, int) or isinstance(lag_s, bool) or lag_s < 0:
        raise ValueError(f"lag_s must be a non-negative int, got {lag_s!r}")
    src = Path(path) if path is not None else Path(config.MATCH_EVENTS)
    if not src.exists():
        raise FileNotFoundError(f"ESPN match events not found: {src} (dataset espn_match_events)")

    raw = pl.read_parquet(src, columns=_SOURCE_COLUMNS)
    if raw.select(pl.col("wallclock_utc").is_null().any()).item():
        raise ValueError(f"{src}: null wallclock_utc rows; cannot place events in time")

    base = raw.with_columns(
        pl.col("event_type").str.strip_chars().str.to_lowercase().alias("_et"),
        pl.col("wallclock_utc").dt.epoch("s").cast(pl.Int64).alias("event_ts_s"),
        pl.col("sequence").cast(pl.Int64),
    )
    types = base.get_column("_et").drop_nulls().unique().to_list()
    pairs = [(t, k) for t in sorted(types) for k in event_kinds(t)]
    kind_map = pl.DataFrame(
        {"_et": [p[0] for p in pairs], "kind": [p[1] for p in pairs]},
        schema={"_et": pl.Utf8, "kind": pl.Utf8},
    )
    # Rows whose event_type maps to no kind (yellow cards) drop out here.
    events = base.join(kind_map, on="_et", how="inner").with_columns(
        (pl.col("event_ts_s") + lag_s).alias("visible_ts_s"),
        pl.col("is_home").cast(pl.Boolean),
    )

    # Netting: link each deleted-after-review to the goal it cancels.
    links: dict[tuple[str, int], int] = {}
    if NET_DISALLOWED_GOALS:
        pool = events.filter(
            (pl.col("kind") == "goal")
            | ((pl.col("kind") == "var") & (pl.col("_et") == DISALLOWED_EVENT_TYPE))
        )
        candidates = [
            {
                "match_key": r["match_key"],
                "sequence": r["sequence"],
                "is_home": r["is_home"],
                "visible_ts_s": r["visible_ts_s"],
                "kind_goal": r["kind"] == "goal",
                "kind_review": r["kind"] == "var",
            }
            for r in pool.select("match_key", "sequence", "is_home", "visible_ts_s", "kind").to_dicts()
        ]
        links = _link_disallowed(candidates)

    link_df = pl.DataFrame(
        {
            "match_key": [k[0] for k in links],
            "sequence": [k[1] for k in links],
            "_cancelled": [True] * len(links),
        },
        schema={"match_key": pl.Utf8, "sequence": pl.Int64, "_cancelled": pl.Boolean},
    )
    events = events.join(link_df, on=["match_key", "sequence"], how="left").with_columns(
        pl.col("_cancelled").fill_null(False)
    )

    # Score deltas: a counted goal adds one to its side; a netted review
    # removes one from the side whose goal it cancels.  Penalty and other rows add zero.
    is_goal_row = pl.col("kind") == "goal"
    is_netted_review = pl.col("_cancelled") & (pl.col("kind") == "var")
    events = events.with_columns(
        pl.when(is_goal_row & pl.col("is_home")).then(1)
        .when(is_netted_review & pl.col("is_home")).then(-1)
        .otherwise(0).cast(pl.Int64).alias("_dh"),
        pl.when(is_goal_row & ~pl.col("is_home")).then(1)
        .when(is_netted_review & ~pl.col("is_home")).then(-1)
        .otherwise(0).cast(pl.Int64).alias("_da"),
    )
    events = events.sort(["match_key", "visible_ts_s", "sequence", "kind"]).with_columns(
        pl.col("_dh").cum_sum().over("match_key").alias("_ch"),
        pl.col("_da").cum_sum().over("match_key").alias("_ca"),
    ).with_columns(
        # Rows that become visible at the same instant share the state after all of them.
        pl.col("_ch").last().over(["match_key", "visible_ts_s"]).alias("home_score"),
        pl.col("_ca").last().over(["match_key", "visible_ts_s"]).alias("away_score"),
    )
    out = events.select(
        pl.col("match_key"),
        pl.col("event_ts_s"),
        pl.col("visible_ts_s"),
        pl.col("kind"),
        pl.col("is_home"),
        pl.col("home_score"),
        pl.col("away_score"),
    )
    return C.conform(out, C.MATCH_EVENTS_SCHEMA)


def covered_matches(path: Path | None = None) -> pl.DataFrame:
    """[match_key] with ESPN events coverage (fixture present).  Others are 'unknown'."""

    src = Path(path) if path is not None else Path(config.FIXTURE_MAP)
    if not src.exists():
        raise FileNotFoundError(f"ESPN fixture map not found: {src} (dataset espn_fixture_map)")
    fixtures = pl.read_parquet(src, columns=["match_key", "match_id", "espn_event_id"])
    return (
        fixtures.filter(pl.col("match_key").is_not_null() & pl.col("espn_event_id").is_not_null())
        .select("match_key")
        .unique()
        .sort("match_key")
    )


def event_triggers(events: pl.DataFrame) -> pl.DataFrame:
    """TRIGGER_SCHEMA rows (goal/red_card/var/penalty) at visible_ts_s."""

    _require_columns(events, ["match_key", "visible_ts_s", "kind"], "events")
    out = events.select(
        pl.col("match_key"),
        pl.col("visible_ts_s").alias("trigger_ts_s"),
        pl.col("kind"),
    ).sort(["match_key", "trigger_ts_s", "kind"])
    bad = set(out.get_column("kind").unique().to_list()) - set(_KIND_ORDER)
    if bad:
        raise ValueError(f"unknown event kinds: {sorted(bad)}")
    return C.conform(out, C.TRIGGER_SCHEMA)


def _goal_diff_expr(leg: pl.Expr, symbol: pl.Expr, diff: pl.Expr) -> pl.Expr:
    """Goal difference from the token's side (token_key convention, see docstring)."""

    return (
        pl.when((leg == "home") & (symbol == "YES")).then(diff)
        .when((leg == "home") & (symbol == "NO")).then(-diff)
        .when((leg == "away") & (symbol == "YES")).then(-diff)
        .when((leg == "away") & (symbol == "NO")).then(diff)
        .when((leg == "draw") & (symbol == "YES")).then(-diff.abs())
        .when((leg == "draw") & (symbol == "NO")).then(diff.abs())
        .otherwise(None)
        .cast(pl.Int64)
    )


def events_state_asof(queries: pl.DataFrame, events: pl.DataFrame, covered: pl.DataFrame) -> pl.DataFrame:
    """For queries [token_key, ts_s, match_key, leg, token_symbol]: secs_since_goal/red/var/penalty,
    goal_diff (token's side), events_null_reason ('no_events' if match not covered).  Uses events
    with visible_ts_s < ts_s only.  Output columns: token_key, ts_s, secs_since_goal, secs_since_red,
    secs_since_var, secs_since_penalty, goal_diff, events_null_reason."""

    _require_columns(queries, ["token_key", "ts_s", "match_key", "leg", "token_symbol"], "queries")
    _require_columns(events, ["match_key", "visible_ts_s", "kind", "home_score", "away_score"], "events")
    _require_columns(covered, ["match_key"], "covered")
    legs = set(queries.get_column("leg").unique().to_list())
    symbols = set(queries.get_column("token_symbol").unique().to_list())
    if not legs <= set(_LEGS):
        raise ValueError(f"unknown leg values: {sorted(legs - set(_LEGS))}")
    if not symbols <= set(C.TOKEN_SYMBOLS):
        raise ValueError(f"unknown token_symbol values: {sorted(symbols - set(C.TOKEN_SYMBOLS))}")

    covered_keys = (
        covered.select(pl.col("match_key").cast(pl.Utf8)).unique().with_columns(pl.lit(True).alias("_covered"))
    )
    q = (
        queries.select(
            pl.col("token_key").cast(pl.Utf8),
            pl.col("ts_s").cast(pl.Int64),
            pl.col("match_key").cast(pl.Utf8),
            pl.col("leg").cast(pl.Utf8),
            pl.col("token_symbol").cast(pl.Utf8),
        )
        .with_row_index("_ord")
        .join(covered_keys, on="match_key", how="left")
        .with_columns(pl.col("_covered").fill_null(False))
        .sort("ts_s")
    )

    # Last visible running score strictly before ts_s (0-0 when none yet).
    state_src = events.select("match_key", "visible_ts_s", "home_score", "away_score").sort("visible_ts_s")
    state = q.join_asof(
        state_src,
        left_on="ts_s",
        right_on="visible_ts_s",
        by="match_key",
        strategy="backward",
        allow_exact_matches=False,
        check_sortedness=False,
    )
    diff = pl.col("home_score").fill_null(0) - pl.col("away_score").fill_null(0)
    state = state.with_columns(
        pl.when(pl.col("_covered"))
        .then(_goal_diff_expr(pl.col("leg"), pl.col("token_symbol"), diff))
        .otherwise(None)
        .cast(pl.Int64)
        .alias("goal_diff"),
    )

    # Seconds since the last visible event of each kind (null when none yet).
    secs: dict[str, str] = {
        "goal": "secs_since_goal",
        "red_card": "secs_since_red",
        "var": "secs_since_var",
        "penalty": "secs_since_penalty",
    }
    for kind, col in secs.items():
        right = (
            events.filter(pl.col("kind") == kind)
            .select("match_key", pl.col("visible_ts_s").alias("_last_ts"))
            .sort("_last_ts")
        )
        joined = state.select("_ord", "ts_s", "match_key").sort("ts_s").join_asof(
            right,
            left_on="ts_s",
            right_on="_last_ts",
            by="match_key",
            strategy="backward",
            allow_exact_matches=False,
            check_sortedness=False,
        )
        state = state.join(
            joined.select("_ord", (pl.col("ts_s") - pl.col("_last_ts")).cast(pl.Float64).alias(col)),
            on="_ord",
            how="left",
        )

    out = (
        state.with_columns(
            pl.when(pl.col("_covered"))
            .then(pl.lit(None, dtype=pl.Utf8))
            .otherwise(pl.lit("no_events"))
            .alias("events_null_reason"),
        )
        .sort("_ord")
        .select(
            "token_key",
            "ts_s",
            "secs_since_goal",
            "secs_since_red",
            "secs_since_var",
            "secs_since_penalty",
            "goal_diff",
            "events_null_reason",
        )
    )
    return C.conform(out, EVENTS_STATE_SCHEMA)
