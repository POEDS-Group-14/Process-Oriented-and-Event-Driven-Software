# Process 3 - Fine (kontrolafgift) dispute

Owner: **Petru-Razvan Ilisei**. DCR graph, executed on dcrgraphs.net through a small Flask app, with Siddhi as the CEP. This is the group's knowledge-intensive process.

The passenger disputes a fine: complaint to Movia, Movia's decision (accept, reject or reduce), appeal to Ankenævnet, case handling, the board's decision and Movia's response. P2 pauses and resumes collection around it.

AI use: models, scripts and documents were made with help from Claude (see the group's AI-use declaration).

| Folder | Contents |
|---|---|
| `models/as-is/`, `models/to-be/` | the DCR models for Process DoCtoR and for dcrgraphs.net (`*_Petru_Razvan_Ilisei.xml`), plus a walkthrough (PDF) |
| `compliance/rules-as-is/` | compliance rules R1-R8 as DCR graphs |
| `compliance/rules-to-be/` | R1-R9 (R9: the board decides, or the parties are told, within 90 days) |
| `logs/` | synthetic event logs for conformance checking |
| `service/` | the Flask app (`p3_app.py`), a demo event sender and the test-case runner |
| `cep/P3_Siddhi.siddhi` | the Siddhi app |
| `demo/` | Postman collection |
| `docs/` | P3 in brief, and the Siddhi and Flask guide (PDF) |

## Logs

- `P3_TOBE_mock_log_SYNTHETIC.xes`: 36 made-up TO-BE cases. D01-D08 and D10 each break one rule (R1-R9), D09 breaks only the full model.
- `P3_mock_log_v2_SYNTHETIC.xes`: the same for the AS-IS (34 cases, R1-R8).

Process DoCtoR's log generator does not support guards, time constraints or data, so the logs were made by script. Each rule flags exactly its planted case.

## Run it

1. Siddhi (optional, for the CEP loop): `docker run -d --name siddhi -p 9390:9390 -p 8280:8280 siddhiio/siddhi-tooling:latest`, open `http://localhost:9390/editor`, paste `cep/P3_Siddhi.siddhi` and press Run.
2. The app, in `service/`:
   ```
   pip install -r requirements.txt
   $env:CEP_URL="http://localhost:8280/p3"     # PowerShell; only when Siddhi runs
   python p3_app.py --graph <graph id> --model ../models/to-be/P3_TOBE_dcrgraphs_Petru_Razvan_Ilisei.xml
   ```
   It asks for the dcrgraphs.net login (the account must be in the DTU community); nothing is stored. Without dcrgraphs.net: `--local` instead of `--graph <graph id>`.
3. Send events to `http://localhost:8280/p3` (Postman: `demo/`), or straight to the app with `python p3_send_events.py F100`, and click the decisions on `http://localhost:5000`.

## Interface (for P2 and the CEP)

- **In:** `POST http://localhost:8280/p3` with `{"event": {"fineId": ..., "eventType": ..., <data>}}`. Event types: `FineIssued`, `ComplaintReceived` (`onBehalfOfAdult`), `IdentityMisuseReported`, `ReminderSent`, `TransferredToGaeldsstyrelsen`, `AppealSubmitted` (`amount`), `FeePaid` (`amountDkk`).
- **Out to P2** (Siddhi stream `ToP2`, logged, since P2 is modelled but not executed): fine cancelled, new deadline (with the new amount), appeal case created (pause collection).
- **Shared key:** the fine number.
