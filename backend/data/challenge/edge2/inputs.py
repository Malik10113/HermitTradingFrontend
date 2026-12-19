"""Build edge2 ``Inputs`` from the derived trader tape (read-only), the lifecycle table and the
optional events / outside-close artifacts. Months are kickoff months and must pass
``common.check_months``."""

from __future__ import annotations

from pathlib import Path
from typing import Sequence

from backend.data.challenge.edge2.contracts import Inputs


def build_inputs(tape_path: Path, months: Sequence[str], *, lifecycle_path: Path | None = None,
                 events_path: Path | None = None, outside_path: Path | None = None,
                 outside_history_path: Path | None = None) -> Inputs:
    raise NotImplementedError("inputs: build_inputs")
