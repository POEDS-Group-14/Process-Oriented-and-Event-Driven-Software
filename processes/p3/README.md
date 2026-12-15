# Process 3 - Fine (kontrolafgift) dispute

Owner: **Petru-Razvan Ilisei**. DCR graph, executed on dcrgraphs.net through a small Flask app, with Siddhi as the CEP. This is the group's knowledge-intensive process.

The passenger disputes a fine: complaint to Movia, Movia's decision (accept, reject or reduce), appeal to Ankenævnet, case handling, the board's decision and Movia's response. P2 pauses and resumes collection around it.

AI use: models, scripts and documents were made with AI assistance (see the group's AI-use declaration).

| Folder | Contents |
|---|---|
| `models/as-is/`, `models/to-be/` | the DCR models for Process DoCtoR and for dcrgraphs.net (`*_Petru_Razvan_Ilisei.xml`), with SVG pictures |
| `compliance/rules-as-is/` | compliance rules R1-R8 as DCR graphs |
| `compliance/rules-to-be/` | R1-R9 (R9: the board decides, or the parties are told, within 90 days) |
| `logs/` | the execution log from dcrgraphs.net and the synthetic event logs |
| `compliance/results/` | conformance results from Process DoCtoR: the execution log against R1-R9, and the synthetic logs (`syntetic/`) |
| `service/` | the Flask app (`p3_app.py`), a demo event sender (`p3_send_events.py`), the test-case runner (`p3_run_cases.py`) and a soundness check (`soundness_check.py`) |
| `cep/P3_Siddhi.siddhi` | the Siddhi app |
| `demo/` | Postman collection |

## Logs

- `P3_execution_log.xes` and `.csv`: 22 test cases (E01-E22) run on dcrgraphs.net by `p3_run_cases.py`. Only steps that dcrgraphs.net accepted are logged. The steps run seconds apart, so each event gets an assumed date, which lets the 30-day and 90-day rules be checked.
- `P3_TOBE_mock_log_SYNTHETIC.xes`: 36 made-up TO-BE cases. D01-D08 and D10 each break one rule (R1-R9), D09 breaks only the full model.
- `P3_mock_log_v2_SYNTHETIC.xes`: the same for the AS-IS (34 cases, R1-R8).

Process DoCtoR's log generator does not support guards, time constraints or data, so the logs were made by script. Each rule flags exactly its planted case.

## Run it

Once: import `models/to-be/P3_TOBE_dcrgraphs_Petru_Razvan_Ilisei.xml` into dcrgraphs.net. The account must be in the DTU community (top-right menu COMMUNITY, then DTU - Danish Technical University). The graph id is the number in the address bar.

1. Siddhi (optional, for the CEP loop): `docker run -d --name siddhi -p 9390:9390 -p 8280:8280 siddhiio/siddhi-tooling:latest`, open `http://localhost:9390/editor`, paste `cep/P3_Siddhi.siddhi` and press Run.
2. The app, in `service/` (PowerShell):
   ```
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   $env:CEP_URL="http://localhost:8280/p3"     # PowerShell; only when Siddhi runs
   python p3_app.py --graph <graph id> --model ../models/to-be/P3_TOBE_dcrgraphs_Petru_Razvan_Ilisei.xml
   ```
   It asks for the dcrgraphs.net login (the account must be in the DTU community); nothing is stored. Without dcrgraphs.net: `--local` instead of `--graph <graph id>`.
3. Send events to `http://localhost:8280/p3` (Postman: `demo/`), or straight to the app with `python p3_send_events.py F100` (use a new fine number for each run), and click the decisions on `http://localhost:5000`.
4. Optional, in `service/`: `python p3_run_cases.py --graph <graph id> --model ../models/to-be/P3_TOBE_dcrgraphs_Petru_Razvan_Ilisei.xml` writes the execution log (`--dry-run` instead of `--graph` runs it offline), and `python soundness_check.py ../models/to-be/P3_TOBE_dcrgraphs_Petru_Razvan_Ilisei.xml` checks for dead activities and deadlocks.

## Interface (for P2 and the CEP)

- **In:** `POST http://localhost:8280/p3` with `{"event": {"fineId": ..., "eventType": ..., <data>}}`. Event types: `FineIssued`, `ComplaintReceived` (`onBehalfOfAdult`), `IdentityMisuseReported`, `ReminderSent`, `TransferredToGaeldsstyrelsen`, `AppealSubmitted` (`amount`), `FeePaid` (`amountDkk`).
- **Out to P2** (Siddhi stream `ToP2`, logged, since P2 is modelled but not executed): fine cancelled, new deadline (with the new amount), appeal case created (pause collection).
- **Shared key:** the fine number.
