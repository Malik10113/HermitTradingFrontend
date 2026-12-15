"""Skeleton smoke tests for the edge package contracts (Wave 0)."""

from __future__ import annotations

import importlib

import polars as pl
import pytest

from backend.data.copy_trade.edge import contracts as C
from tests.data.fixtures.edge import synthetic

MODULES = [
    "spine", "book", "match_events", "harness", "ledger", "target", "baselines", "grid",
    "state", "skill", "skill_flow", "plays", "attribution", "play_model", "q_model",
    "feedback", "evaluate",
]


@pytest.mark.parametrize("name", MODULES)
def test_modules_import(name):
    mod = importlib.import_module(f"backend.data.copy_trade.edge.{name}")
    assert mod.BUILDER_VERSION == f"edge.{name}.v1"


def test_layer_version_deterministic_and_sensitive():
    a = C.layer_version("spine", builder_version="v1", inputs={"tape": "x"}, params={"p": 1})
    assert a == C.layer_version("spine", builder_version="v1", inputs={"tape": "x"}, params={"p": 1})
    assert a != C.layer_version("spine", builder_version="v1", inputs={"tape": "y"}, params={"p": 1})
    assert a.startswith("sha256:")


def test_conform_and_check_schema():
    frame = pl.DataFrame({"token_key": ["c:YES"], "ts_s": [1], "extra": [0]})
    out = C.conform(frame, C.QUERY_SCHEMA)
    C.check_schema(out, C.QUERY_SCHEMA)
    with pytest.raises(KeyError):
        C.conform(pl.DataFrame({"ts_s": [1]}), C.QUERY_SCHEMA)


def test_first_act_per_token():
    frame = pl.DataFrame(
        {
            "token_key": ["a", "a", "a", "b", "b"],
            "ts_s": [3, 1, 2, 1, 2],
            "net_edge_est": [0.5, -0.1, 0.2, None, 0.0],
        }
    )
    out = C.first_act_per_token(frame)
    acted = out.filter(pl.col("acted")).select("token_key", "ts_s").rows()
    assert acted == [("a", 2)]


def test_fixture_writes(tmp_path):
    paths = synthetic.write_inputs(tmp_path)
    tape = pl.read_parquet(paths["events"])
    assert tape.height == 2 * len(synthetic._FILLS)
    assert tape.filter(~pl.col("settlement_known")).height == 2
    assert set(tape["wallet"]) == set(synthetic.WALLETS)
    assert pl.read_parquet(paths["books_dir"] / "year_month=2026-02/league=epl/data_0.parquet").height == 3


def test_feature_schema_contains_model_features():
    fs = C.feature_schema()
    assert list(fs)[: len(C.GRID_SCHEMA)] == list(C.GRID_SCHEMA)
    assert all(f in fs for f in C.MODEL_FEATURES)
    assert list(fs)[-len(C.FEATURE_TAIL_SCHEMA):] == list(C.FEATURE_TAIL_SCHEMA)
