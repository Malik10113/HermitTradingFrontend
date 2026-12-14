"""Holdout ledger tests (atom A5).  Synthetic, tmp_path only; never touches var/."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from backend.data.copy_trade.edge import contracts as C
from backend.data.copy_trade.edge import ledger as L

UNIVERSE = "copy_trade_fixture"
REG = "sha256:" + "a" * 64
REG2 = "sha256:" + "b" * 64
NOW = "2026-12-15T00:20:00Z"


def _reveal(path: Path, *, universe=UNIVERSE, reg=REG, split="T1", variant="v1", now=NOW, code_dirty=False):
    return L.record_reveal(
        universe, reg, split,
        variant=variant, code_sha="deadbeef", code_dirty=code_dirty, now_utc=now, path=path,
    )


def test_first_reveal_is_index_one_without_warning(tmp_path: Path) -> None:
    path = tmp_path / "ledger.jsonl"
    assert L.reveal_count(UNIVERSE, REG, "T1", path=path) == 0
    rec = _reveal(path)
    assert isinstance(rec, C.RevealRecord)
    assert rec.reveal_index == 1
    assert rec.warning is None
    assert rec.ts_utc == NOW
    assert L.reveal_count(UNIVERSE, REG, "T1", path=path) == 1

    lines = path.read_bytes().splitlines()
    assert len(lines) == 1
    first = json.loads(lines[0])
    assert first["prev_sha256"] == ""
    assert first["reveal_index"] == 1
    assert first["warning"] is None


def test_second_reveal_same_key_warns(tmp_path: Path) -> None:
    path = tmp_path / "ledger.jsonl"
    _reveal(path)
    second = _reveal(path, variant="v2")
    assert second.reveal_index == 2
    assert second.warning == "second_reveal"
    assert L.reveal_count(UNIVERSE, REG, "T1", path=path) == 2


def test_third_and_later_reveals_are_repeated(tmp_path: Path) -> None:
    path = tmp_path / "ledger.jsonl"
    for _ in range(2):
        _reveal(path)
    third = _reveal(path)
    fourth = _reveal(path)
    assert (third.reveal_index, third.warning) == (3, "reveal_3")
    assert (fourth.reveal_index, fourth.warning) == (4, "reveal_4")


def test_different_split_is_independent(tmp_path: Path) -> None:
    path = tmp_path / "ledger.jsonl"
    _reveal(path, split="T1")
    _reveal(path, split="T1")
    other = _reveal(path, split="T2")
    assert other.reveal_index == 1
    assert other.warning is None
    assert L.reveal_count(UNIVERSE, REG, "T1", path=path) == 2
    assert L.reveal_count(UNIVERSE, REG, "T2", path=path) == 1


def test_different_registration_hash_is_independent(tmp_path: Path) -> None:
    path = tmp_path / "ledger.jsonl"
    _reveal(path)
    other = _reveal(path, reg=REG2)
    assert other.reveal_index == 1
    assert L.reveal_count(UNIVERSE, REG2, "T1", path=path) == 1


def test_append_preserves_earlier_bytes_and_chains_hash(tmp_path: Path) -> None:
    path = tmp_path / "ledger.jsonl"
    _reveal(path)
    before = path.read_bytes()
    _reveal(path, variant="v2")
    after = path.read_bytes()

    assert after.startswith(before)
    assert len(after) > len(before)
    appended = after[len(before):]
    assert appended.endswith(b"\n") and appended.count(b"\n") == 1
    obj = json.loads(appended)
    # Known answer: prev_sha256 is the sha256 of exactly the bytes before the append.
    assert obj["prev_sha256"] == hashlib.sha256(before).hexdigest()
    assert obj["reveal_index"] == 2
    assert obj["warning"] == "second_reveal"


def test_line_is_canonical_json(tmp_path: Path) -> None:
    path = tmp_path / "ledger.jsonl"
    _reveal(path)
    raw = path.read_bytes()
    obj = json.loads(raw)
    expected = json.dumps(obj, sort_keys=True, separators=(",", ":")) + "\n"
    assert raw.decode() == expected
    assert list(obj) == sorted(obj)


def test_read_ledger_roundtrip_and_missing_file(tmp_path: Path) -> None:
    path = tmp_path / "absent" / "ledger.jsonl"
    assert L.read_ledger(path) == []
    _reveal(path, variant="v1")
    _reveal(path, variant="v2", code_dirty=True)
    records = L.read_ledger(path)
    assert [r.variant for r in records] == ["v1", "v2"]
    assert records[1].code_dirty is True
    assert records[1].warning == "second_reveal"


def test_parent_directories_are_created(tmp_path: Path) -> None:
    path = tmp_path / "a" / "b" / "c" / "ledger.jsonl"
    _reveal(path)
    assert path.exists()


def test_chain_tamper_detected_on_read(tmp_path: Path) -> None:
    path = tmp_path / "ledger.jsonl"
    _reveal(path, variant="v1")
    _reveal(path, variant="v2")
    data = path.read_bytes()
    tampered = data.replace(b'"variant":"v1"', b'"variant":"zz"', 1)
    assert tampered != data and len(tampered) == len(data)
    path.write_bytes(tampered)
    # Line 1 still parses, but line 2 carries the hash of the original bytes.
    with pytest.raises(ValueError, match="line 2"):
        L.read_ledger(path)


def test_tampered_ledger_is_not_extended(tmp_path: Path) -> None:
    path = tmp_path / "ledger.jsonl"
    _reveal(path, variant="v1")
    _reveal(path, variant="v2")
    data = path.read_bytes().replace(b'"variant":"v1"', b'"variant":"zz"', 1)
    path.write_bytes(data)
    with pytest.raises(ValueError):
        _reveal(path, variant="v2")
    assert path.read_bytes() == data


def test_corrupt_line_names_line_number(tmp_path: Path) -> None:
    path = tmp_path / "ledger.jsonl"
    _reveal(path)
    path.write_bytes(path.read_bytes() + b"{not json\n")
    with pytest.raises(ValueError, match="line 2"):
        L.read_ledger(path)


def test_truncated_last_line_rejected(tmp_path: Path) -> None:
    path = tmp_path / "ledger.jsonl"
    _reveal(path)
    _reveal(path, variant="v2")
    data = path.read_bytes()
    path.write_bytes(data[:-1])
    with pytest.raises(ValueError, match="line 2"):
        L.read_ledger(path)


def test_wrong_reveal_index_on_disk_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "ledger.jsonl"
    _reveal(path)
    obj = json.loads(path.read_bytes())
    obj["reveal_index"] = 2  # first line of its key must be index 1
    path.write_bytes((C.canonical_json(obj) + "\n").encode())
    with pytest.raises(ValueError, match="line 1"):
        L.read_ledger(path)


def test_variant_count_distinct_pairs_per_universe(tmp_path: Path) -> None:
    path = tmp_path / "ledger.jsonl"
    assert L.variant_count(UNIVERSE, path=path) == 0
    _reveal(path, reg=REG, variant="v1", split="T1")
    _reveal(path, reg=REG, variant="v1", split="T2")  # same pair, different split
    _reveal(path, reg=REG, variant="v2")
    _reveal(path, reg=REG2, variant="v1")
    _reveal(path, universe="other", reg=REG, variant="v9")
    assert L.variant_count(UNIVERSE, path=path) == 3
    assert L.variant_count("other", path=path) == 1


@pytest.mark.parametrize(
    "bad",
    [
        "2026-12-15T00:20:00",          # naive
        "2026-12-15T00:20:00+05:00",    # non-UTC offset
        "2026-12-15 00:20:00Z",         # not ISO-8601 'T' form
        "not a time",
        "",
    ],
)
def test_naive_or_non_utc_timestamp_rejected(tmp_path: Path, bad: str) -> None:
    path = tmp_path / "ledger.jsonl"
    with pytest.raises(ValueError):
        _reveal(path, now=bad)
    assert not path.exists()


def test_plus_zero_offset_accepted_and_normalised(tmp_path: Path) -> None:
    path = tmp_path / "ledger.jsonl"
    rec = _reveal(path, now="2026-12-15T00:20:00+00:00")
    assert rec.ts_utc == "2026-12-15T00:20:00Z"


def test_empty_identifiers_rejected(tmp_path: Path) -> None:
    path = tmp_path / "ledger.jsonl"
    with pytest.raises(ValueError):
        L.record_reveal("", REG, "T1", variant="v1", code_sha="x", code_dirty=False, now_utc=NOW, path=path)
    assert not path.exists()


def test_default_path_is_under_var_edge() -> None:
    from backend import config

    assert L.default_path() == config.VAR_DIR / "edge" / "holdout_ledger.jsonl"
