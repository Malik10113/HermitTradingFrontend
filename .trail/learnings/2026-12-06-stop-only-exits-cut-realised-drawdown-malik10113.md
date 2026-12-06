---
title: stop-only exits cut realised drawdown while smaller stops cost net on the hold anchor
author: Malik10113
date: 2026-12-06
branch: master
cost: { minutes: 90 }
id: l-92730d99
scope: repo
status: active
src: agent
---

Stage 5 layered stop-only policies (5/10/20 % fixed at entry, first_fill_past, no take) on first_sell and hold_to_settlement and reported realised drawdown on common entries. Cohort A at 30 s: first_sell goes from net -4,568 / DD 9,116 to -2,796 / 3,137 at the 5 % stop; every stop lowers DD. At 10 s stops cut DD by 1.85-3.09 k and are roughly net-neutral. On the hold anchor, smaller stops cost net (hold 30 s: -888 -> -4,712 at 5 %) while the 20 % stop roughly preserves net (-984) and cuts DD to 5,119. Peak utilisation rises with stops because earlier exits free slots and equity falls; do not read that as risk reduction. The no-stop arms reproduce Stage 4's all-entry fills (10,597 first_sell, 9,211 hold), which is the cross-check that the reused engine path is unchanged. Descriptive only: no test, no fees, realised equity.
