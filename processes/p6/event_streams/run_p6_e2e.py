"""Stream raw S-Train telemetry & triggers to Siddhi CEP and resolve user tasks via REST API."""

import argparse
import json
import time
from pathlib import Path
from urllib.request import Request, urlopen

from generate_p6_data import generate_dataset


def http_json(method: str, url: str, payload=None, timeout: float = 15.0):
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = Request(url, data=data, headers=headers, method=method)
    with urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8")
        return resp.status, (json.loads(raw) if raw.strip() else {})


def send_jsonl(url: str, path: Path, delay: float = 0.01, label: str = "events"):
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    for idx, row in enumerate(rows, start=1):
        status, _ = http_json("POST", url, row)
        if idx == len(rows) or idx % 50 == 0 or len(rows) <= 10:
            print(f"  [{idx}/{len(rows)}] {label} -> HTTP {status}")
        if delay and idx < len(rows):
            time.sleep(delay)
    return len(rows)


def wait_and_complete_user_tasks(comm_base: str, period: str, expected_count: int = 1, timeout_s: float = 30.0):
    deadline = time.time() + timeout_s
    completed = set()
    while time.time() < deadline:
        _, body = http_json("GET", f"{comm_base}/p6/user_tasks?state=CREATED")
        items = body.get("items", [])
        for task in items:
            key = str(task.get("userTaskKey"))
            if key in completed:
                continue
            print(
                f"  Found pending user task key={key} elementId={task.get('elementId')} "
                f"processInstanceKey={task.get('processInstanceKey')}"
            )
            _, res = http_json(
                "POST",
                f"{comm_base}/p6/user_tasks/{key}/complete",
                {
                    "case_id": str(task.get("processInstanceKey", key)),
                    "route_id": "S-Line-B",
                    "period": period,
                    "commuter_id": "COMM-B-004-NEMKONTO-FAIL",
                    "paymentSuccess": True,
                    "manualResolutionNote": "NemKonto updated via REST API during E2E test",
                },
            )
            print(f"  Completed user task key={key} -> {res['status']}")
            completed.add(key)

        if len(completed) >= expected_count:
            return sorted(completed)
        time.sleep(1.0)

    raise TimeoutError(f"Expected {expected_count} user task(s), completed {len(completed)}")


def main():
    base_dir = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description="Run Process 6 end-to-end test via Siddhi CEP + Zeebe.")
    parser.add_argument("--siddhi-base", default="http://localhost:7073")
    parser.add_argument("--comm-base", default="http://localhost:5001")
    parser.add_argument("--period", default="2027-03")
    parser.add_argument("--days", type=int, default=10)
    args = parser.parse_args()

    data_dir = base_dir / "p6_data"
    crm_path = base_dir.parent / "data" / "commuters_crm.json"
    telemetry_path, _, triggers_path = generate_dataset(
        data_dir, crm_path, period=args.period, num_days=args.days
    )

    print("1. Streaming raw S-Train arrival telemetry to Siddhi CEP (>3 min or cancelled = late)...")
    send_jsonl(f"{args.siddhi_base}/train-telemetry", telemetry_path, delay=0.01, label="train-telemetry")

    # Brief pause so Siddhi table updates flush before trigger arrives
    time.sleep(1.0)

    print("2. Sending monthly evaluation triggers (CEP -> PAIS)...")
    send_jsonl(f"{args.siddhi_base}/trigger-evaluation", triggers_path, delay=0.5, label="trigger-evaluation")

    print("3. Waiting for Task_HandlePaymentFailure user task and completing via REST/Zeebe API...")
    completed_keys = wait_and_complete_user_tasks(args.comm_base, period=args.period, expected_count=1, timeout_s=30.0)
    print(f"Done! Completed user tasks: {completed_keys}")


if __name__ == "__main__":
    main()
