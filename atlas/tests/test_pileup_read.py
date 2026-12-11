#!/usr/bin/env python3
"""Tests of the reading plans of atlas/python/MultiDetPileup.py (knob ATLAS_PILEUP_READ). No release, no /cvmfs, no network:

    python3 -I -B atlas/tests/test_pileup_read.py

Each test is a known answer: the plan of a small pool worked out by hand, or the events that an emulation of the release's
event selector gives out when it is set the way setup() sets it. The emulation follows EventSelectorAthenaPool::next of
Athena 25.0.72 (Database/AthenaPOOL/EventSelectorAthenaPool/src/EventSelectorAthenaPool.cxx, lines 368 to 404): the event
with count c (from 1, over the file list) is given out if c > SkipEvents and (no skip range is left or c is below the start
of the first one); a range is dropped once c has reached its end. What it gives out must be read_plan(), for at least as
many pool events as the release says the sub-job may need. Jobs in the release (8 events, pool of 500, thin:0.05:1 and
thin:0.2:1) gave records that atlas/pileup_record.py found equal to the plan.
"""
import io, itertools, logging, os, sys, unittest
from types import SimpleNamespace as NS

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "python"))
import MultiDetPileup as M
from MultiDetPileup import parse_read, shuffled_order, thin_runs, pool_start, uniform_start, read_plan
M.log.addHandler(logging.NullHandler())   # the warnings of setup() are tested below, not printed


def take(g, n):
    return list(itertools.islice(g, n))


class Svc:
    def __init__(self, **kw): self.__dict__.update(kw)


class Cfg:
    """the four services setup() touches"""
    def __init__(self):
        self.s = {"AtDSFMTGenSvc": Svc(Seeds=["PileUpCollXingStream OFFSET 340 123 345", "other 1 2"]),
                  "LowPtMinBiasEventSelector": Svc(InputCollections=None, SkipEventRanges=""), "ArrayBM": Svc(), "PileUpEventLoopMgr": Svc()}
    def getService(self, n): return self.s[n]


def flags(nev, files, counts, step):
    """the flags setup() reads, for a sub-job of nev events: 39 crossings, 98.5 pool events per crossing, and the release's file
    list (the pool repeated until it holds the events the sub-job may need)"""
    return NS(Exec=NS(MaxEvents=nev), ExecutorSplitting=NS(Step=step, TotalSteps=4),
              Digitization=NS(PU=NS(FinalBunchCrossing=6, InitialBunchCrossing=-32, NumberOfLowPtMinBias=98.5,
                                    LowPtMinBiasInputCols=files * (1 + -(-int(39 * 98.5 * (1 + nev)) // sum(counts))))))


def selector(sel, files, counts, n):
    """the first n events EventSelectorAthenaPool::next gives out with sel's settings, as (file index, entry); number of ranges"""
    cols = sel.InputCollections; skip = sel.SkipEvents
    rg = [tuple(int(v) for v in (x.split("-") * 2)[:2]) for x in sel.SkipEventRanges.split(",") if x]
    assert rg == sorted(rg)
    out = []; c = 0; k = 0; idx = {f: i for i, f in enumerate(files)}
    for f in cols:
        for e in range(counts[idx[f]]):
            c += 1
            if c > skip and (k >= len(rg) or c < rg[k][0]): out.append((idx[f], e))
            else:
                while k < len(rg) and c >= rg[k][1]: k += 1
            if len(out) >= n: return out, len(rg)
    return out, len(rg)


def run_setup(nev, files, counts, step, read="", **kw):
    """setup() on fake flags and services for a pool with these events per file -> (flags, selector service)"""
    M.pool_events = lambda fs: list(counts)
    fl = flags(nev, files, counts, step); cfg = Cfg(); sel = cfg.getService("LowPtMinBiasEventSelector")
    sel.InputCollections = list(fl.Digitization.PU.LowPtMinBiasInputCols)
    M.setup(fl, cfg, seed=7, read=read, **kw)
    return fl, sel


class Parse(unittest.TestCase):
    def test_modes(self):
        self.assertEqual(parse_read(""), ("seq", ()))
        self.assertEqual(parse_read("shuffle"), ("shuffle", ()))
        self.assertEqual(parse_read("thin:0.2:5"), ("seq", (0.2, 5)))
        self.assertEqual(parse_read("shuffle+thin:0.1:1"), ("shuffle", (0.1, 1)))

    def test_rejects(self):
        for bad in ("thin", "thin:2:5", "thin:0.2:0", "x", "shuffle+x", "downscale:10"):
            with self.assertRaises(ValueError, msg=bad): parse_read(bad)


class Pieces(unittest.TestCase):
    def test_pool_start_unchanged(self):
        self.assertEqual([pool_start(7, s, 500) for s in range(4)], [433, 58, 183, 308])

    def test_shuffle_is_a_permutation_and_differs(self):
        o = [shuffled_order(20, 7, s, r) for s in range(4) for r in range(3)]
        self.assertTrue(all(sorted(x) == list(range(20)) for x in o))
        self.assertEqual(len(set(map(tuple, o))), 12)             # 4 sub-jobs x 3 passes, all different
        self.assertNotEqual(shuffled_order(20, 8, 0, 0), o[0])    # another seed

    def test_thin_fraction_and_order(self):
        for keep, group in ((0.2, 5), (0.1, 5), (0.5, 1), (0.2, 1), (0.05, 1), (0.15, 1), (0.3, 1), (0.07, 1), (0.7, 1), (0.9, 1), (0.13, 3)):
            runs = take(thin_runs(7, 1, keep, group), 200000); last = runs[-1][0] + runs[-1][1]
            self.assertLess(abs(sum(g for _, g in runs) / last / keep - 1), 0.01, (keep, group))    # the fraction asked for, to 1%
            self.assertTrue(all(runs[i][0] >= runs[i - 1][0] + runs[i - 1][1] for i in range(1, len(runs))), (keep, group))

    def test_thin_known_offsets(self):
        # the first positions read, as in the jobs measured on 2026-12-11 (pool_reuse.md section 8): a change of these numbers
        # changes which pool events every thinned job reads
        for args, first in (((7, 0, 0.05, 1), [37, 46, 67, 95, 118, 139, 168, 199, 205, 243]), ((150000, 2, 0.05, 1), [6, 39, 64, 77, 104, 121, 142, 166, 189, 194]),
                            ((150000, 1, 0.2, 1), [3, 7, 13, 16, 23, 28, 34, 35, 39, 48]), ((7, 3, 0.1, 2), [11, 17, 22, 48, 60, 75, 106, 109, 129, 143])):
            self.assertEqual([o for o, _ in take(thin_runs(*args), 10)], first, args)

    def test_uniform_start(self):
        u = [uniform_start(seed, s, 10000) for seed in range(2000) for s in range(4)]
        self.assertLess(abs(sum(u) / len(u) - 5000), 100)         # 8,000 draws: sd of the mean 32
        self.assertTrue(min(u) < 50 and max(u) > 9950)
        self.assertEqual(uniform_start(7, 1, 10000), uniform_start(7, 1, 10000))


class MuOrder(unittest.TestCase):
    def test_permutation_known_and_distinct(self):
        o = M.mu_order(150000, 0, 44)
        self.assertEqual(sorted(o), list(range(44))); self.assertEqual(o, M.mu_order(150000, 0, 44))
        self.assertEqual(o[:10], [12, 27, 1, 25, 26, 21, 11, 42, 18, 41])     # as measured on 2026-12-11: a change reorders every job's mu
        self.assertEqual(len({tuple(M.mu_order(s, k, 44)) for s in (150000, 150001) for k in range(4)}), 8)
        self.assertEqual(M.mu_order(7, 3, 0), []); self.assertEqual(M.mu_order(7, 3, 1), [0])

    def test_random_mu_hands_over_the_rows_in_that_order(self):
        """random_mu with stand-ins for the two release modules it wraps: the rows the release draws (rising mu) come back as the
        same rows, in mu_order(seed, sub-job)"""
        import types
        rows = [{"mu": float(m), "evts": 1} for m in range(10, 54)]                          # 44 rows, rising, as the release returns them
        utils = types.ModuleType("RunDependentSimComps.PileUpUtils"); it = types.ModuleType("RunDependentSimComps.RunDependentMCTaskIterator")
        seen = {}
        it.getRandomlySampledRunLumiInfoFragment = lambda **kw: seen.setdefault("kw", kw) and list(rows)
        def generate(flags, profile, **kw):
            seen["random"] = kw.get("randomMuSampling")
            return it.getRandomlySampledRunLumiInfoFragment(jobnumber=1, task=rows, maxEvents=44, totalEvents=200, skipEvents=0)
        utils.generatePileUpProfile = generate
        pkg = types.ModuleType("RunDependentSimComps"); pkg.PileUpUtils, pkg.RunDependentMCTaskIterator = utils, it
        saved = {k: sys.modules.get(k) for k in ("RunDependentSimComps", utils.__name__, it.__name__)}
        sys.modules.update({"RunDependentSimComps": pkg, utils.__name__: utils, it.__name__: it})
        try:
            M.random_mu(None, seed=150000)
            got = utils.generatePileUpProfile(NS(ExecutorSplitting=NS(Step=2, TotalSteps=4)), "profile")
        finally:
            for k, v in saved.items():
                if v is None: sys.modules.pop(k, None)
                else: sys.modules[k] = v
        self.assertTrue(seen["random"]); self.assertEqual(seen["kw"]["jobnumber"], M.mu_seed(150000, 2))
        self.assertEqual(got, [rows[i] for i in M.mu_order(150000, 2, 44)]); self.assertEqual(sorted(r["mu"] for r in got), [r["mu"] for r in rows])
        self.assertEqual(it.getRandomlySampledRunLumiInfoFragment.__name__, "<lambda>")      # the release function is put back


class Plan(unittest.TestCase):
    counts = [25] * 20; flat = [(f, e) for f in range(20) for e in range(25)]

    def test_sequential(self):
        self.assertEqual(take(read_plan(7, 2, self.counts, ""), 700), [self.flat[(183 + i) % 500] for i in range(700)])

    def test_shuffle(self):
        p = take(read_plan(7, 2, self.counts, "shuffle"), 1000)
        self.assertEqual(sorted(p[:500]), self.flat); self.assertEqual(sorted(p[500:]), self.flat); self.assertNotEqual(p[:500], p[500:])
        self.assertEqual([f for f, e in p[:500:25]], shuffled_order(20, 7, 2, 0))      # whole files, in the drawn order
        self.assertTrue(all(p[i][1] == i % 25 for i in range(1000)))                   # each from its entry 0

    def test_thin(self):
        t = take(read_plan(7, 2, self.counts, "thin:0.2:1"), 400); pos = [f * 25 + e for f, e in t]; st = uniform_start(7, 2, 500)
        steps = [(b - a) % 500 for a, b in zip(pos, pos[1:])]
        self.assertLessEqual((pos[0] - st) % 500, 8)
        self.assertTrue(min(steps) >= 1 and max(steps) <= 9)      # gaps 0..8, then one event
        self.assertLess(abs(sum(steps) / len(steps) - 5), 0.4)

    def test_shuffle_and_thin(self):
        t = take(read_plan(7, 2, self.counts, "shuffle+thin:0.2:1"), 300); full = take(read_plan(7, 2, self.counts, "shuffle"), 2500)
        idx = []; k = 0
        for x in t:
            while full[k] != x: k += 1
            idx.append(k); k += 1
        self.assertTrue(all(1 <= b - a <= 9 for a, b in zip(idx, idx[1:])))            # a subsequence of the shuffled plan

    def test_plans_differ(self):
        m = "shuffle+thin:0.2:1"
        self.assertNotEqual(take(read_plan(7, 1, self.counts, m), 50), take(read_plan(7, 2, self.counts, m), 50))
        self.assertNotEqual(take(read_plan(8, 2, self.counts, "shuffle"), 50), take(read_plan(7, 2, self.counts, "shuffle"), 50))
        self.assertNotEqual(take(read_plan(8, 2, self.counts, "thin:0.05:1"), 50), take(read_plan(7, 2, self.counts, "thin:0.05:1"), 50))


class Setup(unittest.TestCase):
    def setUp(self): self._pool_events = M.pool_events
    def tearDown(self): M.pool_events = self._pool_events

    def test_events_needed(self):
        self.assertEqual(M.pool_events_needed(flags(2, ["a", "b"], [250, 250], 0), 25, 500), 11525)   # the release's log: 11524.5
        fl = flags(2, ["a", "b"], [250, 250], 0); fl.Exec.MaxEvents = -1
        self.assertEqual(M.pool_events_needed(fl, 25, 500), 12000)                                    # the passes of its list but one

    def test_selector_gives_the_plan(self):
        big = [f"f{i}" for i in range(400)]; small = [f"f{i}" for i in range(20)]
        for files, counts, read, nev in ((["a", "b"], [250, 250], "thin:0.05:1", 2), (["a", "b"], [250, 250], "thin:0.2:1", 2), (["a", "b"], [250, 250], "", 2),
                                         (small, [25] * 20, "shuffle", 2), (small, [25] * 20, "shuffle+thin:0.2:1", 2), (big, [250] * 400, "thin:0.05:1", 50),
                                         (["a", "b"], [250, 250], "thin:0.05:1", 68), (["a", "b", "c"], [250, 100, 7], "thin:0.1:3", 3)):
            for step in (0, 3):
                with self.subTest(files=len(files), events=sum(counts), read=read, nev=nev, step=step):
                    fl, sel = run_setup(nev, files, counts, step, read); need = M.pool_events_needed(fl, 0, 0)
                    got, nr = selector(sel, files, counts, need)
                    self.assertEqual(len(got), need)
                    self.assertEqual(got, take(read_plan(7, step, counts, read), need))

    def test_default_sets_what_it_set_before(self):
        """no read mode: only SkipEvents = pool_start; the file list and the skip ranges are not touched"""
        fl, sel = run_setup(2, ["a", "b"], [250, 250], 2)
        self.assertEqual(sel.SkipEvents, 183); self.assertEqual(sel.SkipEventRanges, "")
        self.assertEqual(sel.InputCollections, list(fl.Digitization.PU.LowPtMinBiasInputCols))
        self.assertFalse(hasattr(sel, "OutputLevel"))

    def test_warnings(self):
        buf = io.StringIO(); h = logging.StreamHandler(buf); M.log.addHandler(h); old = M.log.level; M.log.setLevel(logging.INFO)
        def said(n_files, read):
            buf.seek(0); buf.truncate(); run_setup(2, [f"f{i}" for i in range(n_files)], [250] * n_files, 0, read); return buf.getvalue()
        try:
            w = {k: said(*k) for k in ((2, ""), (40, ""), (40, "thin:0.05:1"), (40, "thin:0.5:1"), (320, "thin:0.05:1"), (40, "shuffle"))}
        finally: M.log.removeHandler(h); M.log.setLevel(old)
        self.assertTrue(all("read mode" in x and "Logging error" not in x for x in w.values()))
        self.assertIn("pool of 10000 events read with 'thin:0.05:1'", w[(40, "thin:0.05:1")])        # 10,000 * 0.05 < 4,000
        self.assertIn("80000 pool positions", w[(40, "thin:0.05:1")]); self.assertIn("pool of 80000 events, or a fraction of 0.40)", w[(40, "thin:0.05:1")])
        for k in ((2, ""), (40, ""), (40, "thin:0.5:1"), (320, "thin:0.05:1"), (40, "shuffle")): self.assertNotIn("come back", w[k], k)
        buf2 = io.StringIO(); h = logging.StreamHandler(buf2); M.log.addHandler(h)
        try: run_setup(2, ["a", "b"], [250, 250], 0, "thin:0.05:1")
        finally: M.log.removeHandler(h)
        self.assertIn("(not with a pool of 80000 events)", buf2.getvalue())                          # a pool of 500: no fraction helps

    def test_min_pool(self):
        with self.assertRaisesRegex(RuntimeError, "fewer than the 1000"): run_setup(2, ["a", "b"], [250, 250], 0, min_pool=1000)
        run_setup(2, ["a", "b"], [250, 250], 0, min_pool=500)   # a pool of exactly the limit passes


if __name__ == "__main__":
    unittest.main(verbosity=2)
