"""Per-test time budget with a diagnosis bundle (pytest plugin, loaded from tests/conftest.py).

Each test runs under a wall-clock budget:

* ``@pytest.mark.timeout_s(N)`` on the test, else
* ``HTF_TEST_SLOW_TIMEOUT_S`` (default 1200) for ``@pytest.mark.slow`` tests, else
* ``HTF_TEST_TIMEOUT_S`` (default 300).  A budget <= 0 disables the guard.

When the budget runs out (SIGALRM, main thread, POSIX), the plugin writes a JSON bundle (test id, budget,
elapsed, every thread's Python stack, the interrupted frame's locals summarised, thread-pool env vars, git
SHA) to ``$HTF_TEST_WATCHDOG_DIR/<run id>/`` (default ``var/test_watchdog/<HTF_TEST_RUN_ID or 'adhoc'>/``) and
raises :class:`TestBudgetExceeded`, so the test fails with a pointer to the bundle.

A test stuck inside C code cannot run the Python handler.  As a backstop, ``faulthandler`` dumps the native
stacks of every thread to ``<bundle stem>.faulthandler.txt`` at ``2 x budget`` and exits the process; under
xdist the worker is replaced and the test is reported as crashed.

The bundles are inputs for ``scripts/diagnose_test_timeouts.py``, which asks an LLM for a diagnosis after the
run.  Nothing here touches the network.
"""

from __future__ import annotations

import faulthandler
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[1]
DEFAULT_TIMEOUT_S = 300.0
DEFAULT_SLOW_TIMEOUT_S = 1200.0
_THREAD_ENV = (
    "OPENBLAS_NUM_THREADS",
    "OMP_NUM_THREADS",
    "MKL_NUM_THREADS",
    "POLARS_MAX_THREADS",
    "PYTEST_XDIST_WORKER",
)


class TestBudgetExceeded(Exception):
    """Raised inside a test that ran past its wall-clock budget."""

    __test__ = False  # not a test class


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def budget_s(item: pytest.Item) -> float:
    mark = item.get_closest_marker("timeout_s")
    if mark is not None and mark.args:
        return float(mark.args[0])
    if item.get_closest_marker("slow") is not None:
        return _env_float("HTF_TEST_SLOW_TIMEOUT_S", DEFAULT_SLOW_TIMEOUT_S)
    return _env_float("HTF_TEST_TIMEOUT_S", DEFAULT_TIMEOUT_S)


def run_dir() -> Path:
    base = Path(os.environ.get("HTF_TEST_WATCHDOG_DIR") or REPO / "var" / "test_watchdog")
    return base / (os.environ.get("HTF_TEST_RUN_ID") or "adhoc")


def _stem(nodeid: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", nodeid)[:180]


def _git_sha() -> str | None:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=REPO, capture_output=True, text=True, timeout=5, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    sha = out.stdout.strip()
    return sha if re.fullmatch(r"[0-9a-f]{40}", sha) else None


def _summarise(value: Any) -> str:
    shape = getattr(value, "shape", None)
    if shape is not None:
        return f"{type(value).__name__} shape={tuple(shape)} dtype={getattr(value, 'dtype', '?')}"
    if isinstance(value, (list, tuple, dict, set)):
        return f"{type(value).__name__} len={len(value)}"
    text = repr(value)
    return text if len(text) <= 120 else text[:117] + "..."


def _stacks() -> dict[str, list[str]]:
    names = {t.ident: t.name for t in threading.enumerate()}
    return {
        f"{names.get(ident, '?')} ({ident})": traceback.format_stack(frame)
        for ident, frame in sys._current_frames().items()
    }


def write_bundle(item: pytest.Item, budget: float, elapsed: float, frame: Any) -> Path:
    out = run_dir()
    out.mkdir(parents=True, exist_ok=True)
    locals_summary = {}
    if frame is not None:
        locals_summary = {k: _summarise(v) for k, v in list(frame.f_locals.items())[:40]}
    bundle = {
        "schema": "test_watchdog_bundle_v1",
        "nodeid": item.nodeid,
        "path": str(getattr(item, "path", "")),
        "budget_s": budget,
        "elapsed_s": round(elapsed, 3),
        "marks": sorted({m.name for m in item.iter_markers()}),
        "interrupted_at": traceback.format_stack(frame) if frame is not None else [],
        "interrupted_locals": locals_summary,
        "threads": _stacks(),
        "env": {k: os.environ.get(k) for k in _THREAD_ENV},
        "pid": os.getpid(),
        "python": sys.version.split()[0],
        "git_sha": _git_sha(),
        "written_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    path = out / f"{_stem(item.nodeid)}.json"
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(bundle, indent=2), encoding="utf-8")
    tmp.replace(path)
    return path


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers", "timeout_s(seconds): wall-clock budget for this test (tests/_watchdog.py); <= 0 disables"
    )


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_protocol(item: pytest.Item, nextitem: pytest.Item | None):
    budget = budget_s(item)
    usable = (
        budget > 0
        and hasattr(signal, "SIGALRM")
        and threading.current_thread() is threading.main_thread()
    )
    if not usable:
        yield
        return

    start = time.monotonic()
    fired = False

    def _on_alarm(signum: int, frame: Any) -> None:
        nonlocal fired
        if fired:
            return
        fired = True
        elapsed = time.monotonic() - start
        path = write_bundle(item, budget, elapsed, frame)
        raise TestBudgetExceeded(
            f"{item.nodeid} exceeded its {budget:g} s budget after {elapsed:.1f} s; "
            f"diagnosis bundle: {path}"
        )

    previous = signal.signal(signal.SIGALRM, _on_alarm)
    signal.setitimer(signal.ITIMER_REAL, budget)
    native = _native_dump_file()
    if native is not None:
        native.seek(0)
        native.truncate()
        native.write(f"test: {item.nodeid}\nbudget_s: {budget:g}\n")
        native.flush()
        faulthandler.dump_traceback_later(2.0 * budget, exit=True, file=native)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)
        if native is not None:
            faulthandler.cancel_dump_traceback_later()


_NATIVE: dict[str, Any] = {}


def _native_dump_file():
    """One file per process for the faulthandler backstop; it only gains stacks if the backstop fires."""

    if "file" not in _NATIVE:
        try:
            out = run_dir()
            out.mkdir(parents=True, exist_ok=True)
            _NATIVE["file"] = open(out / f"faulthandler-{os.getpid()}.txt", "w", encoding="utf-8")
        except OSError:
            _NATIVE["file"] = None
    return _NATIVE["file"]


def pytest_unconfigure(config: pytest.Config) -> None:
    """Drop this process's backstop file when it holds only the last test header, and an empty run dir."""

    f = _NATIVE.pop("file", None)
    if f is None:
        return
    name = f.name
    f.close()
    try:
        with open(name, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
        if len(lines) <= 2:
            os.unlink(name)
        parent = Path(name).parent
        if not any(parent.iterdir()):
            parent.rmdir()
    except OSError:
        pass
