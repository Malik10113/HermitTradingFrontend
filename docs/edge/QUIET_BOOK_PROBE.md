# Quiet-book probe: how often does the book change when a print arrives?

> Historical data measurement only. It does not test a strategy. Source artifact:
> `/tmp/opencode/parallel/1215-0301/scratch/F5-R1-out.json` (script `scratch/f5r1_lag.py`, same directory).

## Why this probe exists

The book-state rule (`backend/data/copy_trade/edge/book.py`, `book_state_expr`) calls a snapshot **quiet** when it is
older than `FRESH_BOOK_S` (60 s) but no taker print on the token came after it, up to `BOOK_QUIET_MAX_S` (6 h). A
quiet book is treated as still valid, on the premise that the book only moves when a trade happens. The probe
checks that premise on the data: after a taker print, how long until a fresh snapshot shows the book at that moment?

## Query (what the script does)

Data: months 2026-02 and 2026-09 (the following month is also read, so prints near month end are not right-censored).

1. **Prints.** Taker prints on tokens that map to an order-book token (`book.map_tokens`). Phase per print from
   the lifecycle: `pre` (before kickoff), `inplay` (kickoff to end), `post` (after end), `unknown` (no lifecycle row).
   Unmapped prints are counted, not dropped silently (2,381 unmapped; 1,517,919 mapped taker prints in the two months).
2. **Snapshots.** Distinct `(book token, timestamp_ms)` pairs from the order-book store, for mapped tokens only.
3. **Lag.** For each print, the lag is the time to the **first snapshot at or after the print** on the same token
   (as-of forward join). `lag_s` = snapshot time − print time. A print with no later snapshot has a null lag and is
   counted as a tail.
4. **Gaps.** Consecutive snapshots on a token more than 600 s apart; a gap is "hit" if a taker print falls strictly
   inside it. Gaps are counted by the phase of their start.

Shares reported: fraction of prints with lag ≤ 2, 5, 10, 30, 60 s; median and p90 lag; share with no snapshot in an hour.

## Results

Source: `F5-R1-out.json` → `lag_table`, `gap_table`, `tail_prints_no_later_snapshot`.

| Month | Phase | Prints | Median lag (s) | p90 lag (s) | Lag ≤ 60 s | No snapshot within 1 h |
|---|---|---|---|---|---|---|
| 2026-02 | in-play | 401,311 | 2.03 | 26.0 | 0.965 | 0.0005 |
| 2026-02 | pre-match | 512,414 | 20.79 | 871.4 | 0.633 | 0.0325 |
| 2026-02 | post | 33,827 | 21.01 | 427.0 | 0.654 | 0.0204 |
| 2026-09 | in-play | 339,525 | 3.00 | 33.0 | 0.950 | 0.0001 |
| 2026-09 | pre-match | 217,999 | 26.96 | 1,175.5 | 0.610 | 0.0462 |
| 2026-09 | post | 10,802 | 5.02 | 115.0 | 0.817 | 0.0319 |

Gaps longer than 10 minutes between snapshots on a token, and whether a taker print falls inside:

| Month | Phase | Gaps > 10 min | Share with a taker print inside |
|---|---|---|---|
| 2026-02 | pre-match | 295,259 | 0.998 |
| 2026-02 | in-play | 192 | 1.000 |
| 2026-09 | pre-match | 78,042 | 0.999 |
| 2026-09 | in-play | 250 | 0.996 |

Tail: 858 prints (2026-02) and 379 prints (2026-09) had no later snapshot in the store. The 2026-09 `unknown` phase
(2,041 prints, median lag 261 s) is also reported as-is.

## Reading

- **In play, the book is change-driven.** Within 60 s of a print a fresh snapshot follows 95–97% of the time, median
  2–3 s. A quiet book in play is therefore rarely stale for long.
- **Pre-match, snapshots are sparse.** The median lag is about 21–27 s, the p90 is 15–20 minutes, and 3–5% of prints
  have no snapshot within an hour. Almost every long gap before kickoff contains a print (≈ 99.8%). So prints do
  arrive while the book is unobserved, which is the case the quiet rule is meant for. This probe does not measure
  how far the book moves in those gaps.
- **Verdict recorded in the artifact's own terms:** in-play change-driven; pre-match sparse.

## Consequences for the programme

- The quiet rule is kept. R6 tags quiet-book decisions as `book_quiet` and reports a fresh-only sensitivity
  (`docs/edge/R6_note.md` §2); it does not pool them into a separate verdict.
- Pre-match quiet prices should be read as a separate, weaker group.
- The rule cannot price a copy decision taken right after a skilled taker buy: that buy is itself a print after the
  last snapshot, so the snapshot is never quiet (`docs/edge/R6_note.md` §5, 0 skilled quiet decisions).

## Limitations

- Lags are measured against the store's snapshot clock, not against exchange matching time.
- Taker prints only; maker-side changes are not separated from book changes.
- Two months only (2026-02 and 2026-09). Revealed months; exploratory.
- Gap "hit" tests presence of a print, not its size or side.
