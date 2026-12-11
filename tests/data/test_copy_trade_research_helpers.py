"""Golden tests: shared research helpers agree with the script copies they replace.

Each helper is called next to the script copy it was lifted from, on the same
inputs, and the outputs (strings, bytes, exception messages) must match exactly.
Offline: ``tmp_path`` files only.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import polars as pl
import pytest

from backend import config
from backend.data.copy_trade import capture as backend_capture
from backend.data.copy_trade import clean_wallet as backend_clean_wallet
from backend.data.copy_trade import event_hedging as backend_event_hedging
from backend.data.copy_trade import roles as backend_roles
from backend.data.copy_trade.research import columns, fmt, io
from tests.data._helpers import load_script

NUMBERS = [
    None,
    float("nan"),
    0,
    0.0,
    -0.0,
    -1.5,
    1,
    0.5,
    1 / 3,
    -123456.789,
    1e21,
    -9.87e15,
    2.5,
]


@pytest.fixture(scope="module")
def anticipate():
    return load_script("copy_trade_anticipate")


@pytest.fixture(scope="module")
def capture():
    return load_script("copy_trade_capture")


@pytest.fixture(scope="module")
def duplicate_audit():
    return load_script("copy_trade_duplicate_audit")


@pytest.fixture(scope="module")
def feasibility():
    return load_script("copy_trade_feasibility")


@pytest.fixture(scope="module")
def price_band():
    return load_script("copy_trade_price_band")


@pytest.fixture(scope="module")
def sizing_sltp():
    return load_script("copy_trade_sizing_sltp")


@pytest.fixture(scope="module")
def risk_sizer():
    return load_script("copy_trade_risk_sizer")


@pytest.fixture(scope="module")
def portfolio():
    return load_script("copy_trade_portfolio")


# ---------------------------------------------------------------------------
# fmt
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("value", NUMBERS)
@pytest.mark.parametrize("digits", [3, 0, 6])
def test_fmt_number_matches_script_copy(anticipate, capture, value, digits):
    expected = anticipate._fmt(value, digits=digits)
    assert fmt.fmt_number(value, digits=digits) == expected
    assert capture._fmt(value, digits=digits) == expected


def test_fmt_number_default_digits_and_sentinel(anticipate):
    assert fmt.fmt_number(None) == anticipate._fmt(None) == "not available"
    assert fmt.fmt_number(1234.5) == anticipate._fmt(1234.5) == "1,234.500"


@pytest.mark.parametrize("value", NUMBERS)
def test_usd_or_na_matches_script_copies(risk_sizer, portfolio, value):
    expected = risk_sizer._usd(value)
    assert fmt.usd_or_na(value) == expected
    assert portfolio._usd(value) == expected


@pytest.mark.parametrize("value", NUMBERS)
def test_pct_feasibility_matches_script_copies(feasibility, price_band, value):
    expected = feasibility._pct(value)
    assert fmt.pct_feasibility(value) == expected
    assert price_band._pct(value) == expected


# ---------------------------------------------------------------------------
# io
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    ["", "plain\n", "unicode – é\n", "no trailing newline"],
)
def test_atomic_write_text_matches_script_copy(duplicate_audit, tmp_path, text):
    ours = tmp_path / "ours" / "out.txt"
    theirs = tmp_path / "theirs" / "out.txt"
    io.atomic_write_text(ours, text)
    duplicate_audit._atomic_write_text(theirs, text)
    assert ours.read_bytes() == theirs.read_bytes() == text.encode("utf-8")
    assert sorted(p.name for p in ours.parent.iterdir()) == ["out.txt"]


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"b": 1, "a": [1.5, None, True], "c": {"nested": "x"}},
        {"ratio": 0.1 + 0.2, "neg": -0.0, "big": 1e21},
    ],
)
def test_atomic_write_json_indent_matches_script_copies(
    feasibility, price_band, sizing_sltp, tmp_path, payload
):
    ours = tmp_path / "ours.json"
    io.atomic_write_json_indent(ours, payload)
    for index, module in enumerate((feasibility, price_band, sizing_sltp)):
        theirs = tmp_path / f"theirs_{index}.json"
        module._atomic_write_json(theirs, payload)
        assert ours.read_bytes() == theirs.read_bytes()


def test_atomic_write_json_indent_rejects_nan_like_script(feasibility, tmp_path):
    with pytest.raises(ValueError):
        io.atomic_write_json_indent(tmp_path / "a.json", {"x": float("nan")})
    with pytest.raises(ValueError):
        feasibility._atomic_write_json(tmp_path / "b.json", {"x": float("nan")})


def test_atomic_write_parquet_matches_script_copy(duplicate_audit, tmp_path):
    frame = pl.DataFrame({"wallet": ["a", "b"], "usd": [1.25, -3.0], "n": [1, None]})
    ours = tmp_path / "ours.parquet"
    theirs = tmp_path / "theirs.parquet"
    io.atomic_write_parquet(frame, ours)
    # The script copy takes (path, frame); the research copy takes (frame, path).
    duplicate_audit._atomic_write_parquet(theirs, frame)
    assert pl.read_parquet(ours).equals(pl.read_parquet(theirs))
    assert ours.read_bytes() == theirs.read_bytes()


def test_sha256_file_matches_script_copies(anticipate, capture, tmp_path):
    path = tmp_path / "blob.bin"
    data = bytes(range(256)) * 40
    path.write_bytes(data)
    expected = hashlib.sha256(data).hexdigest()
    assert io.sha256_file(path) == expected
    assert anticipate._sha256_file(path) == expected
    assert capture._sha256_file(path) == expected


def test_sha256_file_multi_chunk(tmp_path):
    path = tmp_path / "big.bin"
    data = b"\x07" * ((1 << 20) + 13)
    path.write_bytes(data)
    assert io.sha256_file(path) == hashlib.sha256(data).hexdigest()


def test_relative_path_matches_script_copy(anticipate, capture):
    inside = Path(config.ROOT) / "scripts" / "copy_trade_anticipate.py"
    outside = Path("/definitely/not/under/the/repo.txt")
    for path in (inside, outside):
        expected = anticipate._relative(path)
        assert io.relative_path(path) == expected
        assert capture._relative(path) == expected
    assert io.relative_path(inside) == "scripts/copy_trade_anticipate.py"


# ---------------------------------------------------------------------------
# columns
# ---------------------------------------------------------------------------


def test_require_columns_matches_backend_copies():
    frame = pl.DataFrame({"b": [1], "a": [2]})
    for names in (["a", "b"], ["b"], ["z", "a", "y"], []):
        ours = _error_or_none(lambda: columns.require_columns(frame, names))
        for other in (backend_capture, backend_roles):
            theirs = _error_or_none(
                lambda: other._require_columns(frame, names)
            )
            assert ours == theirs


def test_require_frame_columns_matches_backend_copies():
    frame = pl.DataFrame({"x": [1]})
    names = ["x", "y", "z"]
    ours = _error_or_none(
        lambda: columns.require_frame_columns(frame, names, what="fills")
    )
    clean = _error_or_none(
        lambda: backend_clean_wallet._require_columns(frame, names, "fills")
    )
    hedge = _error_or_none(
        lambda: backend_event_hedging._require_columns(frame, names, "fills")
    )
    assert ours == clean == hedge
    assert ours == "fills frame is missing column(s): y, z"
    assert (
        _error_or_none(lambda: columns.require_frame_columns(frame, ["x"], what="q"))
        is None
    )


def _error_or_none(call) -> str | None:
    try:
        call()
    except ValueError as exc:
        return str(exc)
    return None
