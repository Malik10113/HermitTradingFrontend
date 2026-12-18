---
title: test_domains data discovery tripped SIGPIPE under pipefail
author: Malik10113
date: 2026-12-17
branch: master
cost: { minutes: 1, tokens: 1517 }
id: l-2e8bfe7d
scope: repo
status: active
src: agent
touches:
  - scripts/test_domains.sh
---

scripts/test_domains.sh reported 'BLOCKED: no tests found for domain data' with 149 test files present. find ... | grep -q . under set -o pipefail fails when grep exits early and find gets SIGPIPE, so the more test files a domain has, the more likely the false BLOCKED. Fixed in 335d028 with find \( ... \) -print -quit. Full --all now takes about 48 min (data domain dominates). A 3600 s timeout killed the first gate at 79% with no failures, so give --all at least 2.5 h when executors share the CPU.
