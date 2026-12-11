"""Digitisation set-up of the pileup switch (atlas/run_atlas.sh with MULTIDET_PILEUP=1): makes the pileup of a job depend on
the job's seed. Used as a postExec of the digitisation substep of Reco_tf.py / Digi_tf.py:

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
pool events of a signal event do not depend on which worker took which event: (pool file list, seed, number of events) fix
the choice, and atlas/pileup_record.py writes it down and checks it. Measured cost against the release default (16 events,
4 workers, 2026-12-10): 3% more CPU and wall time; with the default the pool events of 14 of 16 signal events were others
than a serial job's.

Tested 2026-12-10 (Athena 25.0.72): each of the three settings alone and all together change what they should and nothing
else; an identical repeat reproduces every list of pool events; under 4 and 3 worker processes with --splitConfig the
record's check of the pool sequence passes.

pool_start(seed, step, n) = (seed * 7919 + step * (n // 4)) % n: consecutive seeds start 7919 events apart (modulo the pool
size; 7919 is prime, so all start positions are used before one repeats), and the four beam-spot sub-jobs of one job start a
quarter of the pool apart. The same function is used by atlas/pileup_record.py to check the record.
"""
from AthenaCommon.Logging import logging
log = logging.getLogger("MultiDetPileup")

STRIDE = 7919          # start positions of consecutive seeds are this many pool events apart (modulo the pool size)
STREAM = "PileUpCollXingStream"
BASE_OFFSET = 340      # the release's fixed reseeding offset of that stream (PileUpConfig.PileUpConfigdSFMT)


def pool_start(seed, step, n_pool):
    """first pool event (0-based position in the file list) read by sub-job `step` of the job with this seed"""
    return (int(seed) * STRIDE + max(int(step), 0) * (int(n_pool) // 4)) % int(n_pool) if n_pool > 0 else 0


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


def setup(flags, cfg, seed, serial_equals_mp=True):
    seed = int(seed)
    files = pool_files(flags)
    if not files: raise RuntimeError("MultiDetPileup.setup: no low-pT minimum-bias input (Digitization.PU.LowPtMinBiasInputCols is empty)")
    nev = pool_events(files); n_pool = sum(nev)
    step = flags.ExecutorSplitting.Step if flags.ExecutorSplitting.TotalSteps > 1 else 0
    skip = pool_start(seed, step, n_pool)

    cfg.getService("LowPtMinBiasEventSelector").SkipEvents = skip

    rng = cfg.getService("AtDSFMTGenSvc")
    seeds = [s for s in rng.Seeds if s.split()[0] != STREAM]
    if len(seeds) == len(rng.Seeds): raise RuntimeError(f"MultiDetPileup.setup: no {STREAM} entry in AtDSFMTGenSvc.Seeds = {list(rng.Seeds)}")
    offset = (BASE_OFFSET + 4 * seed + step) % 2**32   # step 0..3: one offset per sub-job of a job, none shared between jobs
    rng.Seeds = seeds + [f"{STREAM} OFFSET {offset} 123 345"]

    cfg.getService("ArrayBM").Seed = seed

    cfg.getService("PileUpEventLoopMgr").AllowSerialAndMPToDiffer = not serial_equals_mp

    log.info("seed %d, sub-job %d of %d: pool of %d files, %d events (%s); LowPtMinBiasEventSelector.SkipEvents = %d; "
             "AtDSFMTGenSvc.Seeds = %s; ArrayBM.Seed = %d; PileUpEventLoopMgr.AllowSerialAndMPToDiffer = %s",
             seed, step, flags.ExecutorSplitting.TotalSteps, len(files), n_pool, " ".join(str(n) for n in nev), skip,
             list(rng.Seeds), seed, not serial_equals_mp)
