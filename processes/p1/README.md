# Process 1 - Travel guarantee claim (Movia)

Owner and author of every model in this folder: **Liam Palmqvist**.
AS-IS and TO-BE in BPMN and DMN, executed on Camunda 7, with Siddhi as the CEP in both directions.

| Folder | Contents |
|---|---|
| `models/travel-guarantee/` | AS-IS: the claim process, its DRD and four decision tables |
| `models/to-be/` | TO-BE: Assess disruption, Decide claim and Handle appeal, their decision tables, processdoctor variants and DCR compliance rules (`*.rules.dcr.xml`) |
| `service/` | bridge, external-task workers, simulator and results pages (Python) |
| `cep/Rejsegaranti.siddhi` | Siddhi app: delays and weather in, payout alerts from the outcomes |
| `recorder/` | records Movia's and DSB S-tog's real-time data and the weather |
| `deploy/` | setup of the always-on server |
| `tools/` | generators for the models and their pictures |

## Run it locally

Requirements: [uv](https://docs.astral.sh/uv/) and Camunda 7 Run on port 8085:

- **Zip (used on Windows):** download Camunda 7 Run 7.18 from https://camunda.org/release/camunda-bpm/run/7.18/ (needs Java 17) and unzip it, for example to `C:\camunda-run`. In `configuration/default.yml`, set `server: port: 8085` and, under `camunda.bpm.run`, `example: enabled: false` (otherwise Camunda adds its invoice demo). Start it with `start.bat` (`start.sh` on Linux/macOS) and wait until it has started.
- **Docker:** `docker compose up -d`. If the image cannot be pulled ("pull access denied"), use the zip.

```bash
cd service
uv run rejsegaranti deploy          # the AS-IS tables and the TO-BE models
uv run rejsegaranti run             # bridge on :8090 and the workers; keep it running

# in a second terminal
cd service
uv run rejsegaranti simulate --post # simulated delays, notices, weather and claims
uv run rejsegaranti export          # event logs (XES) to ../out/
```

- On Windows, add `--with tzdata` to every `uv run`, or the dates are computed without the Copenhagen time zone.
- Results: `localhost:8090/` (AS-IS) and `localhost:8090/to-be` (TO-BE). Cockpit: `localhost:8085/camunda/app/cockpit/default/` (demo/demo). Finished instances are not listed in Cockpit; the results pages show them.
- Appeal: `POST localhost:8090/appeals` with `{"claimId": "C0001", "reason": "..."}`. A case worker decides it in Tasklist (group `caseworker`).
- After a model change, `uv run rejsegaranti replay` decides the stored delays and claims again. It backs up `out/registry.json` first.
- Run only one bridge (`rejsegaranti run`) at a time; a second one overwrites `out/registry.json`. On Windows, find an old one with `netstat -ano | findstr :8090` and stop it with `taskkill /PID <pid> /F`.
- Fresh start: stop the bridge, delete `out/registry.json` and reset Camunda (`docker compose down`, or with the zip: stop Camunda and delete its `camunda-h2-default` folder). Otherwise known delays are skipped and repeated claims get HTTP 409.
- Optional settings: `CAMUNDA_PORT` (8085), `CAMUNDA_URL`, `CEP_URL` (the Siddhi app, `http://localhost:8006/outcomes`), `BRIDGE_PORT` (8090), `DATA_DIR` (`out/`).
- Siddhi locally: Siddhi runner 5.1.2 needs Java 8 to 11. Copy `cep/Rejsegaranti.siddhi` into the runner's `deployment/siddhi-files/`, start it with `JAVA_OPTS=-Duser.timezone=Europe/Copenhagen <runner>/bin/runner.sh`, then run the bridge with `CEP_URL=http://localhost:8006/outcomes` and the recorder with `CEP_URL=http://localhost:8006`.
- macOS with the repo in an iCloud-synced folder: keep the environment outside it with `cd service && rm -rf .venv && UV_PROJECT_ENVIRONMENT=venv.nosync uv sync && ln -s venv.nosync .venv`.

## Data

Locally, delays and claims are simulated on a built-in test line. The server (`deploy/README.md`) starts cases from real delays on the 79 Movia bus and DSB S-tog lines serving Copenhagen; the claims are always simulated, because no public claims data exists. Public results page: https://pinklady.tail3b2c97.ts.net (Cockpit at `/camunda`, read-only `guest` login).

## Tests

```bash
cd service && uv run python -m unittest -v
```

They cover the rules the tables read, the workers of all three processes, the bridge over HTTP, the results pages, and that the models, tables and code use the same names. On Windows one test about Unix file permissions always fails.

## Regenerating the models

- `uv run --project service python tools/build_to_be_bpmn.py`: the TO-BE BPMN files. The activity names come from `service/rejsegaranti/activities.py`. A model edited in Camunda Modeler must not be regenerated afterwards.
- `python3 tools/build_to_be_dmn.py`: the TO-BE decision tables.
- `uv run --project service python tools/build_to_be_dcr.py`: the DCR compliance rules, plus `*.rules.editor.xml` for processdoctor's editor. `--check out` replays the exported logs against them.
- Pictures and PDFs: `cd tools/render && npm install && node render.mjs ../../models/to-be/*.bpmn ../../models/to-be/*.dmn`, and `node render_dcr.mjs ../../models/to-be/*.rules.editor.xml` for the DCR rules.
- After a change: `uv run rejsegaranti deploy`, then `uv run rejsegaranti replay`.

## Known gaps

- The stations of the local test line are approximate (about 100 m); the Copenhagen lines come from Rejseplanen's GTFS feed (`data/stations.csv`).
- The conformance check in processdoctor's Conformance view: upload each `models/to-be/*.rules.dcr.xml` with the matching exported log.
