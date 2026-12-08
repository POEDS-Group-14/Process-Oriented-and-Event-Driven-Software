"""Standalone production-grade DSB S-Train dataset generator -> SQLite (dsb_p6.db) + CSV exports.

Generates a deterministic, full-month (30-day) S-Train arrival telemetry dataset and
Commuter CRM population modeled on official DSB S-tog målestrækninger (92.4% target,
>= 3.0 min late threshold, 30+ day pass minimum, all 5 qualifying pass types plus
Pendler20 / Rejsekort / Enkeltbillet exclusions and edge cases).

Run once to populate processes/p6/data/dsb_p6.db. Execution benchmarks replay directly
from SQLite rather than regenerating synthetic JSON on every run.
"""

import argparse
import csv
import json
import random
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path

OFFICIAL_CORRIDORS = [
    {
        "route_id": "Hellerup – Hillerød",
        "line_codes": "A, E",
        "target_punctuality": 92.4,
        "scenario": "healthy",
        "description": "Healthy corridor (~96.2% punctuality): target met under both AS-IS and TO-BE.",
    },
    {
        "route_id": "Valby – Høje Taastrup",
        "line_codes": "B, Bx",
        "target_punctuality": 92.4,
        "scenario": "boundary",
        "description": (
            "Boundary corridor: >92.4% under AS-IS (>3.0 min bug) so AS-IS pays 0 DKK, "
            "but <92.4% under TO-BE (>=3.0 min real DSB rule) triggering compensation."
        ),
    },
    {
        "route_id": "Svanemøllen – Farum",
        "line_codes": "B, Bx",
        "target_punctuality": 92.4,
        "scenario": "disrupted",
        "description": (
            "Disrupted autumn corridor (~88% punctuality with signal-fault clusters): "
            "triggers compensation under both AS-IS and TO-BE for direct commuter comparison."
        ),
    },
]

SCHEMA_SQL = """
PRAGMA journal_mode=WAL;

DROP TABLE IF EXISTS corridors;
DROP TABLE IF EXISTS train_arrivals;
DROP TABLE IF EXISTS commuters;
DROP TABLE IF EXISTS audit_ledger;
DROP TABLE IF EXISTS proactive_alerts;
DROP TABLE IF EXISTS benchmark_runs;

CREATE TABLE corridors (
    route_id TEXT PRIMARY KEY,
    line_codes TEXT NOT NULL,
    target_punctuality REAL NOT NULL,
    scenario TEXT NOT NULL,
    description TEXT NOT NULL
);

CREATE TABLE train_arrivals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    train_id TEXT NOT NULL,
    route_id TEXT NOT NULL,
    line_code TEXT NOT NULL,
    period TEXT NOT NULL,
    report_date TEXT NOT NULL,
    day_of_month INTEGER NOT NULL,
    scheduled_arrival TEXT NOT NULL,
    actual_arrival TEXT NOT NULL,
    delay_minutes REAL NOT NULL,
    cancelled INTEGER NOT NULL,
    is_peak INTEGER NOT NULL,
    is_mid_month_checkpoint INTEGER NOT NULL DEFAULT 0,
    cause_code TEXT NOT NULL DEFAULT 'NONE'
);

CREATE INDEX idx_train_arrivals_route_period ON train_arrivals(route_id, period, id);

CREATE TABLE commuters (
    commuter_id TEXT PRIMARY KEY,
    crm_bucket_route TEXT NOT NULL,
    primary_route TEXT NOT NULL,
    covered_routes_json TEXT NOT NULL,
    valid_period TEXT NOT NULL,
    pre_registered INTEGER NOT NULL,
    card_type TEXT NOT NULL,
    card_duration_days INTEGER NOT NULL,
    valid_days_in_period INTEGER NOT NULL,
    card_price_dkk REAL NOT NULL,
    has_nemkonto INTEGER NOT NULL,
    zone_count INTEGER NOT NULL,
    profile_tag TEXT NOT NULL
);

CREATE INDEX idx_commuters_bucket ON commuters(crm_bucket_route);

CREATE TABLE audit_ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    mode TEXT NOT NULL,
    entry_type TEXT NOT NULL,
    case_id TEXT NOT NULL,
    route_id TEXT NOT NULL,
    period TEXT NOT NULL,
    commuter_id TEXT NOT NULL DEFAULT '',
    amount_dkk REAL NOT NULL DEFAULT 0.0,
    reason TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE INDEX idx_audit_run_mode ON audit_ledger(run_id, mode, entry_type);
CREATE INDEX idx_audit_idempotency ON audit_ledger(mode, route_id, period, commuter_id, entry_type);

CREATE TABLE proactive_alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    mode TEXT NOT NULL,
    route_id TEXT NOT NULL,
    period TEXT NOT NULL,
    alert_type TEXT NOT NULL,
    rolling_punctuality REAL NOT NULL,
    notified_commuters INTEGER NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE benchmark_runs (
    run_id TEXT PRIMARY KEY,
    mode TEXT NOT NULL,
    period TEXT NOT NULL,
    routes_json TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL,
    duration_seconds REAL NOT NULL,
    metrics_json TEXT NOT NULL
);
"""


def _daily_departure_slots():
    """Realistic Copenhagen S-Train single-direction timetable (~104 trains/day):
    - Early morning (05:00-06:40): every 20 min
    - Daytime & Rush (06:50-19:50): every 10 min
    - Evening / Night (20:00-23:40): every 20 min
    """
    slots = []
    # 05:00 to 06:40 every 20 min (6 trains)
    for m in range(5 * 60, 6 * 60 + 41, 20):
        slots.append((m // 60, m % 60, False))
    # 06:50 to 19:50 every 10 min (79 trains)
    for m in range(6 * 60 + 50, 19 * 60 + 51, 10):
        hour = m // 60
        is_peak = (7 <= hour <= 9) or (15 <= hour <= 17)
        slots.append((hour, m % 60, is_peak))
    # 20:00 to 23:40 every 20 min (12 trains) -> total 97 trains/day (~2,910/month/corridor)
    for m in range(20 * 60, 23 * 60 + 41, 20):
        slots.append((m // 60, m % 60, False))
    return slots


def _generate_corridor_arrivals(corridor: dict, period: str, num_days: int, rng: random.Random):
    year, month = (int(x) for x in period.split("-"))
    start_day = date(year, month, 1)
    slots = _daily_departure_slots()
    route_id = corridor["route_id"]
    scenario = corridor["scenario"]
    primary_line = corridor["line_codes"].split(",")[0].strip()

    # Scenario delay probabilities tuned to produce realistic DSB operational profiles:
    # - healthy:   ~96.2% on-time (both AS-IS and TO-BE >= 92.4%)
    # - boundary:  ~92.7% under AS-IS (>3.0), ~91.6% under TO-BE (>=3.0) -> flips trigger!
    # - disrupted: ~88.5% under AS-IS (>3.0), ~87.4% under TO-BE (>=3.0) -> both below target
    if scenario == "healthy":
        p_cancel = 0.005
        p_strict_late = 0.028
        p_exact_3 = 0.005
        cluster_days = set()
    elif scenario == "boundary":
        p_cancel = 0.011
        p_strict_late = 0.058
        p_exact_3 = 0.015  # ~1.5% exact 3.0 min arrivals -> swings corridor across 92.4%!
        cluster_days = {6, 19}
    else:  # disrupted
        p_cancel = 0.022
        p_strict_late = 0.086
        p_exact_3 = 0.012
        cluster_days = {3, 8, 12, 18, 24}

    rows = []
    seq = 0
    mid_day = max(1, num_days // 2)

    for day_offset in range(num_days):
        cur_day = start_day + timedelta(days=day_offset)
        day_num = day_offset + 1
        report_date = cur_day.isoformat()
        is_cluster_day = day_num in cluster_days

        for idx, (hour, minute, is_peak) in enumerate(slots):
            seq += 1
            train_id = f"{primary_line}-{day_num:02d}-{seq:04d}"
            sched_dt = datetime(cur_day.year, cur_day.month, cur_day.day, hour, minute, 0)
            is_checkpoint = 1 if (day_num == mid_day and idx == len(slots) - 1) else 0

            # Signal fault incident cluster (4 consecutive unpunctual trains in morning rush)
            if is_cluster_day and hour == 8 and minute in (0, 10, 20, 30):
                cancelled = 1 if minute == 30 else 0
                delay = 0.0 if cancelled else round(rng.uniform(4.2, 11.5), 1)
                cause = "SIGNAL_FAULT"
            else:
                peak_mult = 1.25 if is_peak else 0.85
                u = rng.random()
                if u < p_cancel * peak_mult:
                    cancelled = 1
                    delay = 0.0
                    cause = rng.choice(["ROLLING_STOCK", "CREW_SHORTAGE", "TRACK_FAULT"])
                elif u < (p_cancel + p_strict_late) * peak_mult:
                    cancelled = 0
                    delay = round(rng.uniform(3.1, 14.0), 1)
                    cause = rng.choice(["CONGESTION", "SIGNAL_FAULT", "DOOR_FAULT", "WEATHER_LEAVES"])
                elif u < (p_cancel + p_strict_late + p_exact_3) * peak_mult:
                    cancelled = 0
                    delay = 3.0  # Exact 3.0 min boundary! Late in TO-BE (>=3.0), on-time in AS-IS (>3.0)
                    cause = "CONGESTION"
                else:
                    cancelled = 0
                    # Realistic on-time distribution skewed toward 0.0 - 2.4 min
                    delay = round(min(2.9, abs(rng.gauss(0.6, 0.8))), 1)
                    cause = "NONE"

            actual_dt = sched_dt + timedelta(minutes=delay)
            rows.append(
                (
                    train_id,
                    route_id,
                    primary_line,
                    period,
                    report_date,
                    day_num,
                    sched_dt.isoformat(),
                    "" if cancelled else actual_dt.isoformat(),
                    delay,
                    cancelled,
                    1 if is_peak else 0,
                    is_checkpoint,
                    cause,
                )
            )
    return rows


def _generate_corridor_commuters(corridor: dict, period: str, per_corridor: int, rng: random.Random):
    """Build realistic DSB commuter CRM population covering all valid pass types + real-world edge cases."""
    route_id = corridor["route_id"]
    prefix = corridor["scenario"][:3].upper()
    year, month = (int(x) for x in period.split("-"))
    prev_month = f"{year - 1}-12" if month == 1 else f"{year}-{month - 1:02d}"
    other_route = (
        "Hellerup – Klampenborg" if route_id != "Hellerup – Klampenborg" else "Dybbølsbro – Køge"
    )
    transfer_route = "Valby – Nørreport – Hellerup"

    # Weighted profile blueprint (50 commuters per corridor at default scale)
    blueprint = [
        # (count_ratio, profile_tag, card_type, pre_reg, valid_days, duration, route_mode, period_mode, has_nemkonto)
        (0.28, "VALID_PENDLERKORT", "Pendlerkort", 1, 30, 30, "exact", "current", 1),
        (0.14, "VALID_REJSEKORT_PENDLER", "Rejsekort Pendlerkort", 1, 30, 30, "exact", "current", 1),
        (0.10, "VALID_PENDLER_KOMBI", "Pendler Kombi", 1, 30, 60, "exact", "current", 1),
        (0.08, "VALID_UNGDOMSKORT", "Ungdomskort", 1, 30, 30, "exact", "current", 1),
        (0.06, "VALID_ERHVERVSKORT", "Erhvervskort", 1, 30, 365, "exact", "current", 1),
        (0.06, "VALID_MULTI_CORRIDOR", "Pendlerkort", 1, 30, 30, "multi", "current", 1),
        (0.06, "ELIGIBLE_NO_NEMKONTO", "Pendlerkort", 1, 30, 30, "exact", "current", 0),
        (0.06, "UNDER_30_DAYS", "Pendlerkort", 1, 14, 14, "exact", "current", 1),
        (0.04, "PERIOD_MISMATCH", "Pendlerkort", 1, 30, 30, "exact", "previous", 1),
        (0.04, "ROUTE_MISMATCH", "Pendlerkort", 1, 30, 30, "wrong", "current", 1),
        (0.02, "EXCLUDED_PENDLER20", "Pendler20", 1, 30, 30, "exact", "current", 1),
        (0.02, "INVALID_REJSEKORT", "Rejsekort", 1, 30, 30, "exact", "current", 1),
        (0.04, "NOT_PRE_REGISTERED", "Pendlerkort", 0, 30, 30, "exact", "current", 1),
    ]

    # Allocate exact counts summing to per_corridor
    allocations = []
    remaining = per_corridor
    for idx, spec in enumerate(blueprint):
        if idx == len(blueprint) - 1:
            cnt = max(1, remaining)
        else:
            cnt = max(1, round(per_corridor * spec[0]))
            cnt = min(cnt, remaining - (len(blueprint) - 1 - idx))
        remaining -= cnt
        allocations.append((cnt, spec))

    price_ranges = {
        "Pendlerkort": (680.0, 1280.0),
        "Rejsekort Pendlerkort": (680.0, 1250.0),
        "Pendler Kombi": (740.0, 1340.0),
        "Ungdomskort": (430.0, 685.0),
        "Erhvervskort": (850.0, 1450.0),
        "Pendler20": (540.0, 890.0),
        "Rejsekort": (450.0, 750.0),
    }

    rows = []
    idx_num = 0
    for cnt, spec in allocations:
        _, tag, card_type, pre_reg, base_days, duration, route_mode, period_mode, has_nk = spec
        lo, hi = price_ranges[card_type]
        for _ in range(cnt):
            idx_num += 1
            commuter_id = f"DSB-{prefix}-{idx_num:03d}"
            zones = rng.randint(2, 6)
            price = round(rng.uniform(lo, hi) / 5.0) * 5.0
            valid_days = rng.choice([7, 14, 21, 28, 29]) if tag == "UNDER_30_DAYS" else base_days
            valid_period = period if period_mode == "current" else prev_month

            if route_mode == "exact":
                primary_route = route_id
                covered_routes = [route_id]
            elif route_mode == "multi":
                primary_route = transfer_route
                covered_routes = [transfer_route, route_id]
            else:  # wrong route stale in bucket
                primary_route = other_route
                covered_routes = [other_route]

            rows.append(
                (
                    commuter_id,
                    route_id,  # crm_bucket_route (what naive AS-IS lookup returns)
                    primary_route,
                    json.dumps(covered_routes),
                    valid_period,
                    pre_reg,
                    card_type,
                    valid_days if tag == "UNDER_30_DAYS" else duration,
                    valid_days,
                    price,
                    has_nk,
                    zones,
                    tag,
                )
            )
    return rows


def generate_sqlite_dataset(
    db_path: Path,
    export_dir: Path,
    period: str = "2026-11",
    num_days: int = 30,
    commuters_per_corridor: int = 50,
    seed: int = 42,
):
    rng = random.Random(seed)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    export_dir.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(SCHEMA_SQL)

        for c in OFFICIAL_CORRIDORS:
            conn.execute(
                "INSERT INTO corridors (route_id, line_codes, target_punctuality, scenario, description) "
                "VALUES (?, ?, ?, ?, ?)",
                (c["route_id"], c["line_codes"], c["target_punctuality"], c["scenario"], c["description"]),
            )

        all_arrivals = []
        all_commuters = []
        for c in OFFICIAL_CORRIDORS:
            all_arrivals.extend(_generate_corridor_arrivals(c, period, num_days, rng))
            all_commuters.extend(_generate_corridor_commuters(c, period, commuters_per_corridor, rng))

        conn.executemany(
            """
            INSERT INTO train_arrivals (
                train_id, route_id, line_code, period, report_date, day_of_month,
                scheduled_arrival, actual_arrival, delay_minutes, cancelled,
                is_peak, is_mid_month_checkpoint, cause_code
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            all_arrivals,
        )

        conn.executemany(
            """
            INSERT INTO commuters (
                commuter_id, crm_bucket_route, primary_route, covered_routes_json,
                valid_period, pre_registered, card_type, card_duration_days,
                valid_days_in_period, card_price_dkk, has_nemkonto, zone_count, profile_tag
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            all_commuters,
        )
        conn.commit()

        # Export CSV snapshots for inspection & report plots
        arrivals_csv = export_dir / "train_arrivals.csv"
        with arrivals_csv.open("w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(
                [
                    "train_id",
                    "route_id",
                    "line_code",
                    "period",
                    "report_date",
                    "day_of_month",
                    "scheduled_arrival",
                    "actual_arrival",
                    "delay_minutes",
                    "cancelled",
                    "is_peak",
                    "is_mid_month_checkpoint",
                    "cause_code",
                ]
            )
            writer.writerows(all_arrivals)

        commuters_csv = export_dir / "commuters.csv"
        with commuters_csv.open("w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(
                [
                    "commuter_id",
                    "crm_bucket_route",
                    "primary_route",
                    "covered_routes_json",
                    "valid_period",
                    "pre_registered",
                    "card_type",
                    "card_duration_days",
                    "valid_days_in_period",
                    "card_price_dkk",
                    "has_nemkonto",
                    "zone_count",
                    "profile_tag",
                ]
            )
            writer.writerows(all_commuters)

        # Print dataset diagnostics comparing AS-IS (>3.0) vs TO-BE (>=3.0)
        print(f"Created SQLite dataset: {db_path}")
        print(f"CSV exports: {arrivals_csv}, {commuters_csv}")
        print(f"Period: {period} | Days: {num_days} | Total arrivals: {len(all_arrivals)} | Total commuters: {len(all_commuters)}\n")
        print(f"{'Corridor':<26} {'Total':>6} {'Exact=3m':>8} {'AS-IS (>3m)':>12} {'TO-BE (>=3m)':>13}")
        print("-" * 70)
        for c in OFFICIAL_CORRIDORS:
            rid = c["route_id"]
            cur = conn.execute(
                """
                SELECT
                    COUNT(*),
                    SUM(CASE WHEN cancelled = 0 AND delay_minutes = 3.0 THEN 1 ELSE 0 END),
                    SUM(CASE WHEN cancelled = 0 AND delay_minutes <= 3.0 THEN 1 ELSE 0 END),
                    SUM(CASE WHEN cancelled = 0 AND delay_minutes < 3.0 THEN 1 ELSE 0 END)
                FROM train_arrivals
                WHERE route_id = ? AND period = ?
                """,
                (rid, period),
            )
            total, exact3, asis_ok, tobe_ok = cur.fetchone()
            asis_pct = (asis_ok / total) * 100.0
            tobe_pct = (tobe_ok / total) * 100.0
            print(f"{rid:<26} {total:>6} {exact3:>8} {asis_pct:>11.2f}% {tobe_pct:>12.2f}%")
    finally:
        conn.close()


def main():
    base_dir = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description="Generate persistent SQLite DSB S-Train dataset for Process 6.")
    parser.add_argument("--db", type=Path, default=base_dir / "dsb_p6.db", help="SQLite DB output path")
    parser.add_argument("--export-dir", type=Path, default=base_dir / "exports", help="CSV export folder")
    parser.add_argument("--period", default="2026-11", help="Evaluation month (YYYY-MM)")
    parser.add_argument("--days", type=int, default=30, help="Number of days of timetable data")
    parser.add_argument("--commuters-per-corridor", type=int, default=50, help="Commuters per corridor")
    parser.add_argument("--seed", type=int, default=42, help="Deterministic random seed")
    args = parser.parse_args()

    generate_sqlite_dataset(
        db_path=args.db,
        export_dir=args.export_dir,
        period=args.period,
        num_days=args.days,
        commuters_per_corridor=args.commuters_per_corridor,
        seed=args.seed,
    )


if __name__ == "__main__":
    main()
