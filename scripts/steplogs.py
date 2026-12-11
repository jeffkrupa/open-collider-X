"""Readers for the step logs of a run (shared by scripts/compare_seeds.py and scripts/qa.py; one set of parsing rules).

A run directory holds atlas.log / cms.log (one "[exp] === <step>: <date> ===" line per step, then the step's wall time and
peak RSS) and, when delivered (failed job, KEEP_LOGS=1, or while the job is still running), the per-step logs
<exp>/log.<step> written by `/usr/bin/time -v`, and the experiments' own logs (Athena log.generate ..., cmsRun log.<step>).
With pileup (MULTIDET_PILEUP=1) the ATLAS digitisation writes log.HITtoRDOExecutorStep<k> (AthenaMP jobs, or serial jobs at 1
thread) instead of log.HITtoRDO: atlas_logs(), mp_job(), serial_pileup(). The transform's memory monitor output (prmon.summary.<job>.json, prmon.full.<job>): prmon().
"""
import re, datetime, glob, os, json

MONTHS = {m: i + 1 for i, m in enumerate("Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split())}
# Athena sub-logs of each ATLAS step (a transform writes one log per sub-step)
ATLAS_LOGS = {"1_gen": ["log.generate"], "2_sim": ["log.EVNTtoHITS"], "3_reco": ["log.HITtoRDO", "log.RAWtoALL"], "4_deriv": ["log.Derivation"]}
CMS_STEPS = ("1_gensim", "2_digiraw", "3_reco", "4_nano")


def atlas_logs(d, step):
    """the Athena logs of an ATLAS step, in the order the jobs ran: ATLAS_LOGS, except that a pileup digitisation
    (atlas/run_atlas.sh with MULTIDET_PILEUP=1) runs as consecutive AthenaMP jobs, one per beam-spot interval, and writes
    log.HITtoRDOExecutorStep0, 1, ... in place of log.HITtoRDO. Each of those is the log of the parent process; it holds the
    workers' logs too (athenaMP-workers-HITtoRDOExecutorStep<k>-h2r/worker_<i>/AthenaMP.log are copied into it at the end)."""
    out = []
    for lg in ATLAS_LOGS.get(step, []):
        sub = [] if lg != "log.HITtoRDO" or os.path.isfile(f"{d}/atlas/{lg}") else \
            sorted((int(m.group(1)), m.group(0)) for m in (re.fullmatch(r"log\.HITtoRDOExecutorStep(\d+)", os.path.basename(f)) for f in glob.glob(f"{d}/atlas/log.HITtoRDOExecutorStep*")) if m)
        out += [name for _, name in sub] if sub else [lg]
    return out


def _sec(g): return int(g[0]) * 3600 + int(g[1]) * 60 + int(g[2])


def mp_job(txt):
    """An AthenaMP job from the text of its parent log, None if the log is not one. Keys:
      t0, t1    second of the day of 'Workers started processing events' and of the parent's 'Application Manager Stopped
                successfully' (its last such line; the workers' own copies of that line come before it): the job's event loop,
                from the moment the workers take their first events to the moment all have ended and their logs are collected
      workers   [(events processed, event-loop seconds)] per worker process, as the parent reports them at the end
      chunk     events handed to a worker at a time (the event counter's line; None if the workers' logs were not collected)"""
    a = re.search(r"^(\d\d):(\d\d):(\d\d) AthMpEvtLoopMgr\S*\s+INFO Workers started processing events", txt, re.M)
    s = re.findall(r"^(\d\d):(\d\d):(\d\d) .*Application Manager Stopped successfully", txt, re.M)
    w = re.findall(r"\*\*\* Process PID=\d+\. Status \w+\. Number of events processed: (\d+), Event Loop Time: (\d+)sec", txt)
    if not a or not s or not w: return None
    c = re.search(r"Event Chunk size in the queue is\s+'ChunkSize':(\d+)", txt)
    return {"t0": _sec(a.groups()), "t1": _sec(s[-1]), "workers": [(int(n), int(x)) for n, x in w], "chunk": int(c.group(1)) if c else None}


def serial_pileup(txt):
    """The event loop of a pileup digitisation run serially (ATLAS_NTHREADS=1: no AthenaMP workers, the release's
    PileUpEventLoopMgr, which prints neither 'start processing event' nor 'done processing event'): (match of its first
    'PileUpEventLoopMgr INFO nextEvent(): overlaying original event' line, [its 'PileUpEventLoopMgr INFO Event processing
    successful.' lines]), with the HH:MM:SS of each as the groups, as windows() reads the Athena event lines; (None, []) if
    the log has no such lines. Seen in the logs of Athena 25.0.72 (lxplus950 and lxplus9110, 2026-12-11)."""
    return (re.search(r"^(\d\d):(\d\d):(\d\d) PileUpEventLoopMgr\s+INFO nextEvent\(\): overlaying original event", txt, re.M),
            re.findall(r"^(\d\d):(\d\d):(\d\d) PileUpEventLoopMgr\s+INFO Event processing successful", txt, re.M))


def mp_jobs(d, step):
    """[(log name, mp_job)] for the AthenaMP jobs among the logs of an ATLAS step ([] for a step without any)"""
    out = []
    for lg in atlas_logs(d, step):
        try: j = mp_job(open(f"{d}/atlas/{lg}", errors="replace").read())
        except OSError: continue
        if j: out.append((lg, j))
    return out


def prmon(d, step):
    """Memory of an ATLAS step from the release's own monitor (prmon, started by the transform for every Athena job; it sums
    over the job's process tree every 30 s): {'pss_kb', 'rss_kb': the largest summed proportional / resident set size of any
    Athena job of the step, 'job': that job's name, 'series': {job: [(epoch s, PSS kB)]}}. Read from prmon.summary.<job>.json
    and prmon.full.<job> next to the logs; None where there is no such file (a delivery without them, another release)."""
    res = {"pss_kb": None, "rss_kb": None, "job": None, "series": {}}
    for lg in atlas_logs(d, step):
        name = lg[len("log."):]
        try: mx = json.load(open(f"{d}/atlas/prmon.summary.{name}.json"))["Max"]
        except Exception: mx = None
        if mx and mx.get("pss") is not None and (res["pss_kb"] is None or mx["pss"] > res["pss_kb"]): res.update(pss_kb=int(mx["pss"]), rss_kb=int(mx.get("rss", 0)) or None, job=name)
        try:
            rows = [l.split() for l in open(f"{d}/atlas/prmon.full.{name}")]
            i, j = rows[0].index("Time"), rows[0].index("pss")
            res["series"][name] = [(int(r[i]), int(r[j])) for r in rows[1:] if len(r) > max(i, j)]
        except Exception: pass
    return res


def hms(s):
    """'h:mm:ss' or 'm:ss.ss' (as printed by time -v) -> seconds"""
    return sum(float(x) * 60 ** i for i, x in enumerate(reversed(s.split(":"))))


def steps(log):
    """{step: (wall seconds, peak RSS GB)} from atlas.log / cms.log"""
    res = {}
    try: txt = open(log).read()
    except OSError: return res
    for m in re.finditer(r"\[(atlas|cms)\] (\S+) \tElapsed \(wall clock\) time \(h:mm:ss or m:ss\): ([\d:.]+)\n\[\w+\] \S+ \tMaximum resident set size \(kbytes\): (\d+)", txt):
        res[m.group(2)] = (hms(m.group(3)), int(m.group(4)) / 1024 ** 2)
    return res


def timev(path):
    """the /usr/bin/time -v block at the end of a step log: wall_s, user_s, sys_s, rss_kb, exit_status (None if absent)"""
    out = dict(wall_s=None, user_s=None, sys_s=None, rss_kb=None, exit_status=None)
    try: txt = open(path, errors="replace").read()
    except OSError: return out
    for key, pat, conv in (("wall_s", r"Elapsed \(wall clock\) time \(h:mm:ss or m:ss\): ([\d:.]+)", hms), ("user_s", r"User time \(seconds\): ([\d.]+)", float),
                           ("sys_s", r"System time \(seconds\): ([\d.]+)", float), ("rss_kb", r"Maximum resident set size \(kbytes\): (\d+)", int),
                           ("exit_status", r"Exit status: (\d+)", int)):
        m = re.findall(pat, txt)
        if m: out[key] = conv(m[-1])
    sig = re.findall(r"^Command terminated by signal (\d+)", txt, re.M)   # time -v prints "Exit status: 0" for a command killed by a signal
    if sig and out["exit_status"] == 0: out["exit_status"] = 128 + int(sig[-1])
    return out


_DATE = r"\w{3} (\w{3}) +(\d+) (\d\d):(\d\d):(\d\d)( [AP]M)? \w+ (\d{4})"   # `date`; with a 12-hour locale (en_US) "09:17:25 PM"


def _dt(g): return datetime.datetime(int(g[6]), MONTHS[g[0]], int(g[1]), int(g[2]) % 12 + 12 * (g[5] == " PM") if g[5] else int(g[2]), int(g[3]), int(g[4]))


def marks(log):
    """({step: start datetime}, datetime of the '[exp] done:' line or None) from atlas.log / cms.log"""
    starts, done = {}, None
    try: txt = open(log, errors="replace").read()
    except OSError: return starts, done
    for m in re.finditer(r"\[\w+\] === (\S+): " + _DATE + r" ===", txt): starts[m.group(1)] = _dt(m.groups()[1:])
    m = re.search(r"\[\w+\] done: " + _DATE, txt)
    if m: done = _dt(m.groups())
    return starts, done


def line_time(log, text):
    """datetime of the last line '[exp] <text>, <date>' of atlas.log / cms.log (`text` is a regular expression), None if there is none:
    the start of something the chain runs between two steps, such as the ATLAS pileup record"""
    try: m = re.findall(r"\[\w+\] " + text + ", " + _DATE, open(log, errors="replace").read())
    except OSError: return None
    return _dt(m[-1]) if m else None


def _tod(dtm): return dtm.hour * 3600 + dtm.minute * 60 + dtm.second


def windows(d, starts=None, ends=False):
    """{'atlas 2_sim': {'loop_s': ..., 'startup_s': ...}}: event-loop seconds per step and, when the step's start time is in
    `starts` ({'atlas 2_sim': datetime}), the start-up seconds (step start to first event; for a step with several Athena
    logs, plus the gap from the end of the loop of one log to the first event of the next).
    Athena: first 'start processing event' .. last 'done processing event' (HH:MM:SS at the line start, 1 s resolution),
    summed over the step's logs; cmsRun: first .. last 'Begin processing the Nth record' (to the millisecond).
    ends=True (scripts/qa.py; compare_seeds.py keeps the rule above): an Athena loop ends at 'Application Manager Stopped
    successfully' when that is later than the last 'done processing event' line (a derivation prints only the first and every
    100th event, so the last such line is not the end of its loop), and a cmsRun step with a single event is kept (loop 0).
    An AthenaMP job (the sub-jobs of a pileup digitisation, see atlas_logs) has no such event lines in its log: its loop is
    mp_job()'s t0 .. t1, from 'Workers started processing events' to the parent's 'Application Manager Stopped successfully'.
    A pileup digitisation run serially (1 thread: no workers) has none either: its loop is the first 'overlaying original
    event' .. last 'Event processing successful' line of PileUpEventLoopMgr (serial_pileup), with the same end rule. Its
    'Event processing successful' lines, summed over the step's serial logs, are the ATLAS step's 'serial_events' (None for a
    step without such a log): scripts/qa.py requires them to equal the events requested, as it requires of the AthenaMP jobs."""
    starts = starts or {}; res = {}
    for step in ATLAS_LOGS:
        tot, up, prev = 0.0, 0.0, (_tod(starts[f"atlas {step}"]) if f"atlas {step}" in starts else None)
        nser = None   # events of the serial pileup logs (serial_pileup), summed over the step's logs
        for lg in atlas_logs(d, step):
            try: txt = open(f"{d}/atlas/{lg}", errors="replace").read()
            except OSError: tot = None; break
            a = re.search(r"^(\d\d):(\d\d):(\d\d) .*start processing event", txt, re.M)
            b = re.findall(r"^(\d\d):(\d\d):(\d\d) .*done processing event", txt, re.M)
            mp = None if a and b else mp_job(txt)
            if not (a and b) and not mp and "AthMpEvtLoopMgr" not in txt:
                a, b = serial_pileup(txt)
                if a and b: nser = (nser or 0) + len(b)
            if mp: t0, t1 = mp["t0"], mp["t1"]
            elif not a or not b: tot = None; break
            else:
                t0 = int(a.group(1)) * 3600 + int(a.group(2)) * 60 + int(a.group(3)); t1 = int(b[-1][0]) * 3600 + int(b[-1][1]) * 60 + int(b[-1][2])
                s = re.findall(r"^(\d\d):(\d\d):(\d\d) .*Application Manager Stopped successfully", txt, re.M) if ends else None
                if s and (int(s[-1][0]) * 3600 + int(s[-1][1]) * 60 + int(s[-1][2]) - t0) % 86400 > (t1 - t0) % 86400: t1 = int(s[-1][0]) * 3600 + int(s[-1][1]) * 60 + int(s[-1][2])
            tot += (t1 - t0) % 86400
            if prev is not None: up += (t0 - prev) % 86400
            prev = t1
        if tot is not None:
            res[f"atlas {step}"] = {"loop_s": tot, "startup_s": up if f"atlas {step}" in starts else None, "serial_events": nser}
    for step in CMS_STEPS:
        try: txt = open(f"{d}/cms/log.{step}", errors="replace").read()
        except OSError: continue
        m = re.findall(r"Begin processing the \d+\w\w record\..* at (\d+)-(\w+)-(\d+) (\d+):(\d+):([\d.]+)", txt)
        if len(m) < (1 if ends else 2): continue
        day = lambda x: (int(x[2]) * 372 + MONTHS.get(x[1], 0) * 31 + int(x[0])) * 86400 + int(x[3]) * 3600 + int(x[4]) * 60 + float(x[5])
        key = f"cms {step}"
        up = (day(m[0]) % 86400 - _tod(starts[key])) % 86400 if key in starts else None
        res[key] = {"loop_s": day(m[-1]) - day(m[0]), "startup_s": up}
    return res


def loops(d):
    """{'atlas 2_sim': event-loop seconds} (what compare_seeds.py prints)"""
    return {k: v["loop_s"] for k, v in windows(d).items()}
