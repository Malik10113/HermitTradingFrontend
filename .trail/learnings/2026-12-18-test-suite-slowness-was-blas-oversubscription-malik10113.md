---
title: test suite slowness was BLAS oversubscription; g-model diverges
author: Malik10113
date: 2026-12-18
branch: master
cost: { minutes: 18, tokens: 546349 }
id: l-7060aecf
scope: repo
status: active
src: agent
touches:
  - backend/data/copy_trade/edge/skill_gmodel.py
---

The full suite took ~42 min because every pytest-xdist worker ran OpenBLAS with one thread per core; on the small vectors in the edge fits that oversubscription made them ~30x slower (distortion fit 5.8 s single-threaded vs ~1,300 s per worker). tests/conftest.py now pins OPENBLAS/OMP/MKL to 1 (and POLARS_MAX_THREADS under xdist) before numpy loads; do not remove it to 'speed up' a serial run, single-thread BLAS is faster here even serially (43 s -> 5.8 s). Pinning exposed that skill_gmodel.fit_gmodel_exact with C0=0 has no finite maximiser: alpha runs to 3e4-7e5 and 139-167 of 201 grid masses underflow to exactly 0 on every fixture, so the BFGS stop (and share_above) depends on float summation order (0.213/0.194/0.165 at 1/2/6 threads, truth 0.149). Penalties C0 0.001-1 fix the thread dependence but bias share_above to 0.39-0.48; the free NPMLE already failed on the tape (2026-12-17). Owner decision 2026-12-18: any exact-zero grid mass means diverged, never converged, month publishes nulls. Wiring tests stub skill_gmodel._diverged; do not stub it in model-claim tests.
