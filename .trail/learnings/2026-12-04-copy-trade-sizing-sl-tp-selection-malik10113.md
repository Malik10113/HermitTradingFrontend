---
title: Copy-trade sizing/SL-TP selection and provenance traps
author: Malik10113
date: 2026-12-04
branch: master
id: l-c4a689df
scope: repo
status: active
src: agent
touches:
  - scripts/copy_trade_sizing_sltp.py
  - backend/data/copy_trade/selection.py
  - backend/data/copy_trade/sltp.py
---

The frozen copy-trade sizing/SL-TP study treats the wallet-only no-SL/TP policy
as both the fallback and a real selection candidate under `Pair(None, None)`.
`selection.py` already accepts that candidate and the registration tie-break
names `no_sltp`; a runner that feeds only the 20 grid pairs makes `full_sample`
not an upper bound and makes the tie-break unreachable. Feed the baseline's
monthly `PairMonthly` rows into `select_pairs` for both fill models, and when
`None` wins use the baseline's monthly/wallet aggregates. Test a month that
exists only in the baseline, not just the same-month case.

Provenance: `backend.config.code_version` is read at import, so running the
study before committing records the previous commit in the artifact (this
happened twice). Run the final artifact on a clean tree at the final commit,
then confirm `render_note(artifact)` still equals the committed note; the note
must be regenerated, not hand-edited, or `--note-only` stops reproducing it.

Unresolved positions: the zero-bankroll rule covers a full unresolved exit.
A partial exit whose remainder is unresolved still books
`raw_proceeds - entry_cost` over the whole position in `sltp.py`; all 42
unresolved cells in the committed data are full-unresolved baseline cells, so
the numbers stand, but closing this needs a new registration and tests.
