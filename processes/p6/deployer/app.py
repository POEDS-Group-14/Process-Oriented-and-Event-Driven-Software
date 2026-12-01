import asyncio
from contextlib import ExitStack
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import threading

import grpc
import requests
from flask import Flask, jsonify, request
from pyzeebe import Job, ZeebeClient, ZeebeWorker

ZEEBE_ADDRESS = os.getenv("ZEEBE_ADDRESS", "zeebe:26500")
ZEEBE_REST_URL = os.getenv("ZEEBE_REST_URL", "http://zeebe:8080")
BPMN_DIR = os.getenv("BPMN_DIR", "/bpmn")
DATA_DIR = Path(os.getenv("DATA_DIR", "/data"))
CRM_FILE = DATA_DIR / "commuters_crm.json"
LEDGER_FILE = DATA_DIR / "audit_ledger.json"
SIDDHI_P6_OUTCOME_URL = os.getenv("SIDDHI_P6_OUTCOME_URL", "http://siddhi:7073/pais-outcome")
PROCESS_6_ID = "Process_6_CommuterGuarantee"

app = Flask(__name__)
client = None
worker = None
event_loop = None
DATA_LOCK = threading.Lock()


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def run_async(coroutine):
    if event_loop is None:
        raise RuntimeError("Communication adapter is not ready")
    future = asyncio.run_coroutine_threadsafe(coroutine, event_loop)
    return future.result(timeout=30)


def append_ledger_entry(entry_type, data):
    """Append an entry to the Audit / Payout Ledger JSON store thread-safely."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    record = {
        "timestamp": now_iso(),
        "entryType": entry_type,
        **data,
    }
    with DATA_LOCK:
        if LEDGER_FILE.exists():
            try:
                entries = json.loads(LEDGER_FILE.read_text(encoding="utf-8"))
                if not isinstance(entries, list):
                    entries = []
            except (json.JSONDecodeError, OSError):
                entries = []
        else:
            entries = []
        entries.append(record)
        LEDGER_FILE.write_text(json.dumps(entries, indent=2), encoding="utf-8")
    return record


def load_crm_commuters(route_id):
    """Read registered commuters for a specific route from the CRM store."""
    if not CRM_FILE.exists():
        raise FileNotFoundError(f"Commuter CRM file not found: {CRM_FILE}")
    crm_data = json.loads(CRM_FILE.read_text(encoding="utf-8"))
    if isinstance(crm_data, dict):
        return list(crm_data.get(route_id, []))
    if isinstance(crm_data, list):
        return [c for c in crm_data if c.get("routeId") == route_id]
    return []


def p6_callback(
    case_id,
    event,
    route_id="",
    period="",
    commuter_id="",
    role="camunda",
    payload=None,
    error="",
):
    subject_id = f"{route_id}:{period}" if route_id or period else str(case_id)
    if commuter_id:
        subject_id = f"{subject_id}:{commuter_id}"
    body = {
        "case_id": str(case_id),
        "subject_id": subject_id,
        "route_id": str(route_id),
        "period": str(period),
        "commuter_id": str(commuter_id),
        "event": event,
        "timestamp": now_iso(),
        "role": role,
        "payload": json.dumps(payload or {}),
        "error": error,
    }
    response = requests.post(SIDDHI_P6_OUTCOME_URL, json=body, timeout=30)
    response.raise_for_status()


def unwrap_siddhi_event(data):
    if isinstance(data, dict) and isinstance(data.get("event"), dict):
        return data["event"]
    return data if isinstance(data, dict) else {}


@app.post("/start_monthly_evaluation")
def start_monthly_evaluation():
    raw = request.get_json(force=True)
    data = unwrap_siddhi_event(raw)
    route_id = data.get("route_id") or data.get("routeId")
    period = data.get("period")
    if not route_id or not period:
        return jsonify({"error": "route_id and period are required"}), 400

    variables = {
        "routeId": str(route_id),
        "period": str(period),
        "onTimeArrivals": int(data.get("onTimeArrivals", 0)),
        "scheduledArrivals": int(data.get("scheduledArrivals", 0)),
        "delayedTrains": int(data.get("delayedTrains", 0)),
        "cancelledTrains": int(data.get("cancelledTrains", 0)),
        "reportCount": int(data.get("reportCount", 0)),
        "targetPunctuality": float(data.get("targetPunctuality", 92.4)),
    }
    process_key = run_async(client.run_process(PROCESS_6_ID, variables=variables))
    p6_callback(
        process_key,
        "EvaluationStarted",
        route_id=route_id,
        period=period,
        payload={
            "processInstanceKey": process_key,
            "onTimeArrivals": variables["onTimeArrivals"],
            "scheduledArrivals": variables["scheduledArrivals"],
            "delayedTrains": variables["delayedTrains"],
            "cancelledTrains": variables["cancelledTrains"],
            "reportCount": variables["reportCount"],
        },
    )
    return jsonify({"status": "accepted", "case_id": str(process_key), "variables": variables})


@app.get("/p6/user_tasks")
def list_p6_user_tasks():
    state = request.args.get("state", "CREATED")
    process_instance_key = request.args.get("processInstanceKey")
    filter_body = {"state": state} if state else {}
    if process_instance_key:
        filter_body["processInstanceKey"] = str(process_instance_key)

    resp = requests.post(
        f"{ZEEBE_REST_URL}/v2/user-tasks/search",
        json={"filter": filter_body} if filter_body else {},
        timeout=15,
    )
    resp.raise_for_status()
    return jsonify(resp.json())


@app.post("/p6/user_tasks/<user_task_key>/complete")
def complete_p6_user_task(user_task_key):
    data = request.get_json(silent=True) or {}
    variables = data.get("variables")
    if variables is None:
        variables = {
            "paymentSuccess": bool(data.get("paymentSuccess", True)),
            "manualResolutionNote": data.get(
                "manualResolutionNote", "NemKonto details verified and payout retried"
            ),
        }

    resp = requests.post(
        f"{ZEEBE_REST_URL}/v2/user-tasks/{user_task_key}/completion",
        json={"variables": variables},
        timeout=15,
    )
    resp.raise_for_status()

    case_id = data.get("case_id", user_task_key)
    route_id = data.get("route_id", "")
    period = data.get("period", "")
    commuter_id = data.get("commuter_id", "")
    append_ledger_entry(
        "MANUAL_PAYMENT_RESOLUTION",
        {
            "caseId": str(case_id),
            "routeId": route_id,
            "period": period,
            "commuterId": commuter_id,
            "userTaskKey": str(user_task_key),
            "variables": variables,
        },
    )
    p6_callback(
        case_id,
        "PaymentFailureHandled",
        route_id=route_id,
        period=period,
        commuter_id=commuter_id,
        role="case-worker",
        payload={"userTaskKey": str(user_task_key), "variables": variables},
    )
    return jsonify({"status": "completed", "userTaskKey": str(user_task_key), "variables": variables})


async def collect_daily_reports_task(
    routeId="",
    period="",
    onTimeArrivals=0,
    scheduledArrivals=0,
    delayedTrains=0,
    cancelledTrains=0,
    reportCount=0,
    targetPunctuality=92.4,
    job: Job = None,
):
    case_id = job.process_instance_key if job else "UNKNOWN_CASE"
    p6_callback(
        case_id,
        "DailyReportsCollected",
        route_id=routeId,
        period=period,
        role="data-cep-worker",
        payload={
            "onTimeArrivals": onTimeArrivals,
            "scheduledArrivals": scheduledArrivals,
            "delayedTrains": delayedTrains,
            "cancelledTrains": cancelledTrains,
            "reportCount": reportCount,
            "targetPunctuality": targetPunctuality,
        },
    )
    return {}


async def archive_punctuality_task(
    routeId="",
    period="",
    punctuality=100.0,
    targetPunctuality=92.4,
    onTimeArrivals=0,
    scheduledArrivals=0,
    delayedTrains=0,
    cancelledTrains=0,
    job: Job = None,
):
    case_id = job.process_instance_key if job else "UNKNOWN_CASE"
    append_ledger_entry(
        "PUNCTUALITY_TARGET_MET",
        {
            "caseId": str(case_id),
            "routeId": routeId,
            "period": period,
            "punctuality": round(float(punctuality), 2),
            "targetPunctuality": float(targetPunctuality),
            "onTimeArrivals": onTimeArrivals,
            "scheduledArrivals": scheduledArrivals,
            "delayedTrains": delayedTrains,
            "cancelledTrains": cancelledTrains,
            "totalPayoutDkk": 0.0,
        },
    )
    p6_callback(
        case_id,
        "PunctualityArchived",
        route_id=routeId,
        period=period,
        role="audit-archive-worker",
        payload={
            "punctuality": round(float(punctuality), 2),
            "targetPunctuality": float(targetPunctuality),
            "status": "TARGET_MET",
        },
    )
    return {}


async def retrieve_commuters_task(
    routeId="",
    period="",
    punctuality=0.0,
    job: Job = None,
):
    case_id = job.process_instance_key if job else "UNKNOWN_CASE"
    commuters = load_crm_commuters(routeId)
    p6_callback(
        case_id,
        "CommutersRetrieved",
        route_id=routeId,
        period=period,
        role="crm-worker",
        payload={
            "routeId": routeId,
            "punctuality": round(float(punctuality), 2),
            "retrievedCount": len(commuters),
        },
    )
    return {"commuterList": commuters}


async def pay_nemkonto_task(
    commuter=None,
    compensationAmount=0,
    punctuality=100.0,
    routeId="",
    period="",
    job: Job = None,
):
    commuter = commuter or {}
    commuter_id = commuter.get("commuterId", "UNKNOWN_COMMUTER")
    case_id = job.process_instance_key if job else "UNKNOWN_CASE"
    amount = float(compensationAmount or 0)
    has_nemkonto = bool(commuter.get("hasNemKonto", False))
    payment_success = has_nemkonto and amount > 0

    append_ledger_entry(
        "PAYOUT_SUCCESS" if payment_success else "PAYOUT_FAILED",
        {
            "caseId": str(case_id),
            "routeId": routeId,
            "period": period,
            "commuterId": commuter_id,
            "amountDkk": amount,
            "punctuality": round(float(punctuality), 2),
            "hasNemKonto": has_nemkonto,
        },
    )

    if payment_success:
        p6_callback(
            case_id,
            "PayoutProcessed",
            route_id=routeId,
            period=period,
            commuter_id=commuter_id,
            role="nemkonto-worker",
            payload={
                "commuterId": commuter_id,
                "amountDkk": amount,
                "punctuality": round(float(punctuality), 2),
            },
        )
    else:
        p6_callback(
            case_id,
            "PaymentFailed",
            route_id=routeId,
            period=period,
            commuter_id=commuter_id,
            role="nemkonto-worker",
            payload={
                "commuterId": commuter_id,
                "amountDkk": amount,
                "punctuality": round(float(punctuality), 2),
                "hasNemKonto": has_nemkonto,
            },
            error="NEMKONTO_ERR",
        )
    return {"paymentSuccess": payment_success}


async def notify_commuter_task(
    commuter=None,
    isEligible=False,
    compensationAmount=0,
    paymentSuccess=False,
    punctuality=100.0,
    routeId="",
    period="",
    job: Job = None,
):
    commuter = commuter or {}
    commuter_id = commuter.get("commuterId", "UNKNOWN_COMMUTER")
    case_id = job.process_instance_key if job else "UNKNOWN_CASE"
    amount = float(compensationAmount or 0)
    eligible = bool(isEligible)
    paid = bool(paymentSuccess)
    if not eligible:
        outcome = "ineligible"
    elif paid:
        outcome = "compensated"
    else:
        outcome = "payment_unresolved"

    result = {
        "commuterId": commuter_id,
        "isEligible": eligible,
        "compensationAmount": amount,
        "paymentSuccess": paid,
        "punctuality": round(float(punctuality), 2),
        "outcome": outcome,
    }
    p6_callback(
        case_id,
        "CommuterNotified",
        route_id=routeId,
        period=period,
        commuter_id=commuter_id,
        role="notification-worker",
        payload=result,
    )
    return {"commuterResult": result}


async def emit_cep_events_task(
    routeId="",
    period="",
    punctuality=0.0,
    targetPunctuality=92.4,
    onTimeArrivals=0,
    scheduledArrivals=0,
    delayedTrains=0,
    cancelledTrains=0,
    evaluationResults=None,
    job: Job = None,
):
    case_id = job.process_instance_key if job else "UNKNOWN_CASE"
    results = [r for r in (evaluationResults or []) if isinstance(r, dict)]
    eligible_count = sum(1 for r in results if r.get("isEligible"))
    compensated_count = sum(1 for r in results if r.get("outcome") == "compensated")
    total_payout = round(
        sum(float(r.get("compensationAmount", 0)) for r in results if r.get("outcome") == "compensated"),
        2,
    )
    summary = {
        "caseId": str(case_id),
        "routeId": routeId,
        "period": period,
        "punctuality": round(float(punctuality), 2),
        "targetPunctuality": float(targetPunctuality),
        "onTimeArrivals": onTimeArrivals,
        "scheduledArrivals": scheduledArrivals,
        "delayedTrains": delayedTrains,
        "cancelledTrains": cancelledTrains,
        "totalEvaluated": len(results),
        "eligibleCount": eligible_count,
        "compensatedCount": compensated_count,
        "totalPayoutDkk": total_payout,
    }
    append_ledger_entry("MONTHLY_BATCH_SUMMARY", summary)
    p6_callback(
        case_id,
        "MonthlyBatchEvaluated",
        route_id=routeId,
        period=period,
        role="data-cep-worker",
        payload=summary,
    )
    return {}


def collect_resource_paths():
    """Return sorted BPMN and DMN resource paths to deploy."""
    bpmn_dir = Path(BPMN_DIR)
    if not bpmn_dir.is_dir():
        return []
    paths = []
    for ext in ("*.bpmn", "*.dmn"):
        paths.extend(sorted(p for p in bpmn_dir.glob(ext) if p.is_file()))
    return paths


def deploy_resources():
    """Deploy all BPMN and DMN resources to Zeebe via the REST v2 API."""
    resource_paths = collect_resource_paths()
    if not resource_paths:
        raise FileNotFoundError(f"No BPMN/DMN files found in {BPMN_DIR}")

    with ExitStack() as stack:
        files = [
            (
                "resources",
                (
                    path.name,
                    stack.enter_context(open(path, "rb")),
                    "application/xml",
                ),
            )
            for path in resource_paths
        ]
        response = requests.post(
            f"{ZEEBE_REST_URL}/v2/deployments",
            files=files,
            timeout=30,
        )
        response.raise_for_status()
        return response.json(), [path.name for path in resource_paths]


async def deploy_and_work():
    global client, worker
    channel = grpc.aio.insecure_channel(ZEEBE_ADDRESS)
    client = ZeebeClient(grpc_channel=channel)
    worker = ZeebeWorker(grpc_channel=channel)
    worker.task(
        task_type="collect-daily-reports",
        variables_to_fetch=[
            "routeId",
            "period",
            "onTimeArrivals",
            "scheduledArrivals",
            "delayedTrains",
            "cancelledTrains",
            "reportCount",
            "targetPunctuality",
        ],
    )(collect_daily_reports_task)
    worker.task(
        task_type="archive-punctuality",
        variables_to_fetch=[
            "routeId",
            "period",
            "punctuality",
            "targetPunctuality",
            "onTimeArrivals",
            "scheduledArrivals",
            "delayedTrains",
            "cancelledTrains",
        ],
    )(archive_punctuality_task)
    worker.task(
        task_type="retrieve-commuters",
        variables_to_fetch=["routeId", "period", "punctuality"],
    )(retrieve_commuters_task)
    worker.task(
        task_type="pay-nemkonto",
        variables_to_fetch=["commuter", "compensationAmount", "punctuality", "routeId", "period"],
    )(pay_nemkonto_task)
    worker.task(
        task_type="notify-commuter",
        variables_to_fetch=["commuter", "isEligible", "compensationAmount", "paymentSuccess", "punctuality", "routeId", "period"],
    )(notify_commuter_task)
    worker.task(
        task_type="emit-cep-events",
        variables_to_fetch=[
            "routeId",
            "period",
            "punctuality",
            "targetPunctuality",
            "onTimeArrivals",
            "scheduledArrivals",
            "delayedTrains",
            "cancelledTrains",
            "evaluationResults",
        ],
    )(emit_cep_events_task)
    for attempt in range(1, 31):
        try:
            deployment, deployed_files = await asyncio.to_thread(deploy_resources)
            print(
                f"[Camunda] Resources deployed ({', '.join(deployed_files)}): "
                f"deploymentKey={deployment.get('deploymentKey')}",
                flush=True,
            )
            break
        except Exception as error:
            cause = getattr(error, "__cause__", None)
            print(
                f"[Camunda] deployment attempt {attempt} failed: "
                f"{error!r}; cause={cause!r}",
                flush=True,
            )
            if attempt == 30:
                raise
            await asyncio.sleep(2)
    await worker.work()


def serve_http():
    app.run(host="0.0.0.0", port=5001, threaded=True)


async def main():
    global event_loop
    event_loop = asyncio.get_running_loop()
    threading.Thread(target=serve_http, daemon=True).start()
    await deploy_and_work()


if __name__ == "__main__":
    asyncio.run(main())
