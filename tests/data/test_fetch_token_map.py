"""Offline tests for the condition -> ERC-1155 token-map fetcher.

The Data API is replaced by a canned transport and ``sleep`` is a recorder, so
nothing here touches the network or waits.  The fetcher is exercised through
``main`` so the CLI contract -- batching, resume, 4xx accounting, input parsing
and a deterministic parquet artifact -- is what is tested.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import polars as pl
import pytest

from backend import config
from backend.data.copy_trade.onchain import TOKEN_MAP_COLUMNS, TOKEN_MAP_SCHEMA


def _load_script():
    path = Path(config.ROOT) / "scripts" / "fetch_token_map.py"
    spec = importlib.util.spec_from_file_location("htf_fetch_token_map", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


SCRIPT = _load_script()


def _condition(index: int) -> str:
    return f"0x{index:040x}"


def _token_id(condition: str, outcome_index: int) -> str:
    base = int(condition[-8:], 16)
    return str(base * 10 + outcome_index + 1)


class FakeTransport:
    """A transport that answers each requested condition with Yes/No rows."""

    def __init__(self, *, fail_calls=(), duplicate=False):
        self.calls: list[tuple[str, dict[str, object]]] = []
        self.fail_calls = set(fail_calls)
        self.duplicate = duplicate

    def __call__(self, path, params):
        self.calls.append((path, dict(params)))
        call = len(self.calls) - 1
        if call in self.fail_calls:
            raise SCRIPT.TransportError(404, f"HTTP 404 for {path}")
        rows = []
        for condition in str(params["condition"]).split(","):
            for outcome_index, outcome in ((0, "Yes"), (1, "No")):
                row = {
                    "token_id": _token_id(condition, outcome_index),
                    "condition_id": condition,
                    "outcome_index": outcome_index,
                    "outcome": outcome,
                    "neg_risk": False,
                    "module": "drop me",
                }
                rows.append(row)
                if self.duplicate:
                    rows.append(dict(row))
        return {"data": rows}


def _write_conditions(path: Path, conditions: list[str], *, as_json=True) -> Path:
    if as_json:
        path.write_text(json.dumps(conditions), encoding="utf-8")
    else:
        path.write_text(",".join(conditions), encoding="utf-8")
    return path


def _argv(conditions: str, out: Path, *extra: str) -> list[str]:
    return ["--conditions", conditions, "--out", str(out), *extra]


def _frame(path: Path) -> pl.DataFrame:
    return pl.read_parquet(path)


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


def test_batches_ten_conditions_per_call_and_writes_the_map(tmp_path):
    conditions = [_condition(index) for index in range(25)]
    source = _write_conditions(tmp_path / "conditions.json", conditions)
    out = tmp_path / "out" / "token_map.parquet"
    transport = FakeTransport()

    assert SCRIPT.main(_argv(str(source), out), transport=transport, sleep=lambda _: None) == 0

    assert len(transport.calls) == 3
    assert [len(call[1]["condition"].split(",")) for call in transport.calls] == [10, 10, 5]
    assert transport.calls[0][0] == "/tokens"

    frame = _frame(out)
    assert frame.columns == list(TOKEN_MAP_COLUMNS)
    assert frame.height == 50
    assert frame["condition_id"].to_list() == sorted(frame["condition_id"].to_list())
    assert frame["outcome_index"].to_list() == [0, 1] * 25
    assert frame["outcome"].to_list() == ["Yes", "No"] * 25
    assert frame["neg_risk"].to_list() == [False] * 50
    assert "module" not in frame.columns

    metadata = pl.read_parquet_metadata(out)
    assert metadata["schema"] == TOKEN_MAP_SCHEMA


def test_inline_csv_and_csv_file_parse_the_same_conditions(tmp_path):
    conditions = [_condition(index) for index in range(3)]
    out_a = tmp_path / "a.parquet"
    out_b = tmp_path / "b.parquet"
    transport_a = FakeTransport()
    transport_b = FakeTransport()

    assert SCRIPT.main(
        _argv(",".join(conditions), out_a), transport=transport_a, sleep=lambda _: None
    ) == 0
    csv_path = _write_conditions(tmp_path / "conditions.csv", conditions, as_json=False)
    assert SCRIPT.main(
        _argv(str(csv_path), out_b), transport=transport_b, sleep=lambda _: None
    ) == 0

    assert _frame(out_a).equals(_frame(out_b))
    assert transport_a.calls == transport_b.calls


def test_duplicate_rows_are_deduped(tmp_path):
    source = _write_conditions(tmp_path / "conditions.json", [_condition(1)])
    out = tmp_path / "token_map.parquet"

    assert SCRIPT.main(
        _argv(str(source), out), transport=FakeTransport(duplicate=True), sleep=lambda _: None
    ) == 0

    frame = _frame(out)
    assert frame.height == 2
    assert frame.unique().height == 2


def test_sleeps_between_batches_at_the_requested_rate(tmp_path):
    conditions = [_condition(index) for index in range(21)]
    source = _write_conditions(tmp_path / "conditions.json", conditions)
    out = tmp_path / "token_map.parquet"
    sleeps: list[float] = []

    assert SCRIPT.main(
        _argv(str(source), out, "--rps", "4"),
        transport=FakeTransport(),
        sleep=sleeps.append,
    ) == 0

    assert sleeps == pytest.approx([0.25, 0.25])


def test_resume_skips_conditions_already_in_the_output(tmp_path):
    first = _condition(1)
    second = _condition(2)
    source = _write_conditions(tmp_path / "conditions.json", [first, second])
    out = tmp_path / "token_map.parquet"

    initial = pl.DataFrame(
        [
            {
                "condition_id": first,
                "token_id": _token_id(first, 0),
                "outcome_index": 0,
                "outcome": "Yes",
                "neg_risk": False,
            },
            {
                "condition_id": first,
                "token_id": _token_id(first, 1),
                "outcome_index": 1,
                "outcome": "No",
                "neg_risk": False,
            },
        ]
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    initial.write_parquet(out)

    transport = FakeTransport()
    assert SCRIPT.main(
        _argv(str(source), out, "--resume"),
        transport=transport,
        sleep=lambda _: None,
    ) == 0

    assert len(transport.calls) == 1
    assert transport.calls[0][1]["condition"] == second
    frame = _frame(out)
    assert frame["condition_id"].to_list() == [first, first, second, second]
    assert frame.height == 4


def test_4xx_is_recorded_and_exits_one_but_writes_the_successful_batches(tmp_path):
    conditions = [_condition(index) for index in range(15)]
    source = _write_conditions(tmp_path / "conditions.json", conditions)
    out = tmp_path / "token_map.parquet"
    transport = FakeTransport(fail_calls={0})

    assert SCRIPT.main(_argv(str(source), out), transport=transport, sleep=lambda _: None) == 1

    frame = _frame(out)
    assert frame.height == 10
    assert sorted(frame["condition_id"].unique().to_list()) == conditions[10:]


# ---------------------------------------------------------------------------
# Input errors
# ---------------------------------------------------------------------------


def test_missing_conditions_input_exits_two_and_writes_nothing(tmp_path, capsys):
    out = tmp_path / "token_map.parquet"
    missing = tmp_path / "absent.json"

    assert SCRIPT.main(_argv(str(missing), out), transport=FakeTransport()) == 2

    lines = capsys.readouterr().err.splitlines()
    assert len(lines) == 1
    assert lines[0].startswith("fetch_token_map:")
    assert "conditions input not found" in lines[0]
    assert not out.exists()


def test_empty_conditions_file_exits_two(tmp_path, capsys):
    source = tmp_path / "empty.json"
    source.write_text("[]", encoding="utf-8")
    out = tmp_path / "token_map.parquet"

    assert SCRIPT.main(_argv(str(source), out), transport=FakeTransport()) == 2

    assert "no condition ids" in capsys.readouterr().err
    assert not out.exists()


def test_out_of_range_rps_exits_two(tmp_path, capsys):
    source = _write_conditions(tmp_path / "conditions.json", [_condition(1)])
    out = tmp_path / "token_map.parquet"

    assert SCRIPT.main(
        _argv(str(source), out, "--rps", "0"), transport=FakeTransport()
    ) == 2

    assert "--rps" in capsys.readouterr().err
    assert not out.exists()
