# Process 6: AS-IS vs TO-BE Benchmark Comparison Report

- **Dataset**: `processes/p6/data/dsb_p6.db` (Period `2026-11`)
- **AS-IS Run**: `as-is_20261208_120850` (XES: `/XES/as-is_as-is_20261208_120850_process_log.xes`)
- **TO-BE Run**: `to-be_20261208_120907` (XES: `/XES/to-be_to-be_20261208_120907_process_log.xes`)

## Corridor Punctuality Comparison (Both Using Real DSB `>= 3.0 min` Rule)

| Official Corridor (*Målestrækning*) | AS-IS Punctuality | AS-IS Outcome | TO-BE Punctuality | TO-BE Outcome |
| --- | ---: | --- | ---: | --- |
| Hellerup – Hillerød | 96.25% | TARGET_MET | 96.25% | TARGET_MET |
| Valby – Høje Taastrup | 91.96% | COMPENSATION_TRIGGERED | 91.96% | COMPENSATION_TRIGGERED |
| Svanemøllen – Farum | 86.7% | COMPENSATION_TRIGGERED | 86.7% | COMPENSATION_TRIGGERED |

## Process KPI Comparison (Devil's Quadrangle)

| Metric | AS-IS | TO-BE | Notes |
| --- | ---: | ---: | --- |
| Batch completion latency (s) | 12.11 | 11.38 | Apples-to-apples (TO-BE decoupled from manual tasks) |
| Corridors triggering compensation | 2 | 2 | Same real DSB >= 3.0 min rule in both |
| Commuters evaluated | 100 | 100 | Exact same dataset & triggered corridors |
| Eligible commuters | 72 | 78 | TO-BE adds transfer commuters on covered corridors |
| Transfer commuters covered (multi-corridor) | 0 | 6 | Fixes DSB 'kun én målestrækning' lock-in |
| Failed banking API calls (NEMKONTO_ERR) | 6 | 0 | Eliminated via pre-payout NemKonto knock-out |
| Blocking Back-Office tasks in batch | 6 | 0 | TO-BE handles all 6 exceptions asynchronously |
| Mid-month proactive risk alerts | 0 | 2 | New CEP early-warning outreach before payday |
| At-risk commuters warned mid-month | 0 | 10 | Missing NemKonto / unregistered outreach |
| Decisions with explicit reason (%) | 0.0 | 100.0 | 100% transparency vs DSB silent AS-IS |
| Rule sanity: false payouts (<30d/month/route) | 0 | 0 | Both models faithfully enforce DSB core rules |
| Total compensation paid (DKK) | 2110.42 | 2258.75 | TO-BE includes recovered transfer commuters + async retries |

## TO-BE Ineligibility Reason Breakdown

- `EXCLUDED_CARD_PENDLER20`: **2** commuters
- `INVALID_CARD_TYPE`: **2** commuters
- `NOT_PRE_REGISTERED`: **4** commuters
- `PERIOD_MISMATCH`: **4** commuters
- `ROUTE_MISMATCH`: **4** commuters
- `UNDER_30_DAYS_VALIDITY`: **6** commuters
