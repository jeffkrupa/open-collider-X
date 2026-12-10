"""qa.py <run dir> [--out DIR] [--requested N] [--process P] [--rc RC] [--concurrency MODE] [--cpus-used N] [--job-wall S]
                 [--steps "gen atlas cms"] [--allow-missing-timing]
Run it with scripts/qa.sh (python3 with uproot, awkward, numpy, matplotlib from the pinned LCG view).

QA and timing of ONE run (the layout of run_all.sh / of a delivery: gen/, atlas/, cms/, atlas.log, cms.log). condor/job.sh calls it
after the chain, for every run, and delivers its products:
  <out>/timing.json         flat {key: value}, described below           (<out> defaults to the run dir; without --out an
                            existing <run dir>/timing.json is not overwritten, exit status 2: a delivery keeps the job's numbers)
  <out>/qa/*.png            physics plots, ATLAS DAOD_PHYSLITE and CMS NanoAOD, and timing.png
  <out>/qa/checks.json      [{name, passed, value, expectation}]; the exit status is 1 if any check failed, 0 otherwise
The step logs are read with the parsers of scripts/steplogs.py (also used by compare_seeds.py).

Where the numbers come from: the per-step `/usr/bin/time -v` block of <exp>/log.<step> (wall, user+sys, peak RSS of the largest
process of the step, exit status), the Athena / cmsRun event timestamps in the step logs (event loop, start-up), and for the
generator <gen>/gen.time (same, written by gen/run_gen.sh). Steps are discovered from the logs ("=== <step>:" lines of atlas.log
and cms.log, files <exp>/log.<step>), so a step added to the chain appears without a code change; its event loop is only
known for the steps in steplogs.ATLAS_LOGS / CMS_STEPS.

timing.json keys (flat; <S> = "gen", "atlas.<step>" or "cms.<step>", e.g. atlas.2_sim):
  <S>.wall_s, <S>.wall_s_per_event      wall time of the step (includes start-up and shutdown), and divided by the events processed
  <S>.loop_s, <S>.loop_s_per_event      the event loop (null for gen: no event timestamps). Athena: first "start processing event" to
                                        "Application Manager Stopped" (1 s resolution), summed over the step's logs. cmsRun: first "Begin
                                        processing" to the END OF cmsRun (= wall_s - startup_s: its log has no end-of-loop line, so this
                                        includes cmsRun's end-of-job, a few seconds). Per event = / events: in a run of a few events
                                        the first event (lazy initialisation) and that end-of-job dominate it
  <S>.startup_s                         step start to first event (null for gen); +-1 s (the step start is a `date` line). atlas.3_reco
                                        runs two Athena jobs (HITtoRDO, RAWtoALL): the start-up of both, incl. the end of the first
  <S>.cpu_s, <S>.cpu_efficiency         user+sys CPU time of the step and its descendants; cpu_s / (wall_s * threads)
  <S>.threads                           threads the step ran with, read from its log (Athena: "threads = N" / PerfMonMTSvc line; cmsRun:
                                        "setting # threads N"; gen: 1). atlas.1_gen and atlas.4_deriv are serial (1) whatever the job
                                        has: the cores given to the job are cpus_used, the ATLAS setting atlas_threads_env
  <S>.peak_rss_kb                       max RSS of the largest process of the step (time -v). In the concurrent mode an ATLAS and a
                                        CMS step run at the same time: the job needs the sum of the two
  <S>.exit_status                       exit status of the step (time -v); 128 + N if it was killed by signal N
  <S>.out.<file>.bytes, <S>.out.<file>.bytes_per_event   output files of the step that exist, size and size / events. A file has a
                                        fixed part (metadata, branch headers), so a run of a few events overstates the size per event
  events processed = events requested (the generator replaces events it drops, so the chain processes N, see the checks)
  process, seed, events_requested, events_generated, events_atlas, events_cms (events found in DAOD_PHYSLITE / NanoAOD),
  job_wall_s (+ job_wall_source), concurrency (concurrent | sequential | JOB_STEPS list, or "inferred ..." from the logs),
  run_all_rc, cpus_used, atlas_threads_env,
  machine.arch, machine.cpu_model, machine.cpus_logical, machine.cpus_affinity, machine.mem_total_gb,
  machine.cpus_cgroup_quota, machine.mem_cgroup_limit_gb (cgroup v2 limits on this process, e.g. a container's --cpus / --memory;
  null = none found; not read on cgroup v1 hosts), machine.hostname, machine.kernel,
  machine.note   (measured where qa.py runs: right for a job, not for a run analysed later)
  release.athena, release.cmssw, release.scram_arch, release.lcg, release.pythia (versions.env of the repo and the logs),
  repo.commit, repo.provenance_date, repo.uncommitted
Timing completeness (check "timing_complete"): per step wall, wall per event, cpu, efficiency, threads, peak RSS
must be present and positive; loop and start-up present and >= 0 for every step but gen (a 5-event Athena loop can be 0 s at
the 1 s resolution of its log). --allow-missing-timing relaxes this one check only (deliveries made before the instrumentation).
--steps "gen atlas" (condor/job.sh JOB_STEPS): a partial chain; only the experiments named are checked. A run whose events were
replayed (run_all.sh GEN_INPUT_DIR, "generator not run" in gen.log) has no generator step: its gen.* timing is null, not a failure.
"""
import sys, os, re, json, glob, argparse, platform, socket, subprocess, datetime
import numpy as np, uproot, awkward as ak
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))   # python3 -P does not
from steplogs import timev, marks, windows, steps as log_steps

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXPECTED = {"atlas": ["1_gen", "2_sim", "3_reco", "4_deriv"], "cms": ["1_gensim", "2_digiraw", "3_reco", "4_nano"]}
ATLAS_FILE, ATLAS_TREE = "atlas/DAOD_PHYSLITE.out.pool.root", "CollectionTree"
CMS_FILE, CMS_TREE = "cms/step4_nano.root", "Events"

# ---- branch names, read off the stored reference files (DAOD_PHYSLITE with MultiDetPHYSLITE content; NanoAOD with PF candidates, tracks, clusters)
A = dict(event="EventInfoAuxDyn.eventNumber", mu="EventInfoAuxDyn.actualInteractionsPerCrossing",
         trk_theta="InDetTrackParticlesAux.theta", trk_qop="InDetTrackParticlesAux.qOverP",            # pT = sin(theta) / |q/p|, MeV
         cl_e="CaloCalTopoClustersAux.calE", cl_eta="CaloCalTopoClustersAux.calEta",                   # calibrated topocluster, MeV
         pfo_c_pt="GlobalChargedParticleFlowObjectsAux.pt", pfo_c_phi="GlobalChargedParticleFlowObjectsAux.phi",
         pfo_n_pt="GlobalNeutralParticleFlowObjectsAux.pt", pfo_n_phi="GlobalNeutralParticleFlowObjectsAux.phi",
         jet_pt="AnalysisJetsAuxDyn.pt", vtx_type="PrimaryVerticesAuxDyn.vertexType")                  # vertexType 1 = primary, 3 = pile-up, 0 = dummy
CL = ("ECAL", "HCAL", "HF")
C = dict(event="event", mu="Pileup_nTrueInt", trk_pt="Track_pt", pfc_pt="PFCands_pt", jet_pt="Jet_pt", met="PFMET_pt", npv="PV_npvs",
         **{f"cl_{k}_e": f"PFCluster{k}_energy" for k in CL}, **{f"cl_{k}_eta": f"PFCluster{k}_eta" for k in CL})
GEV = 1e-3


def has(tree, name):
    try: tree[name]; return True
    except Exception: return False


def no_objects(tree, name):
    """True if the xAOD container of the dynamic branch `name` ('XAuxDyn.var') is in the file ('XAux.') without any dynamic branch:
    a container with no object in any event of the file is written like that (the jets of a particle gun: seen for 1 photon-gun event)"""
    c = name.split("AuxDyn.")[0]
    return "AuxDyn." in name and c != "EventInfo" and has(tree, c + "Aux.") and not any(k.startswith(c + "AuxDyn.") for k in tree.keys())


def get(tree, name):
    if not has(tree, name) and no_objects(tree, name): return ak.unflatten(np.zeros(0, np.float32), np.zeros(tree.num_entries, np.int64))   # no object in any event
    return tree[name].array()


def quantities_atlas(t):
    """per-event arrays (GeV) of ATLAS DAOD_PHYSLITE: trk_pt, cl_et, pfo_n (count), jet_pt, met (-|sum pT of all PFOs|), npv"""
    q = {}
    q["trk_pt"] = np.sin(get(t, A["trk_theta"])) / abs(get(t, A["trk_qop"])) * GEV
    q["cl_et"] = get(t, A["cl_e"]) / np.cosh(get(t, A["cl_eta"])) * GEV
    pt = ak.concatenate([get(t, A["pfo_c_pt"]), get(t, A["pfo_n_pt"])], axis=1); phi = ak.concatenate([get(t, A["pfo_c_phi"]), get(t, A["pfo_n_phi"])], axis=1)
    q["pfo_pt"] = pt * GEV
    q["met"] = np.hypot(ak.sum(pt * np.cos(phi), axis=1), ak.sum(pt * np.sin(phi), axis=1)) * GEV
    q["jet_pt"] = get(t, A["jet_pt"]) * GEV
    vt = get(t, A["vtx_type"]); q["npv"] = ak.sum((vt == 1) | (vt == 3), axis=1)
    return q


def quantities_cms(t):
    q = {"trk_pt": get(t, C["trk_pt"]), "pfo_pt": get(t, C["pfc_pt"]), "jet_pt": get(t, C["jet_pt"]), "met": get(t, C["met"]), "npv": get(t, C["npv"])}
    q["cl_et"] = ak.concatenate([get(t, C[f"cl_{k}_e"]) / np.cosh(get(t, C[f"cl_{k}_eta"])) for k in CL], axis=1)
    return q


def required(tree, names): return [n for n in names if not has(tree, n) and not no_objects(tree, n)]


def finite(a): return bool(np.isfinite(ak.to_numpy(ak.flatten(ak.fill_none(a, 0), axis=None))).all()) if len(a) else True


# ---------------------------------------------------------------- run description
def read_json(p):
    try: return json.load(open(p))
    except Exception: return None


def find_process(run):
    """name of the card whose bytes equal gen/pythia.cmnd of the run"""
    try: b = open(f"{run}/gen/pythia.cmnd", "rb").read()
    except OSError: return None
    for c in sorted(glob.glob(f"{REPO}/config/pythia/*.cmnd")):
        if open(c, "rb").read() == b: return os.path.basename(c)[:-5]
    return None


def machine():
    m = dict(arch=platform.machine(), hostname=socket.gethostname(), kernel=platform.release(), cpus_logical=os.cpu_count(),
             note="measured where qa.py ran; for a run analysed later this is not the machine that made it")
    try: m["cpus_affinity"] = len(os.sched_getaffinity(0))
    except Exception: m["cpus_affinity"] = None
    model = None
    try: model = re.search(r"^model name\s*:\s*(.+)$", open("/proc/cpuinfo").read(), re.M)
    except OSError: pass
    model = model.group(1).strip() if model else None
    if not model:
        try: model = re.search(r"^Model name:\s*(.+)$", subprocess.run(["lscpu"], capture_output=True, text=True, timeout=20).stdout, re.M).group(1).strip()
        except Exception: pass
    m["cpu_model"] = model
    try: m["mem_total_gb"] = round(int(re.search(r"MemTotal:\s+(\d+)", open("/proc/meminfo").read()).group(1)) / 1024 ** 2, 1)
    except Exception: m["mem_total_gb"] = None
    m["cpus_cgroup_quota"], m["mem_cgroup_limit_gb"] = cgroup_limits()
    return {f"machine.{k}": v for k, v in m.items()}


def cgroup_limits(root="/sys/fs/cgroup", proc="/proc/self/cgroup"):
    """(CPU quota in cores, memory limit in GB) of this process under cgroup v2, None where there is no limit: the smallest
    cpu.max / memory.max of its own cgroup and of every ancestor visible under `root` (in a container with its own cgroup
    namespace that is the container's --cpus / --memory). os.cpu_count() and the affinity mask do not see a CPU quota."""
    cpu, mem = [], []
    try: d = os.path.normpath(root + "/" + next(l.split("::", 1)[1].strip() for l in open(proc) if l.startswith("0::")))
    except Exception: d = root
    while d.startswith(root):
        try:
            q, per = open(f"{d}/cpu.max").read().split()
            if q != "max": cpu.append(int(q) / int(per))
        except Exception: pass
        try:
            v = open(f"{d}/memory.max").read().strip()
            if v.isdigit(): mem.append(int(v) / 1024 ** 3)
        except Exception: pass
        d = os.path.dirname(d)
    return (round(min(cpu), 2) if cpu else None), (round(min(mem), 1) if mem else None)


def repo_info(run):
    out = {"repo.commit": None, "repo.provenance_date": None, "repo.uncommitted": None}
    for p in (f"{run}/PROVENANCE", f"{REPO}/PROVENANCE"):
        if os.path.isfile(p):
            txt = open(p).read()
            c, d = re.search(r"^commit: (\S+)", txt, re.M), re.search(r"^date: (\S+)", txt, re.M)
            u = txt.split("uncommitted:", 1)[-1].strip() if "uncommitted:" in txt else ""
            out.update({"repo.commit": c and c.group(1), "repo.provenance_date": d and d.group(1), "repo.uncommitted": u.replace("\n", "; ") or "none"})
            return out
    try:
        out["repo.commit"] = subprocess.run(["git", "-C", REPO, "rev-parse", "HEAD"], capture_output=True, text=True, timeout=20).stdout.strip() or None
    except Exception: pass
    return out


def releases(run, events_json):
    r = {"release.athena": os.environ.get("ATHENA_RELEASE"), "release.cmssw": os.environ.get("CMSSW_RELEASE"), "release.scram_arch": os.environ.get("SCRAM_ARCH"),
         "release.lcg": os.environ.get("LCG_RELEASE"), "release.pythia": (events_json or {}).get("pythia_version")}
    try:
        m = re.search(r"Using Athena/(\S+) \[", open(f"{run}/atlas.log", errors="replace").read())
        if m: r["release.athena"] = m.group(1)
        m = re.search(r"\[cms\] (CMSSW_\S+) \((\S+)\) on", open(f"{run}/cms.log", errors="replace").read())
        if m: r["release.cmssw"], r["release.scram_arch"] = m.group(1), m.group(2)
    except OSError: pass
    return r


# ---------------------------------------------------------------- steps
def discover(run):
    found = {"atlas": set(), "cms": set()}
    for exp in found:
        starts, _ = marks(f"{run}/{exp}.log"); found[exp] |= set(starts)
        for f in glob.glob(f"{run}/{exp}/log.*"):
            m = re.fullmatch(r"log\.(\d+\w*?_\w+)", os.path.basename(f))
            if m: found[exp].add(m.group(1))
    return {exp: sorted(s, key=lambda x: (int(re.match(r"\d+", x).group()), x)) for exp, s in found.items()}


def threads_of(run, exp, step):
    """threads given to a step, from the logs of its transform / cmsRun"""
    if exp == "cms":
        try: m = re.search(r"setting # threads (\d+)", open(f"{run}/cms/log.{step}", errors="replace").read())
        except OSError: m = None
        if m: return int(m.group(1))
        try: return int(re.findall(r"process\.options\.numberOfThreads = (\d+)", open(f"{run}/cms/step{step}_cfg.py").read())[-1])
        except Exception: return None
    from steplogs import ATLAS_LOGS
    n = []
    for lg in ATLAS_LOGS.get(step, []):
        try: txt = open(f"{run}/atlas/{lg}", errors="replace").read()
        except OSError: continue
        for pat in (r"configured for \[(\d+)\] threads", r"^\d\d:\d\d:\d\d\s+threads = (\d+)"):
            n += [int(x) for x in re.findall(pat, txt, re.M)]
    n = [x for x in n if x > 0]
    return max(n) if n else None


def step_outputs(run, exp, step):
    if exp == "atlas":
        try: cmd = open(f"{run}/atlas/cmd.{step}").read()
        except OSError: return []
        names = []
        for f in re.findall(r"--output\w+File[ =](\S+)", cmd):   # Gen_tf is called with --outputEVNTFile=EVNT.pool.root
            names += sorted(os.path.basename(g) for g in glob.glob(f"{run}/atlas/DAOD_*.{f}")) if f == "out.pool.root" else [f]
        return [f"atlas/{n}" for n in names]
    try: cfg = open(f"{run}/cms/step{step}_cfg.py").read()
    except OSError: return []
    return [f"cms/{n}" for n in re.findall(r"\bfileName = cms\.untracked\.string\('(?:file:)?([^'/]+)'\)", cfg)]


def build_timing(run, nev, gen_events):
    t, status, expected_missing = {}, {}, []
    found = discover(run)
    starts_all = {}
    for exp in ("atlas", "cms"):
        s, _ = marks(f"{run}/{exp}.log"); starts_all.update({f"{exp} {k}": v for k, v in s.items()})
    win = windows(run, starts_all, ends=True)
    rows = [("gen", "gen", f"{run}/gen/gen.time", None)] + [(f"{e}.{s}", e, f"{run}/{e}/log.{s}", s) for e in ("atlas", "cms") for s in found[e]]
    for key, exp, path, step in rows:
        tv = timev(path)
        if exp != "gen":
            lw = log_steps(f"{run}/{exp}.log").get(step)         # atlas.log / cms.log summary, when the step log itself is not delivered
            if tv["wall_s"] is None and lw: tv["wall_s"] = lw[0]
            if tv["rss_kb"] is None and lw: tv["rss_kb"] = int(lw[1] * 1024 ** 2)
        w = win.get(f"{exp} {step}", {}) if step else {}
        th = 1 if exp == "gen" else threads_of(run, exp, step)
        cpu = tv["user_s"] + tv["sys_s"] if tv["user_s"] is not None and tv["sys_s"] is not None else None
        wall = tv["wall_s"]; loop = w.get("loop_s")
        # cmsRun logs when an event starts, not when the loop ends: first to last event START misses the events still running (all of
        # them when events <= threads), so the CMS loop is taken to the end of cmsRun (it then includes cmsRun's end-of-job, a few seconds)
        if exp == "cms" and wall is not None and w.get("startup_s") is not None: loop = max(0.0, wall - w["startup_s"])
        pe = lambda x: None if x is None or not nev else x / nev
        t.update({f"{key}.wall_s": wall, f"{key}.wall_s_per_event": pe(wall), f"{key}.loop_s": loop, f"{key}.loop_s_per_event": pe(loop),
                  f"{key}.startup_s": w.get("startup_s"), f"{key}.cpu_s": cpu, f"{key}.threads": th,
                  f"{key}.cpu_efficiency": cpu / (wall * th) if cpu is not None and wall and th else None,
                  f"{key}.peak_rss_kb": tv["rss_kb"], f"{key}.exit_status": tv["exit_status"]})
        files = ["gen/events.hepmc3", "gen/events.hepmc2"] if exp == "gen" else step_outputs(run, exp, step)
        for f in files:
            for cand in (f, f + ".gz"):
                if os.path.isfile(f"{run}/{cand}"):
                    b = os.path.getsize(f"{run}/{cand}"); n = os.path.basename(cand)
                    t[f"{key}.out.{n}.bytes"], t[f"{key}.out.{n}.bytes_per_event"] = b, pe(b); break
    return t, found


def concurrency(run, arg):
    if arg: return arg
    (sa, da), (sc, dc) = marks(f"{run}/atlas.log"), marks(f"{run}/cms.log")
    if sa and sc and da and dc:
        ov = min(da, dc) > max(min(sa.values()), min(sc.values()))
        return "inferred concurrent (the ATLAS and CMS step intervals overlap)" if ov else "inferred sequential (the intervals do not overlap)"
    return "unknown"


# ---------------------------------------------------------------- plots
def plots(out, qa_, qc, timing, mach):
    import matplotlib; matplotlib.use("Agg"); import matplotlib.pyplot as plt
    os.makedirs(f"{out}/qa", exist_ok=True)
    # (quantity, axis label, range or None = integer count per event, log y); a count panel counts the entries of the quantity in each event
    panels = [("trk_pt", "tracks per event", None, False), ("trk_pt", "track pT [GeV] (last bin: overflow)", (0, 20), True), ("cl_et", "clusters per event", None, False),
              ("cl_et", "cluster ET [GeV] (last bin: overflow)", (0, 20), True), ("pfo_pt", "particle-flow objects per event", None, False),
              ("jet_pt", "jet pT [GeV]", (0, 300), True), ("met", "missing ET [GeV]", (0, 200), True), ("npv", "reconstructed primary vertices per event", None, False)]
    fig, axs = plt.subplots(2, 4, figsize=(18, 8))
    for ax, (k, lab, rng, logy) in zip(axs.flat, panels):
        for name, q, col in (("ATLAS", qa_, "#1f77b4"), ("CMS", qc, "#d62728")):
            if q is None: continue
            cnt = rng is None and k != "npv"
            v = ak.to_numpy(ak.num(q[k], axis=1)) if cnt else ak.to_numpy(ak.flatten(q[k], axis=None))
            if len(v) == 0: continue
            if rng is None:
                hi = max(1, int(np.percentile(v, 99.5)) + 1); step = max(1, hi // 60); bins = np.arange(-0.5, hi + 1.5 + step, step)
            else:
                bins = np.linspace(rng[0], rng[1], 61)
            nev = max(1, len(q["npv"])); h, e = np.histogram(np.clip(v, bins[0], bins[-1]), bins=bins)
            ax.stairs(h / nev, e, color=col, label=f"{name} (mean {v.mean():.3g})", lw=1.5)
        ax.set_xlabel(lab); ax.set_ylabel("entries per event"); ax.legend(fontsize=8)
        if logy: ax.set_yscale("log")
    fig.suptitle("ATLAS DAOD_PHYSLITE vs CMS NanoAOD, same generated events. Not identical definitions: tracks ATLAS InDetTrackParticles vs CMS Track; clusters CaloCalTopoClusters "
                 "vs PFCluster ECAL+HCAL+HF;\nPFO: ATLAS Global charged+neutral vs CMS PFCands; MET: ATLAS |sum pT of all PFOs| (PHYSLITE has no final MET) vs CMS PFMET; jets ATLAS AnalysisJets (AntiKt4EMPFlow) vs CMS Jet.", fontsize=8)
    fig.tight_layout(rect=(0, 0, 1, 0.94)); fig.savefig(f"{out}/qa/physics.png", dpi=110); plt.close(fig)
    # timing: wall time per event for each step, loop per event as a dot
    keys = [k[:-len(".wall_s_per_event")] for k in timing if k.endswith(".wall_s_per_event") and timing[k]]
    if keys:
        fig, ax = plt.subplots(figsize=(9, 0.5 * len(keys) + 2)); y = np.arange(len(keys))[::-1]
        ax.barh(y, [timing[f"{k}.wall_s_per_event"] for k in keys], color=["#1f77b4" if k.startswith("atlas") else "#d62728" if k.startswith("cms") else "#7f7f7f" for k in keys], label="wall per event")
        lk = [(yy, timing[f"{k}.loop_s_per_event"]) for yy, k in zip(y, keys) if timing.get(f"{k}.loop_s_per_event")]
        if lk: ax.plot([v for _, v in lk], [yy for yy, _ in lk], "k|", ms=14, label="event loop per event")
        ax.set_yticks(y); ax.set_yticklabels(keys); ax.set_xscale("log"); ax.set_xlabel("seconds per event"); ax.legend()
        ax.set_title(f"{timing.get('process')} seed {timing.get('seed')}, {timing.get('events_requested')} events, {timing.get('concurrency')}\n"
                     f"{mach.get('machine.cpu_model')}, {mach.get('machine.cpus_logical')} logical CPUs, {mach.get('machine.hostname')}", fontsize=8)
        fig.tight_layout(); fig.savefig(f"{out}/qa/timing.png", dpi=110); plt.close(fig)


def plot_pileup_mu_atlas(run, out):
    """ATLAS pileup (atlas/run_atlas.sh with MULTIDET_PILEUP=1): the mu sampled for each event against the slice of the campaign
    profile that the release assigns to this job number, and the whole profile scaled to the job's number of events. All three
    come from atlas/pileup_record.root (atlas/pileup_record.py); skipped when that file is not there. Returns the file or None."""
    rec = f"{run}/atlas/pileup_record.root"
    if not os.path.isfile(rec): return None
    import matplotlib; matplotlib.use("Agg"); import matplotlib.pyplot as plt
    f = uproot.open(rec); mu = ak.to_numpy(f["pileup/mu"].array()); j = f["job"].arrays()
    exp, pmu, pev = (np.asarray(ak.to_numpy(j[k][0]), float) for k in ("expected_mu", "profile_mu", "profile_events"))
    b = np.arange(0, max(101.0, mu.max() + 2 if len(mu) else 0)); c = 0.5 * (b[1:] + b[:-1]); fig, ax = plt.subplots(figsize=(7, 4.5))
    if len(pmu): ax.hist(pmu, bins=b, weights=pev * len(mu) / pev.sum(), color="0.8", label=f"campaign profile x {len(mu)}/{int(pev.sum())} (mean {np.average(pmu, weights=pev):.1f})")
    if len(exp): ax.hist(exp, bins=b, histtype="step", color="#1f77b4", lw=1.5, label=f"this job's slice (mean {exp.mean():.1f})")
    h = np.histogram(mu, bins=b)[0]; ax.plot(c[h > 0], h[h > 0], "k.", label=f"sampled, {len(mu)} events (mean {mu.mean():.1f})")
    ax.set_xlabel("mu (averageInteractionsPerCrossing)"); ax.set_ylabel("events per unit of mu"); ax.legend(fontsize=8)
    ax.set_title(f"ATLAS pileup: seed {int(j['seed'][0])}, checks events/mu/pool = {int(j['check_events'][0])}/{int(j['check_mu'][0])}/{int(j['check_pool'][0])}", fontsize=9)
    fig.tight_layout(); o = f"{out}/qa/pileup_mu_atlas.png"; fig.savefig(o, dpi=110); plt.close(fig); return o


def plot_pileup(out, mu_a, npv_a, mu_c, npv_c):
    """HOOK for the pile-up chains. Plots the number of reconstructed vertices against the true/sampled mu
    (ATLAS EventInfo actualInteractionsPerCrossing, CMS Pileup_nTrueInt) when the branches exist and mu is not trivial
    (max mu > 1.5: the no-pile-up chain stores 0 or 1); skipped otherwise. Returns the file written or None.
    Add the true-vs-sampled mu comparison here when the pile-up digitisation defines the sampled value."""
    import matplotlib; matplotlib.use("Agg"); import matplotlib.pyplot as plt
    sets = [(n, np.asarray(m, float), np.asarray(v, float), c) for n, m, v, c in (("ATLAS", mu_a, npv_a, "#1f77b4"), ("CMS", mu_c, npv_c, "#d62728")) if m is not None and v is not None]
    if not sets or max(s[1].max() for s in sets if len(s[1])) <= 1.5: return None
    os.makedirs(f"{out}/qa", exist_ok=True); fig, ax = plt.subplots(figsize=(6, 4.5))
    for n, m, v, c in sets:
        b = np.linspace(0, m.max() + 1, 21); i = np.digitize(m, b)
        x = [m[i == j].mean() for j in range(1, len(b)) if (i == j).sum() > 2]; y = [v[i == j].mean() for j in range(1, len(b)) if (i == j).sum() > 2]
        ax.plot(x, y, "o-", color=c, label=n)
    ax.set_xlabel("true mu (mean interactions per crossing)"); ax.set_ylabel("reconstructed primary vertices"); ax.legend(); fig.tight_layout()
    f = f"{out}/qa/pileup_vertices_vs_mu.png"; fig.savefig(f, dpi=110); plt.close(fig)
    tab = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "pileup", "cms_pileup_scenario.json")   # the table the CMS mixer draws mu from
    if mu_c is not None and len(mu_c) > 1 and np.max(mu_c) > 1.5 and os.path.exists(tab):
        s = json.load(open(tab)); m = np.asarray(mu_c, float); b = np.arange(0, 101, 5); fig, ax = plt.subplots(figsize=(6, 4.5))
        ax.hist(m, bins=b, histtype="step", color="#d62728", label=f"CMS Pileup_nTrueInt, {len(m)} events: mean {m.mean():.1f} +- {m.std(ddof=1) / np.sqrt(len(m)):.1f}")
        ax.step(b[:-1], len(m) * np.add.reduceat(np.asarray(s["probValue"]), b[:-1]), where="post", color="k", lw=0.8, label=f"expected, {s['scenario']}: mean {s['expected_mean_nTrueInt']:.1f}")
        ax.set_xlabel("true mu (mean interactions per crossing)"); ax.set_ylabel("events / 5"); ax.set_ylim(0, 1.3 * ax.get_ylim()[1]); ax.legend(fontsize=7); fig.tight_layout()
        fig.savefig(f"{out}/qa/pileup_mu_cms.png", dpi=110); plt.close(fig)
    return f


# ---------------------------------------------------------------- main
def main():
    p = argparse.ArgumentParser(); p.add_argument("run"); p.add_argument("--out"); p.add_argument("--requested", type=int); p.add_argument("--process")
    p.add_argument("--rc", type=int); p.add_argument("--concurrency"); p.add_argument("--cpus-used", type=int); p.add_argument("--job-wall", type=float)
    p.add_argument("--allow-missing-timing", action="store_true"); p.add_argument("--steps", default="gen atlas cms"); a = p.parse_args()
    run = a.run.rstrip("/"); out = (a.out or run).rstrip("/")
    if a.out is None and os.path.isfile(f"{run}/timing.json"):   # a delivery: its timing.json was made in the job, from logs that are not delivered
        print(f"[qa] {run}/timing.json exists and is kept (written by the job, on the machine that ran it); give --out DIR to redo the QA elsewhere"); return 2
    os.makedirs(f"{out}/qa", exist_ok=True)
    exps = [e for e in ("atlas", "cms") if e in a.steps.split()]   # a partial chain (condor/job.sh JOB_STEPS) is checked for the experiments it ran
    checks = []
    def check(name, passed, value, expectation): checks.append({"name": name, "passed": bool(passed), "value": value, "expectation": expectation})

    ej = read_json(f"{run}/gen/events.json")
    nreq = a.requested if a.requested is not None else (ej or {}).get("nevents")
    t = {"process": a.process or find_process(run), "seed": (ej or {}).get("seed"), "events_requested": nreq,
         "events_requested_source": "--requested" if a.requested is not None else "gen/events.json (nevents written by the generator)",
         "events_generated": (ej or {}).get("nevents"), "run_all_rc": a.rc, "cpus_used": a.cpus_used}
    tim, found = build_timing(run, nreq, (ej or {}).get("nevents"))
    t.update(tim); t.update(machine()); t.update(repo_info(run)); t.update(releases(run, ej))
    t["concurrency"] = concurrency(run, a.concurrency)
    try: t["atlas_threads_env"] = int(re.search(r"ATHENA_CORE_NUMBER=(\d+)", open(f"{run}/atlas/atlas_chain.sh").read()).group(1))
    except Exception: t["atlas_threads_env"] = None
    (sa, da), (sc, dc) = marks(f"{run}/atlas.log"), marks(f"{run}/cms.log")
    if a.job_wall is not None: t["job_wall_s"], t["job_wall_source"] = a.job_wall, "job.sh"
    else:
        lo = [min(s.values()) for s in (sa, sc) if s]; hi = [d for d in (da, dc) if d]
        t["job_wall_s"] = (max(hi) - min(lo)).total_seconds() if lo and hi else None; t["job_wall_source"] = "span of the ATLAS and CMS step logs (generator not included)"

    # --- check 1: steps ran and exited 0
    st = {}
    for key in ["gen"] + [f"{e}.{s}" for e in ("atlas", "cms") for s in found[e]]:
        st[key] = t.get(f"{key}.exit_status")
    gen_log = open(f"{run}/gen/gen.log", errors="replace").read() if os.path.isfile(f"{run}/gen/gen.log") else ""
    replayed = "generator not run" in gen_log   # run_all.sh GEN_INPUT_DIR: the events were taken from a stored delivery, there is no generator step to time
    if st["gen"] is None and ej is not None and (replayed or re.search(r"wrote \d+ events", gen_log)):
        st["gen"] = 0   # no gen.time (run before the instrumentation, or events replayed): events.json and the line of gen.log exist
        t["gen.exit_status"], t["gen.exit_status_source"] = 0, "generator not run (GEN_INPUT_DIR)" if replayed else "inferred from gen.log"
    missing = [f"{e}.{s}" for e in exps for s in EXPECTED[e] if f"{e}.{s}" not in st]
    bad = {k: v for k, v in st.items() if v != 0}
    check("steps_exit_status", not bad and not missing and (a.rc in (None, 0)), {"exit_status": st, "failed_or_no_log": bad, "expected_steps_not_found": missing, "run_all_rc": a.rc},
          "gen, atlas 1_gen..4_deriv and cms 1_gensim..4_nano all found with exit status 0; run_all rc 0" + ("" if len(exps) == 2 else f" (steps run: {a.steps})"))

    # --- check 2: final outputs exist and open; read them
    qa_ = qc = None; ev = {}; tr = {}
    for name, rel, tree in (("atlas", ATLAS_FILE, ATLAS_TREE), ("cms", CMS_FILE, CMS_TREE)):
        if name not in exps: continue
        f = f"{run}/{rel}"; ok, why = False, None
        if not os.path.isfile(f): why = "file missing"
        else:
            try: tr[name] = uproot.open(f)[tree]; ev[name] = tr[name].num_entries; ok = True
            except Exception as e: why = f"cannot open: {str(e).splitlines()[0][:160]}"
        check(f"{name}_output_opens", ok, rel if ok else f"{rel}: {why}", f"{rel} exists and its tree {tree} opens")
    t["events_atlas"], t["events_cms"] = ev.get("atlas"), ev.get("cms")

    # --- check 3: event counts. The generator draws until it has N good events (malformed events are dropped and REPLACED, gen/gen_hepmc.cc), so
    # events.json nevents == N is expected, the dropped counts are information; nothing downstream may lose events either.
    drop = {k: (ej or {}).get(k) for k in ("dropped_malformed", "dropped_mixed_partonic", "dropped_ep_violation")}
    check("events_generated", ej is not None and nreq is not None and ej.get("nevents") == nreq, {"found": (ej or {}).get("nevents"), "requested": nreq, "dropped_and_replaced": drop},
          "gen/events.json nevents == events requested (dropped events are replaced by the generator)")
    for name in exps:
        check(f"events_{name}", name in ev and ev[name] == nreq, {"found": ev.get(name), "requested": nreq},
              "events in the final file == events requested. Legitimately lost: none. The generator replaces what it drops, so the chain is fed exactly N events")

    # --- read quantities
    for name, fn, req, tree in (("atlas", quantities_atlas, [A[k] for k in ("event", "trk_theta", "trk_qop", "cl_e", "cl_eta", "pfo_c_pt", "pfo_c_phi", "pfo_n_pt", "pfo_n_phi", "jet_pt", "vtx_type")], tr.get("atlas")),
                                ("cms", quantities_cms, [C[k] for k in ("event", "trk_pt", "pfc_pt", "jet_pt", "met", "npv")] + [C[f"cl_{k}_{x}"] for k in CL for x in ("e", "eta")], tr.get("cms"))):
        if tree is None: continue
        miss = required(tree, req); noobj = [n for n in req if not has(tree, n) and n not in miss]
        check(f"{name}_collections", not miss, {"missing": miss} if miss else {"present": len(req) - len(noobj), "container_with_no_object_in_any_event": noobj} if noobj else f"{len(req)} branches present",
              "tracks, clusters, particle-flow objects, jets, MET, vertices, event number present (an xAOD container with no object in any event has no dynamic branches: reported, not a failure)")
        if miss: continue
        try:
            q = fn(tree)
            if name == "atlas": qa_ = q
            else: qc = q
        except Exception as e: check(f"{name}_read", False, str(e)[:200], "the plotted quantities can be read")

    # --- event numbers, finiteness, non-empty
    try: ea, ec = [np.sort(ak.to_numpy(get(tr[n], b))) if n in tr and has(tr[n], b) else None for n, b in (("atlas", A["event"]), ("cms", C["event"]))]
    except Exception as e: ea = ec = None; check("event_numbers_read", False, str(e).strip().splitlines()[0][:200], "the event-number branches can be read")
    if len(exps) < 2: pass   # one experiment only: nothing to compare
    elif ea is not None and ec is not None:
        same = len(ea) == len(ec) and bool((ea == ec).all()); contiguous = bool((ea == np.arange(1, len(ea) + 1)).all())
        check("same_event_numbers", same, {"atlas_n": len(ea), "cms_n": len(ec), "atlas_is_1_to_N": contiguous, "n_only_in_atlas": int(len(np.setdiff1d(ea, ec))), "n_only_in_cms": int(len(np.setdiff1d(ec, ea)))},
              "the same set of event numbers in DAOD_PHYSLITE and NanoAOD (the generator numbers events 1..N)")
        check("event_numbers_unique", len(np.unique(ea)) == len(ea) and len(np.unique(ec)) == len(ec), None, "no event number twice in a file")
    else: check("same_event_numbers", False, "an output or its event-number branch is missing or unreadable", "the same set of event numbers in both files")
    for name, q in (("atlas", qa_), ("cms", qc)):
        if q is None: continue
        nonfin = [k for k, v in q.items() if not finite(v)]
        check(f"{name}_finite", not nonfin, {"non_finite": nonfin} if nonfin else "all finite", "multiplicities and plotted quantities contain no NaN/inf")
        nt, nc = float(ak.mean(ak.num(q["trk_pt"]))), float(ak.mean(ak.num(q["cl_et"])))
        check(f"{name}_not_empty", nt > 0 or nc > 0, {"mean_tracks": nt, "mean_clusters": nc, "mean_pfo": float(ak.mean(ak.num(q["pfo_pt"])))}, "tracks or clusters non-empty on average (no jet requirement: particle guns)")

    # --- timing completeness
    pos = ("wall_s", "wall_s_per_event", "cpu_s", "cpu_efficiency", "threads", "peak_rss_kb")
    bad_t = []
    for key in ([] if replayed else ["gen"]) + [f"{e}.{s}" for e in ("atlas", "cms") for s in found[e]]:
        for f in pos:
            v = t.get(f"{key}.{f}")
            if v is None or not v > 0: bad_t.append(f"{key}.{f}={v}")
        if key != "gen":
            for f in ("loop_s", "loop_s_per_event", "startup_s"):
                v = t.get(f"{key}.{f}")
                if v is None or v < 0: bad_t.append(f"{key}.{f}={v}")
    for f in ("job_wall_s",):
        if t.get(f) is None: bad_t.append(f"{f}={t.get(f)}")   # 0 is a value: a generator-only job on replayed events takes under a second
    check("timing_complete", a.allow_missing_timing or not bad_t, {"missing_or_not_positive": bad_t[:40], "n": len(bad_t), "relaxed": a.allow_missing_timing},
          "every timing field present and positive (loop and start-up >= 0)" + ("; RELAXED by --allow-missing-timing" if a.allow_missing_timing else ""))

    # --- plots (also when checks failed: for diagnosis)
    try:
        plots(out, qa_, qc, t, {k: v for k, v in t.items() if k.startswith("machine.")})
        mu_a = np.asarray(ak.to_numpy(get(tr["atlas"], A["mu"]))) if "atlas" in tr and has(tr["atlas"], A["mu"]) else None
        mu_c = np.asarray(ak.to_numpy(get(tr["cms"], C["mu"]))) if "cms" in tr and has(tr["cms"], C["mu"]) else None
        plot_pileup(out, mu_a, qa_ and ak.to_numpy(qa_["npv"]), mu_c, qc and ak.to_numpy(qc["npv"]))
        plot_pileup_mu_atlas(run, out)
    except Exception as e: check("plots", False, str(e)[:200], "qa/physics.png and qa/timing.png written")

    json.dump(t, open(f"{out}/timing.json", "w"), indent=1, default=str)
    json.dump(checks, open(f"{out}/qa/checks.json", "w"), indent=1, default=str)
    for c in checks: print(f"[qa] {'PASS' if c['passed'] else 'FAIL'} {c['name']}: {json.dumps(c['value'], default=str)[:300]}" + ("" if c["passed"] else f"   (expected: {c['expectation']})"))
    failed = [c["name"] for c in checks if not c["passed"]]
    print(f"[qa] {len(checks) - len(failed)}/{len(checks)} checks passed" + (f"; FAILED: {', '.join(failed)}" if failed else "") + f"; wrote {out}/timing.json and {out}/qa/")
    return 1 if failed else 0


if __name__ == "__main__": sys.exit(main())
