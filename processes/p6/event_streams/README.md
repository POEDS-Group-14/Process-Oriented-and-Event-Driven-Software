# Process 6 Event Streams & Test Data

This folder contains the raw train telemetry generator and end-to-end runner for **Process 6 — DSB S-Train Commuter Guarantee**.

## Scripts

- `generate_p6_data.py`: Generates 200 raw S-Train arrival events (`train_telemetry.jsonl`) and `evaluation_triggers.jsonl` in `p6_data/`, and seeds the Commuter CRM store at `BPMN/data/commuters_crm.json`.
- `run_p6_e2e.py`: Calls `generate_p6_data.py`, streams raw train telemetry to Siddhi (`http://localhost:7073/train-telemetry`), triggers monthly evaluation (`http://localhost:7073/trigger-evaluation`), and completes `Task_HandlePaymentFailure` via `http://localhost:5001/p6/user_tasks`.

## Usage

From the repository root, with the Docker stack running:

```bash
# Generate telemetry and seed CRM only
python3 ./BPMN/event_streams/generate_p6_data.py --period 2027-04 --days 10

# Run full end-to-end test across all 4 paths
python3 ./BPMN/event_streams/run_p6_e2e.py --period 2027-04
```
