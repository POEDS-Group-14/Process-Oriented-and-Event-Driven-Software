"""Generate the DCR compliance rules of the TO-BE processes for processdoctor.compute.dtu.dk.

  uv run --project service python tools/build_to_be_dcr.py
      -> models/to-be/<process>.rules.dcr.xml, one graph per executable process (DCR Solutions XML, for the
         Conformance view and dcrgraphs.net), and <process>.rules.editor.xml, the same graph in processdoctor's
         editor format with the arrows routed, for the pictures (tools/render/render_dcr.mjs)
  uv run --project service python tools/build_to_be_dcr.py --check out
      also replays out/<log>.xes (from `rejsegaranti export`) against each graph, as a local pre-check

The rules are not the process model: processdoctor derives that from the *.processdoctor.bpmn files. They
are what every execution must respect, whatever path it takes. Event labels are the activity names in
service/rejsegaranti/activities.py and the roles are activities.ROLES, so the exported logs need no
renaming: processdoctor only replays a log event on a graph event with the same label and role.

Open a graph in processdoctor's Conformance view (Open Model > Open DCR Solution XML), not Log
Generation, which refuses every DCR Solutions file. Standard library only.
"""
from __future__ import annotations

import os
import sys
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from typing import Dict, List, Set, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "service"))
from rejsegaranti import activities as A  # noqa: E402
from rejsegaranti.xes import read_xes  # noqa: E402

OUT = os.path.join(HERE, "..", "models", "to-be")

# (kind, source, target, rule) - kind in condition/response/exclude/include/milestone
Rule = Tuple[str, str, str, str]

ASSESS: List[Rule] = [
    ("condition", A.DELAY_REPORTED, A.COLLECT_DISRUPTION, "D1 data is collected for a reported delay"),
    ("condition", A.COLLECT_DISRUPTION, A.DECIDE_EXCLUSION, "D2 the exclusion is decided on the collected data"),
    ("condition", A.DECIDE_EXCLUSION, A.NOTIFY_PASSENGERS, "D3 passengers are told only after the exclusion is decided"),
    ("condition", A.DECIDE_EXCLUSION, A.PUBLISH_ASSESSMENT, "D4 the assessment carries the exclusion"),
    ("response", A.DELAY_REPORTED, A.PUBLISH_ASSESSMENT, "D4 every delay gets a published assessment"),
    ("exclude", A.NOTIFY_PASSENGERS, A.NOTIFY_PASSENGERS, "D5 passengers are notified at most once"),
    ("exclude", A.PUBLISH_ASSESSMENT, A.PUBLISH_ASSESSMENT, "D5 one assessment per delay"),
    ("condition", A.PUBLISH_ASSESSMENT, A.DISRUPTION_ASSESSED, "D6 the case ends after the assessment"),
]

CLAIM: List[Rule] = [
    # C1 the order of the checks: validity first (knock-out), then the delay
    ("condition", A.CLAIM_SUBMITTED, A.CHECK_VALIDITY, "C1 a claim is checked after it is submitted"),
    ("condition", A.CHECK_VALIDITY, A.MATCH_CLAIM, "C1 validity is checked before the delay"),
    ("condition", A.CHECK_VALIDITY, A.REJECT_INVALID, "C1"),
    ("condition", A.MATCH_CLAIM, A.DECIDE_GUARANTEE, "C1 coverage is decided on the matched disruption"),
    ("condition", A.DECIDE_GUARANTEE, A.CALC_REFUND, "C1 a refund only for a decided claim"),
    ("condition", A.DECIDE_GUARANTEE, A.REJECT_NOT_COVERED, "C1"),
    ("condition", A.CALC_REFUND, A.PAY_OUT, "C1 the capped amount is calculated before it is paid"),
    # C2 an invalid claim is never assessed or paid
    *[("exclude", A.REJECT_INVALID, t, "C2 an invalid claim stops here")
      for t in (A.MATCH_CLAIM, A.DECIDE_GUARANTEE, A.CALC_REFUND, A.PAY_OUT, A.REJECT_NOT_COVERED)],
    ("exclude", A.MATCH_CLAIM, A.REJECT_INVALID, "C2 a claim that passed validity is not rejected as invalid"),
    # C3 one outcome per claim, and at most one payout
    ("exclude", A.PAY_OUT, A.PAY_OUT, "C3 at most one payout per claim"),
    ("exclude", A.PAY_OUT, A.REJECT_NOT_COVERED, "C3 a paid claim is not rejected"),
    ("exclude", A.REJECT_NOT_COVERED, A.CALC_REFUND, "C3 a rejected claim gets no refund"),
    ("exclude", A.REJECT_NOT_COVERED, A.PAY_OUT, "C3"),
    ("exclude", A.REJECT_INVALID, A.REJECT_INVALID, "C3 rejected once"),
    ("exclude", A.REJECT_NOT_COVERED, A.REJECT_NOT_COVERED, "C3"),
    # C4 a matched claim is decided, and a covered claim is paid, before the passenger hears the decision
    ("response", A.MATCH_CLAIM, A.DECIDE_GUARANTEE, "C4 a matched claim must be decided"),
    ("response", A.CALC_REFUND, A.PAY_OUT, "C4 a covered claim must be paid"),
    ("milestone", A.DECIDE_GUARANTEE, A.SEND_DECISION, "C4 no decision is sent while coverage is open"),
    ("milestone", A.PAY_OUT, A.SEND_DECISION, "C4 no decision is sent while the payout is open"),
    # C5 every claim gets one decision sent to the passenger
    ("response", A.CLAIM_SUBMITTED, A.SEND_DECISION, "C5 every claim gets a decision"),
    ("condition", A.CHECK_VALIDITY, A.SEND_DECISION, "C5 no decision before the claim is checked"),
    ("exclude", A.SEND_DECISION, A.SEND_DECISION, "C5 one decision per claim"),
    ("condition", A.SEND_DECISION, A.CLAIM_DECIDED, "C5 the case ends after the decision is sent"),
]

APPEAL: List[Rule] = [
    ("condition", A.APPEAL_RECEIVED, A.RETRIEVE_CLAIM, "P1 the claim is retrieved for a received appeal"),
    ("condition", A.RETRIEVE_CLAIM, A.REVIEW_APPEAL, "P1 the case worker sees the claim and its evidence"),
    ("condition", A.REVIEW_APPEAL, A.CALC_REFUND, "P2 no refund without a person reviewing the appeal"),
    ("condition", A.CALC_REFUND, A.PAY_OUT, "P2 the capped amount is calculated before it is paid"),
    ("response", A.CALC_REFUND, A.PAY_OUT, "P3 an upheld appeal must be paid"),
    ("exclude", A.PAY_OUT, A.PAY_OUT, "P3 at most one payout per appeal"),
    ("milestone", A.PAY_OUT, A.SEND_APPEAL_DECISION, "P3 no decision is sent while the payout is open"),
    ("response", A.APPEAL_RECEIVED, A.SEND_APPEAL_DECISION, "P4 every appeal gets a decision"),
    ("condition", A.REVIEW_APPEAL, A.SEND_APPEAL_DECISION, "P4 the decision follows the review"),
    ("exclude", A.SEND_APPEAL_DECISION, A.SEND_APPEAL_DECISION, "P4 one decision per appeal"),
    ("condition", A.SEND_APPEAL_DECISION, A.APPEAL_DECIDED, "P4 the case ends after the decision is sent"),
]

# file name -> (title, layout, rules, exported log). The layout places each event (top left corner of a 130 x 150
# box): the main path left to right in the middle, a branch that only some cases take above it, and the outcome
# every case must reach below it. Within that, the positions were tuned for the fewest arrow crossings, corners and
# small steps, even spacing in a row, and a compact drawing (scored with routes() and tangles()).
GRAPHS = {
    "assess-disruption": ("Assess disruption - compliance rules", {
        A.NOTIFY_PASSENGERS: (450, 20),
        A.DELAY_REPORTED: (40, 240), A.COLLECT_DISRUPTION: (240, 240), A.DECIDE_EXCLUSION: (450, 240),
        A.PUBLISH_ASSESSMENT: (380, 480), A.DISRUPTION_ASSESSED: (580, 480),
    }, ASSESS, "delay-cases-camunda.xes"),
    "decide-claim": ("Decide claim and pay out - compliance rules", {
        A.REJECT_INVALID: (770, 20), A.REJECT_NOT_COVERED: (1020, 20),
        A.CLAIM_SUBMITTED: (40, 360), A.CHECK_VALIDITY: (240, 360), A.MATCH_CLAIM: (440, 360),
        A.DECIDE_GUARANTEE: (640, 360), A.CALC_REFUND: (870, 360), A.PAY_OUT: (1090, 360),
        A.SEND_DECISION: (580, 640), A.CLAIM_DECIDED: (790, 640),
    }, CLAIM, "claims-camunda.xes"),
    "handle-appeal": ("Handle appeal - compliance rules", {
        A.CALC_REFUND: (400, 20), A.PAY_OUT: (600, 20),
        A.APPEAL_RECEIVED: (40, 240), A.RETRIEVE_CLAIM: (240, 240), A.REVIEW_APPEAL: (450, 240),
        A.SEND_APPEAL_DECISION: (400, 480), A.APPEAL_DECIDED: (600, 480),
    }, APPEAL, "appeals-camunda.xes"),
}


def events_of(layout: dict) -> List[str]:
    return list(layout)


GROUP = {"condition": "conditions", "response": "responses", "exclude": "excludes", "include": "includes",
         "milestone": "milestones"}


def to_xml(path: str, title: str, layout: dict, rules: List[Rule]) -> None:
    """A DCR Solutions file (the dcrgraphs.net format processdoctor opens): all events included, none
    executed or pending, placed as the layout says."""
    events = events_of(layout)
    ids = {label: f"Activity{i}" for i, label in enumerate(events)}
    root = ET.Element("dcrgraph", title=title, dataTypesStatus="hide", filterLevel="-1", insightFilter="false",
                      zoomLevel="-1", formGroupStyle="Normal", formLayoutStyle="Horizontal", graphBG="#f1f6fe",
                      graphType="0", exercise="false", version="1.1")
    spec = ET.SubElement(root, "specification")
    res = ET.SubElement(spec, "resources")
    evs = ET.SubElement(res, "events")
    for i, label in enumerate(events):
        e = ET.SubElement(evs, "event", id=ids[label])
        ET.SubElement(e, "precondition", message="")
        c = ET.SubElement(e, "custom")
        vis = ET.SubElement(c, "visualization")
        x, y = layout[label]
        ET.SubElement(vis, "location", xLoc=str(x), yLoc=str(y))
        ET.SubElement(vis, "size", width="130", height="150")
        ET.SubElement(ET.SubElement(c, "roles"), "role").text = A.ROLES[label]
        for tag in ("groups", "phases"):
            ET.SubElement(ET.SubElement(c, tag), tag[:-1])
        for tag in ("eventType", "eventTypeData", "eventDescription", "purpose", "guide"):
            ET.SubElement(c, tag)
        ET.SubElement(c, "eventScope").text = "private"
        ET.SubElement(c, "insight", use="false")
        ET.SubElement(c, "level").text = "1"
        ET.SubElement(c, "sequence").text = str(i + 1)
        ET.SubElement(c, "costs").text = "0"
        ET.SubElement(c, "eventData")
        ET.SubElement(c, "interfaces")
    ET.SubElement(res, "subProcesses")
    ET.SubElement(ET.SubElement(res, "distribution"), "externalEvents")
    labels = ET.SubElement(res, "labels")
    for label in events:
        ET.SubElement(labels, "label", id=label)
    lm = ET.SubElement(res, "labelMappings")
    for label in events:
        ET.SubElement(lm, "labelMapping", eventId=ids[label], labelId=label)
    ET.SubElement(res, "expressions")
    ET.SubElement(res, "variables")
    ET.SubElement(ET.SubElement(res, "variableAccesses"), "writeAccesses")
    custom = ET.SubElement(res, "custom")
    ET.SubElement(custom, "keywords")
    roles = ET.SubElement(custom, "roles")
    for r in sorted({A.ROLES[label] for label in events}):
        ET.SubElement(roles, "role", description="").text = r
    for tag in ("groups", "phases", "eventTypes", "eventParameters"):
        ET.SubElement(custom, tag)
    ET.SubElement(custom, "graphDetails").text = f"{title} (process 1, Movia travel guarantee, TO-BE)."
    ET.SubElement(custom, "graphDocumentation")
    ET.SubElement(custom, "graphLanguage").text = "en-US"
    ET.SubElement(custom, "domain").text = "process"

    cons = ET.SubElement(spec, "constraints")
    groups = {kind: ET.SubElement(cons, tag) for kind, tag in (
        ("condition", "conditions"), ("response", "responses"), ("coresponse", "coresponces"),
        ("exclude", "excludes"), ("include", "includes"), ("milestone", "milestones"),
        ("update", "updates"), ("spawn", "spawns"))}
    for kind, src, tgt, why in rules:
        ET.SubElement(groups[kind], kind, sourceId=ids[src], targetId=ids[tgt], filterLevel="1",
                      description=why, time="", groups="")

    marking = ET.SubElement(ET.SubElement(root, "runtime"), "marking")
    ET.SubElement(marking, "globalStore")
    ET.SubElement(marking, "executed")
    inc = ET.SubElement(marking, "included")
    for label in events:
        ET.SubElement(inc, "event", id=ids[label])
    ET.SubElement(marking, "pendingResponses")
    ET.indent(root)
    ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)


W, H = 130, 150  # an event's box


def hits(pts: list, layout: dict, ends: tuple) -> List[str]:
    """The events (other than the arrow's own) whose box the polyline passes through."""
    out = []
    for e, (x, y) in layout.items():
        if e not in ends and any(
                x - 4 < ax + (bx - ax) * k / 40 < x + W + 4 and y - 4 < ay + (by - ay) * k / 40 < y + H + 4
                for (ax, ay), (bx, by) in zip(pts, pts[1:]) for k in range(41)):
            out.append(e)
    return out


def routes(layout: dict, rules: List[Rule]) -> List[List[Tuple[float, float]]]:
    """Waypoints of each rule's arrow, all of them horizontal and vertical segments. Events on one row with
    nothing between them are joined side to side; any other arrow leaves its source on the side facing the
    target's row, runs along its own lane in the empty band between the rows, and enters its target from that
    band. Arrows share no segment: they leave a side spread out in the order of where they go, and the lanes in
    a band are ordered to cross as little as possible. An event that excludes itself gets a small loop on a free
    corner."""
    rows = sorted({y for _, y in layout.values()})
    row_of = {e: rows.index(y) for e, (_, y) in layout.items()}
    centre = {e: (x + W / 2, y + H / 2) for e, (x, y) in layout.items()}
    plans = {}  # rule index -> ("side", source side, target side) or ("band", source side, target side, band)
    for i, (_, s, t, _) in enumerate(rules):
        if s == t:
            continue
        rs, rt, (sx, _), (tx, _) = row_of[s], row_of[t], layout[s], layout[t]
        if rs == rt and not any(row_of[e] == rs and min(sx, tx) < x < max(sx, tx) for e, (x, _) in layout.items()):
            plans[i] = ("side", "right", "left") if tx > sx else ("side", "left", "right")
        elif rt > rs:
            plans[i] = ("band", "bottom", "top", rt - 1)  # band g lies between row g and row g + 1
        elif rt < rs:
            plans[i] = ("band", "top", "bottom", rt)
        elif rs + 1 < len(rows):
            plans[i] = ("band", "bottom", "bottom", rs)
        else:
            plans[i] = ("band", "top", "top", rs - 1)

    # where each arrow touches its boxes: spread along the side, in the order of the other end
    port = {}
    by_side = defaultdict(list)
    for i, plan in plans.items():
        _, s, t, _ = rules[i]
        by_side[(s, plan[1])].append((i, 0, t))
        by_side[(t, plan[2])].append((i, 1, s))
    for (e, side), uses in by_side.items():
        x, y = layout[e]
        horizontal = side in ("top", "bottom")
        uses.sort(key=lambda u: (centre[u[2]][0 if horizontal else 1], u[0]))
        for k, (i, end, _) in enumerate(uses):
            f = (k + 1) / (len(uses) + 1)
            port[(i, end)] = ((x + W * f, y + (0 if side == "top" else H)) if horizontal
                              else (x + (W if side == "right" else 0), y + H * f))

    # an arrow that is alone on a side moves its end there to line up with its other end, so it runs straight
    for i, plan in plans.items():
        if plan[0] != "band":
            continue
        _, s, t, _ = rules[i]
        for end, (e, side), other in ((1, (t, plan[2]), 0), (0, (s, plan[1]), 1)):
            x = layout[e][0]
            ox = port[(i, other)][0]
            if len(by_side[(e, side)]) == 1 and x + 12 <= ox <= x + W - 12:
                port[(i, end)] = (ox, port[(i, end)][1])
                break

    def geometry(lanes: dict) -> dict:
        out = {}
        for i, plan in plans.items():
            (ax, ay), (bx, by) = port[(i, 0)], port[(i, 1)]
            if plan[0] == "side":
                mid = (ax + bx) / 2
                out[i] = [(ax, ay), (bx, by)] if ay == by else [(ax, ay), (mid, ay), (mid, by), (bx, by)]
            else:
                lane = lanes[i]
                out[i] = [(ax, ay), (bx, by)] if ax == bx else [(ax, ay), (ax, lane), (bx, lane), (bx, by)]
        return out

    bands = defaultdict(list)
    for i, plan in plans.items():
        if plan[0] == "band":
            bands[plan[3]].append(i)

    def lanes_for(order: dict) -> dict:
        lanes = {}
        for g, members in order.items():
            # 30 clear of both rows, so every arrow meets its box in a vertical stub longer than its end marker
            top, bottom = rows[g] + H + 30, rows[g + 1] - 30
            for k, i in enumerate(members):
                lanes[i] = (top + bottom) / 2 if len(members) == 1 else top + (bottom - top) * k / (len(members) - 1)
        return lanes

    order = {g: sorted(m, key=lambda i: min(port[(i, 0)][0], port[(i, 1)][0])) for g, m in bands.items()}
    best = tangles(geometry(lanes_for(order)).values())
    improved = True
    while improved:  # swap neighbouring lanes while that untangles anything
        improved = False
        for g, members in order.items():
            for k in range(len(members) - 1):
                members[k], members[k + 1] = members[k + 1], members[k]
                score = tangles(geometry(lanes_for(order)).values())
                if score < best:
                    best, improved = score, True
                else:
                    members[k], members[k + 1] = members[k + 1], members[k]
    drawn = geometry(lanes_for(order))
    ends = [p for pts in drawn.values() for p in (pts[0], pts[-1])]
    return [drawn[i] if i in drawn else self_loop(layout[s], ends) for i, (_, s, _, _) in enumerate(rules)]


def tangles(paths) -> int:
    """How many times the arrows cross each other, with a segment two arrows share counting ten times."""
    segs = [(n, a, b) for n, pts in enumerate(paths) for a, b in zip(pts, pts[1:])]
    count = 0
    for k, (n, (ax, ay), (bx, by)) in enumerate(segs):
        for m, (cx, cy), (dx, dy) in segs[k + 1:]:
            if n == m:
                continue
            if ax == bx and cy == dy and min(cx, dx) < ax < max(cx, dx) and min(ay, by) < cy < max(ay, by):
                count += 1
            elif ay == by and cx == dx and min(ax, bx) < cx < max(ax, bx) and min(cy, dy) < ay < max(cy, dy):
                count += 1
            elif ax == bx == cx == dx and max(min(ay, by), min(cy, dy)) < min(max(ay, by), max(cy, dy)):
                count += 10
            elif ay == by == cy == dy and max(min(ax, bx), min(cx, dx)) < min(max(ax, bx), max(cx, dx)):
                count += 10
    return count


def self_loop(box: tuple, ends: list) -> List[Tuple[float, float]]:
    """A small loop out of the top or bottom edge and back into the side, on the first corner (top right, bottom
    right, top left, bottom left) where no other arrow starts or ends."""
    x, y = box
    for cx, cy in ((x + W, y), (x + W, y + H), (x, y), (x, y + H)):
        hx, vy = (-30 if cx > x else 30), (30 if cy == y else -30)  # along the top/bottom edge, down/up the side
        out_x, out_y = (24 if cx > x else -24), (-24 if cy == y else 24)  # how far the loop stands off the box
        loop = [(cx + hx, cy), (cx + hx, cy + out_y), (cx + out_x, cy + out_y), (cx + out_x, cy + vy), (cx, cy + vy)]
        if all(abs(ex - lx) + abs(ey - ly) > 40 for ex, ey in ends for lx, ly in (loop[0], loop[-1])):
            return loop
    return loop


def crossings(layout: dict, rules: List[Rule]) -> List[str]:
    """Arrows that pass through the box of an event they do not join, and how often arrows cross."""
    paths = routes(layout, rules)
    found = [f"{kind} {s} -> {t} crosses {e}" for (kind, s, t, _), pts in zip(rules, paths)
             for e in hits(pts, layout, (s, t))]
    return found + [f"{tangles(paths)} arrow crossings"]


def to_editor_xml(path: str, layout: dict, rules: List[Rule]) -> None:
    """The same graph as processdoctor's own editor (DCR-JS) saves it, with the arrows routed by routes()."""
    events = events_of(layout)
    ids = {label: f"Event_{i}" for i, label in enumerate(events)}
    ET.register_namespace("dcr", "http://tk/schema/dcr")
    ET.register_namespace("dcrDi", "http://tk/schema/dcrDi")
    ET.register_namespace("dc", "http://www.omg.org/spec/DD/20100524/DC")
    dcr, di, dc = "{http://tk/schema/dcr}", "{http://tk/schema/dcrDi}", "{http://www.omg.org/spec/DD/20100524/DC}"
    root = ET.Element(dcr + "definitions")
    graph = ET.SubElement(root, dcr + "dcrGraph", id="dcrGraph")
    for label in events:
        ET.SubElement(graph, dcr + "event", id=ids[label], role=A.ROLES[label], description=label, included="true",
                      executed="false", pending="false", enabled="false")
    for i, (kind, s, t, _) in enumerate(rules):
        ET.SubElement(graph, dcr + "relation", id=f"Relation_{i}", type=kind, sourceRef=ids[s], targetRef=ids[t])
    plane = ET.SubElement(ET.SubElement(root, di + "dcrRootBoard", id="RootBoard"), di + "dcrPlane", id="Plane",
                          boardElement="dcrGraph")
    for label in events:
        x, y = layout[label]
        shape = ET.SubElement(plane, di + "dcrShape", id=ids[label] + "_di", boardElement=ids[label])
        ET.SubElement(shape, dc + "Bounds", x=str(x), y=str(y), width=str(W), height=str(H))
    for i, pts in enumerate(routes(layout, rules)):
        rel = ET.SubElement(plane, di + "relation", id=f"Relation_{i}_di", boardElement=f"Relation_{i}")
        for px, py in pts:
            ET.SubElement(rel, di + "waypoint", x=str(round(px)), y=str(round(py)))
    ET.indent(root)
    ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)


def replay(rules: List[Rule], events: List[str], trace: List[str]) -> List[str]:
    """Standard DCR semantics from the initial marking; returns the violations (empty = accepted)."""
    rel: Dict[str, Dict[str, Set[str]]] = {k: defaultdict(set) for k in GROUP}
    for kind, s, t, _ in rules:
        rel[kind][s].add(t)
    executed, included, pending = set(), set(events), set()
    problems = []
    for i, e in enumerate(trace):
        if e not in included:
            problems.append(f"'{e}' excluded" if e in events else f"'{e}' not in the graph")
            if e not in events:
                continue
        blockers = [c for c, ts in rel["condition"].items() if e in ts and c in included and c not in executed]
        blockers += [m for m, ts in rel["milestone"].items() if e in ts and m in included and m in pending]
        problems += [f"'{e}' before '{b}'" for b in blockers]
        executed.add(e)
        pending.discard(e)
        pending |= rel["response"][e]
        included -= rel["exclude"][e]
        included |= rel["include"][e]
    problems += [f"'{p}' still pending at the end" for p in sorted(pending & included)]
    return problems


def check(log_dir: str) -> None:
    for name, (_, layout, rules, log) in GRAPHS.items():
        events = events_of(layout)
        path = os.path.join(log_dir, log)
        if not os.path.exists(path):
            print(f"{name}: no {log}")
            continue
        traces = read_xes(path)
        kinds, bad = Counter(), 0
        for t in traces:
            p = replay(rules, events, [e["name"] for e in t["events"]])
            bad += bool(p)
            kinds.update(p)
        variants = len({tuple(e["name"] for e in t["events"]) for t in traces})
        print(f"{name}: {len(traces)} traces, {variants} variants, {bad} violating")
        shared = len(traces) - len({t["id"] for t in traces})
        if shared:  # processdoctor would merge them into one case, so its result would differ from this one
            print(f"  warning: {shared} traces share a name with another; export again with unique case ids")
        for k, n in kinds.most_common():
            print(f"  {n:5} {k}")


def main() -> None:
    for name, (title, layout, rules, _) in GRAPHS.items():
        events = events_of(layout)
        assert all(s in events and t in events for _, s, t, _ in rules), name
        to_xml(os.path.join(OUT, f"{name}.rules.dcr.xml"), title, layout, rules)
        to_editor_xml(os.path.join(OUT, f"{name}.rules.editor.xml"), layout, rules)
        print(f"{name}.rules.dcr.xml, .rules.editor.xml: {len(events)} events, {len(rules)} relations")
        for c in crossings(layout, rules):
            print("  layout: " + c)
    if sys.argv[1:2] == ["--check"]:
        check(sys.argv[2] if len(sys.argv) > 2 else os.path.join(HERE, "..", "out"))


if __name__ == "__main__":
    main()
