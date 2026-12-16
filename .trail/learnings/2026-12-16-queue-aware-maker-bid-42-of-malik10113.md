---
title: "queue-aware maker bid: 42% of skilled entries are marketable"
author: Malik10113
date: 2026-12-16
branch: master
cost: { minutes: 1, tokens: 2560 }
id: l-29418f85
scope: repo
status: active
src: agent
touches:
  - "backend/data/copy_trade/edge/response.py#simulate_actions"
  - "backend/data/copy_trade/edge/book.py#bid_queue_asof"
---

Back-of-queue maker rule (owner 2026-12-16): a bid at the trader's entry price is at or above the best ask in the as-of snapshot for 1,743 of 4,118 skilled events, so it would be a taker order, not a resting bid; these and no-book rows are excluded and counted, never fallen back to the touch rule. On live rows fill rate 0.42 and fill-weighted realised -0.019/share versus +0.028 under the v2 touch rule: the touch rule's maker edge came from fills a queue would not give. bid_queue_asof keeps book_ts_ms on stale rows as diagnostics, so classify no_book by a null queue_ahead_shares, not by book_ts_ms.
