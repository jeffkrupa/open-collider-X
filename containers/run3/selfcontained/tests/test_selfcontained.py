#!/usr/bin/env python3
"""Tests of mklist.py, check.sh and the layer script of build.sh. They touch neither /cvmfs nor the network:

    python3 -I -B containers/run3/selfcontained/tests/test_selfcontained.py

Each test is one defect found on the first real traces (2026-12-10, .pi/copy_scope_x86_64.md "How the lists were checked"),
written as a known answer: a few strace lines, or a small tree of files and links, and the exact set that must come out.
"""
import gzip, importlib.util, io, json, os, re, shutil, subprocess, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SC = os.path.dirname(HERE)
REPO = os.path.dirname(os.path.dirname(os.path.dirname(SC)))
# To see a test fail on an earlier state of a script: a copy of that state beside the script, named in the environment
# (build.sh finds the repository from its own place, so the copy must lie in this directory).
BUILD_SH = os.environ.get("OCX_TEST_BUILD_SH", os.path.join(SC, "build.sh"))
CHECK_SH = os.environ.get("OCX_TEST_CHECK_SH", os.path.join(SC, "check.sh"))
spec =importlib.util.spec_from_file_location("mklist", os.path.join(SC, "mklist.py"))
mk = importlib.util.module_from_spec(spec); spec.loader.exec_module(mk)
ENOENT = "-1 ENOENT (No such file or directory)"


def wr(path, text):
    with open(path, "w") as f: f.write(text)

def rd(path):
    with open(path) as f: return f.read()

def wrz(path, text):
    with gzip.open(path, "wt") as f: f.write(text)

def rdz(path):
    with gzip.open(path, "rt") as f: return f.read()

def dump(obj, path):
    with open(path, "w") as f: json.dump(obj, f)


def parse(text):
    P = mk.new_parsed()
    mk.parse_strace(io.StringIO(text), P)
    return P


class Parser(unittest.TestCase):
    def test_split_calls_between_threads(self):
        """(f) unfinished/resumed pairs interleaved between three threads: joined per pid, nothing lost, nothing invented."""
        P = parse(f'''100 openat(AT_FDCWD, "/cvmfs/r/a/one", O_RDONLY <unfinished ...>
200 newfstatat(AT_FDCWD, "/cvmfs/r/a/two",  <unfinished ...>
100 <... openat resumed>)           = 3
300 readlink("/cvmfs/r/a/three",  <unfinished ...>
200 <... newfstatat resumed>0x7ffd6dd7abd0, 0) = {ENOENT}
300 <... readlink resumed>"target", 4096) = 6
400 <... openat resumed>)           = 5
500 access("/cvmfs/r/a/four", R_OK <unfinished ...>
500 +++ killed by SIGKILL +++
''')
        self.assertEqual(set(P["ok"]), {"/cvmfs/r/a/one", "/cvmfs/r/a/three"})
        self.assertEqual(P["enoent"], {"/cvmfs/r/a/two"})
        self.assertEqual(P["stats"]["joined"], 3)
        self.assertEqual(P["stats"]["resumed_without_start"], 1)

    def test_descriptor_relative_with_y(self):
        """(c) find names files relative to a descriptor that is a dup (never returned by an open): strace -y gives its path."""
        P = parse(f'''10 execve("/usr/bin/find", ["find", "/cvmfs/r/tree"], 0x7ffe /* 3 vars */) = 0
10 openat(AT_FDCWD</tmp/w>, "/cvmfs/r/tree", O_RDONLY|O_DIRECTORY) = 4</cvmfs/r/tree>
10 newfstatat(5</cvmfs/r/tree>, "sub", {{st_mode=S_IFDIR|0755, st_size=4096, ...}}, AT_SYMLINK_NOFOLLOW) = 0
10 openat(5</cvmfs/r/tree>, "sub", O_RDONLY|O_DIRECTORY <unfinished ...>
10 <... openat resumed>)           = 6</cvmfs/r/tree/sub>
10 newfstatat(7</cvmfs/r/tree/sub>, "leaf", {{st_mode=S_IFREG|0644, st_size=1, ...}}, 0) = 0
10 newfstatat(7</cvmfs/r/tree/sub>, "gone", 0x7ffd, 0) = {ENOENT}
''')
        self.assertEqual(set(P["ok"]), {"/cvmfs/r/tree", "/cvmfs/r/tree/sub", "/cvmfs/r/tree/sub/leaf"})
        self.assertEqual(P["enoent"], {"/cvmfs/r/tree/sub/gone"})
        self.assertEqual(P["stats"]["dirfd_unresolved"], 0)

    def test_descriptor_relative_old_trace_is_counted_not_silent(self):
        """The same without -y cannot be resolved: every such call is counted and the program and its start directory named."""
        P = parse(f'''10 execve("/usr/bin/find", ["find", "/cvmfs/r/tree"], 0x7ffe /* 3 vars */) = 0
10 openat(AT_FDCWD, "/cvmfs/r/tree", O_RDONLY|O_DIRECTORY) = 4
10 newfstatat(5, "sub", {{st_mode=S_IFDIR|0755, st_size=4096, ...}}, AT_SYMLINK_NOFOLLOW) = 0
10 openat(5, "sub", O_RDONLY|O_DIRECTORY) = 6
10 newfstatat(7, "leaf", {{st_mode=S_IFREG|0644, st_size=1, ...}}, 0) = 0
10 newfstatat(7, "gone", 0x7ffd, 0) = {ENOENT}
''')
        self.assertEqual(set(P["ok"]), {"/cvmfs/r/tree"})
        self.assertEqual(P["stats"]["dirfd_unresolved"], 4)
        self.assertEqual(P["unres"][("dirfd", "find", "/cvmfs/r/tree")], 4)

    def test_cwd_own_inherited_shared(self):
        """(c) relative to the working directory: the pid's own chdir, inherited by a child, shared by a thread."""
        P = parse('''1 chdir("/cvmfs/r/dir") = 0
1 access("rel1", R_OK)             = 0
1 clone(child_stack=NULL, flags=CLONE_CHILD_CLEARTID|CLONE_CHILD_SETTID|SIGCHLD, child_tidptr=0x7f) = 2
2 readlink("rel2", 0x7ffd, 4096)   = -1 EINVAL (Invalid argument)
2 chdir("sub")                     = 0
2 execve("./prog", ["./prog"], 0x7ffe /* 1 var */) = 0
1 access("rel3", F_OK)             = 0
1 clone3({flags=CLONE_VM|CLONE_FS|CLONE_FILES|CLONE_SIGHAND|CLONE_THREAD, child_tid=0x7f, exit_signal=0, stack=0x7f, stack_size=0x7fff00}, 88) = 4
4 chdir("/cvmfs/r/other")          = 0
1 access("x", F_OK)                = 0
''')
        self.assertEqual(set(P["ok"]), {"/cvmfs/r/dir", "/cvmfs/r/dir/rel1", "/cvmfs/r/dir/sub", "/cvmfs/r/dir/sub/./prog",
                                        "/cvmfs/r/dir/rel3", "/cvmfs/r/other", "/cvmfs/r/other/x"})
        self.assertEqual(P["maybe"], {"/cvmfs/r/dir/rel2": "EINVAL"})
        self.assertEqual(P["stats"]["relative_unresolved"], 0)

    def test_child_lines_before_the_clone_returns(self):
        """strace often prints the child's first calls before the parent's clone is resumed: they wait, they are not lost."""
        P = parse('''1 chdir("/cvmfs/r/dir") = 0
1 clone(child_stack=NULL, flags=SIGCHLD <unfinished ...>
3 access("early", F_OK)            = 0
1 <... clone resumed>, child_tidptr=0x7f) = 3
3 access("late", F_OK)             = 0
''')
        self.assertEqual(set(P["ok"]), {"/cvmfs/r/dir", "/cvmfs/r/dir/early", "/cvmfs/r/dir/late"})

    def test_cwd_from_getcwd_annotation_fchdir_and_unknown(self):
        P = parse('''7 access("a", F_OK)               = 0
7 getcwd("/cvmfs/r/g", 4096)       = 11
7 access("b", F_OK)                = 0
8 access("lost", F_OK)             = 0
9 openat(AT_FDCWD</cvmfs/r/c>, "f", O_RDONLY) = 3</cvmfs/r/c/f>
9 access("g", F_OK)                = 0
9 fchdir(5</cvmfs/r/d>)            = 0
9 access("h", F_OK)                = 0
''')
        self.assertEqual(set(P["ok"]), {"/cvmfs/r/g/a", "/cvmfs/r/g/b", "/cvmfs/r/c/f", "/cvmfs/r/c/g", "/cvmfs/r/d/h"})
        self.assertEqual(P["stats"]["relative_unresolved"], 1)          # "lost": pid 8 never showed where it is
        self.assertEqual(P["unres"][("cwd", "?", "")], 1)

    def test_failed_calls(self):
        """(e) ENOENT is remembered and never a path to copy; other failures say the path (or an ancestor) may exist."""
        P = parse(f'''1 readlink("/cvmfs/r/file", 0x7ffd, 4096) = -1 EINVAL (Invalid argument)
1 openat(AT_FDCWD, "/cvmfs/r/no", O_RDONLY) = {ENOENT}
1 openat(AT_FDCWD, "/cvmfs/r/x.egg-info/entry_points.txt", O_RDONLY) = -1 ENOTDIR (Not a directory)
1 mkdir("/cvmfs/r/__pycache__", 0777) = -1 EROFS (Read-only file system)
1 openat(AT_FDCWD, "/cvmfs/r/both", O_RDONLY) = {ENOENT}
1 openat(AT_FDCWD, "/cvmfs/r/both", O_RDONLY) = 3
1 newfstatat(AT_FDCWD, "/cvmfs/r/killed",  <unfinished ...>
''')
        self.assertEqual(set(P["ok"]), {"/cvmfs/r/both"})
        self.assertEqual(P["maybe"], {"/cvmfs/r/file": "EINVAL", "/cvmfs/r/x.egg-info/entry_points.txt": "ENOTDIR", "/cvmfs/r/__pycache__": "EROFS"})
        self.assertEqual(P["enoent"], {"/cvmfs/r/no", "/cvmfs/r/both"})   # main() takes "both" out: it was seen to exist

    def test_links_outside_cvmfs(self):
        """(d) scram makes a link in the work area that points into the release: what is opened through it is a /cvmfs file."""
        P = parse('''20 symlink("/cvmfs/r/objs", "/tmp/w/objs-base") = 0
20 openat(AT_FDCWD, "/tmp/w/objs-base/b.obj", O_RDONLY) = 3
20 openat(AT_FDCWD</tmp/w>, "/tmp/w/objs-base/a.obj", O_RDONLY) = 4</cvmfs/r/objs/a.obj>
20 symlinkat("../../cvmfs/r/t2", AT_FDCWD</tmp/w>, "l2") = 0
20 readlink("/tmp/w/l3", "/cvmfs/r/t3", 4096) = 11
20 readlink("/tmp/w/l4", "/cvmfs/r/a/very/long/target/that/strace/c"..., 4096) = 80
''')
        self.assertIn("/cvmfs/r/objs/a.obj", P["ok"])                    # from the descriptor path strace printed
        reached, targets = mk.through_links(P)
        self.assertEqual(set(reached), {"/cvmfs/r/objs/b.obj", "/cvmfs/r/objs/a.obj", "/cvmfs/r/t3"})   # t3: the link itself was read, so its target is reached
        self.assertEqual(set(targets), {"/cvmfs/r/objs", "/cvmfs/r/t2", "/cvmfs/r/t3"})
        self.assertEqual(P["stats"]["readlink_result_cut"], 1)           # a cut result is counted, not used

    def test_execve_from_a_thread(self):
        """An execve from a thread is resumed under the leader's pid: the unfinished half still names the program."""
        P = parse('''30 execve("/cvmfs/r/bin/tool", ["tool"], 0x7ffe /* 2 vars */ <unfinished ...>
31 <... execve resumed>)           = 0
''')
        self.assertEqual(P["maybe"], {"/cvmfs/r/bin/tool": "UNFINISHED"})

    def test_directories_opened_as_directories(self):
        """For rule listed-by-job: O_DIRECTORY opens are remembered under the path of the descriptor; O_PATH ones are not."""
        P = parse('''1 openat(AT_FDCWD</tmp/w>, "/cvmfs/r/view/lib", O_RDONLY|O_NONBLOCK|O_CLOEXEC|O_DIRECTORY) = 3</cvmfs/r/real/lib>
1 openat(AT_FDCWD</tmp/w>, "/cvmfs/r/p", O_RDONLY|O_CLOEXEC|O_PATH|O_DIRECTORY) = 4</cvmfs/r/p>
1 openat(AT_FDCWD, "/cvmfs/r/old", O_RDONLY|O_DIRECTORY) = 5
1 openat(AT_FDCWD, "/cvmfs/r/O_DIRECTORY/file", O_RDONLY) = 6
1 openat(AT_FDCWD, "/cvmfs/r/gone", O_RDONLY|O_DIRECTORY) = -1 ENOENT (No such file or directory)
''')
        self.assertEqual(set(P["opendirs"]), {"/cvmfs/r/real/lib", "/cvmfs/r/old"})

    def test_names_that_are_not_ascii(self):
        self.assertEqual(mk.unescape(r"/cvmfs/r/caf\303\251 \"q\""), '/cvmfs/r/café "q"')


class Symlinks(unittest.TestCase):
    def test_known_answer(self):
        """(d) a path through a linked directory brings each link and its target: relative with .., absolute, chained."""
        with tempfile.TemporaryDirectory() as T:
            T = os.path.realpath(T)
            os.makedirs(f"{T}/real/pkg/1.0/lib"); os.makedirs(f"{T}/view")
            wr(f"{T}/real/pkg/1.0/lib/libx.so.1.2", "x")
            os.symlink("libx.so.1.2", f"{T}/real/pkg/1.0/lib/libx.so")
            os.symlink("1.0", f"{T}/real/pkg/current")
            os.symlink("../real/pkg/current/lib", f"{T}/view/lib")
            os.symlink(f"{T}/view", f"{T}/abs")
            os.symlink("loop", f"{T}/loop")
            W = mk.Walker({})
            real, chain = W.resolve(f"{T}/abs/./lib//libx.so")
            self.assertEqual(real, f"{T}/real/pkg/1.0/lib/libx.so.1.2")
            self.assertEqual(real, os.path.realpath(f"{T}/abs/lib/libx.so"))
            self.assertEqual(set(chain), {(f"{T}/abs", "l"), (f"{T}/view", "d"), (f"{T}/view/lib", "l"), (f"{T}/real/pkg/current", "l"),
                                          (f"{T}/real/pkg/1.0", "d"), (f"{T}/real/pkg/1.0/lib", "d"),
                                          (f"{T}/real/pkg/1.0/lib/libx.so", "l"), (f"{T}/real/pkg/1.0/lib/libx.so.1.2", "f")})
            self.assertEqual(W.resolve(f"{T}/loop/x"), (None, []))
            self.assertEqual(W.resolve(f"{T}/view/lib/../lib/libx.so.1.2")[0], real)      # .. after a link is physical
            self.assertEqual(W.resolve(f"{T}/nothing/here"), (None, []))


def fake_cache(files=(), links=(), dirs=(), start=1):
    """A stat cache for --offline: parents of everything are directories."""
    c, ino = {"/cvmfs": ["d", 0, 1, None]}, [start]
    def parents(p):
        d = os.path.dirname(p)
        while len(d) > len("/cvmfs"):
            if d not in c: ino[0] += 1; c[d] = ["d", 0, ino[0], None]
            d = os.path.dirname(d)
    for p, size in files: ino[0] += 1; c[p] = ["f", size, ino[0], None]; parents(p)
    for p, t in links: ino[0] += 1; c[p] = ["l", 0, ino[0], t]; parents(p)
    for p in dirs: ino[0] += 1; c[p] = ["d", 0, ino[0], None]; parents(p)
    return c


class EndToEnd(unittest.TestCase):
    CMS = "/cvmfs/cms.cern.ch/el9_amd64_gcc12"
    SFT = "/cvmfs/sft.cern.ch/lcg"

    def run_mklist(self, T, traces, *opts, more=None):
        C, S = self.CMS, self.SFT
        cache = fake_cache(
            files=[(f"{C}/cms/cmssw/CMSSW_14_0_21/lib/el9_amd64_gcc12/libA.so", 100),
                   (f"{C}/external/cuda/12.2/lib64/libcudart.so.12.2.1", 700),
                   (f"{C}/external/cuda-compatible-runtime/1.0/test/prog", 50),
                   (f"{S}/releases/cuda/13.3.1/x86_64/lib/libbig.so", 5000),
                   (f"{S}/releases/cudax/1.0/x86_64/lib/libkeep.so", 30),
                   ("/cvmfs/atlas.cern.ch/repo/sw/database/GroupData/dev/x/file.root", 1000),
                   (f"{S}/releases/numpy/2.0/x86_64/lib/python3.13/site-packages/numpy/core.py", 10),
                   ("/cvmfs/cms-ib.cern.ch/sw/x86_64/week1/etc/scramrc/links.db", 5),
                   ("/cvmfs/cms.cern.ch/readlinked", 7), ("/cvmfs/cms.cern.ch/pkg.egg-info", 9), ("/cvmfs/cms.cern.ch/later", 11)],
            links=[(f"{C}/external/cuda/12.2/lib64/libcudart.so.12", "libcudart.so.12.2.1"),
                   (f"{S}/views/LCG_1/x86_64/lib/libbig.so", "../../../../releases/cuda/13.3.1/x86_64/lib/libbig.so"),
                   (f"{S}/views/LCG_1/x86_64/lib/libkeep.so", "../../../../releases/cudax/1.0/x86_64/lib/libkeep.so")],
            dirs=[f"{C}/cms/cmssw/CMSSW_13_3_0/src"])
        cache.update(more or {})
        dump(cache, f"{T}/cache.json")
        out = f"{T}/out"
        r = subprocess.run([sys.executable, "-I", "-B", os.path.join(SC, "mklist.py"), "--offline", "--cache", f"{T}/cache.json",
                            "-o", out, *opts, *traces], capture_output=True, text=True)
        return r, out

    def trace1(self, T):
        C, S = self.CMS, self.SFT
        p = f"{T}/t1.out"
        wr(p, f'''1 openat(AT_FDCWD</tmp/w>, "{C}/cms/cmssw/CMSSW_14_0_21/lib/el9_amd64_gcc12/libA.so", O_RDONLY|O_CLOEXEC) = 3<{C}/cms/cmssw/CMSSW_14_0_21/lib/el9_amd64_gcc12/libA.so>
1 newfstatat(AT_FDCWD</tmp/w>, "{C}/cms/cmssw/CMSSW_13_3_0", {{st_mode=S_IFDIR|0755, st_size=4096, ...}}, 0) = 0
1 newfstatat(AT_FDCWD</tmp/w>, "{C}/cms/cmssw/CMSSW_13_3_0/src", {{st_mode=S_IFDIR|0755, st_size=4096, ...}}, 0) = 0
1 openat(AT_FDCWD</tmp/w>, "{C}/external/cuda/12.2/lib64/libcudart.so.12", O_RDONLY|O_CLOEXEC) = 3<{C}/external/cuda/12.2/lib64/libcudart.so.12.2.1>
1 execve("{C}/external/cuda-compatible-runtime/1.0/test/prog", ["prog", "-k"], 0x7ffe /* 9 vars */) = 0
1 openat(AT_FDCWD</tmp/w>, "{S}/views/LCG_1/x86_64/lib/libbig.so", O_RDONLY|O_CLOEXEC) = 3<{S}/releases/cuda/13.3.1/x86_64/lib/libbig.so>
1 openat(AT_FDCWD</tmp/w>, "{S}/views/LCG_1/x86_64/lib/libkeep.so", O_RDONLY|O_CLOEXEC) = 3<{S}/releases/cudax/1.0/x86_64/lib/libkeep.so>
1 openat(AT_FDCWD</tmp/w>, "/cvmfs/atlas.cern.ch/repo/sw/database/GroupData/dev/x/file.root", O_RDONLY) = 3</cvmfs/atlas.cern.ch/repo/sw/database/GroupData/dev/x/file.root>
1 openat(AT_FDCWD</tmp/w>, "{S}/releases/numpy/2.0/x86_64/lib/python3.13/site-packages/numpy/core.py", O_RDONLY) = 3<{S}/releases/numpy/2.0/x86_64/lib/python3.13/site-packages/numpy/core.py>
1 newfstatat(AT_FDCWD</tmp/w>, "/cvmfs/cms.cern.ch/nonexistent", 0x7ffd, 0) = {ENOENT}
1 openat(AT_FDCWD</tmp/w>, "/cvmfs/cms-ib.cern.ch/sw/x86_64/week1/etc/scramrc/links.db", O_RDONLY) = 3</cvmfs/cms-ib.cern.ch/sw/x86_64/week1/etc/scramrc/links.db>
1 readlink("/cvmfs/cms.cern.ch/readlinked", 0x7ffd, 4096) = -1 EINVAL (Invalid argument)
1 openat(AT_FDCWD</tmp/w>, "/cvmfs/cms.cern.ch/pkg.egg-info/entry_points.txt", O_RDONLY) = -1 ENOTDIR (Not a directory)
1 newfstatat(AT_FDCWD</tmp/w>, "/cvmfs/cms.cern.ch/__pycache__", 0x7ffd, 0) = {ENOENT}
1 mkdir("/cvmfs/cms.cern.ch/__pycache__", 0777) = -1 EROFS (Read-only file system)
''')
        return p

    def lists(self, out):
        d = {}
        for n in os.listdir(out):
            if n.endswith(".list"): d[n[:-5]] = set(rd(os.path.join(out, n)).split("\n")) - {""}
        return d

    def col(self, out, name, i=1):
        return [l.split("\t")[i] for l in rd(os.path.join(out, name)).splitlines() if l and not l.startswith("#")]

    def test_lists_rules_exclusions(self):
        C, S = self.CMS, self.SFT
        with tempfile.TemporaryDirectory() as T:
            t1 = self.trace1(T)
            t2 = f"{T}/t2.out"
            wr(t2, f'2 openat(AT_FDCWD, "/cvmfs/cms.cern.ch/later", O_RDONLY) = 3\n2 openat(AT_FDCWD, "{C}/cms/cmssw/CMSSW_14_0_21/lib/el9_amd64_gcc12/libA.so", O_RDONLY) = 3\n'
                   '2 openat(AT_FDCWD, "/cvmfs/cms.cern.ch/x.pyc.140001", O_WRONLY|O_CREAT|O_EXCL, 0644) = -1 EROFS (Read-only file system)\n')
            r, out = self.run_mklist(T, [t1, t2], "-x", f"{S}/releases/cuda")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            L = self.lists(out)
            # (g) the rule for a whole release needs a FILE inside it: a stat of another release's directory copies a directory entry only
            self.assertEqual(self.col(out, "dirs_whole.txt"), [f"{S}/releases/numpy/2.0/x86_64/lib/python3.13/site-packages/numpy", f"{C}/cms/cmssw/CMSSW_14_0_21"])
            self.assertEqual(L["cms-1-release"], {f"{C}/cms/cmssw/CMSSW_13_3_0", f"{C}/cms/cmssw/CMSSW_13_3_0/src"})
            # CMS cuda: traced files only, the link and its target; cuda-compatible-runtime is another package
            self.assertLessEqual({f"{C}/external/cuda/12.2/lib64/libcudart.so.12", f"{C}/external/cuda/12.2/lib64/libcudart.so.12.2.1",
                                  f"{C}/external/cuda-compatible-runtime/1.0/test/prog"}, L["cms-2-external"])
            # (e) failed calls: EINVAL and the ENOTDIR ancestor are kept, the EROFS path does not exist, ENOENT is not copied
            self.assertLessEqual({"/cvmfs/cms.cern.ch/readlinked", "/cvmfs/cms.cern.ch/pkg.egg-info", "/cvmfs/cms.cern.ch/later"}, L["cms-2-external"])
            everything = set().union(*L.values())
            self.assertFalse([p for p in everything if "nonexistent" in p or "__pycache__" in p or "entry_points" in p])
            # (python stats __pycache__, ENOENT, then tries to make it, EROFS: still a path that does not exist)
            self.assertEqual(rdz(f"{out}/enoent.txt.gz").split(), ["/cvmfs/cms.cern.ch/__pycache__", "/cvmfs/cms.cern.ch/nonexistent"])
            # (g) -x .../releases/cuda removes that one file and the view link that would dangle; .../releases/cudax stays
            self.assertEqual(L["generator"], {f"{S}/views/LCG_1/x86_64/lib/libkeep.so", f"{S}/releases/cudax/1.0/x86_64/lib/libkeep.so"})
            self.assertFalse([p for p in everything if "/releases/cuda/" in p or p.endswith("libbig.so") or "cms-ib" in p])
            ex = [l.split("\t") for l in rd(f"{out}/excluded_files.txt").splitlines() if not l.startswith("#")]
            self.assertEqual(sorted(ex), sorted([[f"{S}/releases/cuda", "5000", f"{S}/releases/cuda/13.3.1/x86_64/lib/libbig.so"],
                                                 ["/cvmfs/cms-ib.cern.ch", "5", "/cvmfs/cms-ib.cern.ch/sw/x86_64/week1/etc/scramrc/links.db"]]))
            self.assertIn(f"{S}/releases/cuda", rd(f"{out}/excludes.txt").split("\n"))
            # sibling rule, layers, what each input added
            self.assertEqual(self.col(out, "dirs_siblings.txt"), ["/cvmfs/atlas.cern.ch/repo/sw/database/GroupData/dev/x"])
            per = [l.split("\t") for l in rd(f"{out}/per_trace.txt").splitlines() if not l.startswith("#")]
            # second input: one new existing path, one new file (its failed write to a path that does not exist is not counted)
            self.assertEqual([p[2:6] for p in per][1], ["1", "1", "0", "0"])
            self.assertEqual(per[1][6], "11")
            self.assertIn("NOT resolved: 0 to the working directory, 0 to a descriptor", r.stdout)

    def test_listed_by_job(self):
        """A directory the job opened as a directory gets its direct children by name (file, link as link, sub-directory as an
        empty entry); not when it was opened with O_PATH, not inside a whole directory, not with --no-listed-dirs."""
        C = self.CMS
        P, R = "/cvmfs/cms.cern.ch/pkg/1.0/python", f"{C}/cms/cmssw/CMSSW_14_0_21"
        more = fake_cache(files=[(f"{P}/used.py", 4), (f"{P}/other.py", 6), ("/cvmfs/cms.cern.ch/pathonly/x", 1), (f"{R}/python/in_release.py", 2)],
                          links=[(f"{P}/lib.so", "../../../elsewhere/lib.so.1")], dirs=[f"{P}/sub"], start=5000)
        more["__ls__"] = {P: [["lib.so", "l"], ["other.py", "f"], ["sub", "d"], ["used.py", "f"]],
                          "/cvmfs/cms.cern.ch/pathonly": [["x", "f"]], f"{R}/python": [["in_release.py", "f"]]}
        with tempfile.TemporaryDirectory() as T:
            t = f"{T}/t.out"
            wr(t, f'''1 openat(AT_FDCWD</tmp/w>, "{R}/lib/el9_amd64_gcc12/libA.so", O_RDONLY|O_CLOEXEC) = 3<{R}/lib/el9_amd64_gcc12/libA.so>
1 openat(AT_FDCWD</tmp/w>, "{P}", O_RDONLY|O_NONBLOCK|O_CLOEXEC|O_DIRECTORY) = 4<{P}>
1 openat(AT_FDCWD</tmp/w>, "{P}/used.py", O_RDONLY|O_CLOEXEC) = 5<{P}/used.py>
1 openat(AT_FDCWD</tmp/w>, "/cvmfs/cms.cern.ch/pathonly", O_RDONLY|O_CLOEXEC|O_PATH|O_DIRECTORY) = 6</cvmfs/cms.cern.ch/pathonly>
1 openat(AT_FDCWD</tmp/w>, "{R}/python", O_RDONLY|O_NONBLOCK|O_CLOEXEC|O_DIRECTORY) = 7<{R}/python>
''')
            r, out = self.run_mklist(T, [t], more=more)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            L = self.lists(out)["cms-2-external"]
            self.assertLessEqual({P, f"{P}/used.py", f"{P}/other.py", f"{P}/lib.so", f"{P}/sub", "/cvmfs/cms.cern.ch/pathonly"}, L)
            self.assertFalse([q for q in L if q.endswith("/pathonly/x") or "elsewhere" in q or "in_release" in q])
            self.assertEqual(sorted(l.split("\t") for l in rd(f"{out}/listed_added.txt").splitlines() if not l.startswith("#")),
                             [["d", f"{P}/sub"], ["f", f"{P}/other.py"], ["l", f"{P}/lib.so"]])
            row = [l.split("\t") for l in rd(f"{out}/dirs_listed.txt").splitlines() if not l.startswith("#")]
            self.assertEqual([x[1:9] for x in row], [[P, "2", "1", "1", "1", "1", "1", "6"]])
            r, out2 = self.run_mklist(T, [t], "--no-listed-dirs", more=more)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertFalse({f"{P}/other.py", f"{P}/lib.so", f"{P}/sub"} & self.lists(out2)["cms-2-external"])

    def test_geant4_data_set_whole_and_measured(self):
        """One opened file of an ATLAS Geant4 data set takes the data set whole (Geant4 opens the other files when an event
        needs them), with its size measured by reading that directory only; a data set that was only looked at stays out.
        Other rules are measured only when asked (--measure RULE)."""
        G = "/cvmfs/atlas.cern.ch/repo/sw/software/25.0/Geant4/share/geant4.10.6/data"
        X = "/cvmfs/atlas.cern.ch/repo/sw/database/GroupData/dev/x"
        Y = "/cvmfs/sft.cern.ch/lcg/releases/MCGenerators/pythia8/317-fcd99/x86_64-el9-gcc14-opt/share/Pythia8"
        more = fake_cache(files=[(f"{G}/PhotonEvaporation/z83.a209", 100), (f"{G}/PhotonEvaporation/z84.a210", 200),
                                 (f"{G}/PhotonEvaporation/sub/deep.dat", 50), (f"{G}/G4NDL/big.z", 9000), (f"{X}/other.root", 30),
                                 (f"{Y}/pdfdata/proton.dat", 7), (f"{Y}/pdfdata/pomeron.data", 5), (f"{Y}/xmldoc/Index.xml", 3), (f"{Y}/xmldoc/Other.xml", 3)],
                          links=[(f"{G}/PhotonEvaporation/latest", "z84.a210")], dirs=[f"{X}/subdir"], start=7000)
        more["__ls__"] = {f"{G}/PhotonEvaporation": [["latest", "l"], ["sub", "d"], ["z83.a209", "f"], ["z84.a210", "f"]],
                          f"{G}/PhotonEvaporation/sub": [["deep.dat", "f"]],
                          f"{Y}/pdfdata": [["pomeron.data", "f"], ["proton.dat", "f"]],
                          X: [["file.root", "f"], ["other.root", "f"], ["subdir", "d"]]}
        with tempfile.TemporaryDirectory() as T:
            t = f"{T}/t.out"
            wr(t, f'''1 openat(AT_FDCWD</tmp/w>, "{G}/PhotonEvaporation/z83.a209", O_RDONLY) = 3<{G}/PhotonEvaporation/z83.a209>
1 newfstatat(AT_FDCWD</tmp/w>, "{G}/G4NDL", {{st_mode=S_IFDIR|0755, st_size=4096, ...}}, 0) = 0
1 openat(AT_FDCWD</tmp/w>, "{X}/file.root", O_RDONLY) = 3<{X}/file.root>
1 openat(AT_FDCWD</tmp/w>, "{Y}/pdfdata/proton.dat", O_RDONLY) = 3<{Y}/pdfdata/proton.dat>
1 openat(AT_FDCWD</tmp/w>, "{Y}/xmldoc/Index.xml", O_RDONLY) = 3<{Y}/xmldoc/Index.xml>
''')
            r, out = self.run_mklist(T, [t], more=more)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            w = [l.split("\t") for l in rd(f"{out}/dirs_whole.txt").splitlines() if not l.startswith("#")]
            # Pythia's parton-density files: the directory whole (2 files, 12 bytes); its other data only as traced
            self.assertEqual([x[1:7] for x in w if x[2] == "pythia8-pdfdata"], [[f"{Y}/pdfdata", "pythia8-pdfdata", "2", "0", "0", "12"]])
            self.assertFalse([x for x in w if "xmldoc" in x[1]])
            g = [x for x in w if x[2] == "geant4-data"]
            self.assertEqual([x[1:7] for x in g], [[f"{G}/PhotonEvaporation", "geant4-data", "3", "1", "1", "350"]])
            self.assertIn("measured (2 directory reads", g[0][7])
            L = set().union(*self.lists(out).values())
            self.assertIn(f"{G}/G4NDL", L)                                              # the directory entry, nothing in it
            self.assertFalse([p for p in L if "big.z" in p or "PhotonEvaporation/" in p])    # inside the whole directory: not listed singly
            s = [l.split("\t") for l in rd(f"{out}/dirs_siblings.txt").splitlines() if not l.startswith("#")]
            self.assertEqual([(x[1], x[3], x[5], x[6]) for x in s], [(X, "2", "1", "1030")])  # read once: what is directly inside
            r, out0 = self.run_mklist(T, [t], "--sibling-gb", "0", more=more)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            s = [l.split("\t") for l in rd(f"{out0}/dirs_siblings.txt").splitlines() if not l.startswith("#")]
            self.assertEqual([(x[1], x[6]) for x in s], [(X, "unknown")])              # no limit: not read unless asked
            r, out2 = self.run_mklist(T, [t], "--sibling-gb", "0", "--measure", "atlas-groupdata-releasedata", more=more)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            s = [l.split("\t") for l in rd(f"{out2}/dirs_siblings.txt").splitlines() if not l.startswith("#")]
            self.assertEqual([(x[1], x[3], x[5], x[6]) for x in s], [(X, "2", "1", "1030")])  # file.root 1000 + other.root 30; subdir not entered

    def test_siblings_directory_above_the_limit(self):
        """A siblings directory with MORE than --sibling-gb (default 1 GB) directly inside is taken by its traced files only and
        reported; one exactly at the limit and one below are taken as before, with their measured size (no "unknown"). A job
        that listed the big directory does not bring its files back. --sibling-gb 0 is the rule without limit."""
        G = "/cvmfs/atlas.cern.ch/repo/sw/database/GroupData"
        A, B, C = f"{G}/Big", f"{G}/Small", f"{G}/AtLimit"
        more = fake_cache(files=[(f"{A}/used.root", 600_000_000), (f"{A}/unused.root", 400_000_001), (f"{A}/sub/deep.root", 5),
                                 (f"{B}/used.txt", 10), (f"{B}/other.txt", 20),
                                 (f"{C}/used.root", 600_000_000), (f"{C}/other.root", 400_000_000)],
                          links=[(f"{A}/alias", "used.root")], start=9000)
        more["__ls__"] = {A: [["alias", "l"], ["sub", "d"], ["unused.root", "f"], ["used.root", "f"]],
                          B: [["other.txt", "f"], ["used.txt", "f"]], C: [["other.root", "f"], ["used.root", "f"]]}
        rows = lambda out, n: [l.split("\t") for l in rd(f"{out}/{n}").splitlines() if not l.startswith("#")]
        with tempfile.TemporaryDirectory() as T:
            t = f"{T}/t.out"
            wr(t, f'''1 openat(AT_FDCWD</tmp/w>, "{A}/used.root", O_RDONLY) = 3<{A}/used.root>
1 openat(AT_FDCWD</tmp/w>, "{A}", O_RDONLY|O_NONBLOCK|O_CLOEXEC|O_DIRECTORY) = 4<{A}>
1 openat(AT_FDCWD</tmp/w>, "{B}/used.txt", O_RDONLY) = 3<{B}/used.txt>
1 openat(AT_FDCWD</tmp/w>, "{C}/used.root", O_RDONLY) = 3<{C}/used.root>
''')
            r, out = self.run_mklist(T, [t], more=more)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            # below and exactly at the limit: direct children, sizes measured (1 GB = 1e9 bytes is not above 1 GB)
            sib = rows(out, "dirs_siblings.txt")
            self.assertEqual([(x[1], x[3], x[6]) for x in sib], [(C, "2", "1000000000"), (B, "2", "30")])
            self.assertTrue(all(x[7].startswith("measured (1 directory read") for x in sib), sib)
            # above: not a siblings directory; what is inside against what is listed
            self.assertEqual([x[1:11] for x in rows(out, "dirs_traced_only.txt")],
                             [[A, "atlas-groupdata-releasedata", "2", "1", "1", "1000000001", "1", "0", "600000000", "yes"]])
            L = self.lists(out)["atlas-3-data"]
            self.assertIn(f"{A}/used.root", L)
            self.assertFalse({f"{A}/unused.root", f"{A}/alias", f"{A}/sub/deep.root", f"{B}/used.txt", f"{C}/other.root"} & L)
            self.assertIn("siblings directories with more than 1 GB directly inside (--sibling-gb): 1, taken by their traced files only", r.stdout)
            self.assertIn("left out: 1 files, 0.400 GB", r.stdout)
            self.assertIn(f"  {A}: 2 files, 1 links, 1.000 GB directly inside; listed (traced): 1 files, 0 links, 0.600 GB; a job opened it as a directory", r.stdout)
            # sizes: the layer counts its listed file and the two directories; nothing is unknown
            row = [l.split() for l in r.stdout.splitlines() if l.startswith("atlas-3-data")][0]
            self.assertEqual((row[5], row[6], row[7], row[8]), ("2", "1.00", "0", "1.60"))
            self.assertIn("TOTAL_BYTES 1600000030", r.stdout)
            # a higher limit takes it as before; no limit: as before and not read
            r, out2 = self.run_mklist(T, [t], "--sibling-gb", "1.5", more=more)
            self.assertEqual([(x[1], x[6]) for x in rows(out2, "dirs_siblings.txt")], [(C, "1000000000"), (A, "1000000001"), (B, "30")])
            self.assertEqual(rows(out2, "dirs_traced_only.txt"), [])
            self.assertNotIn(f"{A}/used.root", self.lists(out2).get("atlas-3-data", set()))
            r, out3 = self.run_mklist(T, [t], "--sibling-gb", "0", more=more)
            self.assertEqual([(x[1], x[6]) for x in rows(out3, "dirs_siblings.txt")], [(C, "unknown"), (A, "unknown"), (B, "unknown")])
            self.assertIn("siblings directories: no limit (--sibling-gb 0), not read", r.stdout)
            self.assertIn("3 directories of unknown size count 0", r.stdout)

    def test_sizes_given_for_directories_without_a_catalog(self):
        """--sizes: a directory without a catalog of its own gets the size of the table (whole: everything below it; siblings
        directory that cannot be read: what is directly inside), with the table's source in the last column; nothing stays
        unknown. A table that is not one stops the run."""
        S = self.SFT
        N = f"{S}/releases/numpy/2.0/x86_64/lib/python3.13/site-packages/numpy"
        X = "/cvmfs/atlas.cern.ch/repo/sw/database/GroupData/dev/x"
        R = f"{self.CMS}/cms/cmssw/CMSSW_14_0_21"
        with tempfile.TemporaryDirectory() as T:
            t1 = self.trace1(T)
            r, out = self.run_mklist(T, [t1])
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            # --offline has no catalog counters: the release, the python package and the directory that is not in the cache
            self.assertIn("3 directories of unknown size count 0", r.stdout)
            wr(f"{T}/sizes.tsv", f"# dir\tregular\tsymlinks\tdirs\tbytes\tsource\n{N}\t40\t2\t3\t123456789\tcatalog abc123 of sft.cern.ch\n"
                                 f"{X}\t5\t0\t1\t2000000\tcatalog def456, direct children\n{R}/\t1000\t10\t100\t3000000000\tcatalog 777 of cms.cern.ch\n")
            r, out = self.run_mklist(T, [t1], "--sizes", f"{T}/sizes.tsv")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            w = [l.split("\t") for l in rd(f"{out}/dirs_whole.txt").splitlines() if not l.startswith("#")]
            self.assertEqual([x[3:8] for x in w if x[1] == N], [["40", "2", "3", "123456789", "given (--sizes): catalog abc123 of sft.cern.ch"]])
            s = [l.split("\t") for l in rd(f"{out}/dirs_siblings.txt").splitlines() if not l.startswith("#")]
            self.assertEqual([x[1:8] for x in s], [[X, "atlas-groupdata-releasedata", "5", "0", "1", "2000000", "given (--sizes): catalog def456, direct children"]])
            self.assertIn("0 directories of unknown size count 0", r.stdout)
            self.assertIn("given: 3 directories, 3.125 GB", r.stdout)
            self.assertIn("TOTAL_BYTES 3125462585", r.stdout)                           # the three directories + the 5796 bytes of the six listed files
            tot = [l.split() for l in r.stdout.splitlines() if l.startswith("TOTAL ")][0]
            self.assertEqual(tot[6], "0")                                               # column "unknown" of the TOTAL row
            wr(f"{T}/bad.tsv", f"{N}\tmany\t0\t0\t1\tsomewhere\n")
            r, _ = self.run_mklist(T, [t1], "--sizes", f"{T}/bad.tsv")
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)

    def test_two_releases_stop_the_run(self):
        """A second CMSSW release with a traced FILE in it is a surprise: exit 3 and no lists, not 5 GB more."""
        C = self.CMS
        with tempfile.TemporaryDirectory() as T:
            t1 = self.trace1(T)
            cache_extra = f"{C}/cms/cmssw/CMSSW_13_3_0/lib/libB.so"
            r, out = self.run_mklist(T, [t1])
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            c = json.loads(rd(f"{T}/cache.json")); c[cache_extra] = ["f", 5, 999, None]; c[os.path.dirname(cache_extra)] = ["d", 0, 998, None]
            t3 = f"{T}/t3.out"; wr(t3, f'1 openat(AT_FDCWD, "{cache_extra}", O_RDONLY) = 3\n')
            t4 = f"{T}/t4.out"; wr(t4, f'1 openat(AT_FDCWD, "/cvmfs/atlas.cern.ch/repo/sw/software/25.0/Athena/25.0.72/InstallArea/x86_64-el9-gcc15-opt/lib/libC.so", O_RDONLY) = 3\n'
                                                    f'1 openat(AT_FDCWD, "/cvmfs/atlas.cern.ch/repo/sw/software/25.0/AthenaExternals/25.0.72/InstallArea/x86_64-el9-gcc15-opt/lib/libD.so", O_RDONLY) = 3\n')
            for p in ("/cvmfs/atlas.cern.ch/repo/sw/software/25.0/Athena/25.0.72/InstallArea/x86_64-el9-gcc15-opt/lib/libC.so",
                      "/cvmfs/atlas.cern.ch/repo/sw/software/25.0/AthenaExternals/25.0.72/InstallArea/x86_64-el9-gcc15-opt/lib/libD.so"):
                c[p] = ["f", 5, hash(p) % 100000 + 2000, None]
                d = os.path.dirname(p)
                while d not in c: c[d] = ["d", 0, hash(d) % 100000 + 200000, None]; d = os.path.dirname(d)
            dump(c, f"{T}/cache2.json")
            r = subprocess.run([sys.executable, "-I", "-B", os.path.join(SC, "mklist.py"), "--offline", "--cache", f"{T}/cache2.json", "-o", f"{T}/out2", t1, t3, t4],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
            self.assertIn("named release directories", r.stdout)
            self.assertFalse(os.path.exists(f"{T}/out2"))


class CheckSh(unittest.TestCase):
    def run_check(self, T, *opts):
        return subprocess.run(["bash", CHECK_SH, *opts], capture_output=True, text=True, env=dict(os.environ, CHECK_ROOT=f"{T}/host", TMPDIR=T))

    def test_missing_excluded_expected_connect(self):
        with tempfile.TemporaryDirectory() as T:
            for p in ("have", "excl/x", "excl-other/y", "dir/rel"):
                os.makedirs(os.path.dirname(f"{T}/host/cvmfs/r/{p}"), exist_ok=True); wr(f"{T}/host/cvmfs/r/{p}", "x")
            tr = f"{T}/image.out"
            wr(tr, f'''1 openat(AT_FDCWD, "/cvmfs/r/have", O_RDONLY) = {ENOENT}
1 openat(AT_FDCWD, "/cvmfs/r/absent", O_RDONLY) = {ENOENT}
1 newfstatat(AT_FDCWD, "/cvmfs/r/excl/x",  <unfinished ...>
2 openat(AT_FDCWD, "/cvmfs/r/excl-other/y", O_RDONLY) = {ENOENT}
1 <... newfstatat resumed>0x7ffd, 0) = {ENOENT}
3 newfstatat(5</cvmfs/r/dir>, "rel", 0x7ffd, 0) = {ENOENT}
3 access("relative/without/directory", F_OK) = {ENOENT}
3 connect(4<socket:[1]>, {{sa_family=AF_INET, sin_port=htons(3128), sin_addr=inet_addr("188.184.1.2")}}, 16 <unfinished ...>
3 <... connect resumed>)                = -1 EINPROGRESS (Operation now in progress)
3 connect(5, {{sa_family=AF_INET, sin_port=htons(53), sin_addr=inet_addr("127.0.0.1")}}, 16) = 0
3 connect(6, {{sa_family=AF_UNIX, sun_path="/var/run/nscd/socket"}}, 110) = {ENOENT}
''')
            r = self.run_check(T, "-x", "/cvmfs/r/excl", "-o", f"{T}/missing.txt", tr)
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertEqual(rd(f"{T}/missing.txt").split(), ["/cvmfs/r/dir/rel", "/cvmfs/r/excl-other/y", "/cvmfs/r/have"])
            self.assertIn("left out by prefix: 1", r.stdout)
            self.assertIn("relative without a directory, not checked: 1", r.stdout)
            self.assertIn("1 188.184.1.2 port 3128 -> -1 EINPROGRESS", r.stdout)
            self.assertNotIn("127.0.0.1", r.stdout)
            # -N: a path that did not exist on CVMFS in the reference traces is the expected answer
            neg = f"{T}/enoent.txt.gz"; wrz(neg, "/cvmfs/r/have\n/cvmfs/r/other\n")
            r = self.run_check(T, "-x", "/cvmfs/r/excl", "-N", neg, "-o", f"{T}/missing2.txt", tr)
            self.assertEqual(rd(f"{T}/missing2.txt").split(), ["/cvmfs/r/dir/rel", "/cvmfs/r/excl-other/y"])
            self.assertIn("expected from the reference traces (-N): 1", r.stdout)

    def test_names_as_strace_writes_them(self):
        """(review N2) strace writes a byte outside printable ASCII as an octal number, a quote and a backslash with a
        backslash: a missing file with such a name must be looked up under its real name and reported."""
        with tempfile.TemporaryDirectory() as T:
            names = ["café.txt", "with space.txt", "back\\slash.txt", 'quo"te.txt', "tab\there.txt", "日本.root", "plain.txt", "bell\x07.txt"]
            os.makedirs(f"{T}/host/cvmfs/r")
            for n in names: wr(f"{T}/host/cvmfs/r/{n}", "x")
            def strace(n):   # as strace prints a name: \" \\ \t, other bytes outside 0x20..0x7e in octal (three digits here, the short form below)
                return "".join({34: '\\"', 92: "\\\\", 9: "\\t"}.get(b) or (chr(b) if 32 <= b < 127 else "\\%03o" % b) for b in n.encode())
            tr = f"{T}/image.out"
            wr(tr, "".join(f'1 openat(AT_FDCWD, "/cvmfs/r/{strace(n)}", O_RDONLY) = {ENOENT}\n' for n in names).replace("\\007.txt", "\\7.txt")
                   + f'1 openat(AT_FDCWD, "/cvmfs/r/not\\303\\251there.txt", O_RDONLY) = {ENOENT}\n')
            self.assertIn('"/cvmfs/r/caf\\303\\251.txt"', rd(tr)); self.assertIn('"/cvmfs/r/bell\\7.txt"', rd(tr))
            r = subprocess.run(["bash", CHECK_SH, "-o", f"{T}/missing.txt", tr], capture_output=True, env=dict(os.environ, CHECK_ROOT=f"{T}/host", TMPDIR=T))
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            with open(f"{T}/missing.txt", "rb") as f: got = f.read().decode().splitlines()
            self.assertEqual(sorted(got), sorted(f"/cvmfs/r/{n}" for n in names))
            self.assertIn(b"present on the host's /cvmfs: 8  (ENOENT paths under /cvmfs: 9,", r.stdout)

    def test_clean(self):
        with tempfile.TemporaryDirectory() as T:
            os.makedirs(f"{T}/host/cvmfs/r")
            tr = f"{T}/image.out"
            wr(tr, f'1 openat(AT_FDCWD, "/cvmfs/r/absent", O_RDONLY) = {ENOENT}\n1 openat(AT_FDCWD, "/cvmfs/r/there", O_RDONLY) = 3\n')
            r = self.run_check(T, tr)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("check.sh: CLEAN", r.stdout)


class LayerScript(unittest.TestCase):
    def test_left_out_repositories_are_empty_directories(self):
        """build.sh's final script: a whole repository named in excludes.txt exists in the image as an empty directory (the
        state the test runs had); a directory below a repository is not created, comment lines are skipped."""
        line = [l for l in rd(BUILD_SH).splitlines() if l.startswith('X="${EXCLUDES_FILE:-')]
        self.assertEqual(len(line), 1)
        with tempfile.TemporaryDirectory() as T:
            wr(f"{T}/excludes.txt", "# CMS integration builds /cvmfs/not-this.cern.ch\n/cvmfs/cms-ib.cern.ch\n# why\n/cvmfs/atlas.cern.ch/repo/containers\n/cvmfs/unpacked.cern.ch/\n")
            r = subprocess.run(["bash", "-c", line[0]], env=dict(os.environ, EXCLUDES_FILE=f"{T}/excludes.txt", IMAGE_ROOT=f"{T}/img"), capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(sorted(os.listdir(f"{T}/img/cvmfs")), ["cms-ib.cern.ch", "unpacked.cern.ch"])
            self.assertEqual(os.listdir(f"{T}/img/cvmfs/cms-ib.cern.ch"), [])

    def final_inputs(self, T):
        """A conditions set with the layout conditions.sh writes, the build context, and an image root as the software layers leave it."""
        cond, ctx, img = f"{T}/cond", f"{T}/ctx", f"{T}/img"
        P = f"{cond}/atlas/atlas-condb.cern.ch/repo/conditions"
        files = {"atlas/geomDB/geomDB_sqlite": "geom", "atlas/cool/COOLOFL_LAR.db": "cool", "atlas/poolfiles.txt": "list", "cms/gt.db": "gt",
                 "inventory/geom.txt": "inv", "atlas/atlas-condb.cern.ch/repo/conditions/cond09/traced.pool.root": "traced",
                 "atlas/atlas-condb.cern.ch/repo/conditions/cond08/untraced.pool.root": "untraced",
                 "atlas/atlas-condb.cern.ch/repo/conditions/poolcond/PoolFileCatalog.xml": "<staged catalog/>"}
        for p, text in files.items():
            os.makedirs(os.path.dirname(f"{cond}/{p}"), exist_ok=True); wr(f"{cond}/{p}", text)
        wr(f"{cond}/atlas/setup.sh", '# for the image\nexport CORAL_DBLOOKUP_PATH="/opt/multidet/conditions/atlas"             # lookup\n')
        wr(f"{cond}/atlas/dblookup.xml", "<servicelist/>\n"); wr(f"{cond}/SUMMARY.txt", "summary\n")
        sums = subprocess.run(["sha256sum", *sorted(files)], cwd=cond, capture_output=True, text=True, check=True).stdout
        wr(f"{cond}/SHA256SUMS", sums)
        for p in (".build/logs/big.log", ".stage/geom.ok", "logs/results.md"):          # beside the set, not part of it
            os.makedirs(os.path.dirname(f"{cond}/{p}"), exist_ok=True); wr(f"{cond}/{p}", "work")
        os.makedirs(ctx); wr(f"{ctx}/repo.tar.gz", "tarball"); wr(f"{ctx}/IMAGE_INFO", "tag=x\n"); wr(f"{ctx}/entrypoint.sh", "#!/bin/bash\n")
        wr(f"{ctx}/excludes.txt", "/cvmfs/cms-ib.cern.ch\n")
        os.makedirs(f"{ctx}/src/containers/run3/selfcontained"); wr(f"{ctx}/src/containers/run3/selfcontained/README.md", "# the README\n")   # the git archive of the commit
        # the image before the final stage: /tmp and /var/tmp as in the pinned rootfs, and what a layer copied from the repository
        L = f"{img}/cvmfs/atlas-condb.cern.ch/repo/conditions"
        for d in (f"{img}/tmp", f"{img}/var/tmp", f"{L}/cond09", f"{L}/poolcond", f"{L}/logDir"): os.makedirs(d)
        os.chmod(f"{img}/tmp", 0o755); os.chmod(f"{img}/var/tmp", 0o755)
        wr(f"{L}/cond09/traced.pool.root", "traced"); wr(f"{L}/poolcond/PoolFileCatalog.xml", "<the catalog on CVMFS at build time/>"); wr(f"{L}/logDir/lastUpdate", "stamp")
        return cond, ctx, img

    def run_final(self, T):
        script = subprocess.run(["bash", BUILD_SH, "--print-final-script"], capture_output=True, text=True, check=True).stdout
        return subprocess.run(["bash", "-s"], input=script, capture_output=True, text=True,
                              env=dict(os.environ, IMAGE_ROOT=f"{T}/img", FINAL_CTX=f"{T}/ctx", FINAL_COND=f"{T}/cond"))

    def test_final_stage_puts_the_conditions_where_the_job_reads_them(self):
        """build.sh's final script on a set with the layout of conditions.sh (review S1): the staged POOL tree ends at
        /cvmfs/atlas-condb.cern.ch and is all there is at that path (the offline test runs had it bound over the repository);
        the rest of the set at /opt/multidet/conditions, without the work area. (review S5): /tmp and /var/tmp get mode 1777."""
        with tempfile.TemporaryDirectory() as T:
            cond, ctx, img = self.final_inputs(T)
            r = self.run_final(T)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            got = set()
            for root, ds, fs in os.walk(f"{img}/cvmfs/atlas-condb.cern.ch"):
                for n in fs: got.add(os.path.relpath(os.path.join(root, n), f"{img}/cvmfs/atlas-condb.cern.ch"))
            self.assertEqual(got, {"repo/conditions/cond09/traced.pool.root", "repo/conditions/cond08/untraced.pool.root", "repo/conditions/poolcond/PoolFileCatalog.xml"})
            self.assertEqual(rd(f"{img}/cvmfs/atlas-condb.cern.ch/repo/conditions/poolcond/PoolFileCatalog.xml"), "<staged catalog/>")
            C = f"{img}/opt/multidet/conditions"
            self.assertEqual(sorted(os.listdir(C)), ["SHA256SUMS", "SUMMARY.txt", "atlas", "cms", "inventory"])
            self.assertEqual(os.readlink(f"{C}/atlas/atlas-condb.cern.ch"), "/cvmfs/atlas-condb.cern.ch")
            self.assertEqual(sorted(os.listdir(f"{C}/atlas")), ["atlas-condb.cern.ch", "cool", "dblookup.xml", "geomDB", "poolfiles.txt", "setup.sh"])
            for d in ("tmp", "var/tmp", "scratch"):
                self.assertEqual(os.stat(f"{img}/{d}").st_mode & 0o7777, 0o1777, d)
            self.assertEqual(os.listdir(f"{img}/cvmfs/cms-ib.cern.ch"), [])
            self.assertIn("conditions set verified in the image (8 checksums); 3 files of the staged POOL tree", r.stdout)
            self.assertEqual((rd(f"{img}/opt/multidet/README.md"), os.stat(f"{img}/opt/multidet/README.md").st_mode & 0o7777), ("# the README\n", 0o644))   # the users' README

    def test_final_stage_refuses_a_set_that_is_not_right(self):
        for what, msg in (("no_pool", "no staged POOL tree"), ("no_sums", "no SHA256SUMS"), ("prefix", "not written for prefix /opt/multidet/conditions"),
                          ("changed", "does not match its SHA256SUMS")):
            with tempfile.TemporaryDirectory() as T:
                cond, ctx, img = self.final_inputs(T)
                if what == "no_pool": os.rename(f"{cond}/atlas/atlas-condb.cern.ch", f"{cond}/cvmfs")
                if what == "no_sums": os.remove(f"{cond}/SHA256SUMS")
                if what == "prefix": wr(f"{cond}/atlas/setup.sh", 'export CORAL_DBLOOKUP_PATH="/tmp/set/atlas"\n')
                if what == "changed": wr(f"{cond}/atlas/atlas-condb.cern.ch/repo/conditions/cond08/untraced.pool.root", "other bytes")
                r = self.run_final(T)
                self.assertEqual(r.returncode, 1, what + r.stdout + r.stderr)
                self.assertIn(msg, r.stdout, what)

    def test_copy_one_layer(self):
        """build.sh's layer script on a small tree: list entries without recursion, whole directories, direct children,
        and an excluded directory that shares its first letters with a kept one."""
        with tempfile.TemporaryDirectory() as T:
            src, dst, lists = f"{T}/src", f"{T}/dst", f"{T}/lists"
            for p in ("r/keep/a", "r/whole/sub/f", "r/whole/cuda/big", "r/whole/cuda-x/small", "r/sib/f1", "r/sib/f2", "r/sib/subdir/deep", "r/dironly/inner"):
                os.makedirs(os.path.dirname(f"{src}/{p}"), exist_ok=True); wr(f"{src}/{p}", p)
            os.symlink("a", f"{src}/r/keep/link"); os.makedirs(lists); os.makedirs(f"{T}/tmp")
            wr(f"{lists}/L.list", "/cvmfs/r/keep/a\n/cvmfs/r/keep/link\n/cvmfs/r/dironly\n")
            wr(f"{lists}/dirs_whole.txt", "# layer\tdir\n" "L\t/cvmfs/r/whole\tr\n" "M\t/cvmfs/r/other\tr\n")
            wr(f"{lists}/dirs_siblings.txt", "# layer\tdir\n" "L\t/cvmfs/r/sib\tr\n")
            wr(f"{lists}/excludes.txt", "# NVIDIA\n/cvmfs/r/whole/cuda\n")
            script = subprocess.run(["bash", BUILD_SH, "--print-layer-script"], capture_output=True, text=True, check=True).stdout
            self.assertIn("set -euo pipefail", script)
            r = subprocess.run(["bash", "-s", "L"], input=script, capture_output=True, text=True,
                               env=dict(os.environ, LAYER_LISTS=lists, LAYER_SRC=src, LAYER_DST=dst, LAYER_TMP=f"{T}/tmp", LAYER_SKIPPED=f"{T}/skipped"))
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(rd(f"{T}/skipped/L.txt"), "")                                  # nothing left out: the file is there, empty
            self.assertIn("layer L: 0 path(s) left out", r.stdout)
            self.assertEqual(sorted(os.listdir(f"{T}/tmp")), ["excl.txt", "repos.txt", "sib.txt", "whole.txt"])   # tar's messages are not left in the image
            got = set()
            for root, ds, fs in os.walk(dst):
                for n in ds + fs: got.add(os.path.relpath(os.path.join(root, n), dst))
            self.assertEqual(got, {"r", "r/keep", "r/keep/a", "r/keep/link", "r/dironly", "r/whole", "r/whole/sub", "r/whole/sub/f",
                                   "r/whole/cuda-x", "r/whole/cuda-x/small", "r/sib", "r/sib/f1", "r/sib/f2"})
            self.assertTrue(os.path.islink(f"{dst}/r/keep/link"))
            # (review B1) a repository of this layer that is not visible: exit 4 before anything is copied, not tar's exit 2 after the rest
            wr(f"{lists}/N.list", "/cvmfs/r/keep/a\n/cvmfs/notmounted.test/x\n")
            r = subprocess.run(["bash", "-s", "N"], input=script, capture_output=True, text=True,
                               env=dict(os.environ, LAYER_LISTS=lists, LAYER_SRC=src, LAYER_DST=f"{T}/dst2", LAYER_TMP=f"{T}/tmp", LAYER_SKIPPED=f"{T}/skipped"))
            self.assertEqual(r.returncode, 4, r.stdout + r.stderr)
            self.assertIn("repository notmounted.test is not visible", r.stdout)
            self.assertEqual(os.listdir(f"{T}/dst2"), [])

    @staticmethod
    def unreadable_by_others(paths, want_dir):
        """The first host path of these that this user cannot read, that is not this user's and has no read bit for others."""
        for p in paths:
            try: st = os.stat(p)
            except OSError: continue
            if os.path.isdir(p) == want_dir and st.st_uid != os.geteuid() and not st.st_mode & 0o004 and not os.access(p, os.R_OK):
                return p, st
        return None, None

    @unittest.skipIf(os.geteuid() == 0, "root reads every file")
    def test_paths_no_user_can_read(self):
        """(build of 2026-12-14, layer atlas-3-data: eight editor swap files of mode 0600 on /cvmfs stopped tar with exit code 2)
        A path tar cannot read is left out only when no ordinary user can read it (no read bit for others, owner not the user
        who runs the script): it is named in the log and in <layer>.txt with mode, owner and type, and the layer goes on. A file
        or directory of the user's own that tar cannot read, a path that is not there, stop the layer."""
        f, fst = self.unreadable_by_others(("/etc/shadow", "/etc/gshadow", "/etc/sudoers"), False)
        d, dirst = self.unreadable_by_others(("/root",), True)
        if not f or not d:
            self.skipTest("this host has no file and no directory of another owner that others cannot read (/etc/shadow, /root)")
        script = subprocess.run(["bash", BUILD_SH, "--print-layer-script"], capture_output=True, text=True, check=True).stdout
        with tempfile.TemporaryDirectory() as T:
            src, lists = f"{T}/src", f"{T}/lists"
            for p in ("r/keep/a", "r/whole/sub/f", "r/sib/f1"):
                os.makedirs(os.path.dirname(f"{src}/{p}"), exist_ok=True); wr(f"{src}/{p}", p)
            os.symlink("/", f"{src}/host"); os.makedirs(lists); os.makedirs(f"{T}/tmp")   # /cvmfs/host/<p> is the host's /<p>
            wr(f"{lists}/excludes.txt", "")
            def layer(name, listed=(), whole=(), sib=()):
                wr(f"{lists}/{name}.list", "".join(f"/cvmfs/{p}\n" for p in listed))
                wr(f"{lists}/dirs_whole.txt", "# layer\tdir\n" + "".join(f"{name}\t/cvmfs/{p}\tr\n" for p in whole))
                wr(f"{lists}/dirs_siblings.txt", "# layer\tdir\n" + "".join(f"{name}\t/cvmfs/{p}\tr\n" for p in sib))
                out = f"{T}/dst-{name}"
                r = subprocess.run(["bash", "-s", name], input=script, capture_output=True, text=True,
                                   env=dict(os.environ, LAYER_LISTS=lists, LAYER_SRC=src, LAYER_DST=out, LAYER_TMP=f"{T}/tmp", LAYER_SKIPPED=f"{T}/skipped"))
                got = set()
                for root, ds, fs in os.walk(out):
                    for n in ds + fs: got.add(os.path.relpath(os.path.join(root, n), out))
                return r, got
            # another owner's file (explicit list) and directory (taken whole) that others cannot read: left out, named, recorded
            hf, hd = "host" + f, "host" + d
            r, got = layer("A", listed=("r/keep/a", hf), whole=("r/whole", hd), sib=("r/sib",))
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(got, {"r", "r/keep", "r/keep/a", "r/whole", "r/whole/sub", "r/whole/sub/f", "r/sib", "r/sib/f1"})   # not even an empty directory
            self.assertEqual(rd(f"{T}/skipped/A.txt"),
                             f"{fst.st_mode & 0o7777:04o}\t{fst.st_uid}:{fst.st_gid}\t{'regular empty file' if fst.st_size == 0 else 'regular file'}\t/cvmfs/{hf}\n"
                             f"{dirst.st_mode & 0o7777:04o}\t{dirst.st_uid}:{dirst.st_gid}\tdirectory\t/cvmfs/{hd}\n")
            self.assertIn(f"layer A: left out, no ordinary user can read it: /cvmfs/{hf} (", r.stdout)
            self.assertIn(f"layer A: left out, no ordinary user can read it: /cvmfs/{hd} (directory, mode {dirst.st_mode & 0o7777:04o}, owner {dirst.st_uid}:{dirst.st_gid})", r.stdout)
            self.assertIn("layer A: 2 path(s) left out", r.stdout)
            self.assertIn(f"tar: {hf}: Cannot open: Permission denied", r.stderr)        # tar's own words stay in the log
            # the user's own file and directory that tar cannot read (mode 0000): the layer stops; so does a path that is not there
            wr(f"{src}/r/keep/mine", "x"); os.makedirs(f"{src}/r/mydir/in"); os.chmod(f"{src}/r/keep/mine", 0); os.chmod(f"{src}/r/mydir", 0)
            try:
                for name, kw, msg in (("B", dict(listed=("r/keep/a", hf, "r/keep/mine")), "tar cannot read /cvmfs/r/keep/mine, which others can read or the user of the build owns"),
                                      ("C", dict(listed=("r/keep/a",), whole=("r/mydir",)), "tar cannot read /cvmfs/r/mydir, which others can read or the user of the build owns"),
                                      ("D", dict(listed=("r/keep/a", hf, "r/keep/missing")), "tar error that is not an unreadable path: tar: r/keep/missing: Cannot stat: No such file or directory")):
                    r, got = layer(name, **kw)
                    self.assertEqual(r.returncode, 2, (name, r.stdout, r.stderr))
                    self.assertIn(msg, r.stdout, name)
                    self.assertIn(f"layer {name}: stopped: tar failed (exit code 2) on more than paths that no ordinary user can read", r.stdout)
            finally:
                os.chmod(f"{src}/r/keep/mine", 0o644); os.chmod(f"{src}/r/mydir", 0o755)


FAKE_PODMAN = r"""#!/bin/bash
# a podman that runs nothing: every call is logged, the "images" are the lines of the file $SHIM_IMAGES, the "containers" the
# lines of $SHIM_IMAGES.c (name, state, exit code). A line "run" or "commit" in the file $SHIM_IMAGES.fail makes one such call
# fail (and is taken out); "run" stands for the run of a stage container, one with --name.
echo "$*" >> "$SHIM_LOG"
C="$SHIM_IMAGES.c"; F="$SHIM_IMAGES.fail"; touch "$C"
drop() { grep -v "^$1 " "$C" > "$C.new"; mv "$C.new" "$C"; }
fail_once() { grep -qx "$1" "$F" 2>/dev/null || return 1; sed -i "0,/^$1\$/{//d}" "$F"; }
case "$1 $2" in
  "image exists") grep -qxF -- "$3" "$SHIM_IMAGES" 2>/dev/null;;
  "info --format") case "$3" in *TmpDir*) echo "${SHIM_TMPD:-$SHIM_STORE}";; *) echo "$SHIM_STORE";; esac;;
  "import "*) cat > /dev/null; echo "${@: -1}" >> "$SHIM_IMAGES";;       # as podman: the image is made when the input ends
  "tag "*) grep -qxF -- "$2" "$SHIM_IMAGES" || exit 125; shift 2; for t in "$@"; do grep -qxF -- "$t" "$SHIM_IMAGES" || echo "$t" >> "$SHIM_IMAGES"; done;;
  "untag "*) grep -vxF -- "$3" "$SHIM_IMAGES" > "$SHIM_IMAGES.new"; mv "$SHIM_IMAGES.new" "$SHIM_IMAGES";;
  "rmi "*) grep -qxF -- "$2" "$SHIM_IMAGES" && { grep -vxF -- "$2" "$SHIM_IMAGES" > "$SHIM_IMAGES.new"; mv "$SHIM_IMAGES.new" "$SHIM_IMAGES"; };;
  "images "*) sed 's|^|localhost/|' "$SHIM_IMAGES";;
  "run "*) name=""; prev=""; for a in "$@"; do [ "$prev" != --name ] || name="$a"; prev="$a"; done      # a container stays only with --name
    [ -n "$name" ] || exit 0
    if fail_once run; then echo "$name exited 1" >> "$C"; exit 1; fi
    echo "$name exited 0" >> "$C";;
  "inspect "*) grep "^${@: -1} " "$C" | cut -d' ' -f2-; grep -q "^${@: -1} " "$C";;
  "rm "*) drop "${@: -1}";;
  "commit "*) grep -q "^${@: -2:1} exited 0$" "$C" || exit 125; ! fail_once commit || exit 125; echo "${@: -1}" >> "$SHIM_IMAGES";;
  "save "*) echo "archive of ${@: -1}";;
  *) exit 0;;
esac
"""


@unittest.skipUnless(os.path.exists(os.path.join(REPO, ".git")), "build.sh reads the commit from the git checkout")
class BuildSh(unittest.TestCase):
    """build.sh --dry-run with a podman that runs nothing: the commands of a build as it would run them. No image is made,
    nothing under /cvmfs is read (BUILD_TEST_ROOTFS and BUILD_TEST_CVMFS name empty directories)."""

    def inputs(self, T, gb=(0.3, 0.5)):
        """Lists of two layers (their sizes in GB as summary.txt gives them), a conditions set, a fake podman. A run that is not
        a dry run needs the free space build.sh asks for with these sizes (below 13 GB): skipped where that is not there."""
        lists, cond = f"{T}/lists", f"{T}/cond"
        for d in (lists, f"{cond}/atlas/atlas-condb.cern.ch/repo/conditions/poolcond", f"{cond}/cms", f"{T}/rootfs", f"{T}/cvmfs/a.test", f"{T}/cvmfs/b.test", f"{T}/store"):
            os.makedirs(d)
        wr(f"{lists}/layers.txt", "l1\nl2\n"); wr(f"{lists}/arch.txt", os.uname().machine + "\n")
        wr(f"{lists}/l1.list", "/cvmfs/a.test/f\n"); wr(f"{lists}/l2.list", "/cvmfs/b.test/g\n")
        wr(f"{lists}/dirs_whole.txt", "# layer\tdir\nl1\t/cvmfs/a.test/whole\ttoy\n"); wr(f"{lists}/dirs_siblings.txt", "# layer\tdir\n")
        wr(f"{lists}/excludes.txt", "# left out\n/cvmfs/left-out.test\n")
        wr(f"{lists}/summary.txt", "architecture toy; a layer named l1 in the text above the table is not a size: l1 1 2 3 4 5 6 7 999999.00\n"
                                   "layer               files  symlinks    dirs  traced GB   whole/sibling dirs  known GB  unknown  layer GB\n"
                                   f"l1                      1         0       0       1.00                    1      2.00        0      {gb[0]:.2f}\n"
                                   f"l2                      1         0       0       5.00                    0      0.00        0      {gb[1]:.2f}   (a remark of mklist.py)\n"
                                   f"TOTAL                   2         0       0       6.00                    1                  0      {sum(gb):.2f}\nTOTAL_BYTES {int(sum(gb) * 1e9)}\n")
        wr(f"{cond}/atlas/atlas-condb.cern.ch/repo/conditions/poolcond/PoolFileCatalog.xml", "<catalog/>\n")
        wr(f"{cond}/atlas/setup.sh", 'export CORAL_DBLOOKUP_PATH="/opt/multidet/conditions/atlas"\n'); wr(f"{cond}/atlas/dblookup.xml", "<servicelist/>\n")
        wr(f"{cond}/atlas/poolfiles.txt", ""); wr(f"{cond}/cms/gt.db", "gt\n")
        wr(f"{cond}/SHA256SUMS", "0000  cms/gt.db\n")
        wr(f"{T}/podman", FAKE_PODMAN); os.chmod(f"{T}/podman", 0o755); wr(f"{T}/images", "")
        return lists, cond

    def build(self, T, *args, dry=False, lists=None, cond=None, env=None, space=True):
        """build.sh with the fake podman. Not a dry run unless asked: the stages then run, and call the fake podman."""
        e = dict(os.environ, PODMAN=f"{T}/podman", SHIM_LOG=f"{T}/podman.log", SHIM_IMAGES=f"{T}/images", SHIM_STORE=f"{T}/store",
                 BUILD_TEST_ROOTFS=f"{T}/rootfs", BUILD_TEST_CVMFS=f"{T}/cvmfs", TMPDIR=T)
        e.update(env or {})
        if not dry and space and shutil.disk_usage(T).free < 13e9:
            self.skipTest(f"less than 13 GB free at {T}: build.sh would stop at its space check")
        mode = ["--dry-run"] if dry else ["-n", os.uname().nodename.split(".")[0]]
        return subprocess.run(["bash", BUILD_SH, *mode, "-l", lists or f"{T}/lists", "-c", cond or f"{T}/cond", "-w", f"{T}/w", *args],
                              capture_output=True, text=True, env=e)

    def dry(self, T, *args, **kw):
        return self.build(T, *args, dry=True, **kw)

    def commands(self, r):
        return [l[2:] for l in r.stdout.splitlines() if l.startswith("+ ")]

    def podman_calls(self, T):
        return rd(f"{T}/podman.log").splitlines() if os.path.exists(f"{T}/podman.log") else []

    def test_every_container_of_the_build_runs_without_selinux_labels(self):
        """(review B2) SELinux enforcing: a bind from /tmp is unreadable in the container without --security-opt label=disable."""
        with tempfile.TemporaryDirectory() as T:
            self.inputs(T)
            r = self.dry(T, "-o", f"{T}/out.tar.zst")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            runs = [c for c in self.commands(r) if " run " in c]
            self.assertGreaterEqual(len(runs), 4, r.stdout)          # two layers, prebuilt, final
            for c in runs:
                self.assertIn(" --security-opt label=disable ", c)
                self.assertIn(" --network none ", c)
                self.assertNotRegex(c, r":[a-z,]*\bz\b", c)          # never relabel a host directory

    def test_cvmfs_bind_and_repositories(self):
        """(review B1) /cvmfs is bound :ro,rslave (only then does autofs mount a repository on demand in the container). A
        repository named in the lists that does not mount stops the build with exit code 4 before anything is imported or
        run; before the first layer a container checks that every repository is visible through the bind."""
        with tempfile.TemporaryDirectory() as T:
            self.inputs(T)
            r = self.dry(T)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("# repositories named in the lists: a.test b.test\n", r.stdout)
            cmds = self.commands(r)
            binds = [w for c in cmds for w in c.split() if w.startswith(f"{T}/cvmfs:")]
            self.assertEqual(len(binds), 4, cmds)                      # the check before the layers, two layers, prebuilt
            self.assertEqual({b.split(":", 2)[2] for b in binds}, {"ro,rslave"})
            runs = [c for c in cmds if " run " in c]
            first_layer = min(i for i, c in enumerate(runs) if "/scripts/layer.sh" in c)
            self.assertTrue(runs[first_layer - 1].endswith("bash /scripts/repos.sh a.test b.test"), runs)
            # a real run (the fake podman): repository c.test is in the lists and not under the tree that stands for /cvmfs
            wr(f"{T}/lists/l2.list", "/cvmfs/b.test/g\n/cvmfs/c.test/h\n")
            r = self.build(T, "base", "layers")
            self.assertEqual(r.returncode, 4, r.stdout + r.stderr)
            self.assertIn("repository c.test does not mount", r.stdout)
            self.assertFalse([c for c in self.podman_calls(T) if c.split()[0] in ("import", "run", "commit")], self.podman_calls(T))
            os.makedirs(f"{T}/cvmfs/c.test")
            r = self.build(T, "base", "layers")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertTrue([c for c in self.podman_calls(T) if c.startswith("import ")])

    @unittest.skipIf(os.geteuid() == 0, "root reads a file of mode 000")
    def test_base_import(self):
        """(review S7) tar fails on one unreadable file of the rootfs, podman has made an image all the same: it must not
        carry the name that the next run accepts. (review S4) every entry of the base layer is written with owner 0:0."""
        with tempfile.TemporaryDirectory() as T:
            self.inputs(T)
            wr(f"{T}/rootfs/unreadable", "x"); os.chmod(f"{T}/rootfs/unreadable", 0)
            r = self.build(T, "base")
            tag = [w for l in r.stdout.splitlines() if l.startswith("# stage base:") for w in l.split() if w.startswith("ocxtest-base:")][0]
            self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(rd(f"{T}/images"), "", "an image is left after a failed import")
            tar = [c for c in self.commands(r) if c.startswith("tar ")]
            self.assertEqual(len(tar), 1)
            self.assertIn(" --owner=0 --group=0 ", tar[0])
            os.chmod(f"{T}/rootfs/unreadable", 0o644)
            r = self.build(T, "base")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(rd(f"{T}/images").split(), [tag])
            r = self.build(T, "base")
            self.assertIn(f"# skip: {tag} exists", r.stdout)

    def names(self, r):
        """The image names of a build as its output gives them: base, prebuilt, each layer, final (the stage image)."""
        n = {}
        for l in r.stdout.splitlines():
            if l.startswith("# stage base:"): n["base"] = l.split(" becomes ")[1].split()[0]
            elif l.startswith("# stage prebuilt:"): n["prebuilt"] = l.rsplit(" -> ", 1)[-1]
            elif l.startswith("# stage layers:"): n[l.split()[3]] = l.rsplit(" -> ", 1)[-1]
            elif l.startswith("# stage final:"): n["final"] = l.rsplit(" -> ", 1)[-1].split(",")[0]
        self.assertEqual(sorted(n), ["base", "final", "l1", "l2", "prebuilt"], r.stdout + r.stderr)
        return n

    def changed(self, a, b):
        return {k for k in a if a[k] != b[k]}

    def test_stage_order(self):
        """(review-flip F14) the stages are made in the order base, the layers, prebuilt, final, each in a container of the
        image below: the layers on base, prebuilt on the last layer, final on prebuilt"""
        with tempfile.TemporaryDirectory() as T:
            self.inputs(T)
            r = self.dry(T); n = self.names(r)
            self.assertEqual([l.split(":")[0][len("# stage "):] for l in r.stdout.splitlines() if l.startswith("# stage ")],
                             ["base", "layers", "layers", "prebuilt", "final"], r.stdout)
            runs = [c for c in self.commands(r) if " run --name " in c]
            self.assertEqual([c.split()[-4] if "/scripts/layer.sh" in c else c.split()[-3] for c in runs],
                             [n["base"], n["l1"], n["l2"], n["prebuilt"]], runs)          # the image each stage starts from
            self.assertEqual([c.split()[-1] for c in runs], ["l1", "l2", "/scripts/prebuilt.sh", "/scripts/final.sh"])

    def test_stage_names_follow_their_inputs(self):
        """(review S6) A stage is skipped when its image exists, so its name must change when the stage would come out
        different: other lists, another conditions set, another commit. A change renames its stage and every stage above.
        (review-flip F14) prebuilt lies above the layers: a change of the lists renames it, a change of the repository renames
        prebuilt and final only."""
        with tempfile.TemporaryDirectory() as T:
            lists, cond = self.inputs(T)
            a = self.names(self.dry(T))
            self.assertEqual(self.names(self.dry(T)), a)                                        # same inputs, same names
            wr(f"{lists}/l2.list", "/cvmfs/b.test/g\n/cvmfs/b.test/one-more\n"); b = self.names(self.dry(T))
            self.assertEqual(self.changed(a, b), {"l2", "prebuilt", "final"})
            wr(f"{lists}/dirs_whole.txt", "# layer\tdir\nl1\t/cvmfs/a.test/whole\ttoy\nl1\t/cvmfs/a.test/whole2\ttoy\n"); c = self.names(self.dry(T))
            self.assertEqual(self.changed(b, c), {"l1", "l2", "prebuilt", "final"})
            wr(f"{lists}/dirs_siblings.txt", "# layer\tdir\nl2\t/cvmfs/b.test/sib\ttoy\n"); d = self.names(self.dry(T))
            self.assertEqual(self.changed(c, d), {"l2", "prebuilt", "final"})
            wr(f"{lists}/excludes.txt", "# left out\n/cvmfs/left-out.test\n/cvmfs/a.test/whole/not-this\n"); e = self.names(self.dry(T))
            self.assertEqual(self.changed(d, e), {"l1", "l2", "prebuilt", "final"})
            wr(f"{cond}/SHA256SUMS", "1111  cms/gt.db\n"); f = self.names(self.dry(T))        # another conditions set
            self.assertEqual(self.changed(e, f), {"final"})
            wr(f"{cond}/atlas/dblookup.xml", "<servicelist><other/></servicelist>\n"); g = self.names(self.dry(T))   # not in SHA256SUMS
            self.assertEqual(self.changed(f, g), {"final"})
            git = lambda *a: subprocess.run(["git", "-C", REPO, *a], capture_output=True, text=True)
            if git("rev-parse", "--verify", "HEAD~1^{commit}").returncode == 0:                 # another commit
                r = self.dry(T, "-C", "HEAD~1")
                self.assertIn("final", self.changed(g, self.names(r)))
                self.assertNotEqual(r.stdout.split("gets the name ")[1].split()[0], self.dry(T).stdout.split("gets the name ")[1].split()[0])
            # the commit that last changed what the prebuilt stage is built from, against its parent: prebuilt and final, and
            # no layer unless the base changed (config/versions.env names the rootfs)
            pre = ["gen", "cms/build.sh", "cms/HepMCTools", "config/versions.env", "scripts/common.sh"]
            x = git("log", "-1", "--format=%H", "--", *pre).stdout.strip()
            if x and all(git("rev-parse", "--verify", f"{x}~1:{p}").returncode == 0 for p in pre):
                m, n = self.names(self.dry(T, "-C", x)), self.names(self.dry(T, "-C", f"{x}~1"))
                self.assertLessEqual({"prebuilt", "final"}, self.changed(m, n))
                if "base" not in self.changed(m, n): self.assertEqual(self.changed(m, n), {"prebuilt", "final"})

    def test_a_stage_of_other_inputs_is_not_reused(self):
        """(review S6) a build, then one more entry in the list of the second layer, then the build again: base and the first
        layer are skipped, the second layer, prebuilt (above the layers) and the final stage are made again, and the name of
        the result moves to the new image. An archive of the first build is neither taken for the second nor overwritten."""
        with tempfile.TemporaryDirectory() as T:
            lists, cond = self.inputs(T)
            out = f"{T}/out.tar.zst"
            r = self.build(T, "-o", out)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            a = self.names(r); final = r.stdout.split("gets the name ")[1].split()[0]
            self.assertEqual(sorted(rd(f"{T}/images").split()), sorted([*a.values(), final]))
            self.assertTrue(os.path.getsize(out) > 0)
            # (review S3) the archive names the image as docker understands the short name, not localhost/<name>
            self.assertEqual([c for c in self.podman_calls(T) if c.startswith("save ")], [f"save --format docker-archive docker.io/library/{final}"])
            self.assertEqual(subprocess.run(["zstd", "-dc", out], capture_output=True, text=True).stdout, f"archive of docker.io/library/{final}\n")
            n0 = len(self.podman_calls(T))
            r = self.build(T, "-o", out)                                                       # again: nothing to do
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(r.stdout.count("# skip: "), 6, r.stdout)
            self.assertFalse([c for c in self.podman_calls(T)[n0:] if c.split()[0] in ("import", "run", "commit", "save")])
            n0 = len(self.podman_calls(T))
            wr(f"{lists}/l2.list", "/cvmfs/b.test/g\n/cvmfs/b.test/one-more\n")
            r = self.build(T, "-o", out)
            self.assertEqual(r.returncode, 5, r.stdout + r.stderr)                             # the archive is of the first build
            self.assertIn("is NOT of this build", r.stdout)
            b = self.names(r)
            for k in ("base", "l1"): self.assertIn(f"# skip: {b[k]} exists", r.stdout)
            calls = self.podman_calls(T)[n0:]
            self.assertEqual([c.split()[-1] for c in calls if c.startswith("commit ")], [b["l2"], b["prebuilt"], b["final"]])
            self.assertEqual(len([c for c in calls if c.startswith("run ") and "/scripts/layer.sh" in c]), 1)
            self.assertIn(f"tag {b['final']} {final}", calls)                                    # the name of the result follows
            self.assertIn("stage images in the store that this build does not use", r.stdout)
            self.assertIn(a["l2"], [l for l in r.stdout.splitlines() if "does not use" in l][0])
            self.assertFalse([c for c in calls if c.startswith("rmi ")])                         # nothing is removed
            r = self.build(T, "-o", f"{T}/out2.tar.zst")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(rd(f"{T}/out2.tar.zst.buildkey").strip(), b["final"].split("-")[-2])

    def test_space_needed(self):
        """(review S2) While podman commits a layer it holds it four times. A stage needs, beyond what is free now, what this
        run made before it + 4 x its size; the largest of these + 8 GB must be free on the device of the podman store and of
        podman's temporary directory. An existing stage image counts nothing. Not enough: exit code 3, nothing imported."""
        with tempfile.TemporaryDirectory() as T:
            lists, cond = self.inputs(T, gb=(3.0, 5.0))
            space = lambda r: [l for l in r.stdout.splitlines() if l.startswith("# space: ")]
            r = self.dry(T); s = space(r)
            # (review-flip F14: in the order of the stages) base 2 x 2.0; l1 2.0 + 4 x 3; l2 5.0 + 4 x 5; prebuilt 10.0 + 4 x 0.5;
            # final 10.5 + 4 x (a few bytes)
            self.assertEqual([l.split(":")[1].strip() for l in s if " GB; while it is made, " in l], ["base", "l1", "l2", "prebuilt", "final"], s)
            self.assertIn("# space: base: 2.0 GB; while it is made, 4.0 GB more than now in the store", s)
            self.assertIn("# space: l1: 3.0 GB; while it is made, 14.0 GB more than now in the store", s)
            self.assertIn("# space: l2: 5.0 GB; while it is made, 25.0 GB more than now in the store", s)
            self.assertIn("# space: prebuilt: 0.5 GB; while it is made, 12.0 GB more than now in the store", s)
            self.assertIn("# space: final: 0.0 GB; while it is made, 10.5 GB more than now in the store", s)
            self.assertEqual(len([l for l in s if l.startswith("# space: NEEDED 33.0 GB = peak 25.0 GB at l2 ")]), 1, s)
            self.assertIn(f"the podman store {T}/store and podman's temporary directory {T}/store are on one device", s[-2])
            # the archive on the same device: all that was made + half of it = 10.5 + 5.25, below the peak of l2
            r = self.dry(T, "-o", f"{T}/out.tar.zst"); s = space(r)
            self.assertTrue([l for l in s if l.startswith("# space: save: the archive, about 5.3 GB, on the device of the store: 15.8 GB more")], s)
            self.assertTrue([l for l in s if l.startswith("# space: NEEDED 33.0 GB = peak 25.0 GB at l2 ")], s)
            # base and the first layer exist: the second layer needs 4 x 5
            n = self.names(r); wr(f"{T}/images", "".join(n[k] + "\n" for k in ("base", "l1")))
            s = space(self.dry(T))
            self.assertIn("# space: l1: its image exists, nothing more needed", s)
            self.assertTrue([l for l in s if l.startswith("# space: NEEDED 28.0 GB = peak 20.0 GB at l2 ")], s)
            # every layer exists (a change of the repository): prebuilt 4 x 0.5, final 0.5 + 4 x (a few bytes)
            wr(f"{T}/images", "".join(n[k] + "\n" for k in ("base", "l1", "l2")))
            s = space(self.dry(T))
            self.assertTrue([l for l in s if l.startswith("# space: NEEDED 10.0 GB = peak 2.0 GB at prebuilt ")], s)
            wr(f"{T}/images", "")
            # the temporary directory on another device: two of the four copies are there
            if os.path.isdir("/dev/shm") and os.stat("/dev/shm").st_dev != os.stat(T).st_dev:
                s = space(self.dry(T, env={"SHIM_TMPD": "/dev/shm"}))
                self.assertIn("# space: l2: 5.0 GB; while it is made, 15.0 GB more than now in the store and 10.0 GB in the temporary directory", s)
                self.assertTrue([l for l in s if l.startswith(f"# space: NEEDED 23.0 GB in the podman store {T}/store (peak 15.0 GB at l2") and
                                 "and 18.0 GB in podman's temporary directory /dev/shm" in l], s)
            # a layer for which the disk is too small: the dry run says so, a real run stops before the import
            lists, cond = None, None
        with tempfile.TemporaryDirectory() as T:
            self.inputs(T, gb=(3.0, 999999.0))
            r = self.dry(T)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("# NOT ENOUGH SPACE: 4000009.0 GB needed", r.stdout)                # 5.0 + 4 x 999999 + 8
            self.assertIn("(dry run: a real run would stop here)", r.stdout)
            r = self.build(T, space=False)
            self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
            self.assertFalse([c for c in self.podman_calls(T) if c.split()[0] in ("import", "run", "commit")])
            # no size for a layer in summary.txt: no check is possible, a real run of the layers stops
            wr(f"{T}/lists/summary.txt", "TOTAL_BYTES 8\n")
            r = self.build(T, space=False)
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            self.assertIn("summary.txt has no size for the layer(s) l1 l2", r.stderr)

    def test_space_check_needs_real_sizes(self):
        """mklist.py counts a directory of unknown size as 0 (the first lists: 509 directories, 65.8 GB). Lists with such
        directories: the dry run names the layers, a real run of the layers stops with exit code 2 before anything is
        imported. An upper bound in a row is named and stops nothing."""
        with tempfile.TemporaryDirectory() as T:
            lists, cond = self.inputs(T)
            self.assertFalse([l for l in self.dry(T).stdout.splitlines() if "unknown size" in l or "upper bound" in l])
            summary = rd(f"{lists}/summary.txt")
            wr(f"{lists}/summary.txt", summary.replace("5.00                    0      0.00        0", "5.00                   94      0.00       94"))
            r = self.dry(T)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("# space: the lists count directories of unknown size as 0 (layer:directories): l2:94.", r.stdout)
            r = self.build(T, space=False)
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            self.assertIn("has directories of unknown size (layer:directories: l2:94)", r.stderr)
            self.assertFalse([c for c in self.podman_calls(T) if c.split()[0] in ("import", "run", "commit")])
            wr(f"{lists}/summary.txt", summary.replace("   (a remark of mklist.py)", "   (includes 12.77 GB upper bound: catalog covers all platforms)"))
            r = self.dry(T)
            self.assertIn("# space: the size of these layers includes an upper bound (a catalog of several platforms), so the need below is too high by the difference: l2", r.stdout)
            self.assertNotIn("unknown size", r.stdout)

    def test_inputs_on_a_disk_of_this_node(self):
        """(review N5) build.sh measured the conditions set with du at every call, also on EOS. The set, the lists and the work
        directory are bound into the containers of the build: a real run wants them on a local disk (exit code 2), and nothing
        of a set on EOS is read or measured (the path given here does not exist: any access would show as a changed key)."""
        with tempfile.TemporaryDirectory() as T:
            self.inputs(T)
            r = self.dry(T, cond="/eos/no-such-instance/cond")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("-c /eos/no-such-instance/cond is not on a disk of this node; a real run of the stage(s) final would stop", r.stdout)
            self.assertIn("# space: the conditions set is not on a disk of this node and is not measured: 2.5 GB taken for it", r.stdout)
            self.assertNotIn("is not a verified conditions set", r.stdout)
            n0 = len(self.podman_calls(T))
            r = self.build(T, "final", cond="/eos/no-such-instance/cond")
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            self.assertIn("-c /eos/no-such-instance/cond is not on a disk of this node", r.stderr)
            r = self.build(T, "base", "layers", "-w", "/afs/no-such-cell/w")
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            self.assertIn("-w /afs/no-such-cell/w is not on a disk of this node", r.stderr)
            self.assertEqual(self.podman_calls(T)[n0:], [])                                    # both stopped before any call of podman
            r = self.build(T, "base", cond="/eos/no-such-instance/cond")                  # the base stage binds none of them
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_a_failed_commit_does_not_copy_the_layer_again(self):
        """(review S8) The commit of a layer fails (disk full, a kill) after the script in the container has copied everything:
        the next run commits that container and does not run the layer script again. A container whose script failed is
        removed and the layer starts from zero; one that still runs stops the build."""
        with tempfile.TemporaryDirectory() as T:
            lists, cond = self.inputs(T)
            layer_runs = lambda calls, l: [c for c in calls if c.startswith("run ") and c.endswith(f"/scripts/layer.sh {l}")]
            wr(f"{T}/images.fail", "commit\n")
            r = self.build(T, "base", "layers")
            self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
            n = self.names(self.dry(T))
            self.assertEqual(rd(f"{T}/images").split(), [n["base"]])                          # no image of the layer
            self.assertEqual(len(layer_runs(self.podman_calls(T), "l1")), 1)
            n0 = len(self.podman_calls(T))
            r = self.build(T, "base", "layers")                                             # the same command again
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            calls = self.podman_calls(T)[n0:]
            self.assertEqual(layer_runs(calls, "l1"), [], "the layer was copied a second time")
            self.assertIn("not run again, commit only", r.stdout)
            self.assertEqual(len(layer_runs(calls, "l2")), 1)
            self.assertEqual([c.split()[-1] for c in calls if c.startswith("commit ")], [n["l1"], n["l2"]])
            self.assertEqual(rd(f"{T}/images.c"), "")                                         # no container is left
            # the script of a layer fails: its container is not committed by the next run, the layer runs again
            wr(f"{lists}/l2.list", "/cvmfs/b.test/g\n/cvmfs/b.test/one-more\n"); wr(f"{T}/images.fail", "run\n")
            r = self.build(T, "base", "layers")
            self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn(" exited 1\n", rd(f"{T}/images.c"))
            n0 = len(self.podman_calls(T))
            r = self.build(T, "base", "layers")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(len(layer_runs(self.podman_calls(T)[n0:], "l2")), 1)
            self.assertNotIn("commit only", r.stdout)
            # a container of this stage that still runs
            wr(f"{lists}/l2.list", "/cvmfs/b.test/g\n/cvmfs/b.test/two-more\n")
            c = [w for l in self.dry(T).stdout.splitlines() if l.startswith("+ ") and " run --name " in l and l.endswith("layer.sh l2") for w in [l.split(" --name ")[1].split()[0]]][0]
            wr(f"{T}/images.c", f"{c} running 0\n"); n0 = len(self.podman_calls(T))
            r = self.build(T, "base", "layers")
            self.assertEqual(r.returncode, 5, r.stdout + r.stderr)
            self.assertIn(f"container {c} is running", r.stdout)
            self.assertFalse([x for x in self.podman_calls(T)[n0:] if x.split()[0] in ("rm", "commit") or x.startswith("run --name")])


ENTRYPOINT = os.environ.get("OCX_TEST_ENTRYPOINT", os.path.join(REPO, "containers", "run3", "entrypoint.sh"))


class EntryPoint(unittest.TestCase):
    """containers/run3/entrypoint.sh (review S10) with a repository tarball that holds stand-ins: a config/versions.env that
    ends the preflight at once, and a condor/job.sh that prints its arguments and "delivers" one file. No chain runs."""

    def run_ep(self, T, *args, env=None, final=None, scratch=None):
        if not os.path.exists(f"{T}/repo.tar.gz"):
            for p, text in (("config/versions.env", 'echo "pins of a stand-in"; echo "image /nowhere"; exit 0\n'), ("PROVENANCE", "commit: stand-in\n"),
                            ("condor/job.sh", 'echo "JOB $*"; echo "JOBTMP ${TMPDIR}"; echo "JOBMARK ${MULTIDET_PILEUP_POOL_CHECKED-}"; mkdir -p "$4" && echo x > "$4/result"\n')):
                os.makedirs(os.path.dirname(f"{T}/repo/{p}"), exist_ok=True); wr(f"{T}/repo/{p}", text)
            subprocess.run(["tar", "czf", f"{T}/repo.tar.gz", "-C", f"{T}/repo", "."], check=True)
            os.makedirs(f"{T}/scratch"); os.makedirs(f"{T}/out")
        e = {k: v for k, v in os.environ.items() if k not in ("KEEP", "HEPMC", "SEED", "SEED0", "PROCESS", "NEVENTS", "FINAL_BASE", "MULTIDET_SITE", "TASK_INDEX")}
        e.update(REPO_TARBALL=f"{T}/repo.tar.gz", MULTIDET_NATIVE="1", SCRATCH_BASE=scratch or f"{T}/scratch", MULTIDET_CPUS="1")
        e.update(env or {})
        lead = ["ttbar", "7", "5", final or f"{T}/out/seed7"] if args != ("ARRAY",) else []
        r = subprocess.run(["bash", ENTRYPOINT, *lead, *(a for a in args if a != "ARRAY")], capture_output=True, text=True, env=e, cwd=T)   # cwd: the stand-in job writes a relative final directory there
        job = [l[4:] for l in r.stdout.splitlines() if l.startswith("JOB ")]
        return r, (job[0] if job else None)

    def test_keep_and_hepmc_with_and_without_their_names(self):
        with tempfile.TemporaryDirectory() as T:
            F = f"ttbar 7 5 {T}/out/seed7 "
            for args, want in (((), "min 0"), (("aod",), "aod 0"), (("std", "1"), "std 1"), (("all", "0"), "all 0"), (("1",), "1 0"), (("0", "1"), "0 1"),   # as before
                               (("keep=std", "hepmc=1"), "std 1"), (("hepmc=1", "keep=std"), "std 1"), (("std", "hepmc=1"), "std 1"),
                               (("keep=aod", "1"), "aod 1"), (("keep=aod",), "aod 0"), (("hepmc=1",), "min 1"), (("keep=min", "hepmc=0"), "min 0"), (("", "1"), "min 1")):
                r, job = self.run_ep(T, *args)
                self.assertEqual((r.returncode, job), (0, F + want), (args, r.stdout, r.stderr))
            r, job = self.run_ep(T, env={"KEEP": "aod", "HEPMC": "1"})                       # the environment, when no argument says it
            self.assertEqual(job, F + "aod 1")
            r, job = self.run_ep(T, "std", env={"KEEP": "aod", "HEPMC": "1"})
            self.assertEqual(job, F + "std 1")
            r, job = self.run_ep(T, "ARRAY", env={"PROCESS": "ttbar", "SEED": "7", "FINAL_BASE": f"{T}/out", "NEVENTS": "5", "KEEP": "std", "HEPMC": "1"})
            self.assertEqual((r.returncode, job), (0, F + "std 1"), r.stdout + r.stderr)
            self.assertEqual(os.listdir(f"{T}/scratch"), [])                                 # each task directory was removed
            self.assertEqual(rd(f"{T}/out/seed7/result"), "x\n")

    def test_anything_else_is_refused_at_the_start(self):
        with tempfile.TemporaryDirectory() as T:
            for args, msg in ((("keep=bogus",), "keep must be min, aod, std or all, not 'bogus'"), (("bogus",), "keep must be"), (("std", "2"), "hepmc must be 0 or 1, not '2'"),
                              (("std", "hepmc=yes"), "hepmc must be 0 or 1, not 'yes'"), (("std", "1", "more"), "too many arguments"), (("keep=std", "keep=aod"), "keep is given twice"),
                              (("hepmc=1", "hepmc=0"), "hepmc is given twice"), (("hepmc=1", "std"), "stands for hepmc, which is given already"),
                              (("pileup=200",), "argument 5 not understood: pileup=200"), (("keep=",), "keep= has no value"), (("std", "keep=all"), "keep is given twice")):
                r, job = self.run_ep(T, *args)
                self.assertEqual((r.returncode, job), (2, None), (args, r.stdout, r.stderr))
                self.assertIn(msg, r.stdout, args)
                self.assertIn("usage: multidet-run3 <process> <seed> <nevents> <final dir> [keep=min|aod|std|all] [hepmc=0|1]", r.stdout)
            r, job = self.run_ep(T, "ARRAY", env={"PROCESS": "ttbar", "SEED": "7", "FINAL_BASE": f"{T}/out", "HEPMC": "true"})
            self.assertEqual((r.returncode, job), (2, None), r.stdout + r.stderr)
            self.assertEqual(os.listdir(f"{T}/scratch"), []); self.assertEqual(os.listdir(f"{T}/out"), [])   # nothing was made

    @unittest.skipIf(os.geteuid() == 0, "root writes everywhere")
    def test_the_final_directory_and_the_scratch_directory_are_tried_at_the_start(self):
        with tempfile.TemporaryDirectory() as T:
            r, job = self.run_ep(T, final=f"{T}/out/a/b/seed7")                             # parents are made
            self.assertEqual((r.returncode, job), (0, f"ttbar 7 5 {T}/out/a/b/seed7 min 0"), r.stdout + r.stderr)
            os.makedirs(f"{T}/ro"); os.chmod(f"{T}/ro", 0o555)
            try:
                for final in (f"{T}/ro/seed7", f"{T}/ro/x/seed7", f"{T}/ro"):                # cannot be made; cannot be written
                    r, job = self.run_ep(T, final=final)
                    self.assertEqual((r.returncode, job), (2, None), (final, r.stdout, r.stderr))
                    self.assertIn(f"the final directory {final} cannot be created or written", r.stdout)
                    self.assertIn("--security-opt label=disable", r.stdout)
                self.assertEqual(os.listdir(f"{T}/ro"), [])
                r, job = self.run_ep(T, final="out/seed7")                                  # relative: it would lie in the scratch directory
                self.assertEqual((r.returncode, job), (2, None), r.stdout + r.stderr)
                self.assertIn("must be an absolute path or an xrootd URL", r.stdout)
                # a final directory that is there is left as it is; one that had to be made is not left behind by a refused start
                r, job = self.run_ep(T, "keep=std", final=f"{T}/out/new/seed8", scratch=f"{T}/ro")
                self.assertEqual((r.returncode, job), (2, None), r.stdout + r.stderr)
                self.assertIn(f"the scratch directory {T}/ro cannot be written", r.stdout)   # before: /tmp was taken without a word
                self.assertFalse(os.path.exists(f"{T}/out/new/seed8"))
                r, job = self.run_ep(T, scratch=f"{T}/no-such-directory")
                self.assertEqual((r.returncode, job), (2, None), r.stdout + r.stderr)
            finally:
                os.chmod(f"{T}/ro", 0o755)
            r, job = self.run_ep(T, final="root://eos.example//eos/x/seed7")              # xrootd: not tried here (the stand-in job makes a directory of that name)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_pileup_settings_are_tried_at_the_start(self):
        """with the repository's own scripts/common.sh in the tarball: the switch and the pool (check_pileup) before the job"""
        with tempfile.TemporaryDirectory() as T:
            os.makedirs(f"{T}/repo/scripts"); shutil.copy(os.path.join(REPO, "scripts", "common.sh"), f"{T}/repo/scripts/common.sh")
            self.run_ep(T)                                                                  # makes the stand-in tarball, with common.sh
            for env, msg in (({"MULTIDET_PILEUP": "2"}, "[multidet-run3] MULTIDET_PILEUP='2': 0 (no pileup) or 1 (pileup)"),
                             ({"MULTIDET_PILEUP": "1"}, "[multidet-run3] MULTIDET_PILEUP=1 needs MULTIDET_PILEUP_POOL="),
                             ({"MULTIDET_PILEUP": "1", "MULTIDET_PILEUP_POOL": f"{T}/out"}, "no atlas pool file in MULTIDET_PILEUP_POOL")):
                r, job = self.run_ep(T, env=env)
                self.assertEqual((r.returncode, job), (2, None), (env, r.stdout, r.stderr)); self.assertIn(msg, r.stdout)
                self.assertEqual(os.listdir(f"{T}/scratch"), [])
            for j in ("seed100001", "seed100002"):
                for f in ("atlas/HITS.pool.root", "cms/step1_gensim.root"): os.makedirs(os.path.dirname(f"{T}/pool/{j}/{f}"), exist_ok=True); wr(f"{T}/pool/{j}/{f}", "x")
            # (review-flip F2) a pool limit set and a pool without a manifest: refused at the start, the message names the tool
            r, job = self.run_ep(T, env={"MULTIDET_PILEUP": "1", "MULTIDET_PILEUP_POOL": f"{T}/pool", "CMS_PILEUP_MAX_FILE_EVENTS": "5"})
            self.assertEqual((r.returncode, job), (2, None), r.stdout + r.stderr); self.assertIn(f"A manifest for this pool: pileup/pool_manifest.sh {T}/pool", r.stdout)
            off = {"MULTIDET_PILEUP_MIN_POOL": "0", "CMS_PILEUP_MIN_POOL": "0", "CMS_PILEUP_MAX_FILE_EVENTS": "0"}   # no limit: no manifest needed
            with open(os.path.join(REPO, "scripts", "common.sh")) as f:                  # the switch's one default: the test holds with either
                default = re.search(r'^export MULTIDET_PILEUP="\$\{MULTIDET_PILEUP:-([01])\}"$', f.read(), re.M).group(1)
            if default == "1":                                                              # nothing set = pileup: no pool, refused at the start
                r, job = self.run_ep(T)
                self.assertEqual((r.returncode, job), (2, None), r.stdout + r.stderr); self.assertIn("MULTIDET_PILEUP=1 needs MULTIDET_PILEUP_POOL=", r.stdout)
            for env in ({} if default == "0" else {"MULTIDET_PILEUP_POOL": f"{T}/pool", **off}, {"MULTIDET_PILEUP": "0"}, {"MULTIDET_PILEUP": "1", "MULTIDET_PILEUP_POOL": f"{T}/pool", **off}):
                r, job = self.run_ep(T, env=env)
                self.assertEqual((r.returncode, job), (0, f"ttbar 7 5 {T}/out/seed7 min 0"), (env, r.stdout, r.stderr))
            r, job = self.run_ep(T, env={"MULTIDET_PILEUP": "1", "MULTIDET_PILEUP_POOL": f"{T}/pool", "JOB_STEPS": "gen", "MULTIDET_SITE": ""})
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            # the pool limits of a pileup job (defaults in scripts/common.sh), read from the pool's manifest: the test pool is
            # refused at the start; the three escapes (-e NAME=0) let it run
            with open(f"{T}/pool/pool_manifest.txt", "w") as f:
                for j in ("seed100001", "seed100002"):
                    for d, rel in (("atlas", "atlas/HITS.pool.root"), ("cms", "cms/step1_gensim.root")): f.write(f"{d} 250 1 {j}/{rel}\n")
            on = {"MULTIDET_PILEUP": "1", "MULTIDET_PILEUP_POOL": f"{T}/pool"}
            r, job = self.run_ep(T, env=on)
            self.assertEqual((r.returncode, job), (2, None), r.stdout + r.stderr); self.assertIn("fewer than MULTIDET_PILEUP_MIN_POOL=4000", r.stdout)
            r, job = self.run_ep(T, env=dict(on, MULTIDET_PILEUP_MIN_POOL="0", CMS_PILEUP_MIN_POOL="0", CMS_PILEUP_MAX_FILE_EVENTS="0"))
            self.assertEqual((r.returncode, job), (0, f"ttbar 7 5 {T}/out/seed7 min 0"), r.stdout + r.stderr)
            # (review-flip F10) the job gets the marker of the passed check (it does not read the pool's files again); one that
            # came in with the environment is dropped
            mark = lambda r: [l[8:] for l in r.stdout.splitlines() if l.startswith("JOBMARK ")]
            r, job = self.run_ep(T, env=dict(on, MULTIDET_PILEUP_MIN_POOL="500", CMS_PILEUP_MIN_POOL="0", CMS_PILEUP_MAX_FILE_EVENTS="0", MULTIDET_PILEUP_POOL_CHECKED="stale"))
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr); self.assertNotIn("MULTIDET_PILEUP_POOL_CHECKED", r.stdout)
            self.assertEqual(len(mark(r)), 1); self.assertTrue(mark(r)[0].startswith(f"{T}/pool|") and mark(r)[0].endswith("|500/0/0|atlas cms"), mark(r))
            for env in ({"MULTIDET_PILEUP": "0"}, dict(on, JOB_STEPS="gen", MULTIDET_SITE="")):                   # nothing checked: no marker
                r, job = self.run_ep(T, env=dict(env, MULTIDET_PILEUP_POOL_CHECKED="stale"))
                self.assertEqual((r.returncode, mark(r)), (0, [""]), (env, r.stdout + r.stderr))


if __name__ == "__main__":
    unittest.main(verbosity=2)
