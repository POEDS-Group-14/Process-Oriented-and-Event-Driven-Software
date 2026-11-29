"""Generate the DCR compliance rules of the TO-BE processes for processdoctor.compute.dtu.dk.

  uv run --project service python tools/build_to_be_dcr.py
      -> models/to-be/<process>.rules.dcr.xml, one graph per executable process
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

# file name -> (title, layout, rules, exported log). The layout is rows of events (None leaves a column empty), as
# in the BPMN models: the main path in the first row; the alternatives in the second, under the step they replace,
# and the last steps after it, so the long relations to them do not run through the boxes in between.
GRAPHS = {
    "assess-disruption": ("Assess disruption - compliance rules", [
        [A.DELAY_REPORTED, A.COLLECT_DISRUPTION, A.DECIDE_EXCLUSION, A.NOTIFY_PASSENGERS],
        [None, None, None, None, A.PUBLISH_ASSESSMENT, A.DISRUPTION_ASSESSED]], ASSESS, "delay-cases-camunda.xes"),
    "decide-claim": ("Decide claim and pay out - compliance rules", [
        [A.CLAIM_SUBMITTED, A.CHECK_VALIDITY, A.MATCH_CLAIM, A.DECIDE_GUARANTEE, A.CALC_REFUND, A.PAY_OUT],
        [None, None, A.REJECT_INVALID, None, A.REJECT_NOT_COVERED, None, A.SEND_DECISION, A.CLAIM_DECIDED]],
        CLAIM, "claims-camunda.xes"),
    "handle-appeal": ("Handle appeal - compliance rules", [
        [A.APPEAL_RECEIVED, A.RETRIEVE_CLAIM, A.REVIEW_APPEAL, A.CALC_REFUND, A.PAY_OUT],
        [None, None, None, None, None, A.SEND_APPEAL_DECISION, A.APPEAL_DECIDED]], APPEAL, "appeals-camunda.xes"),
}


def events_of(layout: list) -> List[str]:
    return [label for row in layout for label in row if label]


GROUP = {"condition": "conditions", "response": "responses", "exclude": "excludes", "include": "includes",
         "milestone": "milestones"}


def to_xml(path: str, title: str, layout: list, rules: List[Rule]) -> None:
    """A DCR Solutions file (the dcrgraphs.net format processdoctor opens): all events included, none
    executed or pending, placed as the layout says."""
    events = events_of(layout)
    ids = {label: f"Activity{i}" for i, label in enumerate(events)}
    pos = {label: (col, row) for row, labels in enumerate(layout) for col, label in enumerate(labels) if label}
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
        col, row = pos[label]
        ET.SubElement(vis, "location", xLoc=str(50 + col * 230), yLoc=str(50 + row * 330))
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
        print(f"{name}.rules.dcr.xml: {len(events)} events, {len(rules)} relations")
    if sys.argv[1:2] == ["--check"]:
        check(sys.argv[2] if len(sys.argv) > 2 else os.path.join(HERE, "..", "out"))


if __name__ == "__main__":
    main()
