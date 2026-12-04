# Session master — sizing + SL/TP handoff (2026-12-04)

## Objective

Write the handoff for adding point-in-time position sizing and stop-loss /
take-profit exits to the copy trades, including the Polymarket automation
question and the limit-vs-first-fill comparison.

## What was delivered

- Handoff: `docs/COPY_TRADE_SIZING_SLTP_HANDOFF_2026-12-04.md`
- Trail learning:
  `.trail/learnings/2026-12-04-polymarket-prediction-market-clob-has-no-malik10113.md`

No executable study was added in this session; the handoff freezes the design
and the implementation contract for the next agent.

## Why the handoff exists

Cohort A’s loss is the settlement book, not fees or only delay. At 30 s,
no band, Conservative:

- mirrored sells: +$2,472;
- held to settlement: −$11,572;
- NO net −$8,227, YES net −$3,344;
- three months (2026-05, 2026-01, 2025-12) account for almost the whole loss.

The copy holds the wallets’ residual losers to settlement. The next test is an
exit policy, not another entry band.

## Polymarket automation finding (a)

The prediction-market CLOB has **no native stop-loss, take-profit or bracket
order type**. Official order types are `GTC`, `GTD`, `FOK` and `FAK`; all orders
are limit orders.

- A take-profit can be a resting `GTC` sell limit.
- A stop-loss needs an external watcher that submits a market or limit sell
  when the trigger hits.
- Polymarket Perps has native TP/SL and brackets, but that is a separate
  product, not the outcome-token venue.
- Third-party services (e.g. Bravado) offer prediction-market stops/takes, but
  their stop is held off-book until triggered and cannot protect against
  resolution.

Sources are listed in the handoff §5.

## Spec highlights

- Sizing: fixed stake, fixed fraction of bankroll, risk-to-stop; all use only
  closed-trade bankroll and past data; caps and no pyramiding preserved.
- Stop/take grid: 5/10/20/30% stop, 5/10/20/30/50% take; fixed at entry.
- Selection: rolling 1 month, expanding; full-sample only as an in-sample upper
  bound; minimum 10 closed trades; no-SL/TP fallback.
- Exit priority: stop > take > wallet sell > settlement.
- Fill models:
  - `trigger_limit`: stop-limit at the trigger; a gap below can leave it
    unfilled.
  - `first_fill_past`: first print beyond the trigger; worse for a stop, better
    for a take.
- No leakage: triggers scan strictly after entry; sizing uses past prints;
  MFE/MAE are evaluation-only.

## Open questions left for the owner

- Include `vol_scaled` sizing in v1 or defer?
- Is stop > take > wallet-sell tie priority correct?
- Trailing stops or partial take-profits? Default no.
- Pre-declared headline delay (default 30 s; 0 s upper bound).
- Include the 30 s / 1¢ band replication for Cohort B? Default yes, separate.

## Verification

- Documentation only; no data or code paths changed.
- `trail check` clean.
- The handoff names exact files, function contracts, tests and acceptance
  commands.

## Next

Start a fresh implementation session at
`docs/COPY_TRADE_SIZING_SLTP_HANDOFF_2026-12-04.md` §4. Freeze the registration
and hash before writing the simulator.

## Session boundary

This objective is complete. Do not start the implementation in this session.
