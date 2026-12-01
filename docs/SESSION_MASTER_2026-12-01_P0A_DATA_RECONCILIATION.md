# Session master — 2026-12-01 — P0-a trader-model data reconciliation

**Objective.** Execute `RESEARCH_IMPLEMENTATION_PLAN.md` §2 P0-a: the
conversion/naked-sell reconciliation and the resolved-but-unsettled settlement question —
the item the 2026-12-01 trader-alpha session master marked "do first; blocks everything".

**Method.** `/parallel` run `1201-p0a`, base `b562481`, clean tree, baseline
`--domain data --fast` green. 2 disjoint recon agents → 6-atom wave 1 → clean review
(BLOCK) → 6-atom fix wave → clean review (BLOCK) → 4-atom fix wave + 2 tests-only ripple
atoms → full-suite gate. Ledger, briefs and reports: `/tmp/opencode/parallel/1201-p0a/`.
All non-orchestration work ran on `opencode-go/deepseek-v4.1-flash#high`.

## Verdict on the two P0-a questions

1. **Conversion/naked-sell reconciliation — no booking is possible; exposure is now
   explicit.** The tape has no conversion/merge/CTF record and `neg_risk=1` for all 5,781
   conditions, so a naked sell's cause stays `unknown` and buy-side quantity is never
   fabricated. Shipped exposure surface: `tape.wallet_inventory_completeness` (per-wallet
   naked tokens/USD/share, no-buy and both-legs-naked pair counts, `cause='unknown'`),
   `naked_tokens_{h}d` / `naked_notional_usd_{h}d` / `naked_share_{h}d` /
   `n_fully_naked_sells_{h}d` in snapshot targets with walkforward `forward_*` twins
   (NULL, never 0.0, for no-sell windows). Register numbers (shipped-clamp definition):
   3,622,175 pairs, 2,235,128 no-buy, ≈323,097 both-legs-naked; fill-level naked
   $904,478,577 of $1,115,404,000 sell USD; order-independent class 248,160 sells>buys.
2. **123 resolved-but-unsettled conditions — no settlement-mapping gap.** All 123 are
   `closed=0` upstream at capture; `coverage()` on the live artifact confirms
   17,032 conditions / 15,316 settled / 1,716 unsettled / **0 closed-but-unsettled**.
   The real defect was semantic: `resolved_ts` was a synthetic match-end, and
   `settled_ts_utc` is a row-update proxy. Now: `resolved_ts =
   max(null-aware greatest(actual_end_utc, event_date + 1d), markets.end_date,
   last_trade_ts)` — end terms are floors, never preferences (measured: 180 conditions
   move later, 0 earlier); `settlement_known` requires both published sides;
   `settlement.coverage()` / `unsettled_condition_ids()` audit the artifact.

## Landed (master, all gates green at each pick)

- Wave 1: `d8ad509` docs findings · `f348f8c` settlement coverage · `c6ac10e` targets
  magnitudes · `2317dea` unresolved-settlement guards (tests-only) · `3036b61`
  walkforward magnitudes · `6743307` tape settlement-known + end-date basis + inventory
  completeness · `970b875` register note moved to its render source
- Wave 2 (review fixes): `d73255a` targets null-vs-0.0 · `01fd241` end-date lower bound +
  both-sides settlement_known · `832645e` leaderboard artifact v3 + markets fingerprint ·
  `367b77c` docs corrections · `e0940ce` walkforward provenance + `markets_path` ·
  `520741e` `factor_data_version` + cache gate hash the markets input
- Wave 3 (review fixes): floored resolution (`4c549c7`), panel/CLI `markets_path` +
  projected read (`2cb5b08`), loud-fail markets loading (`3997b50`), register pair-table
  and trace corrections (`0b93899`), plus tests-only ripples `9562ea7` (store causal
  as-of) and `18f9741` (API point-in-time), and the master's one-line repin
  `test(factors): pin named-file resolution at the event_date floor`.

## Verification

- Per-atom: each pick gated on its own test file (all green at pick time).
- Final: `scripts/test_domains.sh --all` →
  `passed=data indicators engine api frontend tooling; blocked=none; failed=none; skipped=e2e`
  (e2e operator-skip unchanged from baseline). Render idempotence for
  `docs/DATA_REGISTER.md` verified twice. `coverage()` verified on the live settlement
  artifact. 115+ in-scope tests cited by the wave-2 reviewer all green.

## Key findings beyond the plan

- `markets.parquet` silently became a factor input; every version/cache gate now hashes
  it. Existing `data_version`s change once and the first factor run after deploy
  re-extracts the event cache and forces one leaderboard rebuild (v3) — expected.
- `settlement_known` has no consumer yet and 0 half-published conditions exist in
  current data (latent, accepted).
- An absent *default* `config.MARKETS` still falls back to `event_date + 1d` (documented
  in-code; caller-named paths raise). Recorded as the wave's one accepted residual.

## Unresolved / next actions

- **P0-d first:** build `docs/DEV_LOOP_SPEC.md` (dev-loop + storage) before P0-b, so the
  pre-registered walk-forward can be iterated on cheaply.
- P0-b (pre-registered walk-forward) and P0-c (maker/queue simulator) remain the next
  plan items, in a fresh session.
- Wire the new naked-sell telemetry into an artifact/UI consumer (opt-in decision), and
  decide the wallet-capping policy the telemetry enables.
- Rebuild `var/factors` artifacts once on the operator's schedule (cache self-heals).

## Accepted risks (full list in the run ledger)

Leaderboards v3 cache-miss falls back to full in-memory compact until the manual
rebuild; `targets.sold_usd` includes unresolved-market sells where walkforward sums
resolved+settled only; `BUILDER_VERSION` stays v2 while `ARTIFACT_SCHEMA_VERSION` is 3;
settlement `coverage()` auto-builds the artifact on a missing path.

**Recommendation:** start the next objective (P0-b or the simulator) in a fresh
orchestration session; this one carries three waves of context.
