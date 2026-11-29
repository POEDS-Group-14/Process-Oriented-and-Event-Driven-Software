"""Send what the recorder sees to the Siddhi app of process 1 (cep/Rejsegaranti.siddhi):

- every new or changed stop-level incident (POST /incidents): a call 20+ minutes late, an early departure, a
  cancelled call. Siddhi folds a journey's incidents into one delay situation and passes it to the bridge;
- every OpenWeatherMap observation (POST /weather), valid until the next one.

Stops are named by station, as in data/stations.csv: the stop name without the street in brackets. Times go as
epoch milliseconds, because the date library bundled with Siddhi 5.1 cannot parse ISO offsets such as +01:00.
The decision tables in Camunda apply the rules (more than 20 minutes, force-majeure thresholds); this only reports.
"""
from __future__ import annotations

import json
import re
import urllib.request
from datetime import datetime, timedelta


def station_name(stop_name: str) -> str:
    return re.sub(r"\s*\([^)]*\)\s*$", "", stop_name).strip()


def millis(ts: str) -> int:
    return int(datetime.fromisoformat(ts).timestamp() * 1000)


def post(base: str, path: str, events: list) -> None:
    """One request per batch: Siddhi's JSON mapper takes a list of {"event": {...}}."""
    body = json.dumps([{"event": e} for e in events]).encode()
    req = urllib.request.Request(base.rstrip("/") + path, data=body, method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10):
        pass


def incident_event(row: dict) -> dict:
    """An incident row (siri.parse_et) as an IncidentStream event. A cancelled call has no minutes: the key is
    left out (Siddhi reads a missing key as null, but rejects a whole batch over a JSON null)."""
    event = {"type": row["type"], "timeKind": row["timeKind"], "line": row["line"], "journeyRef": row["journeyRef"],
             "stopName": station_name(row["stopName"]), "aimedMillis": millis(row["aimedTime"]),
             "detectedMillis": millis(row["detectedAt"] or row["receivedAt"])}
    if row["minutes"] != "":
        event["minutes"] = float(row["minutes"])
    return event


def weather_event(row: dict, valid_s: float) -> dict:
    """An OpenWeatherMap row (owm.to_row) as a WeatherObservationStream event."""
    t = datetime.fromisoformat(row["observedAt"])
    return {"observedAt": row["observedAt"], "validTo": (t + timedelta(seconds=valid_s)).isoformat(),
            **{k: float(row[f] or 0) for k, f in (("windSpeed", "wind_speed"), ("windGust", "wind_gust"),
                                                   ("rain1h", "rain_1h"), ("snow1h", "snow_1h"))}}
