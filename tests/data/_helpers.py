"""Test helpers shared across ``tests/data``."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

from backend import config


def load_script(name: str, *, path: Path | None = None) -> ModuleType:
    """Load a script file as a module and register it in ``sys.modules``.

    The registration is deliberate: fork-pool workers pickle functions by
    ``__module__``, so a script that is loaded but not registered cannot be
    pickled. ``path`` defaults to ``scripts/<name>.py`` under the repo root.
    """

    target = path if path is not None else Path(config.ROOT) / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, target)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module
