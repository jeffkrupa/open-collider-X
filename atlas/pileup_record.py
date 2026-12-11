#!/usr/bin/env python
"""Record of the pileup that each signal event got in the ATLAS digitisation, as a small flat ROOT file that uproot reads.

    python atlas/pileup_record.py --rdo tmp.RDO* --out pileup_record.root --seed 150000 --nevents 200 --hits HITS.pool.root \
           [--pool-dir <pool directory>] --pool <pool HITS files, in the order given to the digitisation> [--no-split] [--job-number N] [--random-mu]

Run inside the Athena environment (asetup), after Reco_tf.py: the RDO is the only file that holds the list of pool events
(container PileUpEventInfo); it is a temporary file of the chain and neither AOD nor DAOD_PHYSLITE keeps the list. Reco_tf.py
leaves the RDO as one file per digitisation sub-job and worker process (tmp.RDO_ExecutorStep<s>_<k>, not merged); all are read.
Reading uses ROOT only (TTree::Draw on the stored class descriptions), writing too.

Output, tree "pileup", one entry per signal event (in the order of the RDO files):
  event, run, lumiBlock, bcid       of the signal event as digitised (lumi block and bcid are set by the digitisation)
  lumiBlock_sim                     its lumi block in the signal HITS file (the simulation's beam-spot interval is lumiBlock_sim / 1000,
                                    the digitisation's lumiBlock / 1000; they differ for events near the boundaries of the four
                                    sub-jobs when the HITS file is not in the order the simulation numbered its lumi blocks).
                                    The digitisation takes the events in HITS order: the sub-job, the pool events and the mu of
                                    an event follow from its position there. With more than 1 simulation thread that order
                                    depends on the threads' timing, so a repeat of the job (same seed) gives the same values to
                                    other events; with 1 thread a repeat is identical
  mu, mu_actual                     averageInteractionsPerCrossing (the value sampled from the campaign profile for this event's
                                    lumi block) and actualInteractionsPerCrossing; both are also in AOD and DAOD_PHYSLITE
  mixture_lo, mixture_hi            pileUpMixtureID (a hash of the sub-event list made by the digitisation, kept in the AOD)
  n_pileup, n_intime                pool events overlaid in all crossings / in the signal crossing
  pu_event  (vector<ULong64_t>)     event number of every pool event overlaid, in the order they were read from the pool
  pu_time   (vector<short>)         its bunch crossing as a time in ns relative to the signal (0 = in time, -800 .. +150)
  pos_first (Long64_t)              position in the pool (0-based, counted in the order of --pool) of the first pool event of
                                    this signal event; -1 if --pool was not given or the list is not what a serial job reads
Tree "job", one entry: seed, job_number, n_events, split (1: four beam-spot sub-jobs), pool_events, n_other_beamspot (signal
  events digitised in another beam-spot interval than they were simulated in), pool_file (names),
  pool_file_events, start (pool position at which each sub-job began), random_mu (1: the mu of each event was drawn at
  random from the profile, --random-mu; 0: the release's slices by job number), expected_mu (the mu values this job must
  have, one per event, sorted), profile_mu / profile_events (the whole campaign profile), check_events, check_mu, check_pool
  (1 passed, 0 failed, -1 not done).

The file is written as <out>.part and gets its name only after the checks: if one fails (exit status 1) it is left as
<out>.failed, for diagnosis, and no <out> exists, so that a rerun of the chain in the same directory (which runs this tool
when <out> is missing) cannot pass on a record whose check failed.

Checks:
  events  the RDO holds exactly --nevents signal events, each once
  mu      the sampled mu values are, as a set with multiplicities, the ones this job must have (computed here with the
          release's own functions, as RunDependentSimComps.PileUpUtils.generatePileUpProfile does): with --random-mu (the
          chain, atlas/python/MultiDetPileup.random_mu) the draw per event with the seed of each sub-job; without it the
          slice of the profile that the release assigns to this job number, number of events and split
  pool    (with --hits and --pool) every sub-job read the pool in sequence, from the start position that
          atlas/python/MultiDetPileup.py sets for this seed, each signal event taking the next n_pileup pool events in the
          order of the signal HITS file. If this holds, (pool file list, seed, number of events, order of the signal HITS
          file) reproduce the choice; the HITS order is not fixed by the seed when the simulation ran with several threads.
"""
import argparse, array, os, sys
import ROOT

ROOT.gROOT.SetBatch(True)
ROOT.gErrorIgnoreLevel = ROOT.kError
PROFILE = "RunDependentSimData.PileUpProfile_run470000_MC23e_MultiBeamspot"   # the profile of Campaigns.MC23e
SPLIT = "Campaigns.BeamspotSplitMC23e"


def draw(t, exprs):
    """columns (lists of float) of TTree::Draw over all entries; vector expressions are flattened"""
    e = ":".join(exprs)
    n = t.Draw(e, "", "goff")
    if n < 0: raise RuntimeError(f"cannot read {e}")
    if n > t.GetEstimate(): t.SetEstimate(n + 1); n = t.Draw(e, "", "goff")
    cols = [t.GetVal(i) for i in range(len(exprs))]
    return [[c[k] for k in range(n)] for c in cols]


def open_tree(path):
    f = ROOT.TFile.Open(path)
    if not f or f.IsZombie(): raise RuntimeError(f"cannot open {path}")
    t = f.Get("CollectionTree")
    if not t: raise RuntimeError(f"no CollectionTree in {path}")
    return f, t


def aux_names(t):
    """(static EventInfo aux branch, its dynamic prefix, static PileUpEventInfo aux branch or None); the names carry the type in
    HITS/RDO ('xAOD::EventAuxInfo_v3_EventInfoAux.') and not in AOD/DAOD ('EventInfoAux.')"""
    b = [x.GetName() for x in t.GetListOfBranches()]
    ei = [x for x in b if x.endswith("EventInfoAux.") and not x.endswith("PileUpEventInfoAux.")]
    pu = [x for x in b if x.endswith("PileUpEventInfoAux.")]
    if len(ei) != 1: raise RuntimeError(f"expected one EventInfoAux. branch, found {ei}")
    return ei[0], ei[0][:-1] + "Dyn.", (pu[0] if pu else None)


def event_numbers(path, lumi=False):
    """event numbers of a HITS file in file order (lumi=True: also their lumi blocks)"""
    f, t = open_tree(path); ei, _, _ = aux_names(t)
    ev, lb = ([int(x) for x in c] for c in draw(t, [ei + "eventNumber", ei + "lumiBlock"]))
    f.Close(); return (ev, lb) if lumi else ev


def read_rdo(paths):
    """list of per-event dicts from the RDO file(s), in file order"""
    events = []
    for path in paths:
        f = ROOT.TFile.Open(path)
        if not f or f.IsZombie(): raise RuntimeError(f"cannot open {path}")
        t = f.Get("CollectionTree")
        if not t or t.GetEntries() == 0:   # the parent process of a multi-process digitisation writes a file without events
            print(f"[pileup_record] {path}: no events, skipped"); f.Close(); continue
        ei, dyn, pu = aux_names(t); n = int(t.GetEntries())
        if pu is None: raise RuntimeError(f"{path}: no PileUpEventInfo container (not an RDO of a pileup digitisation)")
        run, lb, ev, bcid = draw(t, [ei + "runNumber", ei + "lumiBlock", ei + "eventNumber", ei + "bcid"])
        mu, mua = draw(t, [dyn + "averageInteractionsPerCrossing", dyn + "actualInteractionsPerCrossing"])
        if not (len(run) == len(mu) == n): raise RuntimeError(f"{path}: {n} entries but {len(run)} / {len(mu)} values read")
        st, sty, sidx, sent = draw(t, [dyn + "subEventTime", dyn + "subEventType", dyn + "subEventLink.m_persIndex", "Entry$"])
        pev, pent = draw(t, [pu + "eventNumber", "Entry$"])
        if len(st) != len(pev): raise RuntimeError(f"{path}: {len(st)} sub-event times but {len(pev)} PileUpEventInfo entries")
        mix = [(0, 0)] * n   # 64-bit values: read exactly, not through Draw (doubles)
        try:
            lo, hi = array.array("Q", [0]), array.array("Q", [0])
            t.SetBranchStatus("*", 0)
            for name, buf in ((dyn + "pileUpMixtureIDLowBits", lo), (dyn + "pileUpMixtureIDHighBits", hi)):
                t.SetBranchStatus(name, 1); t.SetBranchAddress(name, buf)
            mix = []
            for i in range(n): t.GetEntry(i); mix.append((int(lo[0]), int(hi[0])))
        except Exception as e: print(f"[pileup_record] pileUpMixtureID not read ({e})")
        rows = [dict(event=int(ev[i]), run=int(run[i]), lumiBlock=int(lb[i]), bcid=int(bcid[i]), mu=float(mu[i]), mu_actual=float(mua[i]),
                     mixture=mix[i], pu_event=[], pu_time=[], signal=0) for i in range(n)]
        first = {}   # entry -> index of its first sub-event in the flattened lists (both lists are entry-ordered)
        for k, e in enumerate(pent): first.setdefault(int(e), k)
        for k in range(len(st)):
            e = int(sent[k])
            if int(pent[k]) != e or int(sidx[k]) != k - first[e]: raise RuntimeError(f"{path}: sub-event {k} of entry {e} is not element {k - first[e]} of PileUpEventInfo")
            if int(sty[k]) == 0: rows[e]["signal"] += 1; continue   # xAOD::EventInfo::Signal: the signal event itself
            rows[e]["pu_event"].append(int(pev[k])); rows[e]["pu_time"].append(int(st[k]))
        f.Close(); events += rows
    return events


def split_counts(nevents):
    from PyJobTransforms.trfExeStepTools import loadSplitConfig
    steps, fractions = loadSplitConfig(SPLIT)
    counts = [round(nevents * x) for x in fractions[:-1]]; counts.append(nevents - sum(counts))
    return counts


def expected_slice(job_number, nevents, split, random_seed=None):
    """(sorted mu values the release assigns to this job, profile rows) -- as PileUpUtils.generatePileUpProfile does.
    random_seed (the job's seed): the draw per event of MultiDetPileup.random_mu; None: the slices by job number"""
    from importlib import import_module
    from RunDependentSimComps.RunDependentMCTaskIterator import getRunLumiInfoFragment, getRandomlySampledRunLumiInfoFragment
    prof = import_module(PROFILE).setupProfile(None)
    parts = [(prof, nevents)] if not split else [([x for x in prof if x.get("step") == s], n) for s, n in enumerate(split_counts(nevents))]
    if random_seed is not None:
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "python"))
        from MultiDetPileup import mu_seed
    mu = []
    for s, (task, n) in enumerate(parts):
        if n < 1: continue
        if random_seed is not None: rows = getRandomlySampledRunLumiInfoFragment(jobnumber=mu_seed(random_seed, s), task=task, maxEvents=n, totalEvents=nevents, skipEvents=0)
        else: rows = getRunLumiInfoFragment(jobnumber=job_number - 1, task=task, maxEvents=n, totalEvents=nevents, skipEvents=0)
        for x in rows: mu += [float(x["mu"])] * int(x["evts"])
    return sorted(mu), prof


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--rdo", nargs="+", required=True); ap.add_argument("--out", required=True)
    ap.add_argument("--seed", type=int, required=True); ap.add_argument("--job-number", type=int, help="default: the seed")
    ap.add_argument("--nevents", type=int); ap.add_argument("--no-split", action="store_true")
    ap.add_argument("--random-mu", action="store_true", help="the job drew the mu of each event at random (MultiDetPileup.random_mu, seed --seed)")
    ap.add_argument("--hits"); ap.add_argument("--pool", nargs="*", default=[]); ap.add_argument("--start", type=int, nargs="*", help="pool start of each sub-job (default: MultiDetPileup.pool_start)")
    ap.add_argument("--pool-dir", help="the pool files are named relative to this directory in the record (default: their base names)")
    ap.add_argument("--read", default="", help="ATLAS_PILEUP_READ of the job (atlas/python/MultiDetPileup.py parse_read): how the sub-jobs went through the pool")
    a = ap.parse_args()
    pool_names = [os.path.relpath(p, a.pool_dir) if a.pool_dir else os.path.basename(p) for p in a.pool]
    job = a.job_number if a.job_number is not None else a.seed; split = not a.no_split
    ev = read_rdo(a.rdo); n = len(ev); nreq = a.nevents if a.nevents is not None else n
    ok = {"events": -1, "mu": -1, "pool": -1}; msg = []

    numbers = [e["event"] for e in ev]
    ok["events"] = int(n == nreq and len(set(numbers)) == n and all(e["signal"] == 1 for e in ev))
    if not ok["events"]: msg.append(f"events: {n} in the RDO ({len(set(numbers))} distinct), {nreq} expected")

    exp, prof = [], []
    try:
        exp, prof = expected_slice(job, nreq, split, a.seed if a.random_mu else None)
        got = sorted(e["mu"] for e in ev)
        ok["mu"] = int(len(got) == len(exp) and all(abs(x - y) < 1e-3 for x, y in zip(got, exp)))
        if not ok["mu"]: msg.append(f"mu: sampled {got[:5]}..{got[-5:]} (n={len(got)}), expected for {'the random draw of seed ' + str(a.seed) if a.random_mu else 'job number ' + str(job)} {exp[:5]}..{exp[-5:]} (n={len(exp)})")
    except ImportError as e: print(f"[pileup_record] expected mu slice not computed (no Athena release here: {e})")

    pool_ev, pool_n, starts = [], [], []
    for e in ev: e["pos_first"] = -1; e["lumiBlock_sim"] = -1
    if a.hits:   # beam-spot interval of the simulation (its lumi block / 1000) against the one of the digitisation: information, not a check
        hev, hlb = event_numbers(a.hits, lumi=True); sim_lb = dict(zip(hev, hlb))
        for e in ev: e["lumiBlock_sim"] = sim_lb.get(e["event"], -1)
    other = sum(1 for e in ev if e["lumiBlock_sim"] >= 0 and e["lumiBlock_sim"] // 1000 != e["lumiBlock"] // 1000)
    if a.pool and a.hits:
        for p in a.pool: x = event_numbers(p); pool_n.append(len(x)); pool_ev += x
        npool = len(pool_ev); order = {e: i for i, e in enumerate(hev)}
        counts = split_counts(nreq) if split else [nreq]
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "python"))
        from MultiDetPileup import pool_start, parse_read, read_plan
        order_, thin_ = parse_read(a.read); first_of = [sum(pool_n[:i]) for i in range(len(pool_n))]
        if a.start: starts = list(a.start)
        elif order_ == "seq" and not thin_: starts = [pool_start(a.seed, s, npool) for s in range(len(counts))]
        else: starts = []                                    # the plan of atlas/python/MultiDetPileup.py read_plan, not one start position

        def stream(s):
            """positions (in the order of --pool) of the pool events that sub-job s reads, in order"""
            if a.start:
                pos = starts[s] if s < len(starts) else 0
                while True: yield pos % npool; pos += 1
            else:
                for fi, e in read_plan(a.seed, s, pool_n, a.read): yield first_of[fi] + e

        by = sorted(ev, key=lambda e: order.get(e["event"], 1 << 62)); bad = []; k = 0
        for s, c in enumerate(counts):
            it = stream(s)
            for e in by[k:k + c]:
                want = [next(it) for _ in range(len(e["pu_event"]))]
                if [pool_ev[p] for p in want] == e["pu_event"]: e["pos_first"] = want[0] if want else -1
                else: bad.append(e["event"])
            k += c
        ok["pool"] = int(not bad and k == n)
        if not ok["pool"]: msg.append(f"pool: {len(bad)} of {n} signal events do not hold the pool events of " + (f"a sequential read from the start positions {starts}" if starts else f"the reading plan '{a.read}' (MultiDetPileup.read_plan)") + f" (first: events {bad[:8]})")

    part, failed = a.out + ".part", a.out + ".failed"   # <out> itself only after the checks (see the top)
    for p in (a.out, failed):
        if os.path.exists(p): os.remove(p)
    fo = ROOT.TFile.Open(part, "RECREATE"); t = ROOT.TTree("pileup", "pileup of each signal event (ATLAS digitisation)")
    if not fo or fo.IsZombie(): raise RuntimeError(f"cannot write {part}")
    Q = lambda: array.array("Q", [0]); I = lambda: array.array("i", [0]); F = lambda: array.array("f", [0.]); L = lambda: array.array("q", [0])
    b = dict(event=Q(), run=I(), lumiBlock=I(), lumiBlock_sim=I(), bcid=I(), mu=F(), mu_actual=F(), mixture_lo=Q(), mixture_hi=Q(), n_pileup=I(), n_intime=I(), pos_first=L())
    code = dict(event="l", run="I", lumiBlock="I", lumiBlock_sim="I", bcid="I", mu="F", mu_actual="F", mixture_lo="l", mixture_hi="l", n_pileup="I", n_intime="I", pos_first="L")
    for k, v in b.items(): t.Branch(k, v, f"{k}/{code[k]}")
    vev = ROOT.std.vector("unsigned long long")(); vt = ROOT.std.vector("short")(); t.Branch("pu_event", vev); t.Branch("pu_time", vt)
    for e in ev:
        b["event"][0] = e["event"]; b["run"][0] = e["run"]; b["lumiBlock"][0] = e["lumiBlock"]; b["lumiBlock_sim"][0] = e["lumiBlock_sim"]; b["bcid"][0] = e["bcid"]; b["mu"][0] = e["mu"]; b["mu_actual"][0] = e["mu_actual"]
        b["mixture_lo"][0], b["mixture_hi"][0] = e["mixture"]; b["n_pileup"][0] = len(e["pu_event"]); b["n_intime"][0] = sum(1 for x in e["pu_time"] if x == 0); b["pos_first"][0] = e["pos_first"]
        vev.clear(); vt.clear()
        for x in e["pu_event"]: vev.push_back(x)
        for x in e["pu_time"]: vt.push_back(x)
        t.Fill()
    t.Write()
    j = ROOT.TTree("job", "the job's pileup settings, its slice of the profile and the checks")
    jb = dict(seed=Q(), job_number=Q(), n_events=I(), split=I(), random_mu=I(), pool_events=I(), n_other_beamspot=I(), check_events=I(), check_mu=I(), check_pool=I()); jc = dict(seed="l", job_number="l")
    for k, v in jb.items(): j.Branch(k, v, f"{k}/{jc.get(k, 'I')}")
    jb["seed"][0] = a.seed; jb["job_number"][0] = job; jb["n_events"][0] = n; jb["split"][0] = int(split); jb["random_mu"][0] = int(a.random_mu); jb["pool_events"][0] = len(pool_ev); jb["n_other_beamspot"][0] = other
    jb["check_events"][0] = ok["events"]; jb["check_mu"][0] = ok["mu"]; jb["check_pool"][0] = ok["pool"]
    vecs = dict(start=("int", starts), pool_file_events=("int", pool_n), expected_mu=("float", exp), profile_mu=("float", [float(x["mu"]) for x in prof]),
                profile_events=("int", [int(x["evts"]) for x in prof]), pool_file=("string", pool_names))
    keep = []
    for k, (typ, vals) in vecs.items():
        v = ROOT.std.vector(typ)(); keep.append(v)
        for x in vals: v.push_back(x)
        j.Branch(k, v)
    j.Fill(); j.Write(); fo.Close()
    final = failed if msg else a.out; os.replace(part, final)

    mus = [e["mu"] for e in ev]; npu = [len(e["pu_event"]) for e in ev]
    print(f"[pileup_record] {n} signal events, mu {min(mus):.1f}..{max(mus):.1f} mean {sum(mus) / n:.2f}; pool events per signal event {min(npu)}..{max(npu)} mean {sum(npu) / n:.0f}, "
          f"{sum(npu)} in all; pool {len(pool_ev)} events in {len(a.pool)} files, sub-job starts {starts}; {other} events digitised in another beam-spot interval than simulated; wrote {final} ({os.path.getsize(final)} bytes)")
    print("[pileup_record] checks: " + ", ".join(f"{k} {'passed' if v == 1 else 'FAILED' if v == 0 else 'not done'}" for k, v in ok.items()))
    for m in msg: print(f"[pileup_record] FAILED {m}")
    if msg: print(f"[pileup_record] a check failed: the record is left as {failed}, there is no {a.out}")
    return 1 if msg else 0


if __name__ == "__main__": sys.exit(main())
