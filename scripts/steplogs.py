"""Readers for the step logs of a run (shared by scripts/compare_seeds.py and scripts/qa.py; one set of parsing rules).

A run directory holds atlas.log / cms.log (one "[exp] === <step>: <date> ===" line per step, then the step's wall time and
peak RSS) and, when delivered (failed job, KEEP_LOGS=1, or while the job is still running), the per-step logs
<exp>/log.<step> written by `/usr/bin/time -v`, and the experiments' own logs (Athena log.generate ..., cmsRun log.<step>).
"""
import re, datetime

MONTHS = {m: i + 1 for i, m in enumerate("Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split())}
# Athena sub-logs of each ATLAS step (a transform writes one log per sub-step)
ATLAS_LOGS = {"1_gen": ["log.generate"], "2_sim": ["log.EVNTtoHITS"], "3_reco": ["log.HITtoRDO", "log.RAWtoALL"], "4_deriv": ["log.Derivation"]}
CMS_STEPS = ("1_gensim", "2_digiraw", "3_reco", "4_nano")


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


def marks(log):
    """({step: start datetime}, datetime of the '[exp] done:' line or None) from atlas.log / cms.log"""
    starts, done = {}, None
    try: txt = open(log, errors="replace").read()
    except OSError: return starts, done
    pat = r"\w{3} (\w{3}) +(\d+) (\d\d):(\d\d):(\d\d)( [AP]M)? \w+ (\d{4})"   # `date`; with a 12-hour locale (en_US) "09:17:25 PM"
    dt = lambda g: datetime.datetime(int(g[6]), MONTHS[g[0]], int(g[1]), int(g[2]) % 12 + 12 * (g[5] == " PM") if g[5] else int(g[2]), int(g[3]), int(g[4]))
    for m in re.finditer(r"\[\w+\] === (\S+): " + pat + r" ===", txt): starts[m.group(1)] = dt(m.groups()[1:])
    m = re.search(r"\[\w+\] done: " + pat, txt)
    if m: done = dt(m.groups())
    return starts, done


def _tod(dtm): return dtm.hour * 3600 + dtm.minute * 60 + dtm.second


def windows(d, starts=None, ends=False):
    """{'atlas 2_sim': {'loop_s': ..., 'startup_s': ...}}: event-loop seconds per step and, when the step's start time is in
    `starts` ({'atlas 2_sim': datetime}), the start-up seconds (step start to first event; for a step with several Athena
    logs, plus the gap from the end of the loop of one log to the first event of the next).
    Athena: first 'start processing event' .. last 'done processing event' (HH:MM:SS at the line start, 1 s resolution),
    summed over the step's logs; cmsRun: first .. last 'Begin processing the Nth record' (to the millisecond).
    ends=True (scripts/qa.py; compare_seeds.py keeps the rule above): an Athena loop ends at 'Application Manager Stopped
    successfully' when that is later than the last 'done processing event' line (a derivation prints only the first and every
    100th event, so the last such line is not the end of its loop), and a cmsRun step with a single event is kept (loop 0)."""
    starts = starts or {}; res = {}
    for step, logs in ATLAS_LOGS.items():
        tot, up, prev = 0.0, 0.0, (_tod(starts[f"atlas {step}"]) if f"atlas {step}" in starts else None)
        for lg in logs:
            try: txt = open(f"{d}/atlas/{lg}", errors="replace").read()
            except OSError: tot = None; break
            a = re.search(r"^(\d\d):(\d\d):(\d\d) .*start processing event", txt, re.M)
            b = re.findall(r"^(\d\d):(\d\d):(\d\d) .*done processing event", txt, re.M)
            if not a or not b: tot = None; break
            t0 = int(a.group(1)) * 3600 + int(a.group(2)) * 60 + int(a.group(3)); t1 = int(b[-1][0]) * 3600 + int(b[-1][1]) * 60 + int(b[-1][2])
            s = re.findall(r"^(\d\d):(\d\d):(\d\d) .*Application Manager Stopped successfully", txt, re.M) if ends else None
            if s and (int(s[-1][0]) * 3600 + int(s[-1][1]) * 60 + int(s[-1][2]) - t0) % 86400 > (t1 - t0) % 86400: t1 = int(s[-1][0]) * 3600 + int(s[-1][1]) * 60 + int(s[-1][2])
            tot += (t1 - t0) % 86400
            if prev is not None: up += (t0 - prev) % 86400
            prev = t1
        if tot is not None:
            res[f"atlas {step}"] = {"loop_s": tot, "startup_s": up if f"atlas {step}" in starts else None}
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
