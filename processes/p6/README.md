# Process 6 — DSB S-Train Commuter Guarantee (Rejsetidsgaranti)

This project implements **Process 6: DSB S-Train Commuter Guarantee** as a process-oriented, event-driven system using **BPMN 2.0**, **DMN decision tables**, **Complex Event Processing (CEP)**, and **Python microservices** orchestrated in Docker.

---

## What Does This Process Do? (Beginner Overview)

Under DSB's S-Train Commuter Guarantee, commuters who hold a qualifying monthly pass and pre-register are entitled to compensation if their train line's monthly punctuality drops below **92.4%**.

How DSB's punctuality and compensation rules work in this implementation:

1. **Raw Train Telemetry & Delay Classification (Siddhi CEP)**:
   - Individual S-Train arrival events (`scheduled_arrival`, `actual_arrival`, `delay_minutes`, `cancelled`) stream into **Siddhi CEP**.
   - Following DSB's S-Train definition, Siddhi marks a train as **on time** if `delay_minutes <= 3.0` and `cancelled == false`, and **unpunctual** if `delay_minutes > 3.0` or `cancelled == true`.
   - Siddhi updates the monthly route totals, flags cancelled trains (`CEP_TrainCancelled`), and raises `CEP_Alert_ConsecutiveDelays` whenever 3 trains in a row on a route are unpunctual.
2. **Trigger Monthly Evaluation**: Either on the monthly schedule (15th of the month) or via an on-demand trigger from Siddhi, **Camunda Zeebe** starts `Process_6_CommuterGuarantee`.
3. **Collect & Calculate Punctuality**: The `Data & CEP Interface` lane collects the route telemetry summary and calculates:
   $$\text{punctuality (\%)} = \frac{\text{onTimeArrivals}}{\text{scheduledArrivals}} \times 100$$
4. **Check Punctuality Target (`92.4%`)**:
   - **Path 1 — Target Met ($\ge 92.4\%$)**: `Archive monthly punctuality report` writes a `PUNCTUALITY_TARGET_MET` compliance entry (`0 DKK` owed) to the Audit Ledger. Commuter PII is never loaded (**data minimization**).
   - **Target Missed ($< 92.4\%$)**: `Retrieve registered commuters` fetches commuters for that route from the **Commuter CRM** (`BPMN/data/commuters_crm.json`) and evaluates each commuter in parallel:
     - **Path 2 — Ineligible Commuter**: `Decision_CheckEligibility` checks pre-registration, qualifying pass (`Pendlerkort`, `Ungdomskort`, or `Erhvervskort`), and `validDaysInPeriod >= 1`. Ineligible commuters skip payout and receive an ineligibility notification.
     - **Path 3 — Eligible + Automatic Payout Succeeds**: `Decision_CalculateCompensationAmount` calculates the DSB shortfall refund:
       $$\text{compensation} = \text{cardPriceDkk} \times \frac{\min(\text{validDaysInPeriod}, 30)}{30} \times \frac{\text{targetPunctuality} - \text{punctuality}}{100}$$
       (capped at 50% for extreme outages). `Pay to NemKonto` records `PAYOUT_SUCCESS` in the Audit Ledger and notifies the commuter.
     - **Path 4 — Eligible + Payout Fails (Manual Handling)**: If NemKonto payout fails (`hasNemKonto == false`), `Task_HandlePaymentFailure` pauses in the **Back-Office** lane for resolution via REST API, logs `MANUAL_PAYMENT_RESOLUTION`, and then notifies the commuter.
5. **Batch CEP Summary & XES Logging**: After the multi-instance subprocess finishes, `Log outcome & emit CEP batch summary` writes `MONTHLY_BATCH_SUMMARY` to the Audit Ledger and emits `MonthlyBatchEvaluated` back to Siddhi (**PAIS $\rightarrow$ CEP**). Every CEP alert and workflow event is exported as JSON and IEEE **XES** logs.

---

## System Components

| Service / Component | Technology | Plain-English Role | Port |
| --- | --- | --- | --- |
| **Workflow Engine** (`zeebe`) | Camunda Zeebe `8.8.0` | Runs the 3-lane BPMN collaboration and evaluates DMN decision tables step by step. | `26501` (gRPC), `9601` |
| **Process Monitor** (`operate`) | Camunda Operate `8.8.0` | Web UI to inspect process diagrams, variables, multi-instance history, and DMN decisions. | `8081` (`http://localhost:8081`) |
| **Search / Storage** (`elasticsearch`) | Elasticsearch `8.18.0` | Stores Zeebe execution history for Operate. | `9200` |
| **Event Processor** (`siddhi`) | WSO2 Siddhi Runner | **CEP layer**: classifies raw S-Train delays (`> 3.0 min` or cancelled), triggers Zeebe (**CEP $\rightarrow$ PAIS**), and analyzes workflow outcomes (**PAIS $\rightarrow$ CEP**). | `7073` |
| **Integration & Workers** (`communication`) | Python (Flask + `pyzeebe`) | Deploys `.bpmn` / `.dmn` models, runs all 6 Zeebe workers (`collect-daily-reports`, `archive-punctuality`, `retrieve-commuters`, `pay-nemkonto`, `notify-commuter`, `emit-cep-events`), reads/writes `BPMN/data/`, and serves REST endpoints. | `5001` |
| **Audit & XES Logger** (`logging-service`) | Python (Flask + Waitress) | Writes every CEP and workflow event to JSON and `.xes` files. | `5010` |

---

## Prerequisites

- **Docker Engine** and **Docker Compose** (`docker info` and `docker compose version` succeed)
- **Python 3** (standard library only on host; no extra `pip` install needed)

---

## How to Run Process 6 Step by Step

### 1. Start the System

```bash
cd BPMN
docker compose up -d --build
```

Wait ~30–45 seconds on first startup for Elasticsearch, Zeebe, and Operate to initialize, then verify deployment:

```bash
docker compose ps
docker compose logs communication
```

Look for `[Camunda] Resources deployed (Process_6_Commuter_Guarantee_SESE_Camunda8.bpmn, Decision_CalculateCompensationAmount.dmn, Decision_CheckEligibility.dmn)`.

### 2. Generate Synthetic Train Telemetry & CRM Data

`BPMN/event_streams/generate_p6_data.py` builds deterministic raw train arrivals and commuter CRM records covering all 4 paths:

```bash
python3 ./BPMN/event_streams/generate_p6_data.py --period 2027-04 --days 10
```

This creates:
- **`BPMN/event_streams/p6_data/train_telemetry.jsonl`**: 200 raw S-Train arrival events (100 for `S-Line-A` with `95.0%` on time $\le 3.0$ min, and 100 for `S-Line-B` with `86.0%` on time including 3 consecutive late trains and 3 cancellations).
- **`BPMN/data/commuters_crm.json`**: Commuter CRM records (`COMM-A-001` plus 4 commuters on `S-Line-B` covering ineligible, full 30-day payout, and 15-day pro-rata failed NemKonto).
- **`BPMN/event_streams/p6_data/evaluation_triggers.jsonl`**: Monthly evaluation triggers for both routes.

### 3. Run the End-to-End Test (Covers All 4 Paths)

From the repository root:

```bash
python3 ./BPMN/event_streams/run_p6_e2e.py --period 2027-04
```

What it does automatically:
1. Calls `generate_p6_data.py` to generate telemetry and seed `BPMN/data/commuters_crm.json`.
2. Streams all 200 raw train events to Siddhi (`http://localhost:7073/train-telemetry`).
3. Triggers monthly evaluation for both routes (`http://localhost:7073/trigger-evaluation`).
4. Polls `GET http://localhost:5001/p6/user_tasks?state=CREATED` until `Task_HandlePaymentFailure` appears (`COMM-B-004-NEMKONTO-FAIL`) and completes it via `POST http://localhost:5001/p6/user_tasks/<userTaskKey>/complete`.

> **Tip:** Use a fresh `--period` value (e.g. `2027-05`) on each run so Siddhi starts a clean `RouteMonthlyStatsTable` aggregation bucket.

### 4. Inspect Execution in Camunda Operate

1. Open **`http://localhost:8081`** in your browser (redirects to `http://localhost:8081/operate` directly, no login needed).
2. Click **Processes**, and under **Instances States** on the left check **Finished Instances** $\rightarrow$ **Completed** (Operate defaults to showing only Running instances).
3. Select **`P6 - DSB S-Train Commuter Guarantee (SESE - Camunda 8)`** and click any instance key to inspect the 3-lane collaboration diagram, variables, multi-instance history, and DMN rule evaluations (under **Decisions**).

### 5. (Optional) Handle User Tasks Manually via REST API

```bash
# List pending user tasks
curl -s http://localhost:5001/p6/user_tasks?state=CREATED

# Complete a specific user task by its userTaskKey
curl -X POST http://localhost:5001/p6/user_tasks/<USER_TASK_KEY>/complete \
  -H "Content-Type: application/json" \
  -d '{"paymentSuccess": true, "manualResolutionNote": "Verified NemKonto manually"}'
```

### 6. Stop the System

```bash
cd BPMN
docker compose down
```

---

## Where All the Data Lives

| What | Location | Description |
| --- | --- | --- |
| **BPMN Process Model** | `BPMN/bpmn/Process_6_Commuter_Guarantee_SESE_Camunda8.bpmn` | Executable Camunda 8 collaboration (3 lanes, external pools, data stores, FEEL script, parallel multi-instance subprocess, DMN calls, user task). |
| **DMN Decision Tables** | `BPMN/bpmn/Decision_CheckEligibility.dmn`<br>`BPMN/bpmn/Decision_CalculateCompensationAmount.dmn` | Eligibility table (`isEligible`) and DSB shortfall + pro-rata validity-window calculation (`compensationAmount`). |
| **Siddhi CEP Rules** | `BPMN/siddhi/CommuterGuaranteeApp.siddhi` | Raw train delay classification (`> 3.0 min` or `cancelled`), consecutive-delay detection, monthly route stats table, Zeebe trigger, and PAIS outcome rules. |
| **Python Workers & API** | `BPMN/deployer/app.py` | 6 Zeebe workers (`collect-daily-reports`, `archive-punctuality`, `retrieve-commuters`, `pay-nemkonto`, `notify-commuter`, `emit-cep-events`) + REST endpoints. |
| **Commuter CRM Store** | `BPMN/data/commuters_crm.json` | Persisted commuter registry read by `retrieve-commuters` only when punctuality `< 92.4%`. |
| **Audit / Payout Ledger** | `BPMN/data/audit_ledger.json` | Appended by `archive-punctuality`, `pay-nemkonto`, manual user-task completion, and `emit-cep-events`. |
| **Test Data Generator & Runner** | `BPMN/event_streams/generate_p6_data.py`<br>`BPMN/event_streams/run_p6_e2e.py` | Generates raw train telemetry + CRM seed and executes the full E2E run. |
| **Generated Stream Files** | `BPMN/event_streams/p6_data/train_telemetry.jsonl`<br>`BPMN/event_streams/p6_data/evaluation_triggers.jsonl` | Raw train arrival events and monthly triggers. |
| **JSON & XES Logs (Output)** | `BPMN/logging_service/logs/<timestamp>_events.json`<br>`BPMN/logging_service/XES/<timestamp>_process_log.xes` | Chronological JSON logs and IEEE XES 2.0 event logs ready for `processdoctor.dtu.dk`. |
