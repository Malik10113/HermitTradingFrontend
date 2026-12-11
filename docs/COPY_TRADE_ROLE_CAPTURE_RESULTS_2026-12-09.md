# Copy-trade — role split, event panel and capture curve (2026-12-09)

## Re-run 2026-12-11 (code 0cbd4c6)

Method: `scripts/copy_trade_role_split.py` and `scripts/copy_trade_capture.py` on code 0cbd4c6 with the inputs listed in F3-compare §15, using membership `walkforward_consistency.json`, an assumed input (the published doc names no membership file and the artifact records no membership path or hash; F3-compare §15); artifacts under `var/rerun_1211/role_capture/` (role split SHA-256 `5e570bd4…`, capture curve `89b13e02…`); only the figures in the table and the superseded list were re-measured.

| Figure | Published | Re-run 2026-12-11 |
|---|---|---|
| Cohort A fills, role split (`cohorts/A/fills`) | 634,291 | 285,728 |
| Maker share of fills (`cohorts/A/maker_share`) | 89.3% | 97.2% |
| Taker share of fills (`cohorts/A/taker_fills` / `fills`, 7,959 / 285,728) | 10.7% | 2.8% |
| Taker markout @ 30 s, bp (`cohorts/A/markout_by_role/taker/30`) | +41.63 [+24.97, +59.57] | +139.53 [+66.14, +214.77] |
| Maker markout @ 30 s, bp (`cohorts/A/markout_by_role/maker/30`) | −5.00 [−14.82, +4.83] | −9.38 [−22.27, +3.80] |
| Pre-registered verdict (`verdict`) | taker | taker |
| Cohort B taker / maker @ 30 s, bp | −36.35 / −18.10 | unchanged |
| Capture ratio, cohort A taker, 30 s horizon, 5 s delay (`cells`, all/all/all) | 0.358 [0.091, 0.534] | 0.324 [0.089, 0.555] |
| Capture ratio, same, 15 s delay | 0.332 [0.186, 0.472] | 0.266 [−0.002, 0.520] |

Partial exits with unknown settlement: 0 (0.00 USD)

> Figures below are the original publication; where the table above differs, the re-run supersedes them.

### Superseded statements (re-run 2026-12-11)

- §1 (l.18): "Cohort A (point-in-time, 634,291 fills)" → 285,728 fills.
- §1 table (l.23–24): see the table above (shares, markouts and intervals).
- §3 table (l.60–62), n column: 101,741 / 101,728 / 101,693 at 0 / 5 / 15 s → 6,387 / 6,385 / 6,383.
- §3 (l.60–62): 0 s ratio 1.000 unchanged; 5 s 0.358 → 0.324; 15 s 0.332 → 0.266 (intervals in the table above).
- §3 (l.65–66): "roughly 36% … roughly 33%" → roughly 32% and roughly 27%.
- §3 (l.74–76, corrected-rule reading): "5 s and 15 s are usable" → on the re-run 5 s passes `ci_lo > 0` (0.089) and 15 s does not (−0.002). This reading remains post hoc.
- §5 (l.92–94): "~64% of the 30 s move is gone by … 5 s" → about 68% (1 − 0.324).
- §7 (l.129–130): "11% of fills, +41.6 bp at 30 s" → 2.8% of fills, +139.53 bp at 30 s.
- §7 (l.132–133): "0.358 [0.091, 0.534]; fifteen seconds keeps 0.332 [0.186, 0.472]" → 0.324 [0.089, 0.555]; 0.266 [−0.002, 0.520].
- Not re-run and therefore unverified against the re-run cohort: §2 (panel), §6 (anticipation), §8 (direction v3), §9–§12 (acquisition, throughput, persistence, 429 analysis). Their figures are not restated here.

> Descriptive execution measurements, pre-registered before running. **Not a profitability,
> significance, effectiveness or tradeability claim.** No order was placed, no venue credential was
> used and no fund moved.

Pre-registrations: `docs/COPY_TRADE_ROLE_SPLIT_PREREGISTRATION_2026-12-09.md` and
`docs/COPY_TRADE_CAPTURE_CURVE_PREREGISTRATION_2026-12-09.md`. Artifacts:
`var/factors/copy_trade_role_split.json`, `var/factors/copy_trade_capture_curve.json`,
`var/research/copy_trade_panel.parquet` (all gitignored).

## 1. Role split — the cohort's information is in its taker fills

Cohort A (point-in-time, 634,291 fills), notional-weighted forward markout at 30 s, basis points of
the fill price, stationary block bootstrap (2,000 resamples, block 20, seed 20261209):

| Role | Share of fills | Markout @ 30 s | 5% interval |
|---|---:|---:|---|
| taker | 10.7% | **+41.63 bp** | [+24.97, +59.57] |
| maker | 89.3% | −5.00 bp | [−14.82, +4.83] |

The pre-registered verdict is **taker**: the taker interval excludes zero and is more than half the
maker estimate, while the maker interval includes zero with a negative point estimate.

This is the opposite of the Polymarket literature's headline (top earners are liquidity providers)
and it is the more useful answer for this programme: these wallets *are* mostly makers by count, but
the price movement that follows them sits in the minority of fills where they take liquidity. A
copier who mirrors their resting orders is copying the 89% of activity that carries no measurable
markout; a copier who mirrors their aggressive fills is copying the 11% that does.

Cohort B (hindsight, not out of sample) flips sign: taker −36.35 bp [−70.97, +0.93], maker
−18.10 bp [−27.74, −9.12]. Recorded, not used — it is the hindsight cohort.

Consequence for the maker thread: observed maker fills show no positive markout at 30 s, so the
passive-entry pivot is **not supported** by the data. The maker economics model (fill hazard, queue
sweep) is therefore not built; it would be modelling an edge that the fills do not show.

## 2. Event panel

`var/research/copy_trade_panel.parquet`, schema `copy_trade_panel.v1`, 1,361,013 cohort buy fills,
44 columns: identity and context, `role`, forward marks at 5/15/30/60/300 s, `markout_bp_*`,
stateless print-walk VWAPs at 0/5/15/30 s, causal wallet state (60 s and 300 s signed flow, fill
counts, time since previous fill, trailing maker share), settlement fields, and book columns left
null for the later 2026 join. Byte-identical on re-run; 11.85 s and ~3.8 GB RSS on the real tape.

Its known bias is stated in the code: the VWAP columns are a **single-signal upper bound** — each
walk consumes nothing, so it ignores the competition between many simultaneous copies. The portfolio
stage uses the shared pool; the panel measures per-signal capture.

## 3. Capture curve — about a third of the 30 s move survives 5–15 s

Cohort A, taker fills, horizon 30 s, `ratio = mean(capture) / mean(raw)`:

| Delay | Ratio | 5% interval | n |
|---:|---:|---|---:|
| 0 s | 1.000 | [1.000, 1.000] | 101,741 |
| 5 s | **0.358** | [0.091, 0.534] | 101,728 |
| 15 s | **0.332** | [0.186, 0.472] | 101,693 |
| 30 s | not defined | — | 0 |

Reading: copying five seconds after the signal keeps roughly 36% of the move the wallet captured,
fifteen seconds keeps roughly 33%. The intervals are wide, and under the pre-registered "usable
delay" rule (`ci_lo > 0.5`, at least half the information survives) **no non-zero delay is usable**.

### Pre-registration defect, recorded rather than repaired

The pre-registered choice rule is degenerate: at `d = 0` capture equals raw by construction, so its
ratio is 1.0 with a zero-width interval and it can never lose "highest lower bound". The rule should
have excluded `d = 0`. This is a defect in the registration, not in the data, and it is reported as
such. A corrected registration would (a) exclude `d = 0`, (b) set the usability bar at `ci_lo > 0`
rather than `> 0.5`. Under those rules the measured numbers would read "5 s and 15 s are usable but
each retains only about a third" — **that reading is post hoc and is not the registered result**.

No v2 registration was written today. Writing one after seeing these numbers is legitimate only if
it is labelled exploratory and a fresh holdout month confirms it; that is tomorrow's decision, not
today's.

## 4. Fetcher

Two resume holes were fixed and are covered by tests: a failure on the first snapshot request
replayed every activity page, and a failure on the first date of the snapshot phase replayed the
previous date. Both boundaries now advance the checkpoint to the *next* phase/date before the
request. The running acquisition is restarted under the fixed code; its reconciliation is still the
gate for anything position-based.

## 5. Where this leaves the programme

- The taker branch is confirmed by its own pre-registered gate, and the capture curve now puts a
  number on the delay cost for the first time: ~64% of the 30 s move is gone by the time a copy can
  execute at 5 s.
- The maker branch is not supported: the cohort's maker fills have no measurable markout.
- Anything position-based (exposure signals, PnL-based selection, inventory-aware sizing) still
  waits on the reconciliation, and will be labelled as ledger-dependent even if the residual is
  large, per the owner's instruction.

## 6. Anticipation — fills are predictable in time, not in direction

Pre-registrations: `docs/COPY_TRADE_ANTICIPATION_PREREGISTRATION_2026-12-09.md` (run) and
`docs/COPY_TRADE_MARKOUT_DIRECTION_PREREGISTRATION_V2_2026-12-09.md` (run; v1 superseded before any
result because it named three panel columns that do not exist).

**Timing.** Cohort A taker fills are predictable five seconds ahead from pre-fill state: pooled
out-of-fold **AUC 0.9297**, Brier skill 0.4665, **6/6** months with AUC ≥ 0.55, top-decile lift
4.22. Verdict: **predictable**. Caveat, and it is the important one: the strongest features are the
wallet's own trailing activity (`trail_flow_*`, `fills_60s`, `secs_since_cohort_fill`), so the model
is largely detecting that *these wallets trade in bursts*. It says "a fill is imminent on this
token", not "this fill will move the price".

**Direction.** The sign of the 30 s markout is **not** predictable: pooled AUC 0.5646, Spearman
between decile index and decile mean **−0.82**, top-decile mean 133 bp against an overall 618 bp.
Verdict: **not directional**.

Two defects in that measurement must be read with it, both recorded rather than repaired:

1. **The registered feature set includes `m0_price`**, which is the first print *after* the fill and
   the anchor the markout is measured from. That is a leak; the 0.56 AUC is therefore an upper bound
   on predictability, and the true value is lower.
2. **The registered statistic is a mean of an extremely fat-tailed distribution** (per-row markout
   ranges from −215,000 bp to +990,000 bp on fills priced at 0.001–0.01). A mean-based decile table
   is dominated by the tail, which is why the deciles invert while the per-month AUC stays 0.57–0.60.
   Any future registration must winsorise or use medians.

## 7. What the day establishes

- The cohort's information is in its **taker** fills (11% of fills, +41.6 bp at 30 s); its maker
  fills carry nothing measurable, so a passive-entry copy is not supported and the maker economics
  model was not built.
- A five-second copy keeps **about a third** of the 30 s move (0.358 [0.091, 0.534]); fifteen
  seconds keeps 0.332 [0.186, 0.472]. No non-zero delay passes the pre-registered "half survives"
  rule.
- Timing is predictable (bursts), **direction is not** — so the copy programme now has a measured
  reason to be pessimistic that is stronger than the earlier negative grid results: you can tell
  when to act, but not which way, and two thirds of the move is gone by the time you can.
- Nothing position-based, nothing PnL-selected, no new delay/stop/sizing grid.

## 8. Direction, corrected (v3)

v2's direction model was uninterpretable: `m0_price`, the markout's own anchor, was a feature, and
the deciles were means of a distribution ranging over four orders of magnitude. v3 removes the anchor
and switches the decile statistic to the median with per-month 1%/99% winsorisation, registered
before fitting.

Result: **not directional**. Pooled AUC 0.5847, decile Spearman on medians **−1.0**, top-decile
winsorised mean 161.93 bp [9.71, 198.72] against 367.46 bp overall, raw top-decile median 109.89 bp,
n = 27,976.

Two honest notes:
- The AUC rose from 0.5646 to 0.5847 after removing the anchor, contrary to the registration's
  expectation that removing a feature "can only lower" it. Removing a noisy, post-fill feature helped
  the ranking, which is a reminder that leakage can hurt as well as help.
- The decile ordering is **inverted** (Spearman −1.0) while the AUC stays above 0.5: the score ranks
  *hit rate* slightly better than chance but the markout ordering runs the wrong way. That inversion
  is unexplained and is recorded as such rather than chased with a sign flip, which would be a
  post-hoc threshold search.

The direction question is now closed for this feature set: a copier can tell when a wallet acts, not
which way the price will move.

## 9. Acquisition: the checkpoint window and two resume holes

The on-chain reconciliation is now the only gated input, and three defects were found and fixed
while trying to make it run:

1. **The snapshot route only serves a rolling window of closed days, from 2025-12-31 onward.** Every
   2025 date returns `400 date must be a closed UTC day between 2025-12-31 and 2026-12-08`. The
   fetcher treated that as a transport failure, retried five times and marked the wallet failed, so
   **no wallet could ever complete** — the first 2025 date killed every one. A 4xx on a snapshot date
   is now a recorded skip (`requests.skipped_dates`), not a wallet failure, and the date grid was
   changed to 2025-12-31 … 2026-11-30 month ends.
2. **Resume boundaries** advanced only on the last page of a phase, so a failure on the first
   snapshot request replayed every activity page, and a failure on date `D+1` replayed all of `D`.
   Both boundaries now advance to the next phase/date before the request.
3. **Wallet order.** The fetcher sorts the wallet set, so a long acquisition began with the
   multi-gigabyte histories and never banked a completion. `--preserve-order` keeps the `--wallets`
   file order, and the run now processes cheap wallets first
   (`var/onchain/wallets_small_first.json`, 304 wallets by tape fill count).

Consequence for the ledger: **reconciliation checkpoints exist for 2026 only**, and any
explained-vs-unexplained number is a 2026 measurement. The activity feed has full history, so the
ledger can still be replayed from 2024; only the checkpoint dates are windowed.

## 10. Acquisition throughput

The fetcher was latency-bound, not rate-bound: ~845 retries against ~2,360 successful requests and
~25 pages/min sequentially at a 12 req/s cap. Wallets are independent, so `--workers N` now runs
them in a thread pool under the *same* shared token bucket (total request rate is unchanged;
concurrency only fills the latency gaps). Per-wallet cursor semantics are preserved because a wallet
is the unit of parallelism, and the artifacts are byte-identical to a `--workers 1` run.

Measured: three wallets at 150 ms/call went from 2.28 s to 0.99 s at `--workers 3`, with identical
parquet bytes, manifest and `data_version`. Live at `--workers 4` the acquisition moved from
~25 to ~55 pages/min in its first minutes, which puts the remaining ~30 whale wallets at roughly
**8–12 hours** rather than the 18–24 h projected for the sequential run.

### Throughput, second pass

The first four-worker run was *slower* than one worker (1 page/min). Cause: retry backoff went
through the shared limiter, so a single connection reset advanced the global next-slot and stalled
every worker. Backoff is now per worker (`backoff_sleep`), while a `429` with `Retry-After` still
pauses all of them because that is what the server asked for. Pinned by a test that asserts the
shared slot advances by at most the acquire intervals, never by the 15 s of backoff.

Live state after the fix: four workers, zero failed wallets, ~50 requests/min across activity and
snapshots (API latency, not the limiter, sets this), 75 of 304 wallets complete. Remaining work is
concentrated in ~30 wallets; the projection is **≈10–12 hours** unattended, with per-wallet cursors
so any interruption resumes rather than restarts.

## 11. Wallet-level skill does not persist at 300 s

Two pre-registered attempts, because the first tested the metric rather than the hypothesis.

- **v1 (30 s, median deciles):** `not_persistent` — but mechanically. 64.8% of 30 s markouts are
  exactly 0 bp (81.4% at 5 s, 41.4% at 300 s), so every decile median was 0 and the rank correlation
  was undefined. Recorded as a registration defect.
- **v2 (300 s, winsorised mean + hit-rate-among-movers, fixed before fitting):** **not persistent**.
  Spearman between decile and winsorised mean **0.176**, top-minus-bottom **351.8 bp**
  [−22.8, 684.4], zero share 0.411 (so the metric is usable), 112,170 scoreable fills.

The trailing score is strictly causal (prior 30 days, ≥ 20 prior fills, ±5,000 bp clip), so this is
not a leakage artefact. On this cohort's taker fills, a wallet's recent markout does not predict its
next fills' markout at a five-minute horizon.

That is a genuine contrast with the Kalshi and Hyperliquid persistence results, and the honest
reading is not "those studies are wrong" but that the setting differs: their score is a multi-day
notional-weighted wallet score on all markets, while this is a football cohort already selected for
activity, measured per fill at 300 s. It does close the wallet-selection route *on this data*: there
is no trailing-markout signal to rank wallets by.

## 12. Acquisition: the retries are 429s, and the scoped mode

Retry cause, measured rather than assumed:

| Probe | Result |
|---|---|
| 40 sequential pages, heaviest wallet | 40/40 HTTP 200, p50 0.41 s |
| 8 simultaneous requests | 8/8 HTTP 200 |
| `type=` filter on the same page | same 1000 rows, same ~795 KB (filtering does not shrink pages) |
| Fetcher, 4 workers, 20 requests | 1 × 429 |
| Three snapshot requests seconds apart | 200, 429, 429 |
| 429 headers | `cf-ray`, no `Retry-After` captured — the edge, not the origin |

So the retries are intermittent **HTTP 429** from the edge after sustained volume from this address,
not page size, user agent, concurrency or the type filter. Three fixes follow: socket resets are
retryable (they used to abort the run), backoff is per worker (it used to advance the shared
schedule), and pacing is **adaptive** — a 429 widens the interval by 1.5× up to 1 req/s, each
success eases it back, so the run settles at what the server tolerates.

One data-integrity defect was found while measuring: a 429 on a snapshot date was being recorded as
a **skipped date**, silently dropping checkpoints. Only a 400 (the rolling-window refusal) may skip a
date now; everything else is retried.

Throughput while the throttle is active is ~0.3 pages/min, which is a penalty window, not a steady
state: the scoped workload is ~3,800 requests, which is about an hour at 1 req/s and minutes at 3.
