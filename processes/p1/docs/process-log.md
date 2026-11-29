# How process 1 (rejsegaranti) was built

Work log for issues #7-#11. The work was done by Claude (Anthropic's AI assistant, in Cowork) on Liam Palmqvist's instructions, on 31 October 2026. Use it as input for the AI-use declaration in the report (#42, contract section 4.6). Liam reviews and owns the result.

## 1. Brief

Liam's instruction: do the items assigned to him on the project board and put the result in the local `Project` folder.

## 2. Finding the work

- The board is private, and the session's GitHub token was invalid. The board was therefore read through the built-in browser after Liam signed in to GitHub himself.
- Filtering by `assignee:@me` gave seven items:
  - #1 Process 1: Rejsegaranti claim, the parent issue
  - its sub-issues #7 AS-IS, #8 TO-BE, #9 Camunda, #10 DCR and #11 event log
  - #41 final presentation, a group task
- All 45 issues were read for context: processes 2-6, CEP (#37), integration (#38), quality measures (#39) and hand-in (#42/#43). This showed how process 1 connects to the rest:
  - late notices come from process 6
  - delay and weather situations come from the Siddhi CEP
  - outcomes must go back to the CEP
- The GitHub repository was still empty (0 commits), so there was no existing code or structure to follow.
- #41 was left out because it is a group task.

## 3. Checking the rules

The rejsegaranti terms were read on dinletbane.dk. The rule texts are hidden in collapsed FAQ sections, which were opened in the browser, after declining the non-essential cookies. Confirmed rules:

- the delay must be 30 minutes or more
- the payout is capped at 300 kr
- the trip must start and end within 250 m of a station
- the receipt must show start, end, distance, time, minutes and amount
- the transport provider must be a CVR-registered company
- exclusions: planned changes announced at the latest the day before, and force majeure

Background for the force-majeure thresholds:

- DMI warning levels and the cloudburst definition (15 mm in 30 minutes), from a news explainer
- the 29 Line L stations, from Wikipedia

## 4. Constraints found along the way

| Constraint | Effect on the design |
|---|---|
| Rejseplanen API 2.0 is available on request only (raised by Liam) | No real delay data. Delays are simulated, and the code reads a delay CSV so recorded data can replace the simulation later |
| Maven Central and Docker Hub were blocked from both the cloud workspace and Liam's machine | No Java/Spring project could be built. A Camunda 7 Run container with Python external-task workers was chosen instead, using only the standard library |
| No live Camunda engine available | Everything was checked without an engine (section 7). A live run is still to do |
| An OpenStreetMap query for station coordinates was stopped by Liam | Coordinates were entered by hand, marked approximate (±100 m) and flagged for checking |

The plan, including these trade-offs, was presented to Liam and approved before building started.

## 5. Design decisions

- **Two TO-BE processes instead of one.** #9 asks that instances start from the CEP's delay situation, but claims belong to individual passengers.
  - A single process with an event subprocess per claim would make claims overwrite each other's variables.
  - The solution: a *delay case* process, started by the CEP, decides once per delay whether the guarantee applies. A *claim* process, one instance per passenger, reuses that decision.
- **Milestone events** (*Receipt verified*, *Force majeure* and others) make each decision visible in the event log, so the DCR rules can be checked against it.
- **Shared activity names.** The names are defined once (`activities.py`) and used by the BPMN, the event log and the DCR graph. Tests check that they agree.
- **Force majeure.** A DMI warning of level 2 or higher counts first. OpenWeatherMap thresholds are used only when there is no DMI warning; they are group proposals to be justified in the report.
- **Notice rule.** The notice's first-seen date must be before the date the change takes effect. This matches the example in issue #6.
- **Intake validation.** An incomplete receipt is refused at the claim form. This replaces the AS-IS "ask for missing details" loop (contact-reduction heuristic).
- **Every TO-BE change** is linked to a redesign heuristic and a proposed quality measure (`docs/to-be-redesign.md`), because #39 is still open.

## 6. Building

1. **Python service** (`service/rejsegaranti/`):
   - business rules
   - Camunda REST client
   - HTTP bridge for CEP situations and claims
   - external-task workers
   - outbound CEP events
   - simulator
   - XES export
   - DCR generator and checker
2. **BPMN models**, generated from code (`tools/build_bpmn.py`) with full diagram layout.
   - They were rendered with bpmn-js and inspected visually.
   - The layout was revised three times to fix overlapping labels and crossing lines.
3. **DCR graph**, generated in dcrgraphs.net XML, plus a Graphviz drawing.
4. **Docs**: AS-IS, TO-BE rationale, DCR rules, conformance, CEP interface and README.

## 7. Verification

- **BPMN:** both files parsed with bpmn-moddle and the Camunda moddle (0 warnings) and imported into bpmn-js (0 warnings).
- **Unit tests:** 19 tests, passing on Python 3.13 in the workspace and Python 3.10 on Liam's machine. They cover:
  - each rule, including the issue #6 notice example
  - the worker retry and incident paths
  - the bridge over HTTP
  - consistency between the BPMN and the code
  - that simulated traces only follow paths in the BPMN
  - that the DCR graph accepts a clean log and catches each kind of violation
- **Tests that changed the design:**
  - the first DCR version did not enforce "an eligible claim must be paid" (R8), because a pending event that is excluded does not block the end of a trace. An exclude relation was added.
  - the offline simulation did not reproduce the intake check, so it was aligned with the bridge.
- **Dry run on simulated data:**
  - the clean log fully conforms (110 traces, fitness 1.000)
  - all 7 deliberately injected violations were detected (fitness 0.936)
  - these figures show that the pipeline works. They are not findings about Line L.

## 8. Delivery

- The files were copied into `Project/processes/p1-rejsegaranti/`, and a root `README.md` was added.
- Git was initialised with the group repository as `origin`, and one local commit was made. Its author is Liam Palmqvist <liam.palmqvist@icloud.com>, corrected on Liam's request.
- Nothing was pushed, and no issue statuses were changed.
- The connected folder does not allow deletions, so git's lock files were renamed (`.git/stale*`). They can be deleted by hand.

## 9. Open items

- [ ] Request Rejseplanen API 2.0 access, then rerun with recorded delays
- [x] First live run on Camunda (`docker compose up`, then the steps in the README). See section 10
- [ ] Check the station coordinates against OpenStreetMap or Rejseplanen
- [ ] Upload the DCR XML and the exported XES log to processdoctor.dtu.dk, and write the deviation analysis
- [ ] Agree the quality measures with the group (#39)
- [ ] Confirm the AS-IS assumptions (order of the checks, the missing-details loop) with the TAs or the operator
- [ ] Review and push the commit
- [x] Enough real delay cases to analyse: run on every Copenhagen line, not only 150S. See section 11

## 10. First live run on Camunda

Done by Claude (Anthropic's AI assistant, in Claude Code in Liam's terminal) on Liam's instructions, on 31 October 2026, against Camunda 7 Run 7.24 in Docker. What broke and how it was fixed:

- **Deploy rejected:** the generator wrote `<bpmn:documentation>` directly under `<bpmn:definitions>`, which the BPMN schema does not allow. It now goes inside the collaboration (`tools/bpmn_layout.py`), and both models were regenerated.
- **Payout type:** a capped payout came back as the integer 300, so Camunda stored it as Long while other amounts were Double. The cap is now `300.0`, and a test checks the type.
- **Duplicate receipts raised incidents:** `simulate --post` sent all claims within seconds, so a resubmitted receipt raced the first claim to "Pay out claim", and the payout guard left an incident. In the scenario, a resubmission comes days later. The simulator now waits for the first claim's outcome before resubmitting its receipt, which matches the dry run. The guard itself is unchanged.
- **Demo process in the counts:** Camunda Run deploys an "invoice" demo with running instances, so the instance count could never reach 0. It is switched off in `docker-compose.yml`.
- **Local only:** in an iCloud-synced folder, iCloud hides everything in `.venv`, and Python then skips the editable install. The workaround is in the README.

Result on simulated data: 111 claim traces, 0 violating, 0 incidents. All 110 simulated claims got the same outcome as in the dry run (`docs/conformance.md`).

## 11. Process evolution: from bus 150S to every Copenhagen bus and S-tog line

Decided by Liam on 10 November 2026; implemented by Claude (Anthropic's AI assistant, in Claude Code).

**What changed.** The process now runs on every Movia bus and DSB S-tog line with a stop in Copenhagen (79 lines, 4,764 stop points, 2,808 stations), instead of on bus 150S alone. The rules are unchanged (30 minutes, 300 kr, 250 m, notices, force majeure). Only the set of lines a delay case can start on, and the stations a claim is measured against, grew.

**Why.** In the first 2.6 days on the server (7 November 22:20 to 10 November 13:05 UTC) not one 150S journey ran 30+ minutes late; the worst was 25 minutes. So the bridge received no delay, Camunda started no case, the feed simulated no claim, and there was no event log to analyse. In the same period the recorder saw 42 journeys run 30+ minutes late on 22 of the Copenhagen lines (5 of them on the S-tog). With every Copenhagen line, about 16 delay cases a day would have started, each with its simulated claims. 150S was chosen as a stand-in for Line L because it shares Line L's DTU and Lundtofte stops (section "Why bus 150S" in `deploy/README.md`); a stand-in that never qualifies tells us nothing about the process.

**How.**

- `tools/build_stations.py` writes `data/stations.csv` (with a `line` column) for every Movia and DSB S-tog line with a stop inside a box around Copenhagen and Frederiksberg (55.60-55.76 N, 12.40-12.65 E). All of a line's stops are kept, also those outside the box. It replaces `data/stations-150S.csv`.
- `REJSEGARANTI_LINES` (was `REJSEGARANTI_LINE`) selects the lines: `L` (the default, Line L's hand-entered stations), `*` (every line in `data/stations.csv`, set on the server) or a comma-separated list.
- Station names are only unique within a line, so every lookup now takes the line. A claim is matched to a delay by the nearest station of *that delay's* line, and both 250 m checks measure to stations of the delayed line. A notice applies to the lines it lists; one without lines applies to every line.
- The recorder sends every line's delays (`BRIDGE_LINES=*`). The bridge still decides which qualify, and ignores lines it has no stations for (HTTP 202).
- When several lines are configured, a delay situation must name its line (HTTP 400 otherwise).

**Consequences for the analysis.** Delay cases now mix lines with very different frequencies and stop spacing, so per-line results are not comparable without normalising by journeys. The BPMN, DCR and activity names still say Line L, as before. The claims are still simulated. Delays recorded before the change were not replayed into the bridge, so cases start from the deployment onwards.

**Comparing lines.** Raw case counts favour busy lines (5C runs about 490 journeys a weekday, 142 about 64), so `service/rejsegaranti/perline.py` normalises them: delay cases per 1,000 *scheduled* journeys, where the journeys come from GTFS per line and date (`data/journeys.csv`) and are weighted by the share of each day the bridge was receiving data (the recorder's 10-minute weather posts mark that time). Each rate gets a 95% Poisson interval, and lines are ranked by the interval's lower end, so a quiet line with one unlucky journey does not top the list. Counting starts at 10 November 2026 15:00, when the bridge started on every line (`perline.SINCE`). The table is on the results page and in `uv run rejsegaranti per-line` (writes `out/per-line.csv`). Scheduled journeys are the denominator because the recorder only stores journeys that are 20+ minutes late, not every journey that ran; cancelled journeys therefore still count as exposure.

## 12. Process evolution: the Movia TO-BE, decided by the tables

Decided by Liam on 18 November 2026; implemented by Claude (Anthropic's AI assistant, in Claude Code). The full rationale is in `to-be-redesign.md`.

**What changed.** The Line L TO-BE (two processes in one file, rules in Python, checked against a hand-made DCR graph) is replaced by a Movia TO-BE that matches the Movia AS-IS: three executable processes (Assess disruption, Decide claim and pay out, Handle appeal), a passenger journey, a collaboration overview, a process landscape and a TO-BE DRD with six tables. Every decision is taken by a table in Camunda; Python only gathers the inputs and does the side effects (payment, messages, the results page). The old models are in `models/archive/`.

**Why.**

- The old TO-BE used Line L's rules (30 min, 250 m, CVR, notice by the day before), the AS-IS uses Movia's (20 min, 24 h, 14 days, Flextrafik), so comparing them on the same claims compared rule sets, not designs.
- The AS-IS argues that the rules belong in DMN tables rather than in gateways; the old TO-BE put them back in code and gateways.
- processdoctor.compute.dtu.dk rejected the old TO-BE: "Gateway 'Force majeure?' could not be paired" (a split without a join). Reading its parser showed further limits: only the first `<bpmn:process>` per file and only plain `<bpmn:task>` elements are read, so typed tasks and milestone events were invisible to it.
- The old model had no customer side and no person in it; edge cases ended as Camunda incidents.
- The group had not discussed the TO-BE; this rework was agreed on 18 November 2026 (six models were proposed, judged too complex for one diagram but right as separate levels; paying out stays inside the claim process; the appeal process is kept although appeals are expected to be rare).

**How.**

- `tools/build_to_be_bpmn.py` and `tools/build_to_be_dmn.py` generate the models on an explicit grid (the main path on one row, each branch on its own row), one process per file, block-structured, with a `.processdoctor.bpmn` copy of each executable model in which the typed tasks are plain tasks. All copies pass processdoctor's own parser and translation (run locally from the site's Python source).
- The TO-BE decisions have their own keys (`ToBe_*`), so the AS-IS tables stay deployed unchanged for the AS-IS results page.
- `tools/render/render.mjs` renders every model with the bpmn-io viewers, the same rendering as Camunda Modeler; the landscape is a draw.io file in draw.io's default style.
- `uv run rejsegaranti replay` sends every stored delay and claim through the TO-BE, marked as reprocessed so no emails go out, and `/results/to-be` compares the AS-IS and TO-BE outcomes of the same claims.

**Consequences.** The DCR graph and the `check` command are gone: processdoctor derives a DCR graph from the BPMN itself. Delays of 20 to 30 minutes are now stored (the old bridge ignored them), so the AS-IS and the TO-BE both see them from now on; earlier ones were never stored and cannot be replayed.

**Installing on the server (19 November 2026).** Two problems the local runs could not show, because the local Camunda had never held the Line L process:

- Camunda refused the TO-BE: a message start name must be unique across every deployed process, and the archived Line L claim process, kept for its history, already started on `ClaimSubmitted`. The TO-BE claim message is now `ClaimReceived`.
- Claims sent by the feed between the install and the replay matched delays that still had a Line L assessment, without an `exclusion`, and failed. A claim now waits until its delay has a TO-BE assessment. The feed is stopped while the replay runs.

The replay then ran with 0 incidents. The registry from before the replay is kept on the server as `/var/lib/rejsegaranti/registry.before-replay-20261119T132922.json`.

## 13. Feed statistics for the report

On 24 November 2026 Claude (Claude Code), on Liam's instructions, searched the recorded SIRI-ET messages for cause codes, to check whether force majeure could be decided from operator causes. First on the server, then on a local copy, because the server's CPU is too slow and is needed by the live services. The search was turned into `python -m recorder feed-stats` (`recorder/recorder/feedstats.py`, with a test) so the numbers in the report can be reproduced. Result and command: `recorder/README.md`, section "Feed statistics". In short, neither feed carries a cause for any delay or cancellation.

The same session corrected the documentation that still said cases start at 30+ minutes (commit b15db8f).

## 14. DCR compliance rules and the exported logs

On 29 November 2026 Claude (Claude Code), on Liam's instructions, wrote the DCR compliance rules of the TO-BE and exported the event logs from the server, because the only DCR graph was the archived Line L one and no current log existed.

- **Logs.** `uv run rejsegaranti export` against pinklady's Camunda (read-only, about 24 minutes) wrote `out/delay-cases-camunda.xes` (2,140 traces), `out/claims-camunda.xes` (5,188) and `out/appeals-camunda.xes` (0; the appeal tested by hand was on a local engine).
- **Roles.** processdoctor only replays a log event on a graph event with the same role, and the start and end events had none. `activities.ROLES` now gives them one (Passenger, Delay monitor, Claims system). The logs above were exported before the change, so the missing roles were added to the downloaded files instead of exporting again.
- **Rules.** `tools/build_to_be_dcr.py` writes one graph per executable process, `models/to-be/<process>.rules.dcr.xml`, with conditions, responses, excludes and milestones (rules D1-D6, C1-C5 and P1-P4, each relation carries its rule as its description). Its `--check out` option replays the logs with standard DCR semantics as a local pre-check before processdoctor.
- **Pre-check result.** Every delay trace conforms. 75 of the 5,188 claim traces violate C5 ("every claim gets a decision"): each ends after "Check claim validity". Camunda records all 75 as `EXTERNALLY_TERMINATED` between 13:29 and 13:33 UTC on 19 November, the replay at installation (section 12), which cancelled the claims that had waited for a TO-BE assessment. Their claims were decided again in the replay, but those instances ended without a decision, which is what the rule detects.
- **Case ids.** processdoctor's first run showed 1,787 delay traces with up to three cases run together: the traces were named by business key, and `replay` had started a second instance for the same delay or claim, so processdoctor merged traces of the same name. `export.py` now names each trace by its process instance id and keeps the business key as the trace attribute `businessKey`; the downloaded logs were renamed the same way. The local check warns when names repeat.
- **Layout and PDFs.** Liam found the first pictures machine-like, so each event is now placed by hand around the relations (main path in the middle, the branch only some cases take above it, the outcome every case reaches below it), and the generator also writes each graph in processdoctor's editor format (`*.rules.editor.xml`) with every arrow made of horizontal and vertical segments: side to side between neighbours on a row, otherwise out of the side facing the other row and along its own lane in the band between the rows. Arrows leave a side spread out in the order of where they go, the lanes are ordered to cross as little as possible (the generator prints the number of crossings and any arrow through a box), and self-exclusion loops sit on a free corner. An arrow alone on a side lines its end up with the other end, so it runs straight. The positions were then tuned by a search over each event's place in its row and the rows' heights, scoring crossings, corners, small steps, uneven spacing and the drawing's size (`decide-claim` has 5 short crossings in the rejections' exclusions; the other two graphs have none). `tools/render/render_dcr.mjs` opens each editor file in processdoctor's Modeling view in headless Chrome and prints its drawing to `<name>.rules.dcr.pdf`. The upload only works from the temp folder: macOS does not let a Chrome started from a script read `~/Documents`, and the read then hangs without an error.
- **Still to do:** the same check in processdoctor's Conformance view (Open DCR Solution XML with each graph, then the matching log), and the deviation analysis for the report.

## 15. Siddhi as the CEP

On 29 November 2026 Claude (Claude Code), on Liam's instructions, replaced the recorder's own Python "CEP" with a Siddhi app, because the course asks for proper CEP agents and two-way communication between the CEP and the PAIS, and process 1 had neither.

- **The app,** `cep/Rejsegaranti.siddhi`. In: stop-level incidents and OpenWeatherMap observations from the recorder, and the bridge's outcome events. It keeps each journey in a table keyed by `delayId` (its stops, earliest planned departure, longest delay, actual or expected time), posts the journey to the bridge's `/cep/delay` at most once a minute, passes the weather to `/cep/weather`, and logs `LINE COST ALERT` (3,000 kr paid on one line in 24 hours) and `DELAY CLAIMS ALERT` (5 paid claims on one delay in 6 hours), leaving replayed outcomes out.
- **Moved out of Python:** the recorder no longer folds incidents into journeys (`DelayTracker` is gone); it converts its rows into events and posts them (`recorder/cep.py`). The bridge accepts a list of events, which is how Siddhi sends one output batch.
- **Problems found while testing on Siddhi runner 5.1.2 (Java 11):** the runner refuses Java 12+; its start script splits `-Dapps=` at the spaces in the repo path, so the app is copied into `deployment/siddhi-files/`; its date library cannot parse or print `XXX` offsets, so times travel as epoch milliseconds and are printed with `ZZ`; `str:groupConcat` mixed the stops of different journeys even inside a partition, hence the table; the JSON mapper rejects a whole batch over one JSON `null`, so a missing value is left out instead.
- **Tested** locally with a stub bridge, with hand-made events and with the last 200 rows of the server's incident file (141 delays on 14 journeys gave 14 situations). Service tests 37/37 and recorder tests 15/15 pass.
- **Server:** `setup-server.sh` installs the runner and a Java 11 runtime in `/opt/siddhi`, binds the runner's management API to 127.0.0.1 (default admin/admin login), and adds the `rejsegaranti-siddhi` unit; the recorder and bridge units point at it.
