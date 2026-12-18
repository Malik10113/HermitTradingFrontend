"""Suite-wide test setup.

Pin native thread pools to one thread before numpy/scipy/polars load. The tests run
under pytest-xdist (one process per core), and OpenBLAS otherwise starts one thread
per core in every worker. On the small vectors these tests use, that
oversubscription made the edge-model fits ~30x slower under xdist (e.g. the
distortion fit: 5.8 s single-threaded, 43 s with default threads alone, ~1,300 s
under ``-n auto``). Child processes (CLI tests) inherit the setting.

``setdefault`` keeps an explicit operator override. The pin is a no-op for numbers:
BLAS thread count does not change these results beyond float summation order,
which the tests already tolerate.
"""

from __future__ import annotations

import os
import sys

_THREAD_VARS = (
    "OPENBLAS_NUM_THREADS",
    "OMP_NUM_THREADS",
    "MKL_NUM_THREADS",
    "NUMEXPR_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS",
)
for _name in _THREAD_VARS:
    os.environ.setdefault(_name, "1")
# Under xdist there is already one worker process per core, so pin Polars too;
# serial runs (``--group`` without ``--jobs``) keep Polars' own parallelism.
if os.environ.get("PYTEST_XDIST_WORKER"):
    os.environ.setdefault("POLARS_MAX_THREADS", "1")

if "numpy" in sys.modules:  # pragma: no cover - only if a plugin imported numpy first
    import warnings

    warnings.warn(
        "numpy was imported before tests/conftest.py; BLAS thread pinning may not apply",
        RuntimeWarning,
        stacklevel=1,
    )


# Per-test time budget + diagnosis bundles (see tests/_watchdog.py).  Hooks are re-exported so pytest
# registers them from this conftest.
from tests._watchdog import (  # noqa: E402,F401
    pytest_configure,
    pytest_runtest_protocol,
    pytest_unconfigure,
)
