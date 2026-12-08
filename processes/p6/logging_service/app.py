from datetime import datetime, timezone
import json
from pathlib import Path
import re
import threading
import xml.etree.ElementTree as ET

from flask import Flask, jsonify, request

app = Flask(__name__)
LOG_LOCK = threading.Lock()

LOG_DIR = Path("/logs")
XES_DIR = Path("/XES")
LOG_DIR.mkdir(parents=True, exist_ok=True)
XES_DIR.mkdir(parents=True, exist_ok=True)

DEFAULT_RUN = datetime.now(timezone.utc).strftime("%y%m%d_%H%M%S")
EVENTS_BY_STREAM = {}  # key: f"{mode}_{run_id}" -> list[dict]

FLUSH_TRIGGERS = {
    "MonthlyBatchEvaluated",
    "PunctualityArchived",
    "ExceptionResolved",
    "CEP_BatchSummaryProcessed",
}


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sanitize(val: str, fallback: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(val or "").strip()).strip("_")
    return cleaned or fallback


def normalize_event_payload(data):
    payload = (
        data.get("event")
        if isinstance(data, dict) and "event" in data and isinstance(data["event"], dict)
        else data
    )

    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except (TypeError, ValueError):
            payload = {}

    mode = _sanitize(payload.get("mode") or "p6", "p6")
    run_id = _sanitize(payload.get("run_id") or DEFAULT_RUN, DEFAULT_RUN)
    event_name = payload.get("event") or payload.get("activity") or payload.get("name") or "unknown"
    timestamp = payload.get("timestamp") or utc_now_iso()
    case_id = payload.get("case_id") or payload.get("case") or payload.get("trace_id") or "UNKNOWN_CASE"
    subject_id = payload.get("subject_id") or payload.get("route_id")
    role = payload.get("role") or payload.get("user") or payload.get("actor") or "system"
    error = payload.get("error")
    payload_data = payload.get("payload") or {}

    if isinstance(payload_data, str):
        try:
            payload_data = json.loads(payload_data)
        except (TypeError, ValueError):
            payload_data = {"raw": payload_data}

    return mode, run_id, {
        "mode": mode,
        "run_id": run_id,
        "case_id": str(case_id),
        "subject_id": str(subject_id) if subject_id is not None else "",
        "event": str(event_name),
        "timestamp": str(timestamp),
        "role": str(role),
        "error": str(error) if error is not None else "",
        "payload": payload_data,
    }


def _stream_paths(stream_key: str):
    return LOG_DIR / f"{stream_key}_events.json", XES_DIR / f"{stream_key}_process_log.xes"


def _write_stream_files(stream_key: str, events: list):
    json_path, xes_path = _stream_paths(stream_key)
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(events, f, indent=2)

    root = ET.Element(
        "log",
        {
            "xes.version": "2.0",
            "xes.features": "nested-attributes",
            "openxes.version": "1.0RC7",
        },
    )
    ET.SubElement(
        root,
        "extension",
        {"name": "concept", "prefix": "concept", "uri": "http://www.xes-standard.org/concept.xesext"},
    )
    ET.SubElement(
        root,
        "extension",
        {"name": "time", "prefix": "time", "uri": "http://www.xes-standard.org/time.xesext"},
    )
    ET.SubElement(
        root,
        "extension",
        {"name": "org", "prefix": "org", "uri": "http://www.xes-standard.org/org.xesext"},
    )

    global_trace = ET.SubElement(root, "global", {"scope": "trace"})
    ET.SubElement(global_trace, "string", {"key": "concept:name", "value": "name"})

    global_event = ET.SubElement(root, "global", {"scope": "event"})
    ET.SubElement(global_event, "string", {"key": "concept:name", "value": "name"})
    ET.SubElement(global_event, "date", {"key": "time:timestamp", "value": "2026-01-01T00:00:00.000+00:00"})
    ET.SubElement(global_event, "string", {"key": "org:resource", "value": "resource"})
    ET.SubElement(root, "classifier", {"name": "Event Name", "keys": "concept:name"})

    grouped = {}
    for event in events:
        grouped.setdefault(event.get("case_id", "UNKNOWN_CASE"), []).append(event)

    for case_id, case_events in grouped.items():
        trace = ET.SubElement(root, "trace")
        ET.SubElement(trace, "string", {"key": "concept:name", "value": str(case_id)})

        for event in case_events:
            event_el = ET.SubElement(trace, "event")
            ET.SubElement(event_el, "string", {"key": "concept:name", "value": str(event.get("event", "unknown"))})
            ET.SubElement(event_el, "date", {"key": "time:timestamp", "value": str(event.get("timestamp", utc_now_iso()))})
            ET.SubElement(event_el, "string", {"key": "org:resource", "value": str(event.get("role", "system"))})

            if event.get("subject_id"):
                ET.SubElement(event_el, "string", {"key": "subject_id", "value": str(event["subject_id"])})
            if event.get("case_id"):
                ET.SubElement(event_el, "string", {"key": "case_id", "value": str(event["case_id"])})
            if event.get("error"):
                ET.SubElement(event_el, "string", {"key": "error", "value": str(event["error"])})

            payload = event.get("payload") or {}
            if isinstance(payload, dict):
                for key, value in payload.items():
                    if value is None:
                        continue
                    ET.SubElement(event_el, "string", {"key": f"payload:{key}", "value": str(value)})
            elif payload:
                ET.SubElement(event_el, "string", {"key": "payload:raw", "value": str(payload)})

    ET.indent(root)
    ET.ElementTree(root).write(xes_path, encoding="utf-8", xml_declaration=True)
    return str(json_path), str(xes_path)


@app.route("/log", methods=["POST"])
def log_event():
    data = request.get_json(silent=True) or {}
    if not data:
        return jsonify({"status": "invalid", "message": "No JSON payload received"}), 400

    mode, run_id, event = normalize_event_payload(data)
    stream_key = f"{mode}_{run_id}"

    with LOG_LOCK:
        events = EVENTS_BY_STREAM.setdefault(stream_key, [])
        events.append(event)
        should_flush = (event["event"] in FLUSH_TRIGGERS) or (len(events) % 25 == 0)
        if should_flush:
            _, xes_path = _write_stream_files(stream_key, events)
        else:
            _, xes_path = _stream_paths(stream_key)

    return jsonify({"status": "logged", "stream_key": stream_key, "xes_file": str(xes_path)}), 200


@app.route("/flush", methods=["POST"])
def flush_logs():
    body = request.get_json(silent=True) or {}
    target_key = body.get("stream_key")
    flushed = {}
    with LOG_LOCK:
        keys = [target_key] if target_key and target_key in EVENTS_BY_STREAM else list(EVENTS_BY_STREAM.keys())
        for key in keys:
            json_path, xes_path = _write_stream_files(key, EVENTS_BY_STREAM[key])
            flushed[key] = {
                "events": len(EVENTS_BY_STREAM[key]),
                "json_file": json_path,
                "xes_file": xes_path,
            }
    return jsonify({"status": "flushed", "streams": flushed}), 200


if __name__ == "__main__":
    from waitress import serve

    serve(app, host="0.0.0.0", port=5010, threads=8)
