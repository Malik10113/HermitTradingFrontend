# Session master — 2026-12-15 (copy-trade edge programme)

## Goal

Deliver `docs/COPY_TRADE_EDGE_PROGRAMME_PLAN.md` end to end: Waves 0–3, registrations R1–R3 with one reveal
each, and the results document. The run used `/parallel` with Haiku subagents. The owner's instructions were
to ask the open questions up front, then work autonomously, and to record stop rules as outcomes rather than
stopping.

## What shipped

- `backend/data/copy_trade/edge/`: contracts (frozen schemas, layer hash, feature table), spine, book, match_events,
  harness, ledger, target, baselines, grid, state, skill, skill_flow, plays, attribution, play_model, q_model,
  feedback, evaluate, pipeline, run_skill, features, run_models; tests `tests/data/test_edge_*.py`;
  CLIs `scripts/edge_{spine,book,pipeline,r2,features,r3,evaluate}.py`.
- Registrations, notes and manifests in `docs/edge/`; results in `docs/COPY_TRADE_EDGE_PROGRAMME_RESULTS.md`.
- Register entry `edge_layers` in `docs/DATA_REGISTER.md`; changelog entries.

## Decisions

| Decision | Why | Alternative rejected |
|---|---|---|
| ESPN lag 0 s, price trigger 0.03/60 s, pre-match grid start kickoff − 6 h, embargo 1 day, burn-in 3 months with a 25% default cut | Owner answers to the plan's five open items | Guessing (forbidden) |
| Effect size 0.04 → 0.05 per share | Owner, after the power count (933 matches, MDE 0.0459), before any reveal | Run underpowered as report-only |
| VAR goal netting off | 763/775 finals agree without it, 719 with | Plan default (netting) |
| YES = token1 in the book store | sii markets mapping, 95.3% price agreement | Assumption |
| Training subsample capped at 1.0M rows per fold (hash, weight-corrected) | 11 GB RAM; full frames OOM | Full training frames |
| R3 run as the plan's G2 market-and-match-features variant | Plan §7 stop rule after no_skilled_set | Inventing a new skill rule post hoc |
| Continue after stop rules | Owner instruction | Stop at G1 |

## What was measured

- `scripts/test_domains.sh --domain data --fast`: green at `b001a92` and before the final push.
- G1: 933 test matches, MDE 0.0459, powered at 0.05. R1 reference numbers are in the results doc §2.
- G2: no_skilled_set (min q 0.275–0.337).
- G3: T0 fails: −0.0032 [−0.0055, −0.0011] on base60 and −0.0036 [−0.0051, −0.0022] on base60_dense.
  T1 passes (+0.0025), T2a price-level fails, T2b fails. The rule bought both sides of nearly every
  condition (degenerate; results §4).
- Holdout ledger: 14 lines, one reveal per (registration, test month), no repeat.
- Run cost on this machine: base build 30 s; R2 4 min; features 3 min (base60) and 18.5 min (dense,
  28.8M rows, 5.1 GB peak); R3 9.5 min at 6.5 GB peak.

## Open questions

- Is the pre-match phase effect (attribution candidate, CI excludes 0) real? It needs its own registration
  with a fixed decision instant and live-book pricing.
- Why do ~58% of grid instants inside the book window have no snapshot younger than 60 s? A book-store
  density study would answer it.
- The G3F worktree `/root/.local/share/opencode/worktree/512244/1215-0020-g3f` was kept because it holds
  untracked probe output. Remove it with force if you no longer need it. Its branch `pll/1215-0020/G3F`
  is merged.

## Next step

Start a fresh session from `docs/COPY_TRADE_EDGE_NEXT_STEPS_ROADMAP.md`. **First task (§0):** find and verify
a free match-event source with median latency < 5 s and measure ESPN's real delay. The ESPN file's
`publication_latency_s = 30` is a constant assumed bound on every row, not a measurement, and R3 used lag 0.
This is verification only: keep the historical ESPN data, and register the measured lag for the model.
