# Edge feedback: anticipated vs surprise

Historical simulation; diagnostic only; nothing here selects trades or claims profitability.

## Trade set: acted

Rows: 5585; matches: 933; null anticipated flag (excluded): 0

| Group | Rows | Clusters | Mean edge_settle | CI low | CI high |
| --- | --- | --- | --- | --- | --- |
| Anticipated | 0 | 0 | not available | not available | not available |
| Surprise | 5585 | 933 | -0.0036 | -0.0051 | -0.0022 |
| Difference (anticipated - surprise) | 0 | 0 | not available | not available | not available |

## Trade set: copied

Rows: 87404; matches: 0; null anticipated flag (excluded): 87404

| Group | Rows | Clusters | Mean edge_settle | CI low | CI high |
| --- | --- | --- | --- | --- | --- |
| Anticipated | 0 | 0 | not available | not available | not available |
| Surprise | 0 | 0 | not available | not available | not available |
| Difference (anticipated - surprise) | 0 | 0 | not available | not available | not available |

## Trade set: random

Rows: 5546; matches: 933; null anticipated flag (excluded): 0

| Group | Rows | Clusters | Mean edge_settle | CI low | CI high |
| --- | --- | --- | --- | --- | --- |
| Anticipated | 0 | 0 | not available | not available | not available |
| Surprise | 5546 | 933 | -0.0050 | -0.0067 | -0.0034 |
| Difference (anticipated - surprise) | 0 | 0 | not available | not available | not available |

## Ranked candidates

- random:phase:pre_match: effect 0.0213, CI low 0.0031, CI high 0.0408, source decompose:random
- acted:phase:pre_match: effect 0.0192, CI low 0.0004, CI high 0.0394, source decompose:acted
- copied:phase:post_match: effect 0.0169, CI low -0.0055, CI high 0.0409, source decompose:copied
- copied:phase:pre_match: effect 0.0129, CI low -0.0041, CI high 0.0304, source decompose:copied
- copied:league:lal: effect -0.0109, CI low -0.0300, CI high 0.0080, source decompose:copied
- copied:league:fl1: effect 0.0067, CI low -0.0136, CI high 0.0271, source decompose:copied
- random:logit_price: effect -0.0046, CI low -0.0140, CI high 0.0047, source decompose:random
- acted:logit_price: effect -0.0043, CI low -0.0128, CI high 0.0044, source decompose:acted
- copied:logit_price: effect -0.0035, CI low -0.0090, CI high 0.0019, source decompose:copied
- copied:league:epl: effect -0.0029, CI low -0.0211, CI high 0.0152, source decompose:copied
- copied:phase:unknown: effect -0.0028, CI low -0.0750, CI high 0.0759, source decompose:copied
- random:league:lal: effect -0.0023, CI low -0.0066, CI high 0.0020, source decompose:random
- random:league:fl1: effect -0.0022, CI low -0.0075, CI high 0.0028, source decompose:random
- random:league:epl: effect -0.0018, CI low -0.0069, CI high 0.0031, source decompose:random
- acted:league:lal: effect -0.0017, CI low -0.0054, CI high 0.0020, source decompose:acted
- acted:league:fl1: effect -0.0016, CI low -0.0063, CI high 0.0033, source decompose:acted
- acted:league:epl: effect -0.0013, CI low -0.0050, CI high 0.0023, source decompose:acted
