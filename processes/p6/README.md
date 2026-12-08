# Process 6 — DSB S-Train Commuter Guarantee (*Pendler Rejsetidsgaranti*)

Process-oriented, event-driven implementation of **DSB S-Train Commuter Guarantee** with an executable **AS-IS** baseline and an improved **TO-BE** redesign running side-by-side on **Camunda 8 (Zeebe + Operate)**, **WSO2 Siddhi CEP**, **SQLite (`dsb_p6.db`)**, and **IEEE XES** logging for Process DoCtoR conformance checking.

---

## Folder Structure

| Path | Description |
| --- | --- |
| `models/as-is/` | Faithful DSB AS-IS executable Camunda 8 BPMN (`as-is.bpmn`), DMNs (`as-is-eligibility.dmn`, `as-is-compensation.dmn` — real DSB rules with single-corridor lock-in & silent rejections), analytical collaboration (`as-is-analytical.bpmn`), and Process DoCtoR variant (`as-is.processdoctor.bpmn`). |
| `models/to-be/` | Improved TO-BE executable BPMNs (`to-be.bpmn`, decoupled `to-be-exception.bpmn`), DMNs (`to-be-target.dmn`, `to-be-eligibility.dmn`, `to-be-compensation.dmn`), Process DoCtoR variant (`to-be.processdoctor.bpmn`), and DCR compliance rules (`to-be.rules.dcr.xml`). |
| `siddhi/CommuterGuaranteeApp.siddhi` | Dual-mode CEP engine (both using real DSB `>= 3.0 min`): `/as-is/*` (reactive payday-only) vs `/to-be/*` (+ mid-month `CEP_Alert_EarlyThresholdRisk` proactive outreach). |
| `data/generate_dataset.py` | Standalone one-time generator that populates `data/dsb_p6.db` (SQLite) + CSV snapshots (`data/exports/`) with 30 days of realistic S-Train timetables across 3 official DSB *målestrækninger* (`8,730` arrivals, `150` commuters). |
| `event_streams/run_benchmark.py` | Replays the stored SQLite dataset against `--mode as-is`, `--mode to-be`, or `--mode compare` (supports `--routes` to run a single corridor fast) and writes `data/exports/comparison_report.md` & `.csv`. |
| `deployer/app.py` | Auto-deploys both AS-IS and TO-BE models to Zeebe, runs all workers backed by `data/dsb_p6.db`, and exposes REST endpoints on port `5001`. |
| `logging_service/app.py` | Writes separate per-run JSON and IEEE XES 2.0 logs (`as-is_*.xes`, `to-be_*.xes`) on port `5010`. |
| `docs/research-and-redesign.md` | Research findings from Danish sources (`dsb.dk`, `vorestog.dk`, `naevn.dk`, Reddit, Trustpilot) and TO-BE redesign heuristics. |

---

## Quick Start

### 1. Start the Docker Stack
```bash
cd processes/p6
docker compose up -d --build
```
Wait ~30–45 seconds on first boot, then verify deployment:
```bash
docker compose ps
docker compose logs --tail 30 communication
```

### 2. Generate (or Refresh) the Persistent SQLite Dataset
Already pre-generated at `processes/p6/data/dsb_p6.db`. To regenerate from scratch:
```bash
python3 processes/p6/data/generate_dataset.py --period 2026-11 --days 30 --commuters-per-corridor 50
```

### 3. Run AS-IS vs TO-BE Benchmark Comparison
From the repository root:
```bash
# Full 3-corridor comparison (8,730 arrivals, 150 commuters)
python3 processes/p6/event_streams/run_benchmark.py --mode compare

# Fast 1-corridor run (e.g., Svanemøllen – Farum only)
python3 processes/p6/event_streams/run_benchmark.py --mode compare --routes "Svanemøllen – Farum"
```

### 4. Inspect Results
- **Comparison Report**: `processes/p6/data/exports/comparison_report.md` and `comparison_report.csv`
- **Camunda Operate UI**: `http://localhost:8081` (enable **Finished Instances → Completed** to compare `AS-IS: DSB S-Train Commuter Guarantee`, `TO-BE: DSB S-Train Commuter Guarantee`, and `TO-BE: Handle Payment Exception`)
- **XES Logs for Process DoCtoR**: `processes/p6/logging_service/XES/as-is_*.xes` and `to-be_*.xes`
- **DCR Compliance Graph**: `processes/p6/models/to-be/to-be.rules.dcr.xml`
