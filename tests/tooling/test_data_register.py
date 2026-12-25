"""docs/DATA_REGISTER.md is exactly what ``scripts/data_register.py render`` produces from docs/data_register.json."""

from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "data_register.py"

spec = importlib.util.spec_from_file_location("htf_data_register", SCRIPT)
register_mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(register_mod)


def test_rendered_register_matches_the_committed_markdown():
    rendered = register_mod.render_markdown(register_mod.load_register())
    committed = (ROOT / "docs" / "DATA_REGISTER.md").read_text(encoding="utf-8")
    assert rendered == committed


def test_register_names_are_unique():
    names = [entry["name"] for entry in register_mod.load_register()]
    assert len(names) == len(set(names))
