"""Direct pins for ``research.io``, ``research.columns``, ``research.fmt`` and
``policy_common.sha256_file_prefixed``.

Expected values are literals or ``hashlib`` over the same bytes, never the
helper under test recomputed. Offline: ``tmp_path`` files and inline frames only.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import polars as pl
import pytest

from backend.data.copy_trade.research import columns, fmt, io
from backend.data.copy_trade.research import policy_common

EMPTY_SHA256 = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"


def _names(directory: Path) -> list[str]:
    return sorted(entry.name for entry in directory.iterdir())


# --- atomic writes -----------------------------------------------------------


def test_atomic_write_text_writes_exact_utf8_bytes_and_creates_parents(tmp_path: Path) -> None:
    target = tmp_path / "nested" / "deeper" / "out.txt"
    text = "línea one\nline two\n☃\n"

    io.atomic_write_text(target, text)

    assert target.read_bytes() == text.encode("utf-8")
    assert _names(target.parent) == ["out.txt"]


def test_atomic_write_text_replaces_existing_file_without_temp_leftovers(tmp_path: Path) -> None:
    target = tmp_path / "out.txt"
    target.write_text("old contents that are longer than the new ones", encoding="utf-8")

    io.atomic_write_text(target, "new")

    assert target.read_bytes() == b"new"
    assert _names(tmp_path) == ["out.txt"]


def test_atomic_write_json_indent_pins_sorted_two_space_layout(tmp_path: Path) -> None:
    target = tmp_path / "payload.json"

    io.atomic_write_json_indent(target, {"b": 1, "a": [1, 2], "c": {"z": None, "y": True}})

    expected = (
        "{\n"
        '  "a": [\n'
        "    1,\n"
        "    2\n"
        "  ],\n"
        '  "b": 1,\n'
        '  "c": {\n'
        '    "y": true,\n'
        '    "z": null\n'
        "  }\n"
        "}\n"
    )
    assert target.read_bytes() == expected.encode("utf-8")
    assert json.loads(target.read_text(encoding="utf-8")) == {
        "a": [1, 2],
        "b": 1,
        "c": {"y": True, "z": None},
    }
    assert _names(tmp_path) == ["payload.json"]


def test_atomic_write_json_indent_rejects_nan_and_writes_nothing(tmp_path: Path) -> None:
    target = tmp_path / "payload.json"

    with pytest.raises(ValueError):
        io.atomic_write_json_indent(target, {"x": float("nan")})

    assert not target.exists()
    assert _names(tmp_path) == []


def test_atomic_write_parquet_round_trips_and_leaves_no_temp_file(tmp_path: Path) -> None:
    frame = pl.DataFrame({"id": [1, 2, 3], "label": ["a", None, "c"], "x": [0.5, None, 2.0]})
    target = tmp_path / "sub" / "frame.parquet"

    io.atomic_write_parquet(frame, target)

    assert pl.read_parquet(target).equals(frame)
    assert _names(target.parent) == ["frame.parquet"]


# --- content digests ---------------------------------------------------------


def test_sha256_file_matches_hashlib_on_empty_file(tmp_path: Path) -> None:
    empty = tmp_path / "empty.bin"
    empty.write_bytes(b"")

    assert io.sha256_file(empty) == EMPTY_SHA256


def test_sha256_file_matches_hashlib_across_chunk_boundary(tmp_path: Path) -> None:
    # 3,072,000 bytes: spans three 1 MiB read chunks with a short tail.
    payload = bytes(range(256)) * 12_000
    target = tmp_path / "big.bin"
    target.write_bytes(payload)

    expected = hashlib.sha256(payload).hexdigest()
    assert io.sha256_file(target) == expected
    assert policy_common.sha256_file_prefixed(target) == f"sha256:{expected}"


def test_sha256_file_is_bare_lowercase_hex(tmp_path: Path) -> None:
    target = tmp_path / "abc.txt"
    target.write_bytes(b"abc")

    digest = io.sha256_file(target)

    assert digest == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    assert len(digest) == 64
    assert digest == digest.lower()
    assert not digest.startswith("sha256:")


def test_sha256_file_prefixed_format_and_empty_file(tmp_path: Path) -> None:
    empty = tmp_path / "empty.bin"
    empty.write_bytes(b"")

    result = policy_common.sha256_file_prefixed(empty)

    assert result == f"sha256:{EMPTY_SHA256}"
    assert result == "sha256:" + io.sha256_file(empty)


def test_sha256_file_prefixed_accepts_str_path(tmp_path: Path) -> None:
    target = tmp_path / "abc.txt"
    target.write_bytes(b"abc")

    assert policy_common.sha256_file_prefixed(str(target)) == (
        "sha256:ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    )


# --- columns -----------------------------------------------------------------


def test_require_columns_passes_when_all_present() -> None:
    frame = pl.DataFrame({"a": [1], "b": [2]})

    columns.require_columns(frame, ["a", "b"])
    columns.require_columns(frame, [])


def test_require_columns_names_every_missing_column_sorted() -> None:
    frame = pl.DataFrame({"a": [1]})

    with pytest.raises(ValueError) as error:
        columns.require_columns(frame, ["c", "a", "b"])

    assert str(error.value) == "missing columns: b, c"


def test_require_frame_columns_labels_frame_and_keeps_request_order() -> None:
    frame = pl.DataFrame({"a": [1]})

    with pytest.raises(ValueError) as error:
        columns.require_frame_columns(frame, ["c", "a", "b"], what="orders")

    assert str(error.value) == "orders frame is missing column(s): c, b"


# --- number formatting -------------------------------------------------------


def test_fmt_number_pins_grouping_digits_and_none() -> None:
    assert fmt.fmt_number(None) == "not available"
    assert fmt.fmt_number(0) == "0.000"
    assert fmt.fmt_number(1234.5) == "1,234.500"
    assert fmt.fmt_number(1234.5, digits=1) == "1,234.5"
    assert fmt.fmt_number("2") == "2.000"


def test_usd_or_na_pins_two_decimals_and_none() -> None:
    assert fmt.usd_or_na(None) == "n/a"
    assert fmt.usd_or_na(3) == "3.00"
    assert fmt.usd_or_na(1234567.891) == "1,234,567.89"


def test_pct_feasibility_pins_percentage_and_none() -> None:
    assert fmt.pct_feasibility(None) == "n/a"
    assert fmt.pct_feasibility(0.5) == "50.00%"
    assert fmt.pct_feasibility(0) == "0.00%"
