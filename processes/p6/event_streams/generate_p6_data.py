"""Generate raw S-Train arrival telemetry and seed the Commuter CRM store for Process 6."""

import argparse
import json
from datetime import date, datetime, timedelta
from pathlib import Path


def _format_arrival(base_day: date, hour: int, minute: int, delay_minutes: float):
    sched = datetime(base_day.year, base_day.month, base_day.day, hour, minute, 0)
    actual = sched + timedelta(minutes=delay_minutes)
    return sched.isoformat(), actual.isoformat()


def build_train_telemetry(period: str, num_days: int = 10):
    """Generate raw individual S-Train arrival events (10 trains/day per route = 100/route).

    DSB S-Train rule implemented in Siddhi CEP:
      - On time: delay_minutes <= 3.0 and cancelled == False
      - Late/unpunctual: delay_minutes > 3.0 or cancelled == True
    """
    start = date(2026, 10, 1)
    events = []

    # S-Line-A: 95 on-time, 4 delayed (>3 min), 1 cancelled = 95.0% punctuality (>= 92.4% -> Path 1)
    for day_idx in range(num_days):
        day = start + timedelta(days=day_idx)
        report_date = day.isoformat()
        for slot in range(10):
            train_num = day_idx * 10 + slot + 1
            hour = 7 + slot
            if day_idx == 2 and slot == 4:
                delay = 0.0
                cancelled = True
            elif slot == 9 and day_idx in (1, 3, 5, 7):
                delay = 4.5 + (day_idx * 0.4)
                cancelled = False
            else:
                delay = round((slot % 4) * 0.6, 1)  # 0.0 to 1.8 min (<= 3.0 -> on time)
                cancelled = False

            sched_ts, actual_ts = _format_arrival(day, hour, 15, delay)
            events.append(
                {
                    "train_id": f"A-{train_num:03d}",
                    "route_id": "S-Line-A",
                    "period": period,
                    "report_date": report_date,
                    "scheduled_arrival": sched_ts,
                    "actual_arrival": "" if cancelled else actual_ts,
                    "delay_minutes": delay,
                    "cancelled": cancelled,
                }
            )

    # S-Line-B: 86 on-time, 11 delayed (>3 min), 3 cancelled = 86.0% punctuality (6.4% shortfall < 92.4%)
    # Includes 3 consecutive late trains on day 0 (slots 3, 4, 5) to trigger CEP_Alert_ConsecutiveDelays.
    for day_idx in range(num_days):
        day = start + timedelta(days=day_idx)
        report_date = day.isoformat()
        for slot in range(10):
            train_num = day_idx * 10 + slot + 1
            hour = 7 + slot
            if day_idx in (1, 4, 8) and slot == 8:
                delay = 0.0
                cancelled = True
            elif day_idx == 0 and slot in (3, 4, 5):
                delay = 5.2 + slot
                cancelled = False
            elif slot == 7 and day_idx < 8:
                delay = 4.2 + (day_idx * 0.5)
                cancelled = False
            else:
                delay = round((slot % 5) * 0.6, 1)  # 0.0 to 2.4 min (<= 3.0 -> on time)
                cancelled = False

            sched_ts, actual_ts = _format_arrival(day, hour, 20, delay)
            events.append(
                {
                    "train_id": f"B-{train_num:03d}",
                    "route_id": "S-Line-B",
                    "period": period,
                    "report_date": report_date,
                    "scheduled_arrival": sched_ts,
                    "actual_arrival": "" if cancelled else actual_ts,
                    "delay_minutes": delay,
                    "cancelled": cancelled,
                }
            )

    return events


def build_commuters():
    """Generate CRM commuter records matching the DMN camelCase schema."""
    return {
        "S-Line-A": [
            {
                "commuterId": "COMM-A-001",
                "routeId": "S-Line-A",
                "preRegistered": True,
                "cardType": "Pendlerkort",
                "validDaysInPeriod": 30,
                "cardPriceDkk": 920.0,
                "hasNemKonto": True,
            }
        ],
        "S-Line-B": [
            # Path 2: Ineligible (not pre-registered)
            {
                "commuterId": "COMM-B-001-INELIGIBLE-PREREG",
                "routeId": "S-Line-B",
                "preRegistered": False,
                "cardType": "Pendlerkort",
                "validDaysInPeriod": 30,
                "cardPriceDkk": 850.0,
                "hasNemKonto": True,
            },
            # Path 2: Ineligible (non-qualifying card type)
            {
                "commuterId": "COMM-B-002-INELIGIBLE-CARD",
                "routeId": "S-Line-B",
                "preRegistered": True,
                "cardType": "Rejsekort",
                "validDaysInPeriod": 20,
                "cardPriceDkk": 600.0,
                "hasNemKonto": True,
            },
            # Path 3: Eligible + valid NemKonto (full 30-day window: 800 * (30/30) * 6.4% = 51.20 DKK)
            {
                "commuterId": "COMM-B-003-ELIGIBLE-OK",
                "routeId": "S-Line-B",
                "preRegistered": True,
                "cardType": "Pendlerkort",
                "validDaysInPeriod": 30,
                "cardPriceDkk": 800.0,
                "hasNemKonto": True,
            },
            # Path 4: Eligible + missing NemKonto (15-day pro-rata window: 600 * (15/30) * 6.4% = 19.20 DKK)
            {
                "commuterId": "COMM-B-004-NEMKONTO-FAIL",
                "routeId": "S-Line-B",
                "preRegistered": True,
                "cardType": "Ungdomskort",
                "validDaysInPeriod": 15,
                "cardPriceDkk": 600.0,
                "hasNemKonto": False,
            },
        ],
    }


def generate_dataset(output_dir: Path, crm_path: Path, period: str = "2026-10", num_days: int = 10):
    output_dir.mkdir(parents=True, exist_ok=True)
    crm_path.parent.mkdir(parents=True, exist_ok=True)

    telemetry = build_train_telemetry(period=period, num_days=num_days)
    commuters_by_route = build_commuters()

    telemetry_path = output_dir / "train_telemetry.jsonl"
    with telemetry_path.open("w", encoding="utf-8") as f:
        for row in telemetry:
            f.write(json.dumps(row) + "\n")

    crm_path.write_text(json.dumps(commuters_by_route, indent=2), encoding="utf-8")

    triggers = [
        {
            "route_id": route_id,
            "period": period,
            "targetPunctuality": 92.4,
        }
        for route_id in commuters_by_route.keys()
    ]
    triggers_path = output_dir / "evaluation_triggers.jsonl"
    with triggers_path.open("w", encoding="utf-8") as f:
        for row in triggers:
            f.write(json.dumps(row) + "\n")

    return telemetry_path, crm_path, triggers_path


def main():
    base_dir = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description="Generate raw S-Train telemetry and CRM data for Process 6.")
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=base_dir / "p6_data",
        help="Directory where generated stream files are written",
    )
    parser.add_argument(
        "--crm-path",
        type=Path,
        default=base_dir.parent / "data" / "commuters_crm.json",
        help="Path to seed the Commuter Card Registry (CRM) store",
    )
    parser.add_argument("--period", default="2026-10", help="Evaluation period identifier")
    parser.add_argument("--days", type=int, default=10, help="Number of days of train telemetry per route")
    args = parser.parse_args()

    telemetry_path, crm_path, triggers_path = generate_dataset(
        args.output_dir, args.crm_path, period=args.period, num_days=args.days
    )
    print(f"Generated:\n  - {telemetry_path}\n  - {crm_path}\n  - {triggers_path}")


if __name__ == "__main__":
    main()
