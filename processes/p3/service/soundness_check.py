"""P3 soundness check: explores every reachable state of a dcrgraphs.net DCR model.
Checks: every activity can happen (no dead activities), no deadlocks, and every state can still finish.
Simplifications: time is ignored, data uses sample values (bool: true/false, int: 125 and 1000).
Usage: python soundness_check.py <model.xml>   (needs p3_run_cases.py in the same folder)"""
import sys, importlib.util, os
from collections import deque
here = os.path.dirname(os.path.abspath(__file__))
sp = importlib.util.spec_from_file_location("r", os.path.join(here, "p3_run_cases.py")); r = importlib.util.module_from_spec(sp); sp.loader.exec_module(r)
ev, rels = r.read_model(sys.argv[1]); eng = r.LocalEngine(ev, rels)
vals = lambda e: {"bool": [True, False], "int": [125, 1000]}.get(ev[e]["type"], [None])
key = lambda m: (frozenset(m["inc"]), frozenset(m["ex"]), frozenset(m["pen"]))
start = eng.start(); seen = {key(start): start}; edges = {}; q = deque([start]); fired = set()
while q:
    m = q.popleft(); k = key(m); edges[k] = []
    for e in ev:
        for v in vals(e):
            n = dict(inc=set(m["inc"]), ex=set(m["ex"]), pen=set(m["pen"]))
            if eng.execute(n, e, v) is None:
                fired.add(e); nk = key(n); edges[k].append(nk)
                if nk not in seen: seen[nk] = n; q.append(n)
accepting = {k for k in seen if not (k[2] & k[0])}
can_finish = set(accepting); changed = True
rev = {}
for a, bs in edges.items():
    for b in bs: rev.setdefault(b, set()).add(a)
q = deque(accepting)
while q:
    b = q.popleft()
    for a in rev.get(b, ()):
        if a not in can_finish: can_finish.add(a); q.append(a)
dead = sorted(ev[e]["label"] for e in ev if e not in fired)
deadlocks = [k for k in seen if not edges[k] and k not in accepting]
print(f"{os.path.basename(sys.argv[1])}: {len(ev)} activities, {len(seen)} reachable states")
print("  dead activities:", dead or "none")
print("  deadlocks:", len(deadlocks))
print("  states that can no longer finish:", len(seen) - len(can_finish))
