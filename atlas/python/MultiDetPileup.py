"""Digitisation set-up of the pileup switch (atlas/run_atlas.sh with MULTIDET_PILEUP=1): makes the pileup of a job depend on
the job's seed. Used as a preExec and a postExec of the digitisation substep of Reco_tf.py / Digi_tf.py:

    --preExec  'HITtoRDO:from MultiDetPileup import random_mu; random_mu(flags, seed=150000)'
    --postExec 'HITtoRDO:from MultiDetPileup import setup; setup(flags, cfg, seed=150000)'

For a serial or multi-PROCESS digitisation (PileUpEventLoopMgr; Reco_tf.py always runs a pileup digitisation that way). The
release's threaded pileup code (standalone Digi_tf.py --multithreaded True) has none of these services and fails here.

Direct pileup digitisation (Athena 25.0.72, PileUpEventLoopMgr) reads the minimum-bias pool in sequence and chooses nothing
about it at random; three things are the same in every job unless set here (release files read: DigitizationConfig/PileUpConfig.py,
Control/PileUpComps/src/{PileUpEventLoopMgr,BkgStreamsCache,ArrayBM}.cxx, Control/RngComps/src/AtDSFMTGenSvc.cxx):

  1. Start position in the pool. LowPtMinBiasEventSelector starts at the first event of the file list in every job, and in
     every sub-job of --splitConfig. Set here: SkipEvents = pool_start(seed, step, events in the pool), see below.
  2. Stream PileUpCollXingStream (number of collisions in each bunch crossing; which background store takes the next pool
     event). It is reseeded from (event number, run number, offset 340) when the algorithms of an event start, which is
     AFTER the pileup of that event was drawn (PileUpEventLoopMgr::nextEvent): event k is drawn from the state left by
     event k-1, the first event of a process from the start-up seed, which is the offset entry alone. The signal events
     are numbered 1..N in run 470000 in every job, and the four sub-jobs of --splitConfig are four processes. Set here:
     offset = 340 + 4 * seed + sub-job, another one for every sub-job of every job. (It was 340 + seed: the first events
     of the four sub-jobs of a job then had the same numbers of collisions in every crossing.)
  3. Position of the signal crossing in the bunch train (service ArrayBM). Seed 0 (the default) = stream BEAMINT from
     (event number, run number); set here: Seed = seed, the service's own (seed, run, event) generator.

Also set: PileUpEventLoopMgr.AllowSerialAndMPToDiffer = False (default of setup(); the release's own reproducibility test
does the same). A worker process that skips signal events then steps through the pool exactly as a serial job does, so the
pool events of a signal event do not depend on which worker took which event. They, and the event's mu (random_mu below),
depend on the event's POSITION in its sub-job, that is on the order of the events in the signal HITS file: what fixes the
ATLAS pileup of an event is (seed, pool file list, number of events, order of HITS.pool.root), and atlas/pileup_record.py
writes it down and checks it against that order. The order of HITS is the order in which the simulation wrote the events:
with ATLAS_NTHREADS > 1 it depends on the threads' timing and changes from run to run, so a repeat of a job (same seed)
gives out the same pileup and mu values but not to the same events. With 1 thread a repeat is identical (two runs of seed
150000, 8 events, 1 thread, lxplus950, 2026-12-11: review_pileup2 s1 = s2). Measured cost against the release default (16 events,
4 workers, 2026-12-10): 3% more CPU and wall time; with the default the pool events of 14 of 16 signal events were others
than a serial job's.

Tested 2026-12-10 (Athena 25.0.72): each of the three settings alone and all together change what they should and nothing
else; an identical repeat reproduces every list of pool events; under 4 and 3 worker processes with --splitConfig the
record's check of the pool sequence passes.

Order of reading (argument `read` of setup(), knob ATLAS_PILEUP_READ of atlas/run_atlas.sh; see parse_read). Default, and
unchanged: in list order from pool_start. Every signal event then takes CONSECUTIVE pool events for its own crossing, and
two events whose in-time stretches overlap share that pileup. Opt-in: "thin:<keep>:1" makes every sub-job read its own
random fraction <keep> of the pool positions, from a start drawn uniformly over the pool (selector property
SkipEventRanges); "shuffle" reads the pool files in an order of its own (useful only with files of a few events).
read_plan() gives the pool events a sub-job reads and is what atlas/pileup_record.py checks the record against. Argument
`min_pool` (knob MULTIDET_PILEUP_MIN_POOL): the digitisation refuses a pool with fewer events. Known answers:
atlas/tests/test_pileup_read.py.

pool_start(seed, step, n) = (seed * 7919 + step * (n // 4)) % n: consecutive seeds start 7919 events apart (modulo the pool
size; 7919 is prime, so all start positions are used before one repeats), and the four beam-spot sub-jobs of one job start a
quarter of the pool apart. The same function is used by atlas/pileup_record.py to check the record.

mu of each event (random_mu, the preExec). By default the release gives job number j two runs of consecutive mu values of
each sub-job's part of the campaign profile (getRunLumiInfoFragment): ONE job does not follow the profile (200 events: sd of
mu 5 to 35 against the profile's 15.15), a set of jobs only with 200 events each and 20 job numbers in a row. The release
also has a draw per event, getRandomlySampledRunLumiInfoFragment: every event of a sub-job gets one row of that sub-job's
part of the profile, with probability proportional to the row's number of events. No flag or transform argument reaches it
(generatePileUpProfile has the argument randomMuSampling; nothing in the release sets it), so random_mu wraps the two
functions before the skeleton builds the profile: it must run as a preExec. The release seeds the draw with the job number
alone, the same in the four sub-jobs, and the first three sub-jobs have the same list of (mu, events): they would draw the
same mu values. The seed used here is mu_seed(seed, sub-job) = 4 * seed + sub-job. atlas/pileup_record.py makes the same
draw and checks the sampled mu against it. The four sub-jobs hold 22, 22, 22 and 34% of the profile and of the events, so
a job follows the profile when its events split that way (from 50 events on; 4 or 8 events split 25% each: mean 54.9
expected, not 54.1).

Order of the mu values (mu_order). The release returns the drawn rows sorted by (run, start time), which in this profile is
rising mu, and the event-ID modifier (EvtIdModifierSvc, filled from that list by AthenaKernel/EventIdOverrideConfig) gives
event k of a sub-job the row (k + events skipped) modulo the list: mu rose with the position of the event in sub-jobs 0 to
2 (Spearman +0.999; the first 10 events of a 200-event job had mean mu 37.6 against 54.1) and, rotated by the 132 skipped
events, in sub-job 3 (+0.667). random_mu now hands the rows over in an order drawn from (seed, sub-job). The values are
the same (the same multiset: same mean and shape); which event gets which value changes. Nothing in the release depends on
the order of the list (Athena 25.0.72: the modifier maps an index through cumulative counts; LumiProfileSvc keeps a map;
the run and lumi-block ranges and maxNevtsPerXing take min / max). Measured with the release's own functions (1,000 seeds
x 200 events, 2026-12-11, lxplus988): Spearman(position, mu) -0.0003 to +0.0036 (+- 0.005) in the four sub-jobs. A
sub-job's events still all come from its own part of the profile (sub-job 3, the last 34% of a job, has mean mu about 48,
the others about 57).
"""
import math, random

try:
    from AthenaCommon.Logging import logging
    log = logging.getLogger("MultiDetPileup")
except ImportError:   # atlas/pileup_record.py and tests import the functions below without a release
    import logging; log = logging.getLogger("MultiDetPileup")

STRIDE = 7919          # start positions of consecutive seeds are this many pool events apart (modulo the pool size)
STREAM = "PileUpCollXingStream"
BASE_OFFSET = 340      # the release's fixed reseeding offset of that stream (PileUpConfig.PileUpConfigdSFMT)
SMALL_POOL = 4000      # pool events one signal event can read (39 crossings * mu 98.5 = 3,842; 3,886 seen in a 200-event job)


def pool_start(seed, step, n_pool):
    """first pool event (0-based position in the file list) read by sub-job `step` of the job with this seed"""
    return (int(seed) * STRIDE + max(int(step), 0) * (int(n_pool) // 4)) % int(n_pool) if n_pool > 0 else 0


def mu_seed(seed, step):
    """seed of the mu draw of sub-job `step` of the job with this seed (random_mu; atlas/pileup_record.py uses the same)"""
    return 4 * int(seed) + max(int(step), 0)


def mu_order(seed, step, n):
    """the order in which sub-job `step` of the job `seed` hands its n drawn rows (mu values) to its events: a permutation of
    0..n-1 drawn from (seed, step). The release returns the drawn rows sorted by (run, start time), which is rising mu, and the
    digitisation gives them to the events in their order in the HITS file: without this permutation mu would rise with the
    position of the event inside every sub-job (see the top)."""
    out = list(range(int(n))); random.Random(f"MultiDetPileup mu order {int(seed)} {int(step)}").shuffle(out); return out


def random_mu(flags, seed):
    """preExec of the digitisation: the mu of every event is drawn at random from the campaign profile (see the top)"""
    import RunDependentSimComps.PileUpUtils as utils
    import RunDependentSimComps.RunDependentMCTaskIterator as task_iterator
    seed = int(seed)
    generate, sample = utils.generatePileUpProfile, task_iterator.getRandomlySampledRunLumiInfoFragment

    def generate_random(flags, profile, **kw):
        step = flags.ExecutorSplitting.Step if flags.ExecutorSplitting.TotalSteps > 1 else 0

        def sample_seeded(jobnumber, task, maxEvents, totalEvents, skipEvents, sequentialEventNumbers=False):
            if sequentialEventNumbers:   # the release would number the events from the number it seeds with
                raise RuntimeError("MultiDetPileup.random_mu: not with Digitization.PU.ForceSequentialEventNumbers")
            log.info("mu of %d events drawn at random from %d rows (%d events) of the profile, seed %d (job seed %d, sub-job %d); "
                     "handed to the events in an order drawn for this sub-job (mu_order), not in rising mu",
                     maxEvents, len(task), sum(x["evts"] for x in task), mu_seed(seed, step), seed, step)
            rows = sample(jobnumber=mu_seed(seed, step), task=task, maxEvents=maxEvents, totalEvents=totalEvents, skipEvents=skipEvents)
            return [rows[i] for i in mu_order(seed, step, len(rows))]

        task_iterator.getRandomlySampledRunLumiInfoFragment = sample_seeded   # generatePileUpProfile imports it when called
        try: return generate(flags, profile, **dict(kw, randomMuSampling=True))
        finally: task_iterator.getRandomlySampledRunLumiInfoFragment = sample

    utils.generatePileUpProfile = generate_random   # setupPileUpProfile, called by the skeleton after the preExec, looks it up there


def uniform_start(seed, step, n_pool):
    """a start position drawn uniformly over the pool for sub-job `step` of the job `seed` (used when the pool is thinned: with
    pool_start, jobs with consecutive seeds lie on one stretch of 4 * 7919 * jobs pool events whatever the size of the pool)"""
    return random.Random(f"MultiDetPileup start {int(seed)} {int(step)}").randrange(int(n_pool)) if n_pool > 0 else 0


def parse_read(read):
    """ATLAS_PILEUP_READ -> (order, thin). How a digitisation sub-job goes through the pool:
      ""                         order "seq": the file list as given, from pool_start (the chain as it was)
      "shuffle"                  order "shuffle": the pool FILES in an order drawn for every sub-job and every pass over the pool
      "thin:<keep>:<group>"      thin = (keep, group): only groups of <group> consecutive pool positions are read, with gaps drawn
                                 at random in between such that the fraction <keep> of the positions is read; from uniform_start
      "shuffle+thin:<keep>:<group>"   both: every visit of a file reads a random part of it
    (The cache's ReadDownscaleFactor is no handle: set to 10 by post-exec it changed nothing in the record.)"""
    read = (read or "").strip(); order, thin = "seq", ()
    for part in [x for x in read.split("+") if x]:
        f = part.split(":")
        if part == "seq": pass
        elif part == "shuffle": order = "shuffle"
        elif f[0] == "thin" and len(f) == 3:
            thin = (float(f[1]), int(f[2]))
            if not (0 < thin[0] < 1 and thin[1] >= 1): raise ValueError(f"ATLAS_PILEUP_READ={read!r}: thin:<keep fraction in (0,1)>:<group size >= 1>")
        else: raise ValueError(f"ATLAS_PILEUP_READ={read!r}: empty, 'shuffle', 'thin:<keep>:<group>', 'shuffle+thin:<keep>:<group>'")
    return order, thin


def shuffled_order(n_files, seed, step, rep):
    """order (list of file indices) in which pass `rep` of sub-job `step` of the job `seed` goes through the n_files pool files"""
    out = list(range(int(n_files))); random.Random(f"MultiDetPileup shuffle {int(seed)} {int(step)} {int(rep)}").shuffle(out); return out


def thin_runs(seed, step, keep, group):
    """generator of (offset, group): the stream positions offset .. offset+group-1 (counted from the sub-job's first position) are
    read, everything between two groups is skipped. Gap lengths are whole numbers drawn uniformly from 0 .. g, g = 2*group*(1-keep)/keep:
    the mean gap is group*(1-keep)/keep and the fraction `keep` is read. Where g is not a whole number (keep 0.15: 11.33) the upper
    end is g rounded down or up, drawn for every gap such that the mean gap stays g/2."""
    r = random.Random(f"MultiDetPileup thin {int(seed)} {int(step)}"); g = 2 * group * (1 - keep) / keep
    lo = int(math.floor(g + 1e-9)); frac = g - lo if g - lo > 1e-9 else 0.0; pos = 0
    while True:
        top = lo + (r.random() < frac) if frac else lo           # no extra draw where g is a whole number (0.05, 0.1, 0.2, 0.25, 0.4, 0.5)
        pos += r.randint(0, top); yield pos, group; pos += group


def read_plan(seed, step, counts, read):
    """generator of the pool events sub-job `step` reads, in order, as (file index, entry). counts = events per pool file in list
    order. The same function configures nothing: setup() below sets the selector accordingly and atlas/pileup_record.py compares."""
    order, thin = parse_read(read); n_pool = sum(counts); nf = len(counts)
    def base():
        if order == "shuffle":
            rep = 0
            while True:
                for fi in shuffled_order(nf, seed, step, rep):
                    for e in range(counts[fi]): yield fi, e
                rep += 1
        else:
            flat = [(fi, e) for fi in range(nf) for e in range(counts[fi])]
            pos = uniform_start(seed, step, n_pool) if thin else pool_start(seed, step, n_pool)
            while True: yield flat[pos % n_pool]; pos += 1
    if not thin: yield from base(); return
    it = base(); at = 0
    for off, g in thin_runs(seed, step, *thin):
        while at < off: next(it); at += 1
        for _ in range(g): yield next(it); at += 1


def pool_files(flags):
    """the distinct pool files in list order (the release repeats the list so that it never ends)"""
    seen, out = set(), []
    for f in flags.Digitization.PU.LowPtMinBiasInputCols:
        if f not in seen: seen.add(f); out.append(f)
    return out


def pool_events(files):
    """events per pool file, from the files' metadata"""
    from PyUtils.MetaReader import read_metadata
    return [int(read_metadata(f, mode="tiny")[f]["nentries"]) for f in files]


def pool_events_needed(flags, n_rep, n_pool):
    """upper limit of the pool events one sub-job reads, as the release counts it when it sizes the file list
    (RunDependentSimComps.PileUpUtils.generateBackgroundInputCollections: crossings * pool events per crossing * (1 + signal events);
    without Exec.MaxEvents the release counts the events of the input files: then its list, which holds one pass more than needed)"""
    pu = flags.Digitization.PU
    if flags.Exec.MaxEvents > 0:
        return int(math.ceil((1 + pu.FinalBunchCrossing - pu.InitialBunchCrossing) * float(pu.NumberOfLowPtMinBias) * (1 + int(flags.Exec.MaxEvents))))
    return max(n_rep - 1, 1) * n_pool


def setup(flags, cfg, seed, serial_equals_mp=True, read="", min_pool=0):
    seed = int(seed); order, thin = parse_read(read)
    files = pool_files(flags)
    if not files: raise RuntimeError("MultiDetPileup.setup: no low-pT minimum-bias input (Digitization.PU.LowPtMinBiasInputCols is empty)")
    nev = pool_events(files); n_pool = sum(nev)
    if n_pool < int(min_pool): raise RuntimeError(f"MultiDetPileup.setup: the pool has {n_pool} events, fewer than the {int(min_pool)} asked for (MULTIDET_PILEUP_MIN_POOL)")
    # a pool event twice in ONE signal event: when the event steps over more pool positions than the pool holds (as is: a pool
    # of fewer than SMALL_POOL events; thinned: fewer than SMALL_POOL / keep). Said for the opt-in mode only: nothing is added
    # to the log of a job that reads as before.
    if thin and n_pool * thin[0] < SMALL_POOL:
        alt = f", or a fraction of {SMALL_POOL / n_pool:.2f}" if n_pool > SMALL_POOL else ""
        log.warning("pool of %d events read with '%s': a signal event at the largest mu steps over %d pool positions, so pool events come back inside single signal events (not with a pool of %d events%s)",
                    n_pool, read, int(SMALL_POOL / thin[0]), int(SMALL_POOL / thin[0]), alt)
    step = flags.ExecutorSplitting.Step if flags.ExecutorSplitting.TotalSteps > 1 else 0
    sel = cfg.getService("LowPtMinBiasEventSelector")
    n_rep = max(len(flags.Digitization.PU.LowPtMinBiasInputCols) // len(files), 1)   # passes over the pool that the release provides for
    skip = 0 if order == "shuffle" else uniform_start(seed, step, n_pool) if thin else pool_start(seed, step, n_pool)
    passes = n_rep; extra = ""
    if thin:
        # skip ranges for as many pool events as the release says the sub-job may need, and no more: the selector drops a finished
        # range from the front of a vector, so every range costs time in proportion to the number of ranges after it
        need = pool_events_needed(flags, n_rep, n_pool); ranges = []; end = 0; kept = 0
        for off, n in thin_runs(seed, step, *thin):
            if off > end: ranges.append((skip + end + 1, skip + off))      # the selector counts events from 1, the start position included
            end = off + n; kept += n
            if kept >= need: break
        passes = (skip + end) // n_pool + 2                                # the positions stepped over, and a spare pass
        sel.SkipEventRanges = ",".join(f"{a}-{b}" if b > a else f"{a}" for a, b in ranges)
        sel.OutputLevel = 4                                                 # WARNING: the selector prints an INFO line for every skipped event
        extra += f"; reads groups of {thin[1]} pool events, fraction {thin[0]} of the positions ({len(ranges)} skip ranges over {end} positions for {need} pool events)"
    if order == "shuffle":
        cols = []
        for rep in range(passes): cols += [files[i] for i in shuffled_order(len(files), seed, step, rep)]
        sel.InputCollections = cols
        extra += f"; pool files in an order of their own for this sub-job ({passes} passes)"
    elif thin: sel.InputCollections = files * passes
    mode = read or "seq"

    sel.SkipEvents = skip

    rng = cfg.getService("AtDSFMTGenSvc")
    seeds = [s for s in rng.Seeds if s.split()[0] != STREAM]
    if len(seeds) == len(rng.Seeds): raise RuntimeError(f"MultiDetPileup.setup: no {STREAM} entry in AtDSFMTGenSvc.Seeds = {list(rng.Seeds)}")
    offset = (BASE_OFFSET + 4 * seed + step) % 2**32   # step 0..3: one offset per sub-job of a job, none shared between jobs
    rng.Seeds = seeds + [f"{STREAM} OFFSET {offset} 123 345"]

    cfg.getService("ArrayBM").Seed = seed

    cfg.getService("PileUpEventLoopMgr").AllowSerialAndMPToDiffer = not serial_equals_mp

    log.info("seed %d, sub-job %d of %d: pool of %d files, %d events (%s); LowPtMinBiasEventSelector.SkipEvents = %d; "
             "AtDSFMTGenSvc.Seeds = %s; ArrayBM.Seed = %d; PileUpEventLoopMgr.AllowSerialAndMPToDiffer = %s; read mode %s%s",
             seed, step, flags.ExecutorSplitting.TotalSteps, len(files), n_pool, " ".join(str(n) for n in nev), skip,
             list(rng.Seeds), seed, not serial_equals_mp, mode, extra)
