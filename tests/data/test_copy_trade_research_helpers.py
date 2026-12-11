"""Golden pins for the shared copy-trade research helpers.

Every expected value below is a literal captured by running the pre-consolidation
copies (commit 09f799e: ``scripts/copy_trade_*.py`` and
``backend/data/copy_trade/*.py``) on the same inputs. The values are never
recomputed from the helper under test, and no script name is compared with a
shared helper: scripts that alias a shared helper would make such a comparison
tautological. A change to a shared helper therefore fails here.

Offline: ``tmp_path`` files only.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import polars as pl
import pytest

from backend import config
from backend.data.copy_trade import clean_wallet as backend_clean_wallet
from backend.data.copy_trade import event_hedging as backend_event_hedging
from backend.data.copy_trade.research import columns, fmt, io, runner_common

INF = float("inf")
NAN = float("nan")

# (value, fmt_number digits=3, digits=0, digits=6, usd_or_na, pct_feasibility)
NUMBER_PINS = [
    pytest.param(None, "not available", "not available", "not available", "n/a", "n/a", id="none"),
    pytest.param(NAN, "nan", "nan", "nan", "nan", "nan%", id="nan"),
    pytest.param(0, "0.000", "0", "0.000000", "0.00", "0.00%", id="int-zero"),
    pytest.param(0.0, "0.000", "0", "0.000000", "0.00", "0.00%", id="float-zero"),
    pytest.param(-0.0, "-0.000", "-0", "-0.000000", "-0.00", "-0.00%", id="negative-zero"),
    pytest.param(-1.5, "-1.500", "-2", "-1.500000", "-1.50", "-150.00%", id="negative-half-even"),
    pytest.param(1, "1.000", "1", "1.000000", "1.00", "100.00%", id="int-one"),
    pytest.param(0.5, "0.500", "0", "0.500000", "0.50", "50.00%", id="half"),
    pytest.param(1 / 3, "0.333", "0", "0.333333", "0.33", "33.33%", id="third"),
    pytest.param(
        -123456.789,
        "-123,456.789",
        "-123,457",
        "-123,456.789000",
        "-123,456.79",
        "-12345678.90%",
        id="grouped-negative",
    ),
    pytest.param(
        1e21,
        "1,000,000,000,000,000,000,000.000",
        "1,000,000,000,000,000,000,000",
        "1,000,000,000,000,000,000,000.000000",
        "1,000,000,000,000,000,000,000.00",
        "99999999999999991611392.00%",
        id="large",
    ),
    pytest.param(
        -9.87e15,
        "-9,870,000,000,000,000.000",
        "-9,870,000,000,000,000",
        "-9,870,000,000,000,000.000000",
        "-9,870,000,000,000,000.00",
        "-987000000000000000.00%",
        id="large-negative",
    ),
    pytest.param(2.5, "2.500", "2", "2.500000", "2.50", "250.00%", id="two-point-five"),
    pytest.param(2.675, "2.675", "3", "2.675000", "2.67", "267.50%", id="boundary-2.675"),
    pytest.param(0.125, "0.125", "0", "0.125000", "0.12", "12.50%", id="boundary-0.125"),
    pytest.param(1.005, "1.005", "1", "1.005000", "1.00", "100.50%", id="boundary-1.005"),
    pytest.param(0.0005, "0.001", "0", "0.000500", "0.00", "0.05%", id="boundary-0.0005"),
    pytest.param(0.0015, "0.002", "0", "0.001500", "0.00", "0.15%", id="boundary-0.0015"),
    pytest.param(1234.5, "1,234.500", "1,234", "1,234.500000", "1,234.50", "123450.00%", id="grouped"),
    pytest.param(999.9999, "1,000.000", "1,000", "999.999900", "1,000.00", "99999.99%", id="carry"),
    pytest.param(1e-7, "0.000", "0", "0.000000", "0.00", "0.00%", id="tiny"),
    pytest.param(INF, "inf", "inf", "inf", "inf", "inf%", id="inf"),
]


@pytest.mark.parametrize("value, fmt3, fmt0, fmt6, usd, pct", NUMBER_PINS)
def test_number_helpers_match_pre_consolidation_output(value, fmt3, fmt0, fmt6, usd, pct):
    assert fmt.fmt_number(value, digits=3) == fmt3
    assert fmt.fmt_number(value) == fmt3  # default digits is 3
    assert fmt.fmt_number(value, digits=0) == fmt0
    assert fmt.fmt_number(value, digits=6) == fmt6
    assert fmt.usd_or_na(value) == usd
    assert fmt.pct_feasibility(value) == pct


# ---------------------------------------------------------------------------
# io
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text, expected_bytes",
    [
        ("", b""),
        ("plain\n", b"plain\n"),
        ("unicode – é\n", b"unicode \xe2\x80\x93 \xc3\xa9\n"),
        ("no trailing newline", b"no trailing newline"),
    ],
)
def test_atomic_write_text_bytes_and_no_leftover_temp(tmp_path, text, expected_bytes):
    target = tmp_path / "nested" / "dirs" / "out.txt"
    io.atomic_write_text(target, text)
    assert target.read_bytes() == expected_bytes
    assert sorted(p.name for p in target.parent.iterdir()) == ["out.txt"]


@pytest.mark.parametrize(
    "payload, expected_text",
    [
        ({}, "{}\n"),
        (
            {"b": 1, "a": [1.5, None, True], "c": {"nested": "x"}},
            '{\n  "a": [\n    1.5,\n    null,\n    true\n  ],\n  "b": 1,\n'
            '  "c": {\n    "nested": "x"\n  }\n}\n',
        ),
        (
            {"ratio": 0.1 + 0.2, "neg": -0.0, "big": 1e21},
            '{\n  "big": 1e+21,\n  "neg": -0.0,\n  "ratio": 0.30000000000000004\n}\n',
        ),
    ],
)
def test_atomic_write_json_indent_bytes(tmp_path, payload, expected_text):
    target = tmp_path / "ours.json"
    io.atomic_write_json_indent(target, payload)
    assert target.read_bytes() == expected_text.encode("utf-8")


def test_atomic_write_json_indent_rejects_nan_with_pinned_message(tmp_path):
    with pytest.raises(ValueError) as info:
        io.atomic_write_json_indent(tmp_path / "a.json", {"x": NAN})
    assert str(info.value) == "Out of range float values are not JSON compliant: nan"


PARQUET_ROWS = [
    {"wallet": "a", "usd": 1.25, "n": 1},
    {"wallet": "b", "usd": -3.0, "n": None},
]
PARQUET_SHA256 = "5f292beb451c83ab173ca43587a06200593d8e7d8766cd03587eaca6480e1344"


def test_atomic_write_parquet_pinned_contents_and_bytes(tmp_path):
    frame = pl.DataFrame({"wallet": ["a", "b"], "usd": [1.25, -3.0], "n": [1, None]})
    target = tmp_path / "nested" / "ours.parquet"
    io.atomic_write_parquet(frame, target)
    assert pl.read_parquet(target).to_dicts() == PARQUET_ROWS
    assert _sha256_hex(target) == PARQUET_SHA256
    assert sorted(p.name for p in target.parent.iterdir()) == ["ours.parquet"]


SHA_ABC = "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
SHA_BLOB = "e96760a87768717bcebcfd25ddc7d46b4dbc95a4b0014def080c08539f7d90d0"
SHA_BIG = "251a8537cb1916520e9977c53dadb469f8536be3c71c12dc5cd20681e0b25af9"


def test_sha256_file_pinned_digests(tmp_path):
    abc = tmp_path / "abc.bin"
    abc.write_bytes(b"abc")
    blob = tmp_path / "blob.bin"
    blob.write_bytes(bytes(range(256)) * 40)
    assert io.sha256_file(abc) == SHA_ABC
    assert io.sha256_file(blob) == SHA_BLOB


def test_sha256_file_multi_chunk_pinned_digest(tmp_path):
    big = tmp_path / "big.bin"
    big.write_bytes(b"\x07" * ((1 << 20) + 13))
    assert io.sha256_file(big) == SHA_BIG


def test_relative_path_pinned_strings():
    inside = Path(config.ROOT) / "scripts" / "copy_trade_anticipate.py"
    outside = Path("/definitely/not/under/the/repo.txt")
    assert io.relative_path(inside) == "scripts/copy_trade_anticipate.py"
    assert io.relative_path(outside) == "/definitely/not/under/the/repo.txt"


# ---------------------------------------------------------------------------
# runner_common (pure outputs only)
# ---------------------------------------------------------------------------


def test_event_sidecar_pinned_path():
    tape = Path("/x/y/epl_moneyline_tape.parquet")
    assert runner_common._event_sidecar(tape) == Path("/x/y/epl_moneyline_tape.meta.json")


def test_file_sha256_pinned_prefixed_digest(tmp_path):
    path = tmp_path / "abc.bin"
    path.write_bytes(b"abc")
    assert runner_common._file_sha256(path) == "sha256:" + SHA_ABC


def test_load_preregistration_schema_message_pinned(tmp_path):
    path = tmp_path / "prereg.json"
    path.write_text('{"schema": "nope"}', encoding="utf-8")
    with pytest.raises(ValueError) as info:
        runner_common.load_preregistration(path)
    assert str(info.value) == (
        "preregistration schema must be 'copy_trade_feasibility_preregistration_v1', "
        "got 'nope'"
    )


# ---------------------------------------------------------------------------
# columns
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "names, expected",
    [
        (["a", "b"], None),
        (["b"], None),
        (["z", "a", "y"], "missing columns: y, z"),
        ([], None),
    ],
)
def test_require_columns_pinned_messages(names, expected):
    frame = pl.DataFrame({"b": [1], "a": [2]})
    assert _error_or_none(lambda: columns.require_columns(frame, names)) == expected


@pytest.mark.parametrize(
    "names, expected",
    [
        (["x", "y", "z"], "fills frame is missing column(s): y, z"),
        (["z", "y"], "fills frame is missing column(s): z, y"),
        (["x"], None),
    ],
)
def test_require_frame_columns_pinned_messages(names, expected):
    frame = pl.DataFrame({"x": [1]})
    assert (
        _error_or_none(lambda: columns.require_frame_columns(frame, names, what="fills"))
        == expected
    )


def test_require_frame_columns_matches_independent_backend_copies():
    # clean_wallet and event_hedging keep their own copies, so they are real
    # cross-checks; the pinned message above is the contract for all four.
    frame = pl.DataFrame({"x": [1]})
    names = ["x", "y", "z"]
    clean = _error_or_none(
        lambda: backend_clean_wallet._require_columns(frame, names, "fills")
    )
    hedge = _error_or_none(
        lambda: backend_event_hedging._require_columns(frame, names, "fills")
    )
    assert clean == hedge == "fills frame is missing column(s): y, z"


def _sha256_hex(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _error_or_none(call) -> str | None:
    try:
        call()
    except ValueError as exc:
        return str(exc)
    return None
