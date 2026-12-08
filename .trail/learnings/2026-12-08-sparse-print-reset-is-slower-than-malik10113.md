---
title: Sparse print reset is slower than the full copy at 7.8M prints
author: Malik10113
date: 2026-12-08
branch: master
id: l-a1058e17
scope: repo
status: active
src: agent
touches:
  - "backend/data/copy_trade/model.py#PrintIndex"
---

PrintIndex.reset() in backend/data/copy_trade/model.py restores a 62 MB float64 pool. Replacing the np.copyto with a touched-index sparse reset (as the 2026-12-08 external review proposed) is a net loss: full reset 3.61 ms; tracked single-print write 1.63 us vs 0.42 us plain (+1.21 us per consumed print); sparse reset after 200,000 touched prints 11.89 ms. Break-even is ~60k touched prints before the write overhead, which is already 73 ms at that point. A replay consumes far more prints than it resets. Do not re-implement it without a profiler run showing reset time dominating; scripts/copy_trade_profile.py measures the stages.
