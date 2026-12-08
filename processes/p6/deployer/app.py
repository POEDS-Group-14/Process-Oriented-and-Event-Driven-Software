import asyncio
from contextlib import ExitStack
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import threading

import grpc
import requests
from flask import Flask, jsonify, request
from pyzeebe import Job, ZeebeClient, ZeebeWorker

ZEEBE_ADDRESS = os.getenv("ZEEBE_ADDRESS", "zeebe:26500")
ZEEBE_REST_URL = os.getenv("ZEEBE_REST_URL", "http://zeebe:8080")
MODELS_DIR = os.getenv("MODELS_DIR", "/models")
DB_PATH = Path(os.getenv("DB_PATH", "/data/dsb_p6.db"))
SIDDHI_AS_IS_OUTCOME_URL = os.getenv("SIDDHI_AS_IS_OUTCOME_URL", "http://siddhi:7073/as-is/pais-outcome")
SIDDHI_TO_BE_OUTCOME_URL = os.getenv("SIDDHI_TO_BE_OUTCOME_URL", "http://siddhi:7073/to-be/pais-outcome")

PROCESS_AS_IS_ID = "Process_CommuterGuarantee_AsIs"
PROCESS_TO_BE_ID = "Process_CommuterGuarantee_ToBe"
PROCESS_TO_BE_EXCEPTION_ID = "Process_HandlePaymentException_ToBe"

app = Flask(__name__)
client = None
worker = None
event_loop = None
DB_LOCK = threading.Lock()
HTTP_SESSION = requests.Session()


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def run_async(coroutine):
    if event_loop is None:
        raise RuntimeError("Communication adapter is not ready")
    future = asyncio.run_coroutine_threadsafe(coroutine, event_loop)
    return future.result(timeout=30)


def _get_db():
    conn = sqlite3.connect(DB_PATH, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def append_audit_entry(
    run_id,
    mode,
    entry_type,
    case_id,
    route_id,
    period,
    commuter_id="",
    amount_dkk=0.0,
    reason="",
    payload=None,
):
    with DB_LOCK:
        conn = _get_db()
        try:
            conn.execute(
                """
                INSERT INTO audit_ledger (
                    run_id, mode, entry_type, case_id, route_id, period,
                    commuter_id, amount_dkk, reason, payload_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(run_id or "default"),
                    str(mode),
                    str(entry_type),
                    str(case_id),
                    str(route_id),
                    str(period),
                    str(commuter_id or ""),
                    float(amount_dkk or 0.0),
                    str(reason or ""),
                    json.dumps(payload or {}),
                    now_iso(),
                ),
            )
            conn.commit()
        finally:
            conn.close()


def has_prior_payout(run_id, mode, route_id, period, commuter_id):
    """Check idempotency in SQLite so the same commuter is never paid twice for the same corridor & month within a run."""
    with DB_LOCK:
        conn = _get_db()
        try:
            row = conn.execute(
                """
                SELECT 1 FROM audit_ledger
                WHERE run_id = ? AND mode = ? AND route_id = ? AND period = ?
                  AND commuter_id = ? AND entry_type IN ('PAYOUT_SUCCESS', 'EXCEPTION_RETRY_PAYOUT_SUCCESS')
                LIMIT 1
                """,
                (str(run_id), str(mode), str(route_id), str(period), str(commuter_id)),
            ).fetchone()
            return row is not None
        finally:
            conn.close()


def load_commuters_from_db(route_id, mode="as-is"):
    """Load commuters from SQLite dsb_p6.db.
    - AS-IS naively fetches everyone in the crm_bucket_route without filtering route/month.
    - TO-BE fetches commuters whose crm_bucket_route matches (so DMN explicitly audits and logs
      ROUTE_MISMATCH / PERIOD_MISMATCH reasons) OR whose covered_routes includes route_id.
    """
    with DB_LOCK:
        conn = _get_db()
        try:
            if mode == "as-is":
                rows = conn.execute(
                    "SELECT * FROM commuters WHERE crm_bucket_route = ? ORDER BY commuter_id",
                    (route_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM commuters
                    WHERE crm_bucket_route = ? OR covered_routes_json LIKE ?
                    ORDER BY commuter_id
                    """,
                    (route_id, f'%"{route_id}"%'),
                ).fetchall()
        finally:
            conn.close()

    commuters = []
    for r in rows:
        covered = json.loads(r["covered_routes_json"])
        commuters.append(
            {
                "commuterId": r["commuter_id"],
                "routeId": r["primary_route"],
                "coveredRoutes": covered,
                "validPeriod": r["valid_period"],
                "preRegistered": bool(r["pre_registered"]),
                "cardType": r["card_type"],
                "cardDurationDays": int(r["card_duration_days"]),
                "validDaysInPeriod": int(r["valid_days_in_period"]),
                "cardPriceDkk": float(r["card_price_dkk"]),
                "hasNemKonto": bool(r["has_nemkonto"]),
                "profileTag": r["profile_tag"],
            }
        )
    return commuters


def emit_outcome(
    mode,
    run_id,
    case_id,
    event,
    route_id="",
    period="",
    commuter_id="",
    role="camunda",
    payload=None,
    error="",
):
    url = SIDDHI_AS_IS_OUTCOME_URL if mode == "as-is" else SIDDHI_TO_BE_OUTCOME_URL
    subject_id = f"{route_id}:{period}" if route_id or period else str(case_id)
    if commuter_id:
        subject_id = f"{subject_id}:{commuter_id}"
    body = {
        "run_id": str(run_id or "default"),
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
    response = HTTP_SESSION.post(url, json=body, timeout=30)
    response.raise_for_status()


def unwrap_siddhi_event(data):
    if isinstance(data, dict) and isinstance(data.get("event"), dict):
        return data["event"]
    return data if isinstance(data, dict) else {}


# =====================================================================
# HTTP ENDPOINTS (Triggers, Proactive Alerts, User Tasks, Status)
# =====================================================================


def _start_evaluation(mode: str, process_id: str):
    raw = request.get_json(force=True)
    data = unwrap_siddhi_event(raw)
    route_id = data.get("route_id") or data.get("routeId")
    period = data.get("period")
    run_id = str(data.get("run_id") or data.get("runId") or "default")
    if not route_id or not period:
        return jsonify({"error": "route_id and period are required"}), 400

    variables = {
        "runId": run_id,
        "mode": mode,
        "routeId": str(route_id),
        "period": str(period),
        "onTimeArrivals": int(data.get("onTimeArrivals", 0)),
        "scheduledArrivals": int(data.get("scheduledArrivals", 0)),
        "delayedTrains": int(data.get("delayedTrains", 0)),
        "cancelledTrains": int(data.get("cancelledTrains", 0)),
        "reportCount": int(data.get("reportCount", 0)),
        "targetPunctuality": float(data.get("targetPunctuality", 92.4)),
    }
    process_key = run_async(client.run_process(process_id, variables=variables))
    emit_outcome(
        mode=mode,
        run_id=run_id,
        case_id=process_key,
        event="EvaluationStarted",
        route_id=route_id,
        period=period,
        role=f"camunda-{mode}",
        payload={
            "processInstanceKey": process_key,
            "onTimeArrivals": variables["onTimeArrivals"],
            "scheduledArrivals": variables["scheduledArrivals"],
            "delayedTrains": variables["delayedTrains"],
            "cancelledTrains": variables["cancelledTrains"],
        },
    )
    return jsonify({"status": "accepted", "mode": mode, "case_id": str(process_key), "variables": variables})


@app.post("/as-is/start_monthly_evaluation")
def start_as_is_evaluation():
    return _start_evaluation("as-is", PROCESS_AS_IS_ID)


@app.post("/to-be/start_monthly_evaluation")
def start_to_be_evaluation():
    return _start_evaluation("to-be", PROCESS_TO_BE_ID)


@app.post("/to-be/proactive_alert")
def handle_to_be_proactive_alert():
    """Mid-month CEP alert: proactively warn commuters lacking NemKonto or pre-registration before payday."""
    raw = request.get_json(force=True)
    data = unwrap_siddhi_event(raw)
    run_id = str(data.get("run_id") or "default")
    route_id = str(data.get("route_id") or "")
    period = str(data.get("period") or "")
    rolling_pct = round(float(data.get("rollingPunctuality", 0.0)), 2)

    commuters = load_commuters_from_db(route_id, mode="to-be")
    at_risk = [
        c
        for c in commuters
        if c["validPeriod"] == period
        and route_id in c["coveredRoutes"]
        and c["validDaysInPeriod"] >= 30
        and c["cardType"] in ("Pendlerkort", "Rejsekort Pendlerkort", "Pendler Kombi", "Ungdomskort", "Erhvervskort")
        and (not c["hasNemKonto"] or not c["preRegistered"])
    ]

    with DB_LOCK:
        conn = _get_db()
        try:
            conn.execute(
                """
                INSERT INTO proactive_alerts (
                    run_id, mode, route_id, period, alert_type,
                    rolling_punctuality, notified_commuters, payload_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    "to-be",
                    route_id,
                    period,
                    "EARLY_THRESHOLD_RISK_OUTREACH",
                    rolling_pct,
                    len(at_risk),
                    json.dumps({"commuterIds": [c["commuterId"] for c in at_risk]}),
                    now_iso(),
                ),
            )
            conn.commit()
        finally:
            conn.close()

    emit_outcome(
        mode="to-be",
        run_id=run_id,
        case_id=f"proactive:{route_id}:{period}",
        event="ProactiveOutreachSent",
        route_id=route_id,
        period=period,
        role="proactive-cep-worker",
        payload={
            "rollingPunctuality": rolling_pct,
            "notifiedCommuters": len(at_risk),
        },
    )
    return jsonify({"status": "ok", "notifiedCommuters": len(at_risk), "rollingPunctuality": rolling_pct})


@app.get("/user_tasks")
def list_user_tasks():
    state = request.args.get("state", "CREATED")
    element_id = request.args.get("elementId")
    filter_body = {"state": state} if state else {}
    if element_id:
        filter_body["elementId"] = element_id
    resp = HTTP_SESSION.post(
        f"{ZEEBE_REST_URL}/v2/user-tasks/search",
        json={"filter": filter_body} if filter_body else {},
        timeout=15,
    )
    resp.raise_for_status()
    return jsonify(resp.json())


@app.post("/user_tasks/<user_task_key>/complete")
def complete_user_task(user_task_key):
    data = request.get_json(silent=True) or {}
    mode = data.get("mode", "as-is")
    run_id = str(data.get("run_id", "default"))
    variables = data.get("variables")
    if variables is None:
        variables = {
            "paymentSuccess": bool(data.get("paymentSuccess", True)),
            "manualResolutionNote": data.get(
                "manualResolutionNote", "NemKonto verified and payout approved by Back-Office"
            ),
        }

    resp = HTTP_SESSION.post(
        f"{ZEEBE_REST_URL}/v2/user-tasks/{user_task_key}/completion",
        json={"variables": variables},
        timeout=15,
    )
    resp.raise_for_status()

    case_id = str(data.get("case_id", user_task_key))
    route_id = str(data.get("route_id", ""))
    period = str(data.get("period", ""))
    commuter_id = str(data.get("commuter_id", ""))
    append_audit_entry(
        run_id=run_id,
        mode=mode,
        entry_type="MANUAL_PAYMENT_RESOLUTION",
        case_id=case_id,
        route_id=route_id,
        period=period,
        commuter_id=commuter_id,
        reason="BACKOFFICE_APPROVED",
        payload={"userTaskKey": str(user_task_key), "variables": variables},
    )
    emit_outcome(
        mode=mode,
        run_id=run_id,
        case_id=case_id,
        event="PaymentFailureHandled",
        route_id=route_id,
        period=period,
        commuter_id=commuter_id,
        role="case-worker",
        payload={"userTaskKey": str(user_task_key), "variables": variables},
    )
    return jsonify({"status": "completed", "userTaskKey": str(user_task_key), "variables": variables})


@app.get("/runs/<run_id>/status")
def get_run_status(run_id):
    mode = request.args.get("mode", "as-is")
    with DB_LOCK:
        conn = _get_db()
        try:
            rows = conn.execute(
                """
                SELECT entry_type, COUNT(*) AS cnt
                FROM audit_ledger
                WHERE run_id = ? AND mode = ?
                GROUP BY entry_type
                """,
                (run_id, mode),
            ).fetchall()
            completed_corridors = conn.execute(
                """
                SELECT DISTINCT route_id FROM audit_ledger
                WHERE run_id = ? AND mode = ?
                  AND entry_type IN ('PUNCTUALITY_TARGET_MET', 'MONTHLY_BATCH_SUMMARY')
                """,
                (run_id, mode),
            ).fetchall()
        finally:
            conn.close()
    counts = {r["entry_type"]: r["cnt"] for r in rows}
    return jsonify(
        {
            "run_id": run_id,
            "mode": mode,
            "completed_corridors": [r["route_id"] for r in completed_corridors],
            "entry_counts": counts,
        }
    )


# =====================================================================
# AS-IS ZEEBE WORKERS (Original behavior, backed by SQLite)
# =====================================================================


async def as_is_collect_daily_reports(
    runId="default",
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
    emit_outcome(
        "as-is",
        runId,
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
        },
    )
    return {}


async def as_is_archive_punctuality(
    runId="default",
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
    payload = {
        "punctuality": round(float(punctuality), 2),
        "targetPunctuality": float(targetPunctuality),
        "onTimeArrivals": onTimeArrivals,
        "scheduledArrivals": scheduledArrivals,
        "delayedTrains": delayedTrains,
        "cancelledTrains": cancelledTrains,
    }
    append_audit_entry(runId, "as-is", "PUNCTUALITY_TARGET_MET", case_id, routeId, period, payload=payload)
    emit_outcome(
        "as-is",
        runId,
        case_id,
        "PunctualityArchived",
        route_id=routeId,
        period=period,
        role="audit-archive-worker",
        payload=payload,
    )
    return {}


async def as_is_retrieve_commuters(runId="default", routeId="", period="", punctuality=0.0, job: Job = None):
    case_id = job.process_instance_key if job else "UNKNOWN_CASE"
    commuters = load_commuters_from_db(routeId, mode="as-is")
    emit_outcome(
        "as-is",
        runId,
        case_id,
        "CommutersRetrieved",
        route_id=routeId,
        period=period,
        role="crm-worker",
        payload={"retrievedCount": len(commuters), "punctuality": round(float(punctuality), 2)},
    )
    return {"commuterList": commuters}


async def as_is_pay_nemkonto(
    runId="default",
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
    amount = round(float(compensationAmount or 0), 2)
    has_nemkonto = bool(commuter.get("hasNemKonto", False))
    payment_success = has_nemkonto and amount > 0

    entry_type = "PAYOUT_SUCCESS" if payment_success else "PAYOUT_FAILED"
    append_audit_entry(
        runId,
        "as-is",
        entry_type,
        case_id,
        routeId,
        period,
        commuter_id=commuter_id,
        amount_dkk=amount if payment_success else 0.0,
        reason="" if payment_success else "NEMKONTO_ERR",
        payload={
            "intendedAmountDkk": amount,
            "cardType": commuter.get("cardType"),
            "validDaysInPeriod": commuter.get("validDaysInPeriod"),
            "validPeriod": commuter.get("validPeriod"),
            "profileTag": commuter.get("profileTag"),
            "hasNemKonto": has_nemkonto,
        },
    )
    emit_outcome(
        "as-is",
        runId,
        case_id,
        "PayoutProcessed" if payment_success else "PaymentFailed",
        route_id=routeId,
        period=period,
        commuter_id=commuter_id,
        role="nemkonto-worker",
        payload={"amountDkk": amount, "hasNemKonto": has_nemkonto},
        error="" if payment_success else "NEMKONTO_ERR",
    )
    return {"paymentSuccess": payment_success}


async def as_is_notify_commuter(
    runId="default",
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
    amount = round(float(compensationAmount or 0), 2)
    eligible = bool(isEligible)
    paid = bool(paymentSuccess)
    if not eligible:
        outcome = "ineligible"
    elif paid:
        outcome = "compensated"
    else:
        outcome = "payment_unresolved"

    # Real DSB AS-IS provides no structured eligibility reason or breakdown
    result = {
        "commuterId": commuter_id,
        "isEligible": eligible,
        "eligibilityReason": "",
        "compensationAmount": amount if eligible else 0.0,
        "paymentSuccess": paid,
        "punctuality": round(float(punctuality), 2),
        "outcome": outcome,
        "profileTag": commuter.get("profileTag", ""),
    }
    append_audit_entry(
        runId,
        "as-is",
        "COMMUTER_DECISION",
        case_id,
        routeId,
        period,
        commuter_id=commuter_id,
        amount_dkk=amount if outcome == "compensated" else 0.0,
        reason=outcome,
        payload=result,
    )
    emit_outcome(
        "as-is",
        runId,
        case_id,
        "CommuterNotified",
        route_id=routeId,
        period=period,
        commuter_id=commuter_id,
        role="notification-worker",
        payload=result,
    )
    return {"commuterResult": result}


async def as_is_emit_cep_events(
    runId="default",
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
    append_audit_entry(
        runId, "as-is", "MONTHLY_BATCH_SUMMARY", case_id, routeId, period, amount_dkk=total_payout, payload=summary
    )
    emit_outcome(
        "as-is",
        runId,
        case_id,
        "MonthlyBatchEvaluated",
        route_id=routeId,
        period=period,
        role="data-cep-worker",
        payload=summary,
    )
    return {}


# =====================================================================
# TO-BE ZEEBE WORKERS (DSB-compliant, pre-checked, non-blocking, transparent)
# =====================================================================


async def to_be_collect_daily_reports(
    runId="default",
    routeId="",
    period="",
    onTimeArrivals=0,
    scheduledArrivals=0,
    delayedTrains=0,
    cancelledTrains=0,
    reportCount=0,
    job: Job = None,
):
    case_id = job.process_instance_key if job else "UNKNOWN_CASE"
    emit_outcome(
        "to-be",
        runId,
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
        },
    )
    return {}


async def to_be_archive_punctuality(
    runId="default",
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
    payload = {
        "punctuality": round(float(punctuality), 2),
        "targetPunctuality": float(targetPunctuality),
        "onTimeArrivals": onTimeArrivals,
        "scheduledArrivals": scheduledArrivals,
        "delayedTrains": delayedTrains,
        "cancelledTrains": cancelledTrains,
    }
    append_audit_entry(runId, "to-be", "PUNCTUALITY_TARGET_MET", case_id, routeId, period, payload=payload)
    emit_outcome(
        "to-be",
        runId,
        case_id,
        "PunctualityArchived",
        route_id=routeId,
        period=period,
        role="audit-archive-worker",
        payload=payload,
    )
    return {}


async def to_be_retrieve_commuters(runId="default", routeId="", period="", punctuality=0.0, job: Job = None):
    case_id = job.process_instance_key if job else "UNKNOWN_CASE"
    commuters = load_commuters_from_db(routeId, mode="to-be")
    emit_outcome(
        "to-be",
        runId,
        case_id,
        "CommutersRetrieved",
        route_id=routeId,
        period=period,
        role="crm-worker",
        payload={"retrievedCount": len(commuters), "punctuality": round(float(punctuality), 2)},
    )
    return {"commuterList": commuters}


async def to_be_precheck_payout(
    runId="default",
    commuter=None,
    compensationAmount=0,
    routeId="",
    period="",
    job: Job = None,
):
    """Knock-out pre-check: prevents duplicate payouts and avoids doomed banking API calls."""
    commuter = commuter or {}
    commuter_id = commuter.get("commuterId", "UNKNOWN_COMMUTER")
    case_id = job.process_instance_key if job else "UNKNOWN_CASE"
    amount = round(float(compensationAmount or 0), 2)
    is_dup = has_prior_payout(runId, "to-be", routeId, period, commuter_id)
    has_nk = bool(commuter.get("hasNemKonto", False))
    can_auto_pay = (not is_dup) and has_nk and amount > 0

    if is_dup:
        append_audit_entry(
            runId,
            "to-be",
            "DUPLICATE_PAYOUT_PREVENTED",
            case_id,
            routeId,
            period,
            commuter_id=commuter_id,
            reason="ALREADY_PAID",
            payload={"blockedAmountDkk": amount},
        )
    elif not has_nk:
        append_audit_entry(
            runId,
            "to-be",
            "NEMKONTO_PRECHECK_BLOCKED",
            case_id,
            routeId,
            period,
            commuter_id=commuter_id,
            reason="MISSING_NEMKONTO",
            payload={"deferredAmountDkk": amount},
        )

    emit_outcome(
        "to-be",
        runId,
        case_id,
        "PayoutPrechecked",
        route_id=routeId,
        period=period,
        commuter_id=commuter_id,
        role="precheck-worker",
        payload={"isDuplicate": is_dup, "canAutoPay": can_auto_pay, "hasNemKonto": has_nk},
    )
    return {"isDuplicate": is_dup, "canAutoPay": can_auto_pay}


async def to_be_pay_nemkonto(
    runId="default",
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
    amount = round(float(compensationAmount or 0), 2)
    has_nk = bool(commuter.get("hasNemKonto", False))
    payment_success = has_nk and amount > 0

    append_audit_entry(
        runId,
        "to-be",
        "PAYOUT_SUCCESS" if payment_success else "PAYOUT_FAILED",
        case_id,
        routeId,
        period,
        commuter_id=commuter_id,
        amount_dkk=amount if payment_success else 0.0,
        reason="" if payment_success else "BANK_GATEWAY_ERR",
        payload={
            "amountDkk": amount,
            "cardType": commuter.get("cardType"),
            "validDaysInPeriod": commuter.get("validDaysInPeriod"),
            "profileTag": commuter.get("profileTag"),
        },
    )
    emit_outcome(
        "to-be",
        runId,
        case_id,
        "PayoutProcessed" if payment_success else "PaymentFailed",
        route_id=routeId,
        period=period,
        commuter_id=commuter_id,
        role="nemkonto-worker",
        payload={"amountDkk": amount},
        error="" if payment_success else "BANK_GATEWAY_ERR",
    )
    return {"paymentSuccess": payment_success}


async def to_be_escalate_exception(
    runId="default",
    commuter=None,
    compensationAmount=0,
    punctuality=100.0,
    routeId="",
    period="",
    job: Job = None,
):
    """Start decoupled Process_HandlePaymentException_ToBe asynchronously so the monthly batch never blocks."""
    commuter = commuter or {}
    commuter_id = commuter.get("commuterId", "UNKNOWN_COMMUTER")
    parent_case_id = job.process_instance_key if job else "UNKNOWN_CASE"
    amount = round(float(compensationAmount or 0), 2)

    exc_key = await client.run_process(
        PROCESS_TO_BE_EXCEPTION_ID,
        variables={
            "runId": str(runId),
            "mode": "to-be",
            "parentCaseId": str(parent_case_id),
            "routeId": str(routeId),
            "period": str(period),
            "commuter": commuter,
            "commuterId": commuter_id,
            "compensationAmount": amount,
            "punctuality": round(float(punctuality), 2),
        },
    )
    append_audit_entry(
        runId,
        "to-be",
        "PAYMENT_EXCEPTION_ESCALATED",
        parent_case_id,
        routeId,
        period,
        commuter_id=commuter_id,
        amount_dkk=amount,
        reason="DECOUPLED_BACKOFFICE_QUEUE",
        payload={"exceptionProcessKey": str(exc_key), "amountDkk": amount},
    )
    emit_outcome(
        "to-be",
        runId,
        parent_case_id,
        "PaymentExceptionEscalated",
        route_id=routeId,
        period=period,
        commuter_id=commuter_id,
        role="exception-router-worker",
        payload={"exceptionProcessKey": str(exc_key), "amountDkk": amount},
        error="NEMKONTO_MISSING",
    )
    return {"exceptionEscalated": True}


async def to_be_notify_commuter(
    runId="default",
    commuter=None,
    eligibility=None,
    compensationAmount=0,
    paymentSuccess=False,
    isDuplicate=False,
    exceptionEscalated=False,
    punctuality=100.0,
    targetPunctuality=92.4,
    routeId="",
    period="",
    job: Job = None,
):
    commuter = commuter or {}
    eligibility = eligibility if isinstance(eligibility, dict) else {}
    commuter_id = commuter.get("commuterId", "UNKNOWN_COMMUTER")
    case_id = job.process_instance_key if job else "UNKNOWN_CASE"
    eligible = bool(eligibility.get("isEligible", False))
    reason = str(eligibility.get("eligibilityReason", "UNKNOWN"))
    amount = round(float(compensationAmount or 0), 2)
    paid = bool(paymentSuccess)

    if not eligible:
        outcome = "ineligible"
        explanation = (
            f"0 DKK for {routeId} ({period}). Reason: {reason}. "
            f"Corridor punctuality was {round(float(punctuality), 2)}% (target {targetPunctuality}%). "
            f"You may appeal via DSB Kundecenter or Ankenævnet for Bus, Tog og Metro."
        )
    elif isDuplicate:
        outcome = "duplicate_prevented"
        explanation = f"Compensation for {routeId} ({period}) was already paid to your NemKonto."
    elif paid:
        outcome = "compensated"
        explanation = (
            f"{amount:.2f} DKK paid to NemKonto for {routeId} ({period}). "
            f"Punctuality: {round(float(punctuality), 2)}% vs target {targetPunctuality}% "
            f"({round(float(targetPunctuality) - float(punctuality), 2)}% shortfall)."
        )
    elif exceptionEscalated:
        outcome = "escalated_async"
        explanation = (
            f"Eligible for {amount:.2f} DKK on {routeId} ({period}), but NemKonto requires verification. "
            f"Queued for Back-Office without delaying other payouts."
        )
    else:
        outcome = "payment_unresolved"
        explanation = "Payout pending verification."

    result = {
        "commuterId": commuter_id,
        "isEligible": eligible,
        "eligibilityReason": reason,
        "compensationAmount": amount if eligible else 0.0,
        "paymentSuccess": paid,
        "isDuplicate": bool(isDuplicate),
        "exceptionEscalated": bool(exceptionEscalated),
        "punctuality": round(float(punctuality), 2),
        "outcome": outcome,
        "explanation": explanation,
        "profileTag": commuter.get("profileTag", ""),
    }
    append_audit_entry(
        runId,
        "to-be",
        "COMMUTER_DECISION",
        case_id,
        routeId,
        period,
        commuter_id=commuter_id,
        amount_dkk=amount if outcome == "compensated" else 0.0,
        reason=reason,
        payload=result,
    )
    emit_outcome(
        "to-be",
        runId,
        case_id,
        "CommuterNotified",
        route_id=routeId,
        period=period,
        commuter_id=commuter_id,
        role="notification-worker",
        payload=result,
    )
    return {"commuterResult": result}


async def to_be_emit_cep_events(
    runId="default",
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
    escalated_count = sum(1 for r in results if r.get("outcome") == "escalated_async")
    duplicate_count = sum(1 for r in results if r.get("outcome") == "duplicate_prevented")
    total_payout = round(
        sum(float(r.get("compensationAmount", 0)) for r in results if r.get("outcome") == "compensated"),
        2,
    )
    reason_breakdown = {}
    for r in results:
        key = r.get("eligibilityReason", "UNKNOWN")
        reason_breakdown[key] = reason_breakdown.get(key, 0) + 1

    summary = {
        "punctuality": round(float(punctuality), 2),
        "targetPunctuality": float(targetPunctuality),
        "onTimeArrivals": onTimeArrivals,
        "scheduledArrivals": scheduledArrivals,
        "delayedTrains": delayedTrains,
        "cancelledTrains": cancelledTrains,
        "totalEvaluated": len(results),
        "eligibleCount": eligible_count,
        "compensatedCount": compensated_count,
        "escalatedAsyncCount": escalated_count,
        "duplicatesPrevented": duplicate_count,
        "totalPayoutDkk": total_payout,
        "reasonBreakdown": reason_breakdown,
    }
    append_audit_entry(
        runId, "to-be", "MONTHLY_BATCH_SUMMARY", case_id, routeId, period, amount_dkk=total_payout, payload=summary
    )
    emit_outcome(
        "to-be",
        runId,
        case_id,
        "MonthlyBatchEvaluated",
        route_id=routeId,
        period=period,
        role="data-cep-worker",
        payload=summary,
    )
    return {}


async def to_be_retry_payout(
    runId="default",
    parentCaseId="",
    routeId="",
    period="",
    commuterId="",
    compensationAmount=0,
    job: Job = None,
):
    case_id = job.process_instance_key if job else "UNKNOWN_CASE"
    amount = round(float(compensationAmount or 0), 2)
    append_audit_entry(
        runId,
        "to-be",
        "EXCEPTION_RETRY_PAYOUT_SUCCESS",
        case_id,
        routeId,
        period,
        commuter_id=commuterId,
        amount_dkk=amount,
        reason="RETRY_AFTER_VERIFICATION",
        payload={"parentCaseId": parentCaseId, "amountDkk": amount},
    )
    emit_outcome(
        "to-be",
        runId,
        case_id,
        "ExceptionPayoutRetried",
        route_id=routeId,
        period=period,
        commuter_id=commuterId,
        role="nemkonto-retry-worker",
        payload={"parentCaseId": parentCaseId, "amountDkk": amount},
    )
    return {"retrySuccess": True}


async def to_be_notify_resolved(
    runId="default",
    parentCaseId="",
    routeId="",
    period="",
    commuterId="",
    compensationAmount=0,
    job: Job = None,
):
    case_id = job.process_instance_key if job else "UNKNOWN_CASE"
    amount = round(float(compensationAmount or 0), 2)
    emit_outcome(
        "to-be",
        runId,
        case_id,
        "ExceptionResolved",
        route_id=routeId,
        period=period,
        commuter_id=commuterId,
        role="notification-worker",
        payload={"parentCaseId": parentCaseId, "amountDkk": amount},
    )
    return {}


# =====================================================================
# DEPLOYMENT & STARTUP
# =====================================================================


def collect_resource_paths():
    """Collect all executable Camunda 8 BPMN and DMN files from /models (excluding analytical & processdoctor files)."""
    models_dir = Path(MODELS_DIR)
    if not models_dir.is_dir():
        return []
    paths = []
    for ext in ("*.bpmn", "*.dmn"):
        for p in sorted(models_dir.rglob(ext)):
            if not p.is_file():
                continue
            name_lower = p.name.lower()
            if "processdoctor" in name_lower or "analytical" in name_lower:
                continue
            paths.append(p)
    return paths


def deploy_resources():
    resource_paths = collect_resource_paths()
    if not resource_paths:
        raise FileNotFoundError(f"No executable BPMN/DMN files found in {MODELS_DIR}")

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
        response = HTTP_SESSION.post(
            f"{ZEEBE_REST_URL}/v2/deployments",
            files=files,
            timeout=30,
        )
        response.raise_for_status()
        return response.json(), [str(p.relative_to(MODELS_DIR)) for p in resource_paths]


async def deploy_and_work():
    global client, worker
    channel = grpc.aio.insecure_channel(ZEEBE_ADDRESS)
    client = ZeebeClient(grpc_channel=channel)
    worker = ZeebeWorker(grpc_channel=channel)

    # Register AS-IS workers
    worker.task(
        task_type="as-is-collect-daily-reports",
        variables_to_fetch=[
            "runId", "routeId", "period", "onTimeArrivals", "scheduledArrivals",
            "delayedTrains", "cancelledTrains", "reportCount", "targetPunctuality",
        ],
    )(as_is_collect_daily_reports)
    worker.task(
        task_type="as-is-archive-punctuality",
        variables_to_fetch=[
            "runId", "routeId", "period", "punctuality", "targetPunctuality",
            "onTimeArrivals", "scheduledArrivals", "delayedTrains", "cancelledTrains",
        ],
    )(as_is_archive_punctuality)
    worker.task(
        task_type="as-is-retrieve-commuters",
        variables_to_fetch=["runId", "routeId", "period", "punctuality"],
    )(as_is_retrieve_commuters)
    worker.task(
        task_type="as-is-pay-nemkonto",
        variables_to_fetch=["runId", "commuter", "compensationAmount", "punctuality", "routeId", "period"],
    )(as_is_pay_nemkonto)
    worker.task(
        task_type="as-is-notify-commuter",
        variables_to_fetch=[
            "runId", "commuter", "isEligible", "compensationAmount",
            "paymentSuccess", "punctuality", "routeId", "period",
        ],
    )(as_is_notify_commuter)
    worker.task(
        task_type="as-is-emit-cep-events",
        variables_to_fetch=[
            "runId", "routeId", "period", "punctuality", "targetPunctuality",
            "onTimeArrivals", "scheduledArrivals", "delayedTrains", "cancelledTrains",
            "evaluationResults",
        ],
    )(as_is_emit_cep_events)

    # Register TO-BE workers
    worker.task(
        task_type="to-be-collect-daily-reports",
        variables_to_fetch=[
            "runId", "routeId", "period", "onTimeArrivals", "scheduledArrivals",
            "delayedTrains", "cancelledTrains", "reportCount",
        ],
    )(to_be_collect_daily_reports)
    worker.task(
        task_type="to-be-archive-punctuality",
        variables_to_fetch=[
            "runId", "routeId", "period", "punctuality", "targetPunctuality",
            "onTimeArrivals", "scheduledArrivals", "delayedTrains", "cancelledTrains",
        ],
    )(to_be_archive_punctuality)
    worker.task(
        task_type="to-be-retrieve-commuters",
        variables_to_fetch=["runId", "routeId", "period", "punctuality"],
    )(to_be_retrieve_commuters)
    worker.task(
        task_type="to-be-precheck-payout",
        variables_to_fetch=["runId", "commuter", "compensationAmount", "routeId", "period"],
    )(to_be_precheck_payout)
    worker.task(
        task_type="to-be-pay-nemkonto",
        variables_to_fetch=["runId", "commuter", "compensationAmount", "punctuality", "routeId", "period"],
    )(to_be_pay_nemkonto)
    worker.task(
        task_type="to-be-escalate-exception",
        variables_to_fetch=["runId", "commuter", "compensationAmount", "punctuality", "routeId", "period"],
    )(to_be_escalate_exception)
    worker.task(
        task_type="to-be-notify-commuter",
        variables_to_fetch=[
            "runId", "commuter", "eligibility", "compensationAmount", "paymentSuccess",
            "isDuplicate", "exceptionEscalated", "punctuality", "targetPunctuality",
            "routeId", "period",
        ],
    )(to_be_notify_commuter)
    worker.task(
        task_type="to-be-emit-cep-events",
        variables_to_fetch=[
            "runId", "routeId", "period", "punctuality", "targetPunctuality",
            "onTimeArrivals", "scheduledArrivals", "delayedTrains", "cancelledTrains",
            "evaluationResults",
        ],
    )(to_be_emit_cep_events)
    worker.task(
        task_type="to-be-retry-payout",
        variables_to_fetch=["runId", "parentCaseId", "routeId", "period", "commuterId", "compensationAmount"],
    )(to_be_retry_payout)
    worker.task(
        task_type="to-be-notify-resolved",
        variables_to_fetch=["runId", "parentCaseId", "routeId", "period", "commuterId", "compensationAmount"],
    )(to_be_notify_resolved)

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
                f"[Camunda] deployment attempt {attempt} failed: {error!r}; cause={cause!r}",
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
