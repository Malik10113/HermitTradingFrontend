"""Known-answer tests for ``attribution.ledger_rows`` (edge v2, roadmap Phase E).

Inline synthetic frames only; no var/, no sibling repo, no network.
"""

from __future__ import annotations

from datetime import datetime, timezone

import polars as pl
import pytest

from backend.data.copy_trade import fee_regime
from backend.data.copy_trade.edge import attribution as A
from backend.data.copy_trade.edge import contracts as C

# 2026-08-01T00:00:00Z: inside the all-sports 0.05 fee era, so the own fee is 0.05 * a * (1 - a).
T0 = int(datetime(2026, 8, 1, tzinfo=timezone.utc).timestamp())


def _event(event_id: str, **kw) -> dict:
    base = {name: None for name in C.SKILL_EVENT_SCHEMA}
    base.update({
        "event_id": event_id, "month": "2026-08", "wallet": "w0", "token_key": "c:YES",
        "match_key": "m0", "league": "epl", "t0_s": T0, "is_skilled": False, "is_placebo": False,
        "phase": "pre_match", "price_band": "0.3-0.5", "p_skilled": 0.8,
    })
    base.update(kw)
    return base


def _picture(event_id: str, delay_s: int, **kw) -> dict:
    base = {name: None for name in C.PICTURE_SCHEMA}
    base.update({
        "event_id": event_id, "delay_label": str(delay_s), "delay_s": delay_s, "t_s": T0 + delay_s,
        "moment_type": "quiet",
    })
    base.update(kw)
    return base


def _response(event_id: str, delay_s: int, **kw) -> dict:
    base = {name: None for name in C.RESPONSE_SCHEMA}
    base.update({
        "event_id": event_id, "token_key": "c:YES", "match_key": "m0", "fold": "test",
        "is_placebo": False, "action": "take_hold", "delay_s": delay_s, "acted": True,
        "filled": True, "fresh": True, "exec_source": "book",
    })
    base.update(kw)
    return base


def _frames(events, pictures, responses):
    return (
        pl.DataFrame(events, schema=C.SKILL_EVENT_SCHEMA),
        pl.DataFrame(pictures, schema=C.PICTURE_SCHEMA),
        pl.DataFrame(responses, schema=C.RESPONSE_SCHEMA),
    )


def _three_events():
    """Three hand-built taker holds with every component computed by hand.

    A (60 s): entry .40, y 1, price_before .40, price_at .46, drift .01, news .03, footprint .01,
              residual .01, fill .44.  own_fee .012, resp_fee .01232.  realised .54768.
    B (60 s): entry .25, y 0, price_before .27, price_at .22, drift -.02, news -.01, footprint -.01,
              residual -.01, fill .24.  own_fee .009375, resp_fee .00912.  realised -.24912.
    C (300 s): entry .70, y 1, price_before .68, price_at .72, drift 0, news .02, footprint .01,
              residual .01, fill .73.  own_fee .0105, resp_fee .009855.  realised .260145.
    """

    events = [
        _event("ev-a", wallet="w1", entry_price=0.40, y=1.0),
        _event("ev-b", wallet="w2", league="bun", entry_price=0.25, y=0.0, phase="in_play", price_band="0.2-0.3"),
        _event("ev-c", wallet="w1", entry_price=0.70, y=1.0, phase="pre_match", price_band="0.6-0.8"),
    ]
    pictures = [
        _picture("ev-a", 60, price_before=0.40, price_at=0.46, clock_drift=0.01, news_jump=0.03,
                 footprint=0.01, residual=0.01, moment_type="news"),
        _picture("ev-b", 60, price_before=0.27, price_at=0.22, clock_drift=-0.02, news_jump=-0.01,
                 footprint=-0.01, residual=-0.01, moment_type="crowd"),
        _picture("ev-c", 300, price_before=0.68, price_at=0.72, clock_drift=0.0, news_jump=0.02,
                 footprint=0.01, residual=0.01, moment_type="quiet"),
    ]
    responses = [
        _response("ev-a", 60, fill_price=0.44, fee=0.01232, realised_edge=1 - 0.44 - 0.01232),
        _response("ev-b", 60, fill_price=0.24, fee=0.00912, realised_edge=0.0 - 0.24 - 0.00912),
        _response("ev-c", 300, fill_price=0.73, fee=0.009855, realised_edge=1 - 0.73 - 0.009855),
    ]
    return events, pictures, responses


def test_fee_era_precondition():
    # the hand-built own fees assume the 0.05 all-sports rate at T0
    assert fee_regime.historical_sports_rate(T0, "epl") == pytest.approx(0.05)
    assert fee_regime.historical_sports_rate(T0, "bun") == pytest.approx(0.05)


def test_identity_holds_on_three_event_example():
    events, pictures, responses = _three_events()
    # noise rows that must be excluded: a maker bid, a take_exit and an unacted take_hold
    responses += [
        _response("ev-a", 60, action="maker_bid", fill_price=0.41, fee=0.0, realised_edge=0.1),
        _response("ev-b", 60, action="take_exit", fill_price=0.20, fee=0.0, realised_edge=0.2),
        _response("ev-c", 300, acted=False, fill_price=None, fee=None, realised_edge=None),
    ]
    ev, pic, rsp = _frames(events, pictures, responses)

    out = A.ledger_rows(ev, pic, rsp)

    C.check_schema(out, C.ATTRIB_LEDGER_SCHEMA)
    assert out["event_id"].to_list() == ["ev-a", "ev-b", "ev-c"]
    assert out["delay_s"].to_list() == [60, 60, 300]
    rows = {r["event_id"]: r for r in out.iter_rows(named=True)}

    expected = {
        "ev-a": dict(own_edge=0.588, absorbed=0.02, clock_news=0.04, spread_impact=-0.02, fee=0.00032),
        "ev-b": dict(own_edge=-0.259375, absorbed=0.0, clock_news=-0.03, spread_impact=0.02, fee=-0.000255),
        "ev-c": dict(own_edge=0.2895, absorbed=0.0, clock_news=0.02, spread_impact=0.01, fee=-0.000645),
    }
    realised = {"ev-a": 0.54768, "ev-b": -0.24912, "ev-c": 0.260145}
    for event_id, want in expected.items():
        for col, value in want.items():
            assert rows[event_id][col] == pytest.approx(value, abs=1e-12), (event_id, col)
        assert rows[event_id]["realised_edge"] == pytest.approx(realised[event_id], abs=1e-12), event_id

    for row in out.iter_rows(named=True):
        gap = (row["own_edge"] - row["absorbed"] - row["clock_news"] - row["spread_impact"]
               - row["fee"] - row["realised_edge"])
        assert abs(gap) <= 1e-9, row["event_id"]

    # metadata comes from events / picture, with the right row's values
    assert rows["ev-b"]["phase"] == "in_play"
    assert rows["ev-b"]["price_band"] == "0.2-0.3"
    assert rows["ev-b"]["moment_type"] == "crowd"
    assert rows["ev-c"]["moment_type"] == "quiet"
    assert rows["ev-a"]["wallet"] == "w1" and rows["ev-a"]["p_skilled"] == pytest.approx(0.8)


def test_corrupted_realised_edge_raises_naming_event():
    events, pictures, responses = _three_events()
    responses[0] = _response("ev-a", 60, fill_price=0.44, fee=0.01232,
                             realised_edge=(1 - 0.44 - 0.01232) + 0.001)
    ev, pic, rsp = _frames(events, pictures, responses)
    with pytest.raises(AssertionError, match="ev-a"):
        A.ledger_rows(ev, pic, rsp)


def test_corrupted_picture_component_raises_naming_event():
    # residual off by 1e-3 breaks absorbed, so the identity fails for ev-b only
    events, pictures, responses = _three_events()
    pictures[1] = _picture("ev-b", 60, price_before=0.27, price_at=0.22, clock_drift=-0.02, news_jump=-0.01,
                           footprint=-0.01, residual=-0.01 + 0.001, moment_type="crowd")
    ev, pic, rsp = _frames(events, pictures, responses)
    with pytest.raises(AssertionError, match="ev-b"):
        A.ledger_rows(ev, pic, rsp)


def test_null_components_are_dropped_not_zero_filled():
    events, pictures, responses = _three_events()
    # ev-d: footprint null at 60 s (the identity cannot be checked, so the row is dropped)
    events.append(_event("ev-d", wallet="w3", entry_price=0.50, y=1.0))
    pictures.append(_picture("ev-d", 60, price_before=0.50, price_at=0.52, clock_drift=0.0, news_jump=0.02,
                             footprint=None, residual=0.0, moment_type="news"))
    responses.append(_response("ev-d", 60, fill_price=0.51, fee=0.01, realised_edge=0.47))
    # ev-e: take_hold with no picture row at 900 s
    events.append(_event("ev-e", wallet="w4", entry_price=0.30, y=0.0))
    responses.append(_response("ev-e", 900, fill_price=0.31, fee=0.01, realised_edge=-0.32))
    # ev-f: unknown t0_s, so the fee rate and own fee are null
    events.append(_event("ev-f", wallet="w5", entry_price=0.30, y=0.0, t0_s=None))
    pictures.append(_picture("ev-f", 60, price_before=0.30, price_at=0.30, clock_drift=0.0, news_jump=0.0,
                             footprint=0.0, residual=0.0))
    responses.append(_response("ev-f", 60, fill_price=0.31, fee=0.01, realised_edge=-0.32))

    ev, pic, rsp = _frames(events, pictures, responses)
    out = A.ledger_rows(ev, pic, rsp)

    assert out["event_id"].to_list() == ["ev-a", "ev-b", "ev-c"]
    assert out.height == 3
    assert out["own_edge"].null_count() == 0 and out["fee"].null_count() == 0


def test_schema_is_exact_and_output_is_deterministic():
    events, pictures, responses = _three_events()
    ev, pic, rsp = _frames(events, pictures, responses)
    first = A.ledger_rows(ev, pic, rsp)
    second = A.ledger_rows(ev, pic, rsp)

    assert list(first.columns) == list(C.ATTRIB_LEDGER_SCHEMA)
    C.check_schema(first, C.ATTRIB_LEDGER_SCHEMA)
    assert first.equals(second)


def test_empty_selection_returns_empty_frame_with_schema():
    ev = C.empty_frame(C.SKILL_EVENT_SCHEMA)
    pic = C.empty_frame(C.PICTURE_SCHEMA)
    rsp = C.empty_frame(C.RESPONSE_SCHEMA)
    out = A.ledger_rows(ev, pic, rsp)
    C.check_schema(out, C.ATTRIB_LEDGER_SCHEMA)
    assert out.height == 0


def test_kickoff_row_with_coinciding_delay_is_ignored():
    """A kickoff picture row whose delay_s equals a response delay must not break the m:1 join."""

    events, pictures, responses = _three_events()
    base = _frames(events, pictures, responses)
    expected = A.ledger_rows(*base)
    clash = dict(pictures[0])
    clash["delay_label"] = C.PICTURE_KICKOFF_LABEL  # same event_id and delay_s as a numeric row
    out = A.ledger_rows(*_frames(events, pictures + [clash], responses))
    assert out.equals(expected)
