# Process 1 - Interface between the CEP and the engine (for #37 and #38)

The bridge (`uv run rejsegaranti run`) listens on `http://localhost:8090`. Bodies are JSON. Siddhi's `@map(type='json')` wrapper `{"event": {...}}` is accepted as well, and so is a list of them (Siddhi sends the events of one output batch in one request).

The CEP is the Siddhi app `cep/Rejsegaranti.siddhi`. The recorder posts every stop-level incident and every OpenWeatherMap observation to it (`127.0.0.1:8006/incidents`, `/weather`); it folds the incidents of one journey into a delay situation and posts that to the bridge at most once a minute per journey. The bridge posts its outcome events back (`/outcomes`), where the app watches payouts per line (24 hours) and per delay (6 hours) and logs `LINE COST ALERT` and `DELAY CLAIMS ALERT`.

## CEP → engine

| Endpoint | Sent by | Effect |
|---|---|---|
| `POST /cep/delay` | the Siddhi app: one situation per delayed journey (stops 20+ min late) | Starts `tobe-assess-disruption` (message `DelayReported`) once per `delayId`. Later re-emits update the stored situation but start nothing. Delays on other lines get 202 and are ignored. Whether the delay is long enough is decided by the `ToBe_Incident` table (more than 20 min) |
| `POST /cep/weather` | the Siddhi app: every OpenWeatherMap observation, valid until the next (#36) | Stored. Read by *Collect disruption data* for the `ToBe_Cause` table |
| `POST /cep/notice` | notice recorder / process 6 | Stored, keeping the earliest `firstSeen`. Read by *Collect disruption data* (hours announced before the change) |

## Claims and appeals

| Endpoint | Sent by | Effect |
|---|---|---|
| `POST /claims` | claim form or simulator | Stamps `receivedAt` and starts `tobe-decide-claim` (message `ClaimReceived`). Needs `tripStart`, `startLat`, `startLon`, `endLat`, `endLon` (422 with the missing fields otherwise); the receipt is optional, a claim without one is rejected by the tables ("No receipt"). 409 if the `claimId` was submitted already |
| `POST /appeals` | the passenger | `{"claimId": "...", "reason": "..."}`. Starts `tobe-handle-appeal` (message `AppealSubmitted`, business key the claim id). 404 if the claim is unknown, 409 if it was appealed already |
| `POST /replay/reset`, `/replay/delay`, `/replay/claim` | `rejsegaranti replay`, on the same machine only | Back up the registry and clear the decisions, then start the instances again with `reprocessed = true` |

### Claim

```json
{"claimId": "C0001", "tripStart": "2026-11-04T07:20:00+01:00",
 "startLat": 55.77, "startLon": 12.50, "endLat": 55.73, "endLon": 12.47,
 "incident": "delay",
 "receipt": {"receiptId": "R00001", "provider": "Dantaxi 4x48", "transportType": "taxi",
             "time": "2026-11-04T07:20:00+01:00", "amountDkk": 180.0}}
```

- `incident` is optional (default `delay`); the other values of the `ToBe_Incident` table (`bus passed stop`,
  `train did not stop`, `left over 2 min early`, `missed connection`) can come with `visibleToDriver`, `busFull`,
  `stopRequested` and `minutesToNextDeparture`.
- The days to claim are counted from `tripStart` to `receivedAt` in Copenhagen calendar days.

### Delay situation

```json
{"delayId": "L-2026-11-04-0700-LYN", "line": "L",
 "stops": ["Lyngby", "Gammelmosevej", "Buddinge"],
 "plannedDeparture": "2026-11-04T07:00:00+01:00",
 "delayMinutes": 42, "detectedAt": "2026-11-04T07:30:00+01:00",
 "cause": null}
```

- `stops` can also be one comma-separated string.
- `line` is required when the bridge runs on several lines (`REJSEGARANTI_LINES`).
- Stop names must match the stations of that line in `service/rejsegaranti/stations.py` (Line L) or `data/stations.csv`.
- `cause` is optional: `strike`, `fire`, `person_collision` or `natural_event` reach the `ToBe_Cause` table; anything else counts as `none`.

### Weather situation

```json
{"situationId": "DMI-123", "source": "DMI", "level": 2, "type": "storm",
 "area": "Hovedstaden", "validFrom": "...", "validTo": "..."}
{"situationId": "OWM-2026-11-04T07", "source": "OWM",
 "metrics": {"wind_speed": 26.1, "wind_gust": 34.0, "rain_1h": 2.0, "snow_1h": 0},
 "validFrom": "...", "validTo": "..."}
```

### Notice (from process 6)

```json
{"noticeId": "rp-98765", "lines": ["L"], "stops": [],
 "effectiveFrom": "2026-11-04T05:00:00+01:00", "effectiveTo": "2026-11-04T12:00:00+01:00",
 "firstSeen": "2026-11-02T10:14:00+01:00"}
```

An empty `stops` list means the whole line.

## Engine → CEP

If `CEP_URL` is set, each event is POSTed there as `{"event": {...}}`. Every event is also written to `out/cep-events.jsonl`.

| eventType | Fields |
|---|---|
| `PassengersNotified` | `delayId`, `line`, `reprocessed` (simulated: there is no passenger registry) |
| `DelayAssessed` | `delayId`, `exclusion` (`none` when the guarantee can apply), `guaranteeApplies`, the collected inputs (`line`, `service`, `operatorCause`, `dmiLevel`, `windSpeed`, `windGust`, `rain1h`, `snow1h`, `hoursAnnouncedBefore`, `delayMinutes`), `reprocessed` |
| `ClaimPaid` / `ClaimRejected` | `claimId`, `delayId`, `outcome`, `payoutDkk`, `reason`, `reprocessed` |
| `AppealDecided` | `claimId`, `reason`, `upheld`, `reviewNote`, `refundDkk`, `previousOutcome`, `decidedAt` |

All events also carry `eventType` and `emittedAt`. `reprocessed` is true for instances started by
`rejsegaranti replay`; the mailing list sends no email for those.

## Running Siddhi locally

Siddhi runner 5.1.2 (https://github.com/siddhi-io/distribution/releases) needs Java 8 to 11. Its start script splits
`-Dapps=` at spaces, so copy the app into the runner's `deployment/siddhi-files/` instead (also how the server runs it):

```bash
cp cep/Rejsegaranti.siddhi <runner>/deployment/siddhi-files/
JAVA_HOME=<java 11> JAVA_OPTS=-Duser.timezone=Europe/Copenhagen <runner>/bin/runner.sh
```

Then run the bridge with `CEP_URL=http://localhost:8006/outcomes` and the recorder with `CEP_URL=http://localhost:8006`.
