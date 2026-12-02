---
title: Fixture transaction hashes must be 66-char hex
author: Malik10113
date: 2026-12-02
branch: pll/1202-1020/S2FIX
id: l-acfc2cdd
scope: repo
status: active
src: agent
touches:
  - tests/data/conftest.py
  - tests/data/test_factors_tape.py
  - "backend/data/factors/tape.py#_fingerprint_expr"
  - "backend/data/factors/tape.py#normalise_event_frame"
---

A fixture transaction_hash like "tx1" is not just cosmetic: tape._fingerprint_expr
casts the top 16 hex digits with strict=False, so a placeholder parses to null and
every fingerprint-sorted comparison ties on nulls. The cache/frame parity tests
passed for weeks without exercising the sort key S2 changed. Build fixture hashes as
"0x" + 64 lowercase hex (tests.data.conftest.tx_hash hashes a stable seed), and
assert null_count()==0 wherever a test claims to cover ordering.

Also: tape.normalise_event_frame used to cast every present logical column to
_empty_event_schema, which inflated a Categorical-encoded prepared frame's wallet,
condition_id, match_key, league and leg to Utf8 (measured 5.6 MB -> 15.0 MB on a
200k-row frame; 8.0 MB after the fix, the extra being the derived timestamp_utc).
The only dtype the cache actually narrows is log_index (Int32), so the cast list is
_CACHE_WIDENINGS and nothing else.
