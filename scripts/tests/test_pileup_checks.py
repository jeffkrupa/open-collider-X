#!/usr/bin/env python3
"""Tests of the pileup checks of scripts/common.sh: the one default of the switch, check_pileup (the preflight that run_all.sh,
condor/job.sh and containers/run3/entrypoint.sh run before anything else) and pool_files. No release, no /cvmfs, no network:

    python3 -I -B scripts/tests/test_pileup_checks.py

Each test is a known answer: a small pool of empty or one-byte stand-in files laid out as pileup/build_pool.sh lays out a
pool, a setting, and the answer the run scripts must give (refused with a message, or accepted without a word).
"""
import os, re, subprocess, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
COMMON = os.path.join(REPO, "scripts", "common.sh")
# the pool limits off (0: no check), as for a test with a small pool: the tests of other checks set them, so that they do not
# depend on the limits' defaults of a pileup job (scripts/common.sh; class PileupDefaults)
ESC = {"MULTIDET_PILEUP_MIN_POOL": "0", "CMS_PILEUP_MIN_POOL": "0", "CMS_PILEUP_MAX_FILE_EVENTS": "0"}


def sh(script, env=None):
    """run `script` in bash after sourcing scripts/common.sh, with a clean environment plus `env`; -> (exit status, output)"""
    e = {"PATH": "/usr/bin:/bin", "HOME": "/nonexistent"}; e.update(env or {})
    r = subprocess.run(["bash", "-c", f'source "{COMMON}"; {script}'], capture_output=True, text=True, env=e)
    return r.returncode, (r.stdout + r.stderr).strip()


def touch(path, data=b"x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f: f.write(data)


def pool(T, jobs=("seed100001", "seed100002"), dets=("atlas", "cms"), name="pool"):
    """a pool as pileup/build_pool.sh writes it: <pool>/<job>/atlas/HITS.pool.root, <pool>/<job>/cms/step1_gensim.root"""
    p = os.path.join(T, name)
    for j in jobs:
        if "atlas" in dets: touch(f"{p}/{j}/atlas/HITS.pool.root")
        if "cms" in dets: touch(f"{p}/{j}/cms/step1_gensim.root")
    os.makedirs(p, exist_ok=True); return p


# the switch's one default, read from scripts/common.sh: the tests hold with either value, so the flip is that one line
with open(COMMON) as _f: DEFAULT = re.search(r'^export MULTIDET_PILEUP="\$\{MULTIDET_PILEUP:-([01])\}"$', _f.read(), re.M).group(1)


class Default(unittest.TestCase):
    def test_one_default_exported(self):
        for env, want in (({}, DEFAULT), ({"MULTIDET_PILEUP": ""}, DEFAULT), ({"MULTIDET_PILEUP": "0"}, "0"), ({"MULTIDET_PILEUP": "1"}, "1")):
            rc, out = sh('bash -c \'echo "$MULTIDET_PILEUP"\'', env)              # a child process sees it: exported
            self.assertEqual((rc, out), (0, want), env)

    def test_no_other_script_has_a_default(self):
        """the default is written once (scripts/common.sh); a ${MULTIDET_PILEUP:-...} anywhere else would be a second one"""
        hits = []
        walk = [(REPO, [], ["run_all.sh"])] + [w for top in ("atlas", "cms", "condor", "config", "containers", "gen", "pileup", "scripts", "slurm")
                                               for w in os.walk(os.path.join(REPO, top))]   # the source directories only
        for d, _, fs in walk:
            if "/build" in d[len(REPO):] or d.endswith("/tests"): continue   # tests name the pattern themselves
            for f in fs:
                if f.endswith((".sh", ".py", ".sbatch")) or f in ("Containerfile",):
                    with open(os.path.join(d, f), errors="replace") as fh: txt = fh.read()
                    hits += [f"{os.path.relpath(os.path.join(d, f), REPO)}: {m}" for m in re.findall(r"\$\{MULTIDET_PILEUP:?[-=][^}]*\}", txt)]
        self.assertEqual(hits, ['scripts/common.sh: ${MULTIDET_PILEUP:-' + DEFAULT + '}'])


class Seeds(unittest.TestCase):
    def test_seed_zero_refused(self):
        """seed 0 never worked (Pythia clock seed; cmsRun refuses engine seed 0): refused with and without pileup"""
        for pu in ("0", "1"):
            rc, out = sh("check_seed t 0", {"MULTIDET_PILEUP": pu})
            self.assertEqual(rc, 1, pu); self.assertIn("seed 0: seeds start at 1", out)

    def test_seeds(self):
        for seed, pu, ok in (("1", "0", True), ("1", "1", True), ("7", "0", True), ("150000", "1", True), ("12133486", "1", True),
                             ("12133487", "1", False), ("20000000", "1", False), ("20000000", "0", True), ("99999999999999999999", "1", False),
                             ("00", "0", False), ("08", "0", False), ("010", "1", False), ("", "0", False), ("-1", "0", False), ("1e3", "0", False), ("7 ", "0", False)):
            rc, out = sh(f"check_seed t '{seed}'", {"MULTIDET_PILEUP": pu})
            self.assertEqual(rc == 0, ok, (seed, pu, out))
        self.assertEqual(sh("check_seed t 20000000", {"CMS_SIM_SEED_OFFSET": "1"})[0], 1)   # the pool jobs' engine offset: the same bound


class CheckPileup(unittest.TestCase):
    def test_switch_values(self):
        for v in ("true", "2", "yes", " 1", "1 ", "on", "01"):
            rc, out = sh("check_pileup t", {"MULTIDET_PILEUP": v})
            self.assertEqual(rc, 1, v); self.assertIn(f"MULTIDET_PILEUP='{v}': 0 (no pileup) or 1 (pileup)", out)
        self.assertEqual(sh("check_pileup t", {})[0], int(DEFAULT), "unset = the default")   # 1 without a pool: refused
        for env in ({"MULTIDET_PILEUP": "0"}, {"MULTIDET_PILEUP": "0", "MULTIDET_PILEUP_POOL": "/no/such/dir"}):
            self.assertEqual(sh("check_pileup t", env), (0, ""), env)            # off: the pool is not looked at

    def test_pool_layouts(self):
        with tempfile.TemporaryDirectory() as T:
            p = pool(T); on = {"MULTIDET_PILEUP": "1", "MULTIDET_PILEUP_POOL": p, **ESC}
            self.assertEqual(sh("check_pileup t", on), (0, ""))
            self.assertEqual(sh("check_pileup t", dict(on, MULTIDET_PILEUP_POOL=f"{p}/seed100001")), (0, ""))   # one job directory
            self.assertEqual(sh("check_pileup t 'gen atlas cms'", dict(on, MULTIDET_PILEUP_POOL=p + "/")), (0, ""))
            for env, msg in (({"MULTIDET_PILEUP": "1"}, "needs MULTIDET_PILEUP_POOL=<a readable directory"),
                             (dict(on, MULTIDET_PILEUP_POOL=f"{T}/nothing"), f"(got '{T}/nothing')"),
                             (dict(on, MULTIDET_PILEUP_POOL=f"{p}/seed100001/atlas/HITS.pool.root"), "needs MULTIDET_PILEUP_POOL")):
                rc, out = sh("check_pileup t", env); self.assertEqual(rc, 1, env); self.assertIn(msg, out)
            os.makedirs(f"{T}/empty")
            rc, out = sh("check_pileup t", dict(on, MULTIDET_PILEUP_POOL=f"{T}/empty"))
            self.assertEqual(rc, 1); self.assertIn(f"no atlas pool file in MULTIDET_PILEUP_POOL={T}/empty", out)

    def test_detectors_of_the_steps(self):
        with tempfile.TemporaryDirectory() as T:
            a = pool(T, dets=("atlas",), name="a"); on = {"MULTIDET_PILEUP": "1", "MULTIDET_PILEUP_POOL": a, **ESC}
            rc, out = sh("check_pileup t", on); self.assertEqual(rc, 1); self.assertIn(f"no cms pool file in MULTIDET_PILEUP_POOL={a}", out)
            self.assertEqual(sh("check_pileup t 'gen atlas'", on), (0, ""))
            self.assertEqual(sh("check_pileup t gen", {"MULTIDET_PILEUP": "1"}), (0, ""))                    # no detector: no pool needed
            self.assertEqual(sh("check_pileup t ''", {"MULTIDET_PILEUP": "1"}), (0, ""))
            self.assertEqual(sh("check_pileup t", {"MULTIDET_PILEUP": "1", "ATLAS_STOP_AFTER": "sim", "CMS_STOP_AFTER": "sim"}), (0, ""))   # pool jobs
            rc, out = sh("check_pileup t", dict(on, ATLAS_STOP_AFTER="sim")); self.assertIn("no cms pool file", out)

    def test_pool_files(self):
        with tempfile.TemporaryDirectory() as T:
            p = pool(T, jobs=("b", "a", "B", "a_00001", "a_00000"))
            for f in ("x/atlas/HITS.pool.root.part", "y/cms/other.root"): touch(f"{p}/{f}")
            rc, out = sh(f"pool_files {p} cms")
            self.assertEqual(out.split("\n"), [f"{p}/{j}/cms/step1_gensim.root" for j in ("B", "a", "a_00000", "a_00001", "b")])   # LC_ALL=C order
            touch(f"{p}/atlas/HITS.pool.root")                                    # a file at the top: then that one alone, as run_atlas.sh
            self.assertEqual(sh(f"pool_files {p} atlas"), (0, f"{p}/atlas/HITS.pool.root"))
            touch(f"{p}/cms/step1_gensim.root", b"")                              # empty at the top: the job directories, as run_cms.sh
            self.assertEqual(len(sh(f"pool_files {p} cms")[1].split("\n")), 5)
            self.assertEqual(sh(f"pool_files {T}/none atlas"), (0, ""))

    def test_bad_files(self):
        with tempfile.TemporaryDirectory() as T:
            p = pool(T); on = {"MULTIDET_PILEUP": "1", "MULTIDET_PILEUP_POOL": p, **ESC}
            touch(f"{p}/seed100002/cms/step1_gensim.root", b"")
            rc, out = sh("check_pileup t", on); self.assertEqual(rc, 1); self.assertIn(f"cms pool file {p}/seed100002/cms/step1_gensim.root is empty or cannot be read", out)
            self.assertEqual(sh("check_pileup t 'gen atlas'", on), (0, ""))
            q = pool(T, name="with space"); rc, out = sh("check_pileup t", dict(on, MULTIDET_PILEUP_POOL=q))
            self.assertEqual(rc, 1); self.assertIn("has a character outside A-Za-z0-9_./+=-", out)
            r = pool(T, jobs=("j;k",), name="r"); rc, out = sh("check_pileup t", dict(on, MULTIDET_PILEUP_POOL=r))
            self.assertEqual(rc, 1); self.assertIn("j;k/atlas/HITS.pool.root' has a character outside", out)

    def test_cms_threads(self):
        with tempfile.TemporaryDirectory() as T:
            on = {"MULTIDET_PILEUP": "1", "MULTIDET_PILEUP_POOL": pool(T), **ESC}
            self.assertEqual(sh("check_pileup t", dict(on, CMS_NTHREADS="64")), (0, ""))
            rc, out = sh("check_pileup t", dict(on, CMS_NTHREADS="65")); self.assertEqual(rc, 1); self.assertIn("CMS_NTHREADS=65: at most 64", out)
            rc, out = sh("check_pileup t", dict(on, CMS_NTHREADS="4x")); self.assertEqual(rc, 1); self.assertIn("CMS_NTHREADS='4x'", out)
            self.assertEqual(sh("check_pileup t 'gen atlas'", dict(on, CMS_NTHREADS="65")), (0, ""))           # no CMS chain
            self.assertEqual(sh("check_pileup t", {"MULTIDET_PILEUP": "0", "CMS_NTHREADS": "65"}), (0, ""))   # without pileup no limit


def manifest(d, rows):
    """a pool_manifest.txt in d as pileup/pool_manifest.py writes it: rows (detector, events, path relative to d)"""
    with open(f"{d}/pool_manifest.txt", "w") as f:
        f.write("# pool_manifest.txt of a test pool\n# <detector> <events> <bytes> <path relative to this file's directory>\n")
        for det, n, p in rows: f.write(f"{det} {n} {os.path.getsize(os.path.join(d, p))} {p}\n")


class Marker(unittest.TestCase):
    """(review-flip F10) the files of a pool are read once per job: a check that passes exports MULTIDET_PILEUP_POOL_CHECKED, and
    a later check in the same process tree (the same pool, unchanged, the same limits, no other detector) does not read them"""
    def setUp(self):
        self.td = tempfile.TemporaryDirectory(); self.p = p = pool(self.td.name)
        for j in ("seed100001", "seed100002"): manifest(f"{p}/{j}", [("atlas", 250, "atlas/HITS.pool.root"), ("cms", 250, "cms/step1_gensim.root")])
        self.on = {"MULTIDET_PILEUP": "1", "MULTIDET_PILEUP_POOL": p, "MULTIDET_PILEUP_MIN_POOL": "500", "CMS_PILEUP_MIN_POOL": "500", "CMS_PILEUP_MAX_FILE_EVENTS": "0"}
        f = f"{p}/seed100002/cms/step1_gensim.root"
        self.first = f"printf x > {f} && check_pileup t"                            # the first check, of the pool as made
        self.empty = f": > {f}"                                                      # then a pool file emptied
        self.refused = f"MULTIDET_PILEUP=1: cms pool file {f} is empty or cannot be read"
    def tearDown(self): self.td.cleanup()

    def test_marker(self):
        rc, out = sh("check_pileup t && bash -c 'echo \"$MULTIDET_PILEUP_POOL_CHECKED\"'", self.on)   # exported: the job's children see it
        self.assertEqual(rc, 0); self.assertTrue(out.startswith(self.p + "|") and out.endswith("|500/500/0|atlas cms"), out)
        self.assertEqual(sh("check_pileup t gen && echo \"<${MULTIDET_PILEUP_POOL_CHECKED-}>\"", self.on), (0, "<>"))   # nothing checked: no marker
        self.assertEqual(sh("check_pool_floor t /no/such/pool atlas; echo \"<${MULTIDET_PILEUP_POOL_CHECKED-}>\"", self.on)[1].splitlines()[-1], "<>")

    def test_a_repeat_check_reads_no_file(self):
        rc, out = sh(f"{self.first} && {self.empty} && check_pileup t2 && echo skipped && check_pool_floor cms {self.p} cms && echo floor-skipped"
                     " && unset MULTIDET_PILEUP_POOL_CHECKED && check_pileup t3", self.on)
        self.assertEqual((rc, out), (1, f"skipped\nfloor-skipped\n[t3] {self.refused}"))
        rc, out = sh(f"{self.first}; {self.empty}; check_pool_floor cms {self.p} cms", dict(self.on, CMS_PILEUP_MAX_FILE_EVENTS="5"))   # a failed
        self.assertEqual(rc, 1); self.assertIn("more than CMS_PILEUP_MAX_FILE_EVENTS=5", out)                                             # check leaves
        self.assertIn("so CMS_PILEUP_MIN_POOL and CMS_PILEUP_MAX_FILE_EVENTS cannot be checked", out)                                    # no marker

    def test_what_makes_it_check_again(self):
        for again in ("CMS_PILEUP_MIN_POOL=400 check_pileup t2",                                    # other limits
                      f"mkdir {self.p}/seed100003 && check_pileup t2",                              # a job directory added
                      f"echo '# rewritten' > {self.p}/pool_manifest.txt && check_pileup t2",        # a top manifest written
                      f"echo '# again' >> {self.p}/pool_manifest.txt && check_pileup t2",           # and written again
                      f"MULTIDET_PILEUP_POOL={self.td.name}/./pool check_pileup t2 && echo not-again"):   # the same pool by another name: not again
            rc, out = sh(f"{self.first} && {self.empty} && {again}", self.on)
            if again.endswith("not-again"): self.assertEqual((rc, out), (0, "not-again")); continue
            self.assertEqual((rc, out), (1, f"[t2] {self.refused}"), again)
        rc, out = sh(f"printf x > {self.p}/seed100002/cms/step1_gensim.root && check_pileup t 'gen atlas' && {self.empty} && check_pileup t2", self.on)
        self.assertEqual((rc, out), (1, f"[t2] {self.refused}"))                                     # a detector that was not checked


class Floors(unittest.TestCase):
    """the pool floors (check_pool_floor), read from pool_manifest.txt without opening a ROOT file"""
    def setUp(self):
        self.td = tempfile.TemporaryDirectory(); T = self.T = self.td.name
        self.p = pool(T)                                                      # 2 jobs, per-job manifests: ATLAS 250 + 250, CMS 250 + 250
        for j in ("seed100001", "seed100002"): manifest(f"{self.p}/{j}", [("atlas", 250, "atlas/HITS.pool.root"), ("cms", 250, "cms/step1_gensim.root")])
        self.c3 = pool(T, jobs=[f"seed100001_{k:05d}" for k in range(4)], dets=("cms",), name="c3")   # split: 4 CMS files at the top manifest
        for j in ("seed100001", "seed100002"): touch(f"{self.c3}/{j}/atlas/HITS.pool.root")
        manifest(self.c3, [("atlas", 250, f"seed10000{i}/atlas/HITS.pool.root") for i in (1, 2)] + [("cms", 3 if k < 3 else 1, f"seed100001_{k:05d}/cms/step1_gensim.root") for k in range(4)])
        self.on = {"MULTIDET_PILEUP": "1", "MULTIDET_PILEUP_POOL": self.p, **ESC}
    def tearDown(self): self.td.cleanup()

    def test_counts(self):
        self.assertEqual(sh(f"pool_counts {self.p} atlas"), (0, "500 2 0 250"))
        self.assertEqual(sh(f"pool_counts {self.c3} cms"), (0, "10 4 0 3"))
        self.assertEqual(sh(f"pool_counts {self.p}/seed100001 cms"), (0, "250 1 0 250"))      # one job directory as the pool
        self.assertEqual(sh(f"pool_counts {self.T}/none atlas"), (0, "0 0 0 0"))

    def test_nothing_checked_or_said_without_floors(self):
        for env in ({}, {"MULTIDET_PILEUP_MIN_POOL": "0", "CMS_PILEUP_MIN_POOL": "0", "CMS_PILEUP_MAX_FILE_EVENTS": "0"}, {"CMS_PILEUP_MIN_POOL": "00"}):
            self.assertEqual(sh("check_pileup t", dict(self.on, **env)), (0, ""), env)
            self.assertEqual(sh("check_pileup t", dict(self.on, MULTIDET_PILEUP_POOL=f"{self.T}/pool/seed100001", **env)), (0, ""), env)

    def test_floors(self):
        self.assertEqual(sh("check_pileup t", dict(self.on, MULTIDET_PILEUP_MIN_POOL="500", CMS_PILEUP_MIN_POOL="500")), (0, ""))
        rc, out = sh("check_pileup t", dict(self.on, MULTIDET_PILEUP_MIN_POOL="501")); self.assertEqual(rc, 1)
        self.assertIn(f"the atlas pool {self.p} holds 500 events (pool_manifest.txt), fewer than MULTIDET_PILEUP_MIN_POOL=501; MULTIDET_PILEUP_MIN_POOL=0 for a test", out)
        rc, out = sh("check_pileup t", dict(self.on, CMS_PILEUP_MIN_POOL="501")); self.assertEqual(rc, 1); self.assertIn("fewer than CMS_PILEUP_MIN_POOL=501", out)
        self.assertEqual(sh("check_pileup t 'gen atlas'", dict(self.on, CMS_PILEUP_MIN_POOL="501"))[0], 0)          # no CMS chain
        self.assertEqual(sh("check_pileup t", dict(self.on, MULTIDET_PILEUP="0", CMS_PILEUP_MIN_POOL="501")), (0, ""))   # no pileup
        rc, out = sh("check_pool_floor atlas " + self.p + " atlas", {"MULTIDET_PILEUP_MIN_POOL": "4000"}); self.assertEqual(rc, 1)   # the detector scripts' call

    def test_file_size_limit(self):
        rc, out = sh("check_pileup t", dict(self.on, CMS_PILEUP_MAX_FILE_EVENTS="5")); self.assertEqual(rc, 1)
        self.assertIn("a cms pool file of " + self.p + " holds 250 events, more than CMS_PILEUP_MAX_FILE_EVENTS=5", out); self.assertIn("pileup/split_cms_pool.sh", out)
        on3 = dict(self.on, MULTIDET_PILEUP_POOL=self.c3)
        self.assertEqual(sh("check_pileup t", dict(on3, CMS_PILEUP_MAX_FILE_EVENTS="3", CMS_PILEUP_MIN_POOL="10", MULTIDET_PILEUP_MIN_POOL="500")), (0, ""))
        self.assertEqual(sh("check_pileup t", dict(on3, CMS_PILEUP_MAX_FILE_EVENTS="2"))[0], 1)

    def test_no_or_stale_manifest_refused(self):
        """(review-flip F2) a limit that is set and cannot be checked from the manifests refuses the job, naming the tool that
        writes a manifest and the escapes; without a limit of that detector the manifests are not looked at"""
        off = {"MULTIDET_PILEUP_MIN_POOL": "0", "CMS_PILEUP_MIN_POOL": "0", "CMS_PILEUP_MAX_FILE_EVENTS": "0"}
        atlas_only, cms_only = {**self.on, **off, "MULTIDET_PILEUP_MIN_POOL": "100"}, {**self.on, **off, "CMS_PILEUP_MAX_FILE_EVENTS": "5"}
        os.remove(f"{self.p}/seed100002/pool_manifest.txt")                                    # no manifest for one job directory
        rc, out = sh("check_pileup t", atlas_only); self.assertEqual(rc, 1)
        self.assertEqual(out, f"[t] MULTIDET_PILEUP=1: 1 of 2 atlas pool file(s) of {self.p} are not in a pool_manifest.txt (or have changed since), so MULTIDET_PILEUP_MIN_POOL cannot be checked. A manifest for this pool: pileup/pool_manifest.sh {self.p}; or MULTIDET_PILEUP_MIN_POOL=0 to run without the check")
        rc, out = sh("check_pileup t", cms_only); self.assertEqual(rc, 1)
        self.assertIn(f"1 of 2 cms pool file(s) of {self.p} are not in a pool_manifest.txt (or have changed since), so CMS_PILEUP_MIN_POOL and CMS_PILEUP_MAX_FILE_EVENTS cannot be checked. A manifest for this pool: pileup/pool_manifest.sh {self.p}; or CMS_PILEUP_MIN_POOL=0 CMS_PILEUP_MAX_FILE_EVENTS=0 to run without the check", out)
        self.assertEqual(sh(f"check_pool_floor cms {self.p} cms", {"CMS_PILEUP_MIN_POOL": "1"})[0], 1)   # the detector scripts' call
        self.assertEqual(sh("check_pileup t", dict(self.on, **off)), (0, ""))                   # no limit set: nothing looked at, nothing said
        self.assertEqual(sh("check_pileup t 'gen atlas'", cms_only), (0, ""))                   # the limits of a detector that does not mix
        os.remove(f"{self.p}/seed100001/pool_manifest.txt")                                    # no manifest at all
        rc, out = sh("check_pileup t", atlas_only); self.assertEqual(rc, 1); self.assertIn("2 of 2 atlas pool file(s)", out)
        on3 = {**self.on, **off, "MULTIDET_PILEUP_POOL": self.c3, "CMS_PILEUP_MAX_FILE_EVENTS": "3"}
        self.assertEqual(sh("check_pileup t", on3), (0, ""))                                     # covered: checked and passed
        touch(f"{self.c3}/seed100001_00004/cms/step1_gensim.root")                              # a file added after the manifest
        rc, out = sh("check_pileup t", on3); self.assertEqual(rc, 1); self.assertIn("1 of 5 cms pool file(s)", out)
        os.remove(f"{self.c3}/seed100001_00004/cms/step1_gensim.root"); self.assertEqual(sh("check_pileup t", on3), (0, ""))
        touch(f"{self.c3}/seed100001_00002/cms/step1_gensim.root", b"rewritten")              # another size than in the manifest
        rc, out = sh("check_pileup t", on3); self.assertEqual(rc, 1); self.assertIn("1 of 4 cms pool file(s)", out)
        with open(f"{self.c3}/pool_manifest.txt", "w"): pass                                   # an empty manifest
        rc, out = sh("check_pileup t", dict(on3, MULTIDET_PILEUP_MIN_POOL="1")); self.assertEqual(rc, 1)
        self.assertIn(f"2 of 2 atlas pool file(s) of {self.c3}", out); self.assertIn(f"pileup/pool_manifest.sh {self.c3}", out)

    def test_bad_values(self):
        for n in ("MULTIDET_PILEUP_MIN_POOL", "CMS_PILEUP_MIN_POOL", "CMS_PILEUP_MAX_FILE_EVENTS"):
            rc, out = sh("check_pileup t", dict(self.on, **{n: "4k"})); self.assertEqual(rc, 1, n); self.assertIn(f"{n}='4k': empty or 0 (no check), or a number of events", out)

    def test_manifest_writer_round_trip(self):
        """pileup/pool_manifest.py (with a stand-in for its ROOT count) writes what the reader reads"""
        import importlib.util
        spec = importlib.util.spec_from_file_location("pool_manifest", os.path.join(REPO, "pileup", "pool_manifest.py")); pm = importlib.util.module_from_spec(spec); spec.loader.exec_module(pm)
        q = pool(self.T, jobs=["b", "a"], name="q"); touch(f"{q}/a/atlas/HITS.pool.root", b"xyz")
        for k in range(3): touch(f"{q}/a_{k:05d}/cms/step1_gensim.root")                     # split CMS files: no ATLAS file there
        pm.entries = lambda path, tree: {"CollectionTree": 100, "Events": 3}[tree] + (7 if "/b/" in path else 0)
        old = sys.argv; sys.argv = ["pool_manifest.py", q, "--tool", "test"]
        try: self.assertEqual(pm.main(), 0)
        finally: sys.argv = old
        txt = open(f"{q}/pool_manifest.txt").read().splitlines()
        self.assertTrue(txt[0].startswith(f"# pool_manifest.txt of {q}: written by test, repository "))
        self.assertEqual(txt[2:4], ["atlas 100 3 a/atlas/HITS.pool.root", "atlas 107 1 b/atlas/HITS.pool.root"])
        self.assertIn("# total cms 22 events in 5 files, largest file 10", txt)
        self.assertEqual(sh(f"pool_counts {q} cms"), (0, "22 5 0 10")); self.assertEqual(sh(f"pool_counts {q} atlas"), (0, "207 2 0 107"))


class PileupDefaults(unittest.TestCase):
    """the defaults of a pileup job (scripts/common.sh): thinned ATLAS reading and the three pool limits, with pileup only"""
    NAMES = ("ATLAS_PILEUP_READ", "MULTIDET_PILEUP_MIN_POOL", "CMS_PILEUP_MIN_POOL", "CMS_PILEUP_MAX_FILE_EVENTS")
    SHOW = "bash -c 'echo \"$ATLAS_PILEUP_READ|$MULTIDET_PILEUP_MIN_POOL|$CMS_PILEUP_MIN_POOL|$CMS_PILEUP_MAX_FILE_EVENTS|${ATLAS_PILEUP_READ+set}\"'"

    def test_values(self):
        self.assertEqual(sh(self.SHOW, {"MULTIDET_PILEUP": "1"}), (0, "thin:0.1:1|4000|1500|5|set"))   # exported: a child sees them
        for env in ({}, {"MULTIDET_PILEUP": "0"}, {"MULTIDET_PILEUP": ""}):
            on = (env.get("MULTIDET_PILEUP") or DEFAULT) == "1"                                       # unset or empty: the default
            self.assertEqual(sh(self.SHOW, env), (0, "thin:0.1:1|4000|1500|5|set" if on else "||||"), env)   # without pileup: not set at all
        self.assertEqual(sh(self.SHOW, dict(ESC, MULTIDET_PILEUP="1", ATLAS_PILEUP_READ="seq")), (0, "seq|0|0|0|set"))   # the escapes are kept
        self.assertEqual(sh(self.SHOW, {"MULTIDET_PILEUP": "1", "ATLAS_PILEUP_READ": "shuffle", "CMS_PILEUP_MIN_POOL": "20000"}), (0, "shuffle|4000|20000|5|set"))

    def test_test_pool_and_its_escapes(self):
        """the 2 x 250-event test pool, with its manifests: refused by each limit in turn; accepted with the three escapes"""
        with tempfile.TemporaryDirectory() as T:
            p = pool(T); on = {"MULTIDET_PILEUP": "1", "MULTIDET_PILEUP_POOL": p}
            for j in ("seed100001", "seed100002"): manifest(f"{p}/{j}", [("atlas", 250, "atlas/HITS.pool.root"), ("cms", 250, "cms/step1_gensim.root")])
            steps = ((on, "fewer than MULTIDET_PILEUP_MIN_POOL=4000"), (dict(on, MULTIDET_PILEUP_MIN_POOL="0"), "fewer than CMS_PILEUP_MIN_POOL=1500"),
                     (dict(on, MULTIDET_PILEUP_MIN_POOL="0", CMS_PILEUP_MIN_POOL="0"), "more than CMS_PILEUP_MAX_FILE_EVENTS=5"))
            for env, msg in steps:
                rc, out = sh("check_pileup t", env); self.assertEqual(rc, 1, env); self.assertIn(msg, out)
            self.assertEqual(sh("check_pileup t", dict(on, **ESC)), (0, ""))
            self.assertEqual(sh("check_pileup t", {"MULTIDET_PILEUP": "0", "MULTIDET_PILEUP_POOL": p}), (0, ""))   # without pileup: nothing

    def test_production_sized_pool_passes(self):
        """4,000 ATLAS events, 1,500 CMS events in files of 3 (as pileup/split_cms_pool.sh writes them): accepted, no word"""
        with tempfile.TemporaryDirectory() as T:
            p = pool(T, jobs=[f"c_{k:05d}" for k in range(500)], dets=("cms",))
            for j in ("a1", "a2"): touch(f"{p}/{j}/atlas/HITS.pool.root")
            manifest(p, [("atlas", 2000, f"{j}/atlas/HITS.pool.root") for j in ("a1", "a2")] + [("cms", 3, f"c_{k:05d}/cms/step1_gensim.root") for k in range(500)])
            self.assertEqual(sh("check_pileup t", {"MULTIDET_PILEUP": "1", "MULTIDET_PILEUP_POOL": p}), (0, ""))
            rc, out = sh("check_pileup t", {"MULTIDET_PILEUP": "1", "MULTIDET_PILEUP_POOL": p, "CMS_PILEUP_MAX_FILE_EVENTS": "2"}); self.assertEqual(rc, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
