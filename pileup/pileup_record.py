#!/usr/bin/env python3
"""pileup_record.py <cms/step2_pileup_record.root> [--json out.json] [--list out.txt]

Which pool events each event of a CMS job with pileup (MULTIDET_PILEUP=1, cms/run_cms.sh) was given. Needs only python3 with
ROOT (the pinned LCG view: `source gen/env_lcg.sh; python3 -P pileup/pileup_record.py ...`), no CMSSW: the record file is
read through the class descriptions stored in it, like pileup/pool_ids.py reads the pool files.

The file has one entry per event, in the order step 2 processed them (not the order of the NanoAOD: match by event number).
Per event it holds PileupSummaryInfos_addPileupInfo, read here: for each of the 16 bunch crossings -12..+3 (25 ns apart; 0 is
the event's own crossing) the number of collisions overlaid, the true mean number of interactions the mixer drew for the event
(Pileup_nTrueInt of the NanoAOD; Pileup_nPU is the number of collisions in crossing 0) and run:lumi:event of every pool event
overlaid, in the order the mixer read them. A pool event made by pileup/build_pool.sh has run 1, lumi block = the seed of its
pool job, event number = seed*10000 + k: it is generator event k of that pool job.
(The file also holds CrossingFramePlaybackInfoNew_mix, the same identities in the form the CMSSW mixing module replays.)

Prints a summary. --json writes {"events": [{"run", "lumi", "event", "nTrueInt", "crossings": {"-12": {"n": N, "pool":
[[run, lumi, event], ...]}, ...}}]}; --list writes one line per overlaid pool event:
"<run> <lumi> <event> <crossing> <pool run> <pool lumi> <pool event>". Exit status 1 if the file is not consistent (the
identities of an event do not add up to the collisions of its crossings).
"""
import argparse, json, sys
import ROOT

ROOT.gROOT.SetBatch(True)
ROOT.gErrorIgnoreLevel = ROOT.kError   # no "no dictionary for class" warnings: the classes are read from the file's streamer information


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("record"); ap.add_argument("--json"); ap.add_argument("--list")
    a = ap.parse_args()
    f = ROOT.TFile.Open(a.record)
    if not f or f.IsZombie(): raise RuntimeError(f"cannot open {a.record}")
    t = f.Get("Events")
    if not t: raise RuntimeError(f"no tree Events in {a.record}")
    ps = [b.GetName() for b in t.GetListOfBranches() if b.GetName().startswith("PileupSummaryInfos_addPileupInfo_")]
    if len(ps) != 1: raise RuntimeError(f"expected one PileupSummaryInfos_addPileupInfo branch, found {ps}")
    ps = ps[0] + "obj."
    t.SetEstimate(1000000)

    def cols(entry, *exprs):
        """the values of up to 3 expressions for one entry: a list of rows"""
        m = t.Draw(":".join(exprs), "", "goff", 1, entry)
        v = [t.GetVal(i) for i in range(len(exprs))]
        return [[v[i][k] for i in range(len(exprs))] for k in range(max(m, 0))]

    events, problems = [], []
    for entry in range(int(t.GetEntries())):
        ident = cols(entry, "EventAuxiliary.id_.run_", "EventAuxiliary.id_.luminosityBlock_", "EventAuxiliary.id_.event_")[0]
        bx = cols(entry, ps + "bunchCrossing_", ps + "num_PU_vertices_", ps + "TrueNumInteractions_")
        ids = [[int(x) for x in r] for r in cols(entry, ps + "eventInfo_.run_", ps + "eventInfo_.luminosityBlock_", ps + "eventInfo_.event_")]
        ev = {"run": int(ident[0]), "lumi": int(ident[1]), "event": int(ident[2]), "nTrueInt": float(bx[0][2]) if bx else None, "crossings": {}}
        if sum(int(r[1]) for r in bx) != len(ids):
            problems.append(f"event {ev['event']}: {len(ids)} pool-event identities, {sum(int(r[1]) for r in bx)} collisions in {len(bx)} crossings")
        off = 0
        for r in bx:   # the identities are stored crossing after crossing
            n = int(r[1]); ev["crossings"][str(int(r[0]))] = {"n": n, "pool": ids[off:off + n]}; off += n
        events.append(ev)
    f.Close()

    npool = sum(c["n"] for e in events for c in e["crossings"].values())
    lumis = sorted(set(p[1] for e in events for c in e["crossings"].values() for p in c["pool"]))
    bxs = sorted(set(int(b) for e in events for b in e["crossings"]))
    true = [e["nTrueInt"] for e in events if e["nTrueInt"] is not None]
    print(f"[pileup_record] {a.record}: {len(events)} events, crossings {bxs[0] if bxs else None}..{bxs[-1] if bxs else None}, {npool} pool events overlaid "
          f"({npool / max(len(events), 1):.1f} per event), from {len(lumis)} pool job(s) (lumi blocks {lumis[:8]}{' ...' if len(lumis) > 8 else ''}), "
          f"mean nTrueInt {sum(true) / max(len(true), 1):.2f}, mean collisions in crossing 0 {sum(e['crossings'].get('0', {'n': 0})['n'] for e in events) / max(len(events), 1):.2f}")
    if a.json: open(a.json, "w").write(json.dumps({"file": a.record, "events": events}) + "\n")
    if a.list:
        with open(a.list, "w") as o:
            for e in events:
                for b in sorted(e["crossings"], key=int):
                    for p in e["crossings"][b]["pool"]: o.write(f"{e['run']} {e['lumi']} {e['event']} {b} {p[0]} {p[1]} {p[2]}\n")
    for p in problems: print(f"[pileup_record] INCONSISTENT {p}")
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
