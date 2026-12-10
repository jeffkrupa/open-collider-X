#!/usr/bin/env python3
"""pool_ids.py [--atlas HITS.pool.root] [--cms step1_gensim.root] [--seed S --nevents N --first-event F] [--json out.json] [--list ids.txt]

Reads the identity (run, luminosity block, event number) of every event of a pileup-pool file, and checks it against what
pileup/build_pool.sh asked for. Needs only python3 with ROOT (the pinned LCG view), no experiment software: both files are read
through the class descriptions stored in them (ATLAS: the EventInfo auxiliary store of CollectionTree; CMS: EventAuxiliary of Events).

With --seed, --nevents and --first-event (build_pool.sh passes them) each file must hold exactly N events numbered
F .. F+N-1, each once, and the CMS events must be in run 1, luminosity block S; otherwise exit status 1. ATLAS run numbers and
lumi blocks are set by the simulation preset and are only reported. Without the three options the script only reports.
--json writes the summary, --list writes one line "<detector> <run> <lumi> <event>" per event (to compare pool jobs).
"""
import argparse, json, os, sys
from collections import Counter
import ROOT

ROOT.gROOT.SetBatch(True)
ROOT.gErrorIgnoreLevel = ROOT.kError   # no "no dictionary for class" warnings: the classes are read from the files' streamer information


def read(path, tree, exprs):
    """-> list of (run, lumi, event), one per entry of the tree"""
    f = ROOT.TFile.Open(path)
    if not f or f.IsZombie(): raise RuntimeError(f"cannot open {path}")
    t = f.Get(tree)
    if not t: raise RuntimeError(f"no tree {tree} in {path}")
    n = int(t.GetEntries()); t.SetEstimate(n + 1)
    if callable(exprs): exprs = exprs(t)
    m = t.Draw(":".join(exprs), "", "goff") if n else 0
    if m != n: raise RuntimeError(f"{path}: {n} entries in {tree} but {m} read with {exprs}")
    v = [t.GetVal(i) for i in range(3)]
    ids = [(int(v[0][k]), int(v[1][k]), int(v[2][k])) for k in range(n)]   # doubles: exact below 2^53
    f.Close()
    return ids


def atlas_exprs(t):
    """the static EventInfo auxiliary store; its branch is '<type>_EventInfoAux.' in EVNT/HITS and 'EventInfoAux.' in xAOD files"""
    b = [x.GetName() for x in t.GetListOfBranches() if x.GetName().endswith("EventInfoAux.")]
    if len(b) != 1: raise RuntimeError(f"expected one EventInfoAux. branch, found {b}")
    return [b[0] + m for m in ("runNumber", "lumiBlock", "eventNumber")]


CMS_EXPRS = ["EventAuxiliary.id_.run_", "EventAuxiliary.id_.luminosityBlock_", "EventAuxiliary.id_.event_"]


def counts(c, cap=40):
    """{value: events} for a Counter; shortened when there are many distinct values"""
    if len(c) <= cap: return {str(k): c[k] for k in sorted(c)}
    return {"distinct": len(c), "min": min(c), "max": max(c), "events_per_value_min": min(c.values()), "events_per_value_max": max(c.values())}


def summarise(path, ids):
    ev = [i[2] for i in ids]
    return {"file": os.path.abspath(path), "bytes": os.path.getsize(path), "events": len(ids), "event_min": min(ev) if ev else None,
            "event_max": max(ev) if ev else None, "distinct_events": len(set(ev)), "distinct_run_lumi_event": len(set(ids)),
            "runs": counts(Counter(i[0] for i in ids)), "lumis": counts(Counter(i[1] for i in ids))}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--atlas"); ap.add_argument("--cms"); ap.add_argument("--json"); ap.add_argument("--list")
    ap.add_argument("--seed", type=int); ap.add_argument("--nevents", type=int); ap.add_argument("--first-event", type=int)
    a = ap.parse_args()
    check = a.seed is not None and a.nevents is not None and a.first_event is not None
    out = {"seed": a.seed, "nevents": a.nevents, "first_event": a.first_event, "checked": check}
    problems, lines = [], []
    for det, path, tree, exprs in (("atlas", a.atlas, "CollectionTree", atlas_exprs), ("cms", a.cms, "Events", CMS_EXPRS)):
        if not path: continue
        ids = read(path, tree, exprs); s = summarise(path, ids); out[det] = s
        lines += [f"{det} {r} {l} {e}" for r, l, e in ids]
        print(f"[pool_ids] {det}: {s['events']} events, numbers {s['event_min']}..{s['event_max']} ({s['distinct_events']} distinct), runs {s['runs']}, lumis {s['lumis']}, {s['bytes']} bytes")
        if not check: continue
        want = set(range(a.first_event, a.first_event + a.nevents))
        if len(ids) != a.nevents: problems.append(f"{det}: {len(ids)} events, expected {a.nevents}")
        if set(i[2] for i in ids) != want or s["distinct_events"] != len(ids):
            problems.append(f"{det}: event numbers are not exactly {a.first_event}..{a.first_event + a.nevents - 1}, each once")
        if det == "cms" and (set(i[0] for i in ids) != {1} or set(i[1] for i in ids) != {a.seed}):
            problems.append(f"cms: run/lumi are not 1/{a.seed} for every event")
    out["problems"] = problems
    if a.json: open(a.json, "w").write(json.dumps(out, indent=1) + "\n")
    if a.list: open(a.list, "w").write("\n".join(lines) + "\n")
    for p in problems: print(f"[pool_ids] MISMATCH {p}")
    if check and not problems: print("[pool_ids] identities as asked")
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
