#!/usr/bin/env python3
"""mklist.py (stage S3): strace outputs -> the lists the image build (build.sh) consumes.

  mklist.py [-o OUTDIR] [-x PREFIX]... [--max-gb 45] [--max-dirs 300] [--cache FILE] TRACE...
  mklist.py --explain /cvmfs/... [...]      print the symlink chain of each path and stop (no lists)

TRACE is an strace output as containers/run3/selfcontained/trace.sh makes it (`strace -f -y -e trace=%file,connect,clone,...`;
the older form without -y and clone is read too, see "Old traces"), plain, .gz or .zst; or a plain list of paths, one per line
(the .pi/step1_probes/*_traced_paths_1event.txt.gz lists).

Kept from a trace: every path under /cvmfs/ that a call showed to exist, and that exists now:
  - the path argument of a file call that succeeded (open, stat, access, readlink, exec, chdir, statfs, getxattr, ...);
  - the same of a call that failed with anything but ENOENT (readlink on a file that is not a link says EINVAL: it exists;
    ENOTDIR: the nearest existing ancestor is taken);
  - the path strace prints for the descriptor an open returned (`= 3</cvmfs/...>`, with -y): the physical file;
  - the target of a symbolic link that the job created or read OUTSIDE /cvmfs and that points into /cvmfs, and every path
    the job reached through such a link.
Relative paths are resolved, not dropped: against the descriptor's path (`newfstatat(5</cvmfs/dir>, "name")`, with -y), against
the working directory strace prints (`AT_FDCWD</cwd>`), or against the working directory followed per process (chdir, fchdir,
getcwd, inherited at clone/fork; threads share it). Calls split by strace into `<unfinished ...>` / `<... resumed>` are joined
per pid before anything else. What cannot be resolved is counted in summary.txt and listed in unresolved.txt, never silent.
For each kept path every component is resolved physically (`//`, `/./`, `..` normalised; each symlink on the way is emitted,
its target followed until a real file or directory, which is emitted too). Directories are emitted without their content
(tar --no-recursion). The architecture is read from the paths (arch.txt).
Paths that got ENOENT are never copied; they are written to enoent.txt.gz (as the job named them) for check.sh -N.
Rule listed-by-job (on unless --no-listed-dirs): a directory that the job opened as a directory (O_DIRECTORY without O_PATH)
and that no whole directory covers gets its direct children BY NAME: files as files, symbolic links as links (not followed),
sub-directories as empty entries. A listing with fewer names is the one difference no failed call shows; python's import
system, cling's library search, globs and find all work from listings.

Output in OUTDIR (default /tmp/$USER/ocx-lists/out), all paths absolute /cvmfs/...:
  <layer>.list         files, symlinks and directories of one layer (build: tar --no-recursion -T)
  layers.txt           layer names in build order
  dirs_whole.txt       TSV layer, dir, rule, regular, symlinks, dirs, bytes, how   (build: recursive tar of each dir)
  dirs_siblings.txt    TSV layer, dir, rule, ...                                   (build: the direct children of each dir)
  dirs_traced_only.txt TSV per siblings directory above --sibling-gb: what is directly inside it and what of that the jobs
                       touched (report only: such a directory is NOT a row of dirs_siblings.txt; its traced files are
                       list entries)
  dirs_listed.txt      TSV per directory of rule listed-by-job: entries it has, entries added, bytes added (report only)
  listed_added.txt     TSV kind, path: the list entries that exist only by rule listed-by-job (report only)
  excludes.txt         the prefixes left out (build: tar --exclude, check.sh -X); `# reason` lines are comments
  excluded_files.txt   TSV prefix, bytes, path: every real file an exclusion removed (nothing else is removed)
  enoent.txt.gz        paths under /cvmfs that were looked up and do not exist (check.sh -N: expected ENOENT in the image)
  per_trace.txt        TSV: what each input added to the union, in the order given
  unresolved.txt       relative paths without a known directory, by program (empty with traces of the current trace.sh)
  outside.txt          successful absolute paths outside /cvmfs, counted by top directories
  summary.txt arch.txt skipped.txt
What this script reads on CVMFS: explicit traced paths (lstat/readlink, cached with --cache); ONCE each directory that the
traced job itself opened as a directory (rule listed-by-job; one lstat per file added, no descent); for the whole/sibling
directories `attr -q -g catalog_counters <dir>` (one lookup per directory; "unknown" when the directory has no catalog of its
own and --sizes does not give it); ONCE each directory of a siblings rule, with one lstat per file directly inside it (its
size, for the limit --sibling-gb; not with --sibling-gb 0); and the directories of the rules that are MEASURED (measure=True in RULES: the Geant4 data sets a job opened and Pythia's
directory of parton-density files, a few small trees; or --measure RULE, which needs the user's consent for that rule): those
are read whole, nothing outside them. Every
other recursive read happens only in build.sh, after the user has confirmed.
--offline answers every lookup from --cache alone (tests, or a host without /cvmfs).
Old traces (strace without -y): a path relative to a descriptor cannot be resolved (find, rm -r, tar use dups of descriptors,
which a file trace does not show); such calls are counted and unresolved.txt names the programs and the /cvmfs directories
they opened. Take a new trace with trace.sh when that list is not empty.
Exit codes: 0 ok, 2 bad input, 3 over a cap (nothing written).
"""
import argparse, collections, gzip, hashlib, itertools, json, os, pickle, re, stat, subprocess, sys

# ---------------------------------------------------------------------------------------------------------------------
# EDIT HERE. Whole-directory rules, tried in this order on the REAL path of each traced REGULAR FILE; first match wins.
# (A directory or a link alone never triggers a rule: scram stats the directory of every CMSSW release it knows, 61 of them.)
#   whole      : the directory (regex group 1) is copied whole (named = a release the user confirms by name: not counted in
#                --max-dirs, but at most --max-named of them)
#   whole-small: whole if the directory has a catalog of its own and it is smaller than --small-gb; else traced files only
#                (names in traced_only are never whole: too big to be worth it)
#   siblings   : the direct children (files, symlinks) of the directory that holds the traced file (regex group 1 = that
#                directory is dirname(path); the regex must match for the rule to apply). The directory is read once and
#                each file directly inside gets one lstat: that sum is its size. A directory with MORE than --sibling-gb
#                (default 1 GB) directly inside is not taken this way: only its traced files are listed, and summary.txt
#                and dirs_traced_only.txt say what is left out (one calibration directory holds 58 GB of maps, of which
#                every traced job reads the same 13 files). --sibling-gb 0: no limit, nothing read, sizes "unknown".
#   pydir      : the top-level python package directory that holds the traced file (regex group 1)
# bound=True : if the directory has no catalog of its own, use the size of the catalog above it as an upper bound (releases
#              whose platform directories share one catalog); otherwise "unknown" and 0 in the caps.
# --sizes FILE: sizes measured elsewhere (for example from the rows of the CernVM-FS catalog that holds the directory) for
#              directories without a catalog of their own; used before the upper bound and before "unknown". Each row names
#              its source; dirs_whole.txt and dirs_siblings.txt carry it in their last column.
# measure=True (or --measure RULE): if the directory has no catalog of its own, its size is MEASURED: the directory is read
#              (and for a whole rule every directory below it, never anything outside it) and each file gets one lstat.
#              Only for rules whose directories are small, known trees; all other sizes stay "unknown".
RULES = [
    dict(name="athena-installarea", mode="whole", named=True, bound=True,
         pat=r"^(/cvmfs/atlas\.cern\.ch/repo/sw/software/[^/]+/Athena/[^/]+/InstallArea/[^/]+)/"),
    dict(name="athenaexternals-installarea", mode="whole", named=True, bound=True,
         pat=r"^(/cvmfs/atlas\.cern\.ch/repo/sw/software/[^/]+/AthenaExternals/[^/]+/InstallArea/[^/]+)/"),
    dict(name="cmssw-release", mode="whole", named=True, bound=True,
         pat=r"^(/cvmfs/cms\.cern\.ch/[^/]+/cms/cmssw/CMSSW_[^/]+)/"),
    dict(name="cms-package-small", mode="whole-small", named=True, traced_only=("rocm", "cudnn", "cuda", "llvm"),
         pat=r"^(/cvmfs/cms\.cern\.ch/[a-z0-9]+_[a-z0-9_]+_gcc\d+/(?:external|lcg|cms)/([^/]+)/[^/]+)/"),
    # Geant4 opens the files of a data set when an event first needs them (one file per isotope in PhotonEvaporation: 200 ttbar
    # events opened 2,524 of 3,110), so a data set of which ONE file was opened is taken whole. Data sets no job opened stay out.
    dict(name="geant4-data", mode="whole", measure=True,
         pat=r"^(/cvmfs/atlas\.cern\.ch/repo/sw/software/[^/]+/Geant4/share/[^/]+/data/[^/]+)/"),
    # Pythia opens a parton-density file when the process asks for that set (minimum bias: also the pomeron set; the other
    # eleven processes: one file), so the directory of those files is taken whole.
    dict(name="pythia8-pdfdata", mode="whole", measure=True,
         pat=r"^(/cvmfs/sft\.cern\.ch/lcg/releases/MCGenerators/pythia8/[^/]+/[^/]+/share/Pythia8/pdfdata)/"),
    dict(name="atlas-groupdata-releasedata", mode="siblings",
         pat=r"^/cvmfs/atlas\.cern\.ch/repo/sw/database/(?:GroupData|ReleaseData)/.+/[^/]+$"),
    dict(name="cms-data", mode="siblings",
         pat=r"^/cvmfs/cms\.cern\.ch/share/cms/data-[^/]+/.+/[^/]+$"),
    dict(name="python-package", mode="pydir", skip=("site-packages", "torch", "tensorflow", "nvidia", "jaxlib", "onnxruntime"),
         pat=r"^(.*/(?:site-packages|lib(?:64)?/python3\.\d+)/[^/]+)/"),
]
# Layers, in build order (and claim order). First regex that matches the TRACED path (before link resolution) wins; every
# path emitted for it (links, targets) goes to that layer. Each layer should stay near 8 GB (summary warns above --layer-gb).
LAYERS = [
    ("generator",       None),   # special: every chain whose TRACED path matches GENERATOR_ORIGIN, whatever the paths it reaches
    ("atlas-1-athena",  r"^/cvmfs/atlas\.cern\.ch/repo/sw/software/[^/]+/(?:Athena|AthenaExternals)/"),
    ("atlas-2-lcg",     r"^/cvmfs/(?:atlas\.cern\.ch/repo/sw/software/[^/]+/sw/lcg|sft\.cern\.ch/lcg|projects\.cern\.ch/lcg)/releases/(?!cuda/|cudnn/)"),
    ("atlas-3-data",    r"^/cvmfs/(?:atlas\.cern\.ch|atlas-condb\.cern\.ch|atlas-nightlies\.cern\.ch|sft\.cern\.ch|projects\.cern\.ch)/"),
    ("cms-1-release",   r"^/cvmfs/cms\.cern\.ch/[^/]+/cms/cmssw/"),
    ("cms-2-external",  r"^/cvmfs/cms\.cern\.ch/"),
    ("other",           r"^/cvmfs/"),
]
# After the first part, every other layer takes each path by its OWN path (so cuda is one layer however it is reached; the
# NVIDIA CUDA/cuDNN files are in atlas-3-data and the CMS ones in cms-2-external).
GENERATOR_ORIGIN = r"^/cvmfs/sft\.cern\.ch/lcg/views/"
# Left out always (--no-default-excludes keeps them). A prefix is a whole path component: /a/cuda does not take /a/cuda-x.
DEFAULT_EXCLUDES = [
    ("/cvmfs/atlas.cern.ch/repo/containers", "container image entered by the traced run itself; the image's base is that root filesystem"),
    ("/cvmfs/unpacked.cern.ch", "container images of the thin path; the job only reads a lastUpdate stamp there"),
    ("/cvmfs/cms-ib.cern.ch", "CMS integration builds, replaced weekly: not part of the pinned release"),
    ("/cvmfs/atlas-nightlies.cern.ch", "ATLAS nightly builds, replaced daily: not part of the pinned release"),
    ("/cvmfs/sft-nightlies.cern.ch", "LCG nightly builds, replaced daily: not part of the pinned release"),
]
# ---------------------------------------------------------------------------------------------------------------------

PARSER_VERSION = 5            # part of the key of the per-trace parse cache
AT_NAMES = {"openat", "openat2", "newfstatat", "fstatat64", "statx", "faccessat", "faccessat2", "readlinkat", "execveat",
            "name_to_handle_at", "unlinkat", "mkdirat", "mknodat", "fchmodat", "fchmodat2", "fchownat", "utimensat", "futimesat",
            "linkat", "renameat", "renameat2"}
PLAIN_NAMES = {"open", "creat", "execve", "stat", "lstat", "stat64", "lstat64", "access", "readlink", "chdir", "statfs", "statfs64",
               "getxattr", "lgetxattr", "listxattr", "llistxattr", "setxattr", "lsetxattr", "removexattr", "lremovexattr",
               "mkdir", "rmdir", "unlink", "rename", "link", "chmod", "chown", "lchown", "utime", "utimes", "truncate", "mknod",
               "chroot", "uselib", "acct", "swapon", "inotify_add_watch", "mount", "umount2", "pivot_root"}
OPEN_NAMES = {"open", "openat", "openat2", "creat"}
CLONE_NAMES = {"clone", "clone3", "fork", "vfork"}
OTHER_NAMES = {"getcwd", "fchdir", "symlink", "symlinkat"}
INTEREST = AT_NAMES | PLAIN_NAMES | CLONE_NAMES | OTHER_NAMES
RET = re.compile(r'\)\s+=\s+(-?\d+|\?)(?:<(.*)>)?(?:\s+(E[A-Z0-9]+)\s+\(.*\))?\s*$')
RESUMED = re.compile(r'^<\.\.\. (\w+) resumed>\s?(.*)$')
PIDBR = re.compile(r'^\[pid\s+(\d+)\]\s+(.*)$')
DIRFD = re.compile(r'^(AT_FDCWD|-?\d+)(?:<(.*)>)?,\s*$')
FDARG = re.compile(r'^(\d+)(?:<(.*)>)?\s*$')
ESC = re.compile(rb'\\(x[0-9a-fA-F]{2}|[0-7]{1,3}|.)')
SIMPLE = {b"n": b"\n", b"t": b"\t", b"r": b"\r", b'"': b'"', b"\\": b"\\", b"a": b"\a", b"b": b"\b", b"f": b"\f", b"v": b"\v"}
UNF = "<unfinished ...>"


def unescape(s):
    """strace string body -> text; octal and hex escapes are BYTES of a UTF-8 name."""
    if "\\" not in s:
        return s
    def rep(m):
        g = m.group(1)
        if g[:1] == b"x": return bytes([int(g[1:], 16)])
        if g[:1].isdigit(): return bytes([int(g, 8) & 255])
        return SIMPLE.get(g, g)
    return ESC.sub(rep, s.encode("utf-8", "surrogateescape")).decode("utf-8", "surrogateescape")


def next_string(args, start=0):
    """(begin, end, text, cut) of the first quoted string at or after start; (-1, -1, None, False) if none. cut: strace's `"..."`."""
    i = args.find('"', start)
    if i < 0: return -1, -1, None, False
    j, n = i + 1, len(args)
    while j < n:
        c = args[j]
        if c == "\\": j += 2; continue
        if c == '"': break
        j += 1
    return i, j, unescape(args[i + 1:j]), args.startswith("...", j + 1)


def join(base, rel):
    return ("" if base == "/" else base.rstrip("/")) + "/" + rel


def new_parsed():
    return dict(ok={}, maybe={}, enoent=set(), outside=set(), links={}, stats=collections.Counter(), unres=collections.Counter(),
                opendirs={}, fmt="list")


def parse_strace(fh, P):
    """Read one strace output into P (new_parsed()): ok / maybe / enoent paths under /cvmfs, links made or read outside /cvmfs."""
    st, ok, maybe, enoent, outside, links = P["stats"], P["ok"], P["maybe"], P["enoent"], P["outside"], P["links"]
    pending = {}                 # pid -> (name, text so far): one call in progress per thread
    grp, cwd = {}, {}            # pid -> group that shares the working directory (CLONE_FS); group -> cwd
    deferred = {}                # group -> [(name, path, ret_ok, err)] relative calls waiting for the cwd of that group
    exe, absdirs = {}, {}        # pid -> program; pid -> /cvmfs directories it opened (for unresolved.txt)
    members = {}                 # group -> number of threads in it (absent = 1)
    P["fmt"] = "strace"

    def setcwd(g, path, flush=True):
        cwd[g] = path
        if flush and g in deferred:
            for nm, rel, rok, err in deferred.pop(g): record(nm, join(path, rel), rok, err, None)

    def drop_deferred(g, pid):
        for nm, rel, rok, err in deferred.pop(g, ()):
            st["relative_unresolved"] += 1; P["unres"][("cwd", exe.get(pid, "?"), "")] += 1

    def record(name, path, rok, err, fdann):
        if path.startswith("/cvmfs/") or path == "/cvmfs":
            if rok: ok[path] = None
            elif err == "ENOENT": enoent.add(path)
            elif err: maybe.setdefault(path, err)
        elif rok and not path.startswith(("/proc/", "/sys/", "/dev/")):
            outside.add(path)
        if rok and fdann and fdann.startswith("/cvmfs/") and name in OPEN_NAMES:
            if fdann not in ok: ok[fdann] = None; st["from_descriptor_path"] += 1

    for line in fh:
        if not line or line[0] in "+-\n": continue
        c0 = line[0]
        if c0.isdigit():
            sp = line.find(" ")
            if sp < 0: continue
            pid, body = line[:sp], line[sp:].strip()
        elif c0 == "[":
            m = PIDBR.match(line)
            if not m: continue
            pid, body = m.group(1), m.group(2).rstrip()
        else:
            pid, body = "0", line.rstrip()
        if body.startswith("<... "):
            m = RESUMED.match(body)
            if not m or m.group(1) not in INTEREST: continue
            p = pending.pop(pid, None)
            if p is None or p[0] != m.group(1): st["resumed_without_start"] += 1; continue
            name, rest = p[0], p[1] + m.group(2)
            st["joined"] += 1
        else:
            i = body.find("(")
            if i <= 0:
                if body.startswith("+++ exited") or body.startswith("+++ killed"):      # the thread is gone: forget its state
                    g = grp.pop(pid, pid); exe.pop(pid, None); absdirs.pop(pid, None)
                    n = members.get(g, 1) - 1
                    if n <= 0: members.pop(g, None); cwd.pop(g, None); drop_deferred(g, pid)
                    else: members[g] = n
                continue
            name, rest = body[:i], body[i + 1:]
            if name not in INTEREST: continue
            if rest.endswith(UNF):
                pending[pid] = (name, rest[:-len(UNF)]); continue
        is_at = name in AT_NAMES
        r = RET.search(rest)
        if not r: continue
        ret, fdann, err = r.group(1), r.group(2), r.group(3)
        if ret == "?": continue
        rok = ret[0] != "-"
        args = rest[:r.start()]
        g = grp.get(pid, pid)

        if name in CLONE_NAMES:
            if rok and ret != "0":
                child = ret                            # its first lines may stand BEFORE this one (the parent's call returns later)
                if child not in exe and pid in exe: exe[child] = exe[pid]
                if "CLONE_FS" in args:                 # a thread: one working directory for the whole group
                    st["threads"] += 1
                    grp[child] = g; members[g] = members.get(g, 1) + 1
                    waiting = deferred.pop(child, None)
                    if waiting:
                        if g in cwd:
                            for nm, rel, rok2, err2 in waiting: record(nm, join(cwd[g], rel), rok2, err2, None)
                        else: deferred.setdefault(g, []).extend(waiting)
                else:
                    st["processes"] += 1
                    if child not in cwd and g in cwd: setcwd(child, cwd[g])
            continue
        if name == "getcwd":
            if rok:
                b, e, s, cut = next_string(args)
                if s and s.startswith("/") and not cut: setcwd(g, s)
            continue
        if name == "fchdir":
            if rok:
                drop_deferred(g, pid)
                m = FDARG.match(args.strip())
                if m and m.group(2) and m.group(2).startswith("/"): setcwd(g, m.group(2), flush=False)
                else: cwd.pop(g, None); st["fchdir_without_path"] += 1
            continue

        b, e, path, cut = next_string(args)
        if path is None: continue
        pre = args[:b]
        base, kind = None, "abs"
        if name in ("symlink", "symlinkat"):
            # symlink(target, linkpath) / symlinkat(target, newdirfd, linkpath): remember links made outside /cvmfs that point into it
            b2, e2, lpath, cut2 = next_string(args, e + 1)
            if lpath is None or not rok: continue
            if not lpath.startswith("/"):
                mid = args[e + 1:b2].strip().lstrip(",").strip()
                m = DIRFD.match(mid) if mid else None
                if m and m.group(2) and m.group(2).startswith("/"): lpath = join(m.group(2), lpath)
                elif (not m or m.group(1) == "AT_FDCWD") and g in cwd: lpath = join(cwd[g], lpath)
                else: st["symlink_unresolved"] += 1; continue
            if not lpath.startswith("/cvmfs/"):
                links.setdefault(lpath, set()).add(path)
            continue
        if is_at and pre:
            m = DIRFD.match(pre)
            if m:
                if m.group(1) == "AT_FDCWD":
                    ann = m.group(2)
                    if ann and ann.startswith("/") and cwd.get(g) != ann: setcwd(g, ann)
                    kind, base = "cwd", cwd.get(g)
                else:
                    ann = m.group(2)
                    kind, base = "dirfd", (ann if ann and ann.startswith("/") else None)
            else:
                kind = "dirfd"
        else:
            kind, base = "cwd", cwd.get(g)
        if path == "":
            st["empty_path"] += 1; continue
        if path[0] != "/":
            if base is None:
                if kind == "cwd":
                    deferred.setdefault(g, []).append((name, path, rok, err)); st["relative_deferred"] += 1
                    if name == "chdir" and rok: drop_deferred(g, pid); cwd.pop(g, None)
                else:
                    st["dirfd_unresolved"] += 1
                    P["unres"][("dirfd", exe.get(pid, "?"), "|".join(absdirs.get(pid, ())))] += 1
                continue
            path = join(base, path)
            st["relative_resolved"] += 1
        if name == "chdir" and rok:
            drop_deferred(g, pid); setcwd(g, path, flush=False)
        elif name in ("execve", "execveat") and rok:
            exe[pid] = os.path.basename(path)
        elif rok and name in OPEN_NAMES and "O_DIRECTORY" in args[e:] and path.startswith("/cvmfs/"):
            d = absdirs.setdefault(pid, [])
            if len(d) < 4 and path not in d: d.append(path)
            if "O_PATH" not in args[e:]:               # a descriptor that can be read: the job may have listed this directory
                P["opendirs"].setdefault(fdann if fdann and fdann.startswith("/cvmfs/") else path, None)
        record(name, path, rok, err, fdann)
        if rok and name in ("readlink", "readlinkat") and not path.startswith(("/cvmfs/", "/proc/", "/dev/", "/sys/")):
            b2, e2, tgt, cut2 = next_string(args, e + 1)
            if tgt is not None:
                if cut2: st["readlink_result_cut"] += 1
                else: links.setdefault(path, set()).add(tgt)

    for pid, (name, text) in pending.items():        # an execve from a thread is resumed under the leader's pid: keep its path
        if name in ("execve", "execveat"):
            b, e, path, cut = next_string(text)
            if path and path.startswith("/cvmfs/"): maybe.setdefault(path, "UNFINISHED"); st["execve_unfinished_kept"] += 1
    for g in list(deferred): drop_deferred(g, g)
    st["pending_at_end"] = len(pending)


def through_links(P):
    """Paths under /cvmfs that the job reached through a symbolic link it made or read outside /cvmfs. -> (reached, targets)"""
    links = {l: ts for l, ts in P["links"].items()}
    reached, targets = {}, {}
    def expand(l, t):
        return t if t.startswith("/") else join(os.path.dirname(l) or "/", t)
    into = {}
    for l, ts in links.items():
        for t in ts:
            a = os.path.normpath(expand(l, t))
            if a.startswith("/cvmfs/"): into.setdefault(l, set()).add(a); targets[a] = None
    if into:
        for p in P["outside"]:
            q = p
            for _ in range(8):                      # a few links deep at most
                hit = None
                i = len(q)
                while i > 0:
                    pre = q[:i]
                    if pre in into: hit = (pre, i); break
                    i = q.rfind("/", 0, i)
                if not hit: break
                pre, i = hit
                q = sorted(into[pre])[0] + q[i:]
                if q.startswith("/cvmfs/"): reached[q] = None; break
    return reached, targets


def open_any(f):
    """(file handle, process or None) for plain, .gz or .zst text."""
    if f.endswith(".gz"): return gzip.open(f, "rt", errors="surrogateescape"), None
    if f.endswith(".zst"):
        pr = subprocess.Popen(["zstd", "-dc", "--", f], stdout=subprocess.PIPE, text=True, errors="surrogateescape", bufsize=1 << 20)
        return pr.stdout, pr
    return open(f, "rt", errors="surrogateescape"), None


def parse_file(f, cachedir=None):
    """One input -> parsed dict (see new_parsed). Cached per (path, size, mtime) under cachedir."""
    key = None
    if cachedir:
        s = os.stat(f)
        key = os.path.join(cachedir, hashlib.sha1(f"{os.path.abspath(f)}|{s.st_size}|{int(s.st_mtime)}|{PARSER_VERSION}".encode()).hexdigest()[:20] + ".pickle")
        if os.path.exists(key):
            try:
                with open(key, "rb") as fh: return pickle.load(fh)
            except Exception: pass
    P = new_parsed()
    fh, pr = open_any(f)
    with fh:
        first = fh.readline()
        if first.startswith("/") and "(" not in first:
            for l in itertools.chain([first], fh):
                l = l.rstrip("\n")
                if not l: continue
                if l.startswith("/cvmfs/"): P["ok"][l] = None
                else: P["outside"].add(l)
        else:
            parse_strace(itertools.chain([first], fh), P)
    if pr is not None and pr.wait() != 0: raise SystemExit(f"mklist.py: zstd failed on {f}")
    if key:
        os.makedirs(cachedir, exist_ok=True)
        with open(key + ".tmp", "wb") as fh: pickle.dump(P, fh, protocol=4)
        os.replace(key + ".tmp", key)
    return P


def read_inputs(files, stats=None, cachedir=None):
    """All successful /cvmfs paths of the inputs, in order (kept for callers that want only that; main() uses parse_file)."""
    out = []
    for f in files:
        P = parse_file(f, cachedir)
        out.extend(P["ok"])
        if stats is not None: stats.update(P["stats"])
    return out


class Walker:
    """Physical path resolution with cached lstat/readlink; emits every symlink on the way (rec: (kind, size, ino, target))."""
    def __init__(self, cache, offline=False, ls=None):
        self.cache, self.memo, self.nlookup, self.offline = cache, {}, 0, offline
        self.ls, self.nlist = ({} if ls is None else ls), 0
    def listdir(self, d):
        """Direct children of d as [[name, kind]] (kind f, l, d, o from the directory entry: no lstat), or None. ONE directory
        read, cached; never a descent. main() calls it only for directories the traced job itself opened as directories."""
        r = self.ls.get(d, 0)
        if r != 0: return r
        if self.offline: return None
        self.nlist += 1
        try:
            with os.scandir(d) as it:
                r = sorted([e.name, "l" if e.is_symlink() else "d" if e.is_dir(follow_symlinks=False) else "f" if e.is_file(follow_symlinks=False) else "o"]
                           for e in it)
        except OSError:
            r = None
        self.ls[d] = r
        return r
    def lst(self, p):
        r = self.cache.get(p, 0)
        if r != 0: return r
        if self.offline: return None
        self.nlookup += 1
        try:
            st = os.lstat(p)
        except OSError:
            self.cache[p] = None; return None
        if stat.S_ISLNK(st.st_mode):
            try: rec = ["l", 0, st.st_ino, os.readlink(p)]
            except OSError: rec = None
        elif stat.S_ISDIR(st.st_mode): rec = ["d", 0, st.st_ino, None]
        elif stat.S_ISREG(st.st_mode): rec = ["f", st.st_size, st.st_ino, None]
        else: rec = ["o", 0, st.st_ino, None]
        self.cache[p] = rec
        return rec
    def walk(self, cur, tokens, depth):
        """-> (real path, [emitted (path, kind)]) or (None, [])"""
        out = []
        for i, t in enumerate(tokens):
            if t in ("", "."): continue
            if t == "..":
                cur = os.path.dirname(cur) or "/"; continue
            key = (cur, t, depth)
            if key not in self.memo: self.memo[key] = self.step(cur, t, depth)
            cur, em = self.memo[key]
            if cur is None: return None, []
            out.extend(em)
            if i < len(tokens) - 1 and not self.is_dir(cur): return None, []
        return cur, out
    def is_dir(self, p):
        r = self.lst(p); return bool(r) and r[0] == "d"
    def step(self, cur, t, depth):
        cand = (cur.rstrip("/") + "/" + t)
        r = self.lst(cand)
        if r is None: return None, []
        if r[0] != "l": return cand, []
        if depth > 30: return None, []
        tgt = r[3]
        real, em = self.walk("/" if tgt.startswith("/") else cur, tgt.split("/"), depth + 1)
        if real is None: return None, []
        k = self.lst(real)
        return real, [(cand, "l")] + em + [(real, k[0] if k else "o")]
    def resolve(self, path):
        real, em = self.walk("/", path.split("/"), 0)
        if real is None: return None, []
        k = self.lst(real)
        out, seen = [], set()
        for e in em + [(real, k[0] if k else "o")]:
            if e not in seen: seen.add(e); out.append(e)
        return real, out


def counters(path, cache, offline=False):
    """catalog counters of the catalog that holds path: dict or None. One `attr` lookup per directory, cached."""
    if path in cache: return cache[path]
    if offline: return None
    try:
        out = subprocess.run(["attr", "-q", "-g", "catalog_counters", path], capture_output=True, text=True, timeout=120)
        d = dict(m.groups() for m in (re.match(r"^(\w+)[:,]\s*(.*)$", l) for l in out.stdout.splitlines()) if m)
        res = dict(mount=d["catalog_mountpoint"], regular=int(d["regular"]), symlink=int(d["symlink"]), dirs=int(d["dir"]),
                   bytes=int(d["file_size"]))
    except Exception:
        res = None
    cache[path] = res
    return res


def own_catalog(path, c):
    """True if the catalog counters c are those of path itself (catalog mountpoint = path inside the repository)."""
    if not c: return False
    parts = path.split("/")                      # ['', 'cvmfs', repo, ...]
    rel = "/" + "/".join(parts[3:])
    return c["mount"].rstrip("/") == rel.rstrip("/")


def under(q, x):
    """q is x or inside x (x a whole path component: /a/cuda does not hold /a/cuda-compatible-runtime)."""
    return q == x or q.startswith(x + "/")


def main():
    ap = argparse.ArgumentParser(description="strace outputs -> per-layer lists for build.sh (see the header of this file)")
    ap.add_argument("traces", nargs="+", help="strace outputs or path lists (.gz, .zst ok); with --explain: /cvmfs paths")
    ap.add_argument("-o", "--outdir", default="/tmp/%s/ocx-lists/out" % os.environ.get("USER", "user"))
    ap.add_argument("-x", "--exclude", action="append", default=[], metavar="PREFIX", help="leave out this file or directory and what is in it (repeatable; a whole path component)")
    ap.add_argument("--no-default-excludes", action="store_true", help="keep the paths of DEFAULT_EXCLUDES (container images, nightly repositories)")
    ap.add_argument("--max-gb", type=float, default=45.0, help="cap on the total (traced + whole dirs of known size), default 45")
    ap.add_argument("--max-dirs", type=int, default=300, help="cap on whole/sibling directories outside the named releases, default 300")
    ap.add_argument("--max-named", type=int, default=3, help="cap on named release directories taken whole (Athena, AthenaExternals, CMSSW), default 3")
    ap.add_argument("--layer-gb", type=float, default=8.5, help="warn when a layer is larger (default 8.5)")
    ap.add_argument("--small-gb", type=float, default=1.0, help="whole-small rule: packages below this size are taken whole (default 1)")
    ap.add_argument("--sibling-gb", type=float, default=1.0, help="siblings rules: a directory with more than this directly inside is taken by its traced files only and reported "
                    "(default 1); the directories of these rules are read once, one lstat per file. 0: no limit, nothing read")
    ap.add_argument("--sizes", action="append", default=[], metavar="FILE", help="TSV dir, regular files, symlinks, dirs, bytes, source: sizes measured elsewhere for directories "
                    "without a catalog of their own (whole directory: everything below it; siblings directory: what is directly inside). Repeatable")
    ap.add_argument("--cache", default="/tmp/%s/ocx-lists/statcache.json" % os.environ.get("USER", "user"), help="lstat/readlink/counters cache (reused between runs); parsed traces are cached next to it in parsed/")
    ap.add_argument("--no-parse-cache", action="store_true", help="read every trace again")
    ap.add_argument("--offline", action="store_true", help="no file system lookup at all: answer from --cache only (tests)")
    ap.add_argument("--arch", help="override the architecture read from the paths")
    ap.add_argument("--no-counters", action="store_true", help="do not call attr: every directory size is unknown")
    ap.add_argument("--no-rules", action="store_true", help="traced files only: ignore the whole/sibling rules (for comparison with a plain trace total)")
    ap.add_argument("--no-listed-dirs", action="store_true", help="do not add the direct children of directories the job opened as directories (rule listed-by-job)")
    ap.add_argument("--measure", action="append", default=[], metavar="RULE", help="measure the directories of this rule that have no catalog of their own by reading them (whole rules: recursively, inside the directory only; direct-children rules: one read each). Repeatable. geant4-data and pythia8-pdfdata are always measured. Reads CVMFS directories: only with the user's consent for that rule")
    ap.add_argument("--explain", action="store_true", help="print the symlink chain of each given path and exit")
    a = ap.parse_args()

    cache = {}
    if os.path.exists(a.cache):
        try: cache = json.load(open(a.cache))
        except Exception: cache = {}
    ccache = cache.setdefault("__counters__", {})
    lscache = cache.setdefault("__ls__", {})
    lcache = {k: v for k, v in cache.items() if k not in ("__counters__", "__ls__")}
    W = Walker(lcache, a.offline, lscache)

    def save():
        if a.offline: return
        os.makedirs(os.path.dirname(a.cache) or ".", exist_ok=True)
        lcache["__counters__"] = ccache; lcache["__ls__"] = lscache
        with open(a.cache + ".tmp", "w") as fh: json.dump(lcache, fh)
        os.replace(a.cache + ".tmp", a.cache)
        lcache.pop("__counters__", None); lcache.pop("__ls__", None)

    given = {}                                         # --sizes: dir -> (regular, symlinks, dirs, bytes, source)
    for f in a.sizes:
        try: rows = [l.rstrip("\n").split("\t") for l in open(f) if l.strip() and not l.startswith("#")]
        except OSError as e: print(f"mklist.py: cannot read {f}: {e}", file=sys.stderr); return 2
        for x in rows:
            if len(x) < 6 or not x[0].startswith("/cvmfs/") or not all(v.isdigit() for v in x[1:5]):
                print(f"mklist.py: {f}: not 'dir, regular, symlinks, dirs, bytes, source': {x}", file=sys.stderr); return 2
            given[x[0].rstrip("/")] = (int(x[1]), int(x[2]), int(x[3]), int(x[4]), x[5])

    if a.explain:
        for p in a.traces:
            real, chain = W.resolve(p)
            print(f"{p}")
            if real is None: print("   -> does not exist or loop"); continue
            for q, k in chain:
                print(f"   {k}  {q}" + (f"  -> {W.lst(q)[3]}" if k == "l" else ""))
        save(); return 0

    for f in a.traces:
        if not os.path.isfile(f): print(f"mklist.py: cannot read {f}", file=sys.stderr); return 2
    cachedir = None if (a.no_parse_cache or a.offline) else os.path.join(os.path.dirname(os.path.abspath(a.cache)), "parsed")
    stats = collections.Counter()
    parsed = [parse_file(f, cachedir) for f in a.traces]

    # origins: (path, first input that has it, evidence); strong ones first within each input
    first, origins, per = {}, [], [collections.Counter() for _ in parsed]
    enoent, unres, outside = set(), collections.Counter(), collections.Counter()
    for ti, P in enumerate(parsed):
        stats.update(P["stats"]); unres.update(P["unres"])
        reached, targets = through_links(P) if P["links"] else ({}, {})
        per[ti]["ok_paths"] = len(P["ok"])
        stats["reached_through_outside_links"] += len(reached); stats["outside_link_targets"] += len(targets)
        for group, ev in ((P["ok"], "ok"), (reached, "ok"), (targets, "LINKTARGET"), (P["maybe"], None)):
            for p in group:
                if p == "/cvmfs" or p in first: continue
                first[p] = ti; origins.append((p, ti, ev or P["maybe"][p]))
        enoent |= P["enoent"]
        for p in P["outside"]:
            c = p.split("/")
            outside["/" + "/".join(c[1:3])] += 1
        stats["outside_cvmfs"] += len(P["outside"])
    stats["distinct_origins"] = len(origins)

    # architecture from the paths (never fixed in this script)
    nx = sum(1 for p, _, _ in origins if re.search(r"x86_64|amd64", p)); na = sum(1 for p, _, _ in origins if re.search(r"aarch64|arm64", p))
    arch = a.arch or ("x86_64" if nx >= na else "aarch64")
    if nx and na and min(nx, na) > 0.02 * (nx + na):
        print(f"WARNING: paths of both architectures (x86_64/amd64: {nx}, aarch64/arm64: {na}); using {arch}; pass --arch to force", file=sys.stderr)

    layer_re = [(n, re.compile(r)) for n, r in LAYERS if r]
    gen_re = re.compile(GENERATOR_ORIGIN)
    def layer_of(p):
        for n, r in layer_re:
            if r.search(p + "/"): return n
        return "other"

    # resolve every origin -> chain of (path, kind)
    chains, skipped, absent = [], [], set()
    for o, ti, ev in origins:
        real, chain = W.resolve(o)
        if real is None and ev != "ok": absent.add(o)  # a failed call (EROFS, ENOTDIR, ...) on a path that is not there
        if real is None and ev == "ENOTDIR":           # a component is a file: that file exists
            q = o
            while real is None and q.count("/") > 2:
                q = os.path.dirname(q); real, chain = W.resolve(q)
            if real is not None: stats["enotdir_ancestor_kept"] += 1
        if real is None:
            if ev == "ok": skipped.append(o)
            else: stats["failed_call_path_absent"] += 1
            continue
        if ev not in ("ok",): stats["kept_from_failed_call_" + ev] += 1
        per[ti]["new_paths"] += 1                      # first seen in this input and existing
        chain = [(q, k) for q, k in chain if q.startswith("/cvmfs/")]
        if not chain: continue
        chains.append((o, "generator" if gen_re.search(o) else None, chain, ti))
    enoent -= (set(first) - absent)                    # ENOENT list: never a path that some call or the lookup showed to exist
    save()
    layers = [n for n, _ in LAYERS]

    # exclusions: a chain with any path under a prefix is dropped as a whole (a link to an excluded file would dangle)
    excl = ([] if a.no_default_excludes else [(x, why) for x, why in DEFAULT_EXCLUDES]) + [(x.rstrip("/"), "given with -x") for x in a.exclude]
    xs = [x for x, _ in excl]
    excl_report = {x: dict(chains=0, files=set(), bytes=0, links=0) for x in xs}
    kept, attributed = [], set()
    for o, ly, chain, ti in chains:
        hit = next((x for x in xs if any(under(q, x) for q, _ in chain)), None)
        if hit is None: kept.append((o, ly, chain, ti)); continue
        e = excl_report[hit]; e["chains"] += 1
        for q, k in chain:
            if k == "f" and q not in attributed: e["files"].add(q); attributed.add(q)
            elif k == "l": e["links"] += 1
    kept_files = {q for _, _, ch, _ in kept for q, k in ch if k == "f"}
    for x, e in excl_report.items():
        e["files"] -= kept_files                       # a file still wanted through another path is not removed
        e["bytes"] = sum((W.lst(q) or [0, 0])[1] for q in e["files"])

    # claim entries by layer (in layer order); whole/sibling rules
    entries, src = {}, {}                              # path -> (kind, layer); path -> first input
    wholes, sibs, ext_pending, dsrc = {}, {}, {}, {}
    rules = [] if a.no_rules else [(r, re.compile(r["pat"])) for r in RULES]
    order = sorted(range(len(kept)), key=lambda i: (kept[i][1] is None, i))   # generator chains claim first
    def dmark(d, ti):
        if ti < dsrc.get(d, 1 << 30): dsrc[d] = ti
    for i in order:
        o, gly, chain, ti = kept[i]
        for q, k in chain:
            ly = gly or layer_of(q)
            if q not in entries: entries[q] = (k, ly)
            if ti < src.get(q, 1 << 30): src[q] = ti
            if k != "f": continue                      # only a regular file inside a directory triggers a rule
            for r, rx in rules:
                m = rx.match(q)
                if not m: continue
                mode = r["mode"]
                if mode == "siblings":
                    d = os.path.dirname(q)
                    sibs.setdefault(d, (ly, r["name"])); dmark(d, ti)
                    break
                d = m.group(1)
                if mode == "pydir":
                    if os.path.basename(d) in r["skip"] or not W.is_dir(d): continue
                    wholes.setdefault(d, (ly, r["name"], r)); dmark(d, ti); break
                if mode == "whole":
                    wholes.setdefault(d, (ly, r["name"], r)); dmark(d, ti); break
                if mode == "whole-small":
                    if m.group(2) in r["traced_only"]: continue
                    ext_pending.setdefault(d, (ly, r["name"], r)); dmark(d, ti); break
                break

    # sizes of directories from catalog counters (explicit single lookups); decide whole-small
    measured = set(a.measure) | {r["name"] for r in RULES if r.get("measure")}
    def measure(d, recursive):
        """Size of d by reading it: its files and links (recursive: and those of every directory below it). None if a
        directory cannot be read (offline: is not in the cache)."""
        n = dict(regular=0, symlink=0, dirs=0, bytes=0, reads=0)
        todo = [d]
        while todo:
            x = todo.pop()
            kids = W.listdir(x); n["reads"] += 1
            if kids is None: return None
            for name, kind in kids:
                p = x + "/" + name
                if kind == "d":
                    n["dirs"] += 1
                    if recursive: todo.append(p)
                elif kind == "l": n["symlink"] += 1
                else:
                    st = W.lst(p)
                    if st and st[0] == "f": n["regular"] += 1; n["bytes"] += st[1]
        return n
    def dir_size(d, r, rule=None, recursive=True):
        """-> dict(regular, symlink, dirs, bytes, how)"""
        c = None if a.no_counters else counters(d, ccache, a.offline)
        if c and own_catalog(d, c):
            return dict(regular=c["regular"], symlink=c["symlink"], dirs=c["dirs"], bytes=c["bytes"], how="exact")
        if (rule or (r or {}).get("name")) in measured:
            m = measure(d, recursive)
            if m:
                stats["measured_dirs"] += 1; stats["measured_reads"] += m["reads"]
                return dict(regular=m["regular"], symlink=m["symlink"], dirs=m["dirs"], bytes=m["bytes"],
                            how=f"measured ({m['reads']} directory read{'s' if m['reads'] != 1 else ''}, one lstat per file)")
        if d in given:
            g = given[d]
            return dict(regular=g[0], symlink=g[1], dirs=g[2], bytes=g[3], how=f"given (--sizes): {g[4]}")
        if c and r and r.get("bound"):
            return dict(regular=c["regular"], symlink=c["symlink"], dirs=c["dirs"], bytes=c["bytes"], how=f"upper bound (catalog {c['mount']}, all platforms)")
        return dict(regular=None, symlink=None, dirs=None, bytes=None, how="unknown")
    def sib_size(d, rule):
        """What is directly inside a siblings directory (what build.sh copies of it): read once, one lstat per file; else the
        row of --sizes; else as before (the catalog of the subtree, which is not the size of the children, or unknown)."""
        if a.sibling_gb > 0:
            m = measure(d, False)
            if m: return dict(regular=m["regular"], symlink=m["symlink"], dirs=m["dirs"], bytes=m["bytes"], how="measured (1 directory read, one lstat per file): what is directly inside")
            if d in given:
                g = given[d]
                return dict(regular=g[0], symlink=g[1], dirs=g[2], bytes=g[3], how=f"given (--sizes): {g[4]}")
        return dir_size(d, None, rule=rule, recursive=False)
    def children_known(s): return s["how"].startswith("measured") or s["how"].startswith("given")
    for d, (ly, name, r) in list(ext_pending.items()):
        s = dir_size(d, None)
        if s["how"] == "exact" and s["bytes"] < a.small_gb * 1e9: wholes.setdefault(d, (ly, name, r))
        else: stats["cms_pkg_traced_only"] += 1
    # exclusion applies to whole/sibling directories too
    def excluded(d): return any(under(d, x) for x in xs)
    for d in [d for d in wholes if excluded(d)]: del wholes[d]
    for d in [d for d in sibs if excluded(d)]: del sibs[d]
    # outermost directory wins
    def inside_whole(q, strict=False):
        d = os.path.dirname(q) if strict else q
        while len(d) > 1:
            if d in wholes: return True
            d = os.path.dirname(d)
        return False
    for d in [d for d in wholes if inside_whole(d, strict=True)]: del wholes[d]
    for d in [d for d in sibs if inside_whole(d)]: del sibs[d]
    whole_info = {d: dir_size(d, r) for d, (ly, n, r) in wholes.items()}
    sib_info = {d: sib_size(d, sibs[d][1]) for d in sibs}
    # a siblings directory with more than --sibling-gb directly inside: its traced files only (they stay list entries)
    sib_over = {}
    if a.sibling_gb > 0:
        for d in [d for d in sibs if children_known(sib_info[d]) and sib_info[d]["bytes"] > a.sibling_gb * 1e9]:
            sib_over[d] = sibs.pop(d) + (sib_info.pop(d),)
    save()

    # drop entries covered by a whole dir (anything inside) or a sibling dir (direct non-directory children)
    def covered(q, k):
        if inside_whole(q): return True
        return k != "d" and os.path.dirname(q) in sibs
    entries = {q: v for q, v in entries.items() if not covered(q, v[0])}

    # rule listed-by-job: a directory that the job opened as a directory may have been listed (python's import system, cling's
    # library search, shell globs, find), and a listing with fewer names is a difference that no failed call shows (check.sh
    # cannot see it). Its direct children are added BY NAME: regular files as files, symbolic links as links (not followed:
    # the target of a link nobody used is not copied, the link dangles and an open of it fails as a missing file would),
    # sub-directories as empty directory entries. One directory read per such directory, one lstat per added file; no descent.
    listed, added = {}, {}
    if not (a.no_listed_dirs or a.no_rules):
        cand = {}
        for ti, P in enumerate(parsed):
            for d in P.get("opendirs", ()): cand.setdefault(d, ti)
        for d, ti in sorted(cand.items(), key=lambda kv: (kv[1], kv[0])):
            real, _ = W.resolve(d)
            if real is None or not real.startswith("/cvmfs/") or real in listed or not W.is_dir(real): continue
            if excluded(real) or inside_whole(real): continue
            kids = W.listdir(real)
            if kids is None: stats["listed_dir_unreadable"] += 1; continue
            ly = entries[real][1] if real in entries else layer_of(real)
            c = collections.Counter()
            for nm, k in kids:
                q = real + "/" + nm
                c["all_" + k] += 1
                if q in entries or excluded(q): continue
                if k == "d":
                    if q in wholes or q in sibs: continue
                elif real in sibs or real in sib_over: continue
                if k == "f":
                    rec = W.lst(q)
                    if not rec or rec[0] != "f": continue
                    c["bytes"] += rec[1]
                entries[q] = (k, ly); src[q] = ti; added[q] = k; c["new_" + k] += 1
            listed[real] = (ly, ti, c)
        save()
    lsum = collections.Counter()
    for d, (ly, ti, c) in listed.items():
        lsum.update(c); lsum["n"] += 1; lsum["incomplete"] += bool(c["new_f"] + c["new_l"] + c["new_d"] + c["new_o"])

    # per layer counts and bytes (unique inodes); per input: what it added
    perl = {n: dict(files=0, links=0, dirs=0, bytes=0) for n in layers}
    inos = set()
    for q in sorted(entries, key=lambda q: (src.get(q, 0), q)):
        k, ly = entries[q]
        L, T = perl[ly], per[src.get(q, 0)]
        if k == "f":
            rec = W.lst(q); ino = rec[2]
            L["files"] += 1; T["files"] += 1
            if ino not in inos: inos.add(ino); L["bytes"] += rec[1]; T["bytes"] += rec[1]
        elif k == "l": L["links"] += 1; T["links"] += 1
        elif k == "d": L["dirs"] += 1; T["dirs"] += 1
        else: L["files"] += 1; T["files"] += 1
    for d in wholes: per[dsrc.get(d, 0)]["whole"] += 1
    for d in sibs: per[dsrc.get(d, 0)]["siblings"] += 1
    wsum = {n: dict(n=0, bytes=0, unknown=0, files=0, bound=0) for n in layers}
    for d, (ly, nm, r) in wholes.items():
        s = whole_info[d]; w = wsum[ly]; w["n"] += 1
        if s["bytes"] is None: w["unknown"] += 1
        else:
            w["bytes"] += s["bytes"]; w["files"] += s["regular"] or 0
            if s["how"].startswith("upper"): w["bound"] += s["bytes"]
    for d, (ly, nm) in sibs.items():
        s = sib_info[d]; w = wsum[ly]; w["n"] += 1
        if children_known(s): w["bytes"] += s["bytes"]; w["files"] += s["regular"]; continue
        w["unknown"] += 1                 # the catalog of a sibling dir covers its whole subtree, not only the children: never counted
        if s["bytes"] is not None: s["how"] = "catalog of the subtree (upper bound for the children, not counted)"
    over_rows = []                        # directories above --sibling-gb: what is inside, what of it is listed (the traced files)
    for d, (ly, nm, s) in sorted(sib_over.items()):
        t = collections.Counter()
        for q, (k, _) in entries.items():
            if k == "d" or os.path.dirname(q) != d: continue
            if k == "l": t["links"] += 1
            else: t["files"] += 1; t["bytes"] += (W.lst(q) or [0, 0])[1]
        over_rows.append((ly, d, nm, s["regular"], s["symlink"], s["dirs"], s["bytes"], t["files"], t["links"], t["bytes"], "yes" if d in listed else "no", s["how"]))
    how_n, how_b = collections.Counter(), collections.Counter()
    for s in list(whole_info.values()) + list(sib_info.values()):
        k = s["how"].split(" (")[0].split(":")[0]
        how_n[k] += 1; how_b[k] += s["bytes"] or 0
    named = [d for d, (ly, nm, r) in wholes.items() if r.get("named") and r["mode"] == "whole"]
    counted = [d for d, (ly, nm, r) in wholes.items() if not r.get("named")] + list(sibs)

    # report
    L = []
    P = L.append
    P(f"architecture {arch}; inputs {', '.join(a.traces)}")
    P(f"paths under /cvmfs shown to exist {stats['distinct_origins']} (not existing now: {len(skipped)}); kept from calls that failed with "
      f"EINVAL {stats['kept_from_failed_call_EINVAL']}, ENOTDIR {stats['enotdir_ancestor_kept']}, other {sum(v for k, v in stats.items() if k.startswith('kept_from_failed_call_') and k[22:] not in ('EINVAL', 'ENOTDIR', 'LINKTARGET'))}; "
      f"from descriptor paths {stats['from_descriptor_path']}; through links outside /cvmfs {stats['reached_through_outside_links']} "
      f"(+{stats['kept_from_failed_call_LINKTARGET']} link targets); ENOENT under /cvmfs {len(enoent)}")
    P(f"split calls joined {stats['joined']}; relative paths resolved {stats['relative_resolved']}, NOT resolved: {stats['relative_unresolved']} to the working directory, "
      f"{stats['dirfd_unresolved']} to a descriptor (see unresolved.txt); successful paths outside /cvmfs {stats['outside_cvmfs']}; "
      f"lstat lookups this run {W.nlookup}")
    P(f"{'layer':<16}{'files':>9}{'symlinks':>10}{'dirs':>8}{'traced GB':>11}  {'whole/sibling dirs':>19}{'known GB':>10}{'unknown':>9}{'layer GB':>10}")
    tot = collections.Counter()
    for n in layers:
        p, w = perl[n], wsum[n]
        if not (p["files"] or p["links"] or p["dirs"] or w["n"]): continue
        lg = (p["bytes"] + w["bytes"]) / 1e9
        P(f"{n:<16}{p['files']:>9}{p['links']:>10}{p['dirs']:>8}{p['bytes']/1e9:>11.2f}  {w['n']:>19}{w['bytes']/1e9:>10.2f}{w['unknown']:>9}{lg:>10.2f}"
          + (f"   (includes {w['bound']/1e9:.2f} GB upper bound: catalog covers all platforms)" if w["bound"] else "")
          + ("   WARNING: above --layer-gb" if lg > a.layer_gb else ""))
        for k2, v in (("files", p["files"]), ("links", p["links"]), ("dirs", p["dirs"]), ("bytes", p["bytes"] + w["bytes"]), ("tbytes", p["bytes"]), ("wdirs", w["n"]), ("unk", w["unknown"])): tot[k2] += v
    P(f"{'TOTAL':<16}{tot['files']:>9}{tot['links']:>10}{tot['dirs']:>8}{tot['tbytes']/1e9:>11.2f}  {tot['wdirs']:>19}{'':>10}{tot['unk']:>9}{tot['bytes']/1e9:>10.2f}")
    P(f"named release directories taken whole: {len(named)} (cap {a.max_named}); whole/sibling directories outside them: {len(counted)} (cap {a.max_dirs}); "
      f"total {tot['bytes']/1e9:.2f} GB (cap {a.max_gb:g}); {tot['unk']} directories of unknown size count 0")
    if a.no_listed_dirs or a.no_rules: P("rule listed-by-job: off")
    else:
        P(f"rule listed-by-job: {lsum['n']} directories that the job opened as directories lie outside the whole directories; in {lsum['incomplete']} of them "
          f"the traced entries were not all: added by name {lsum['new_f']} files ({lsum['bytes']/1e9:.3f} GB), {lsum['new_l']} symlinks (not followed), "
          f"{lsum['new_d']} directory entries (in the counts above; dirs_listed.txt, listed_added.txt); directory reads this run {W.nlist}")
    if stats["measured_dirs"]:
        P(f"measured by reading them (rules {', '.join(sorted(measured))}): {stats['measured_dirs']} directories, {stats['measured_reads']} directory reads in all (cached)")
    P("sizes of the whole/sibling directories, by source: " + "; ".join(f"{k}: {how_n[k]} directories, {how_b[k]/1e9:.3f} GB" for k in sorted(how_n))
      + (f" (given = --sizes {', '.join(a.sizes)}; each row's source is in the last column of dirs_whole.txt)" if a.sizes else ""))
    if a.sibling_gb > 0:
        P(f"siblings directories with more than {a.sibling_gb:g} GB directly inside (--sibling-gb): {len(over_rows)}, taken by their traced files only "
          f"(not in dirs_siblings.txt; see dirs_traced_only.txt); left out: {sum(r[3] - r[7] for r in over_rows)} files, {sum(r[6] - r[9] for r in over_rows)/1e9:.3f} GB")
        for r in over_rows:
            P(f"  {r[1]}: {r[3]} files, {r[4]} links, {r[6]/1e9:.3f} GB directly inside; listed (traced): {r[7]} files, {r[8]} links, {r[9]/1e9:.3f} GB"
              + ("; a job opened it as a directory: its listing in the image is shorter" if r[10] == "yes" else ""))
    else: P("siblings directories: no limit (--sibling-gb 0), not read")
    if excl_report:
        P("left out (chains dropped; files and bytes = distinct real files not wanted through another path):")
        for x, why in excl:
            e = excl_report[x]
            P(f"  {x}: {e['chains']} traced paths, {len(e['files'])} files, {e['links']} links, {e['bytes']/1e9:.3f} GB   [{why}]")
    over = []
    if tot["bytes"] > a.max_gb * 1e9: over.append(f"total {tot['bytes']/1e9:.2f} GB > --max-gb {a.max_gb:g}")
    if len(counted) > a.max_dirs: over.append(f"{len(counted)} whole/sibling directories > --max-dirs {a.max_dirs}")
    if len(named) > a.max_named: over.append(f"{len(named)} named release directories > --max-named {a.max_named}: " + ", ".join(sorted(named)[:6]))
    if over:
        P("OVER CAP: " + "; ".join(over) + "; no lists written")
        print("\n".join(L)); return 3

    os.makedirs(a.outdir, exist_ok=True)
    od = lambda n: os.path.join(a.outdir, n)
    for n in layers:
        qs = sorted(q for q, (k, ly) in entries.items() if ly == n)
        if qs: open(od(n + ".list"), "w", errors="surrogateescape").write("\n".join(qs) + "\n")
        else:
            try: os.remove(od(n + ".list"))
            except OSError: pass
    used = [n for n in layers if os.path.exists(od(n + ".list")) or wsum[n]["n"]]
    open(od("layers.txt"), "w").write("\n".join(used) + "\n")
    def fmt(v): return "unknown" if v is None else str(v)
    with open(od("dirs_whole.txt"), "w") as f:
        f.write("# layer\tdir\trule\tregular\tsymlinks\tdirs\tbytes\tsize\n")
        for d in sorted(wholes, key=lambda d: (layers.index(wholes[d][0]), d)):
            ly, nm, r = wholes[d]; s = whole_info[d]
            f.write(f"{ly}\t{d}\t{nm}\t{fmt(s['regular'])}\t{fmt(s['symlink'])}\t{fmt(s['dirs'])}\t{fmt(s['bytes'])}\t{s['how']}\n")
    with open(od("dirs_siblings.txt"), "w") as f:
        f.write("# layer\tdir\trule\tregular\tsymlinks\tdirs\tbytes\tsize\n")
        for d in sorted(sibs, key=lambda d: (layers.index(sibs[d][0]), d)):
            ly, nm = sibs[d]; s = sib_info[d]
            f.write(f"{ly}\t{d}\t{nm}\t{fmt(s['regular'])}\t{fmt(s['symlink'])}\t{fmt(s['dirs'])}\t{fmt(s['bytes'])}\t{s['how']}\n")
    with open(od("dirs_traced_only.txt"), "w") as f:
        f.write("# layer\tdir (siblings rule, above --sibling-gb: traced files only)\trule\tregular\tsymlinks\tdirs\tbytes\ttraced regular\ttraced symlinks\ttraced bytes\topened as a directory by a job\tsize\n")
        for r in over_rows: f.write("\t".join(str(v) for v in r) + "\n")
    with open(od("dirs_listed.txt"), "w", errors="surrogateescape") as f:
        f.write("# layer\tdir (opened as a directory by the job, not inside a whole directory)\tfiles\tsymlinks\tdirs\tadded files\tadded symlinks\tadded dirs\tadded bytes\tfirst input\n")
        for d in sorted(listed, key=lambda d: (-listed[d][2]["bytes"], d)):
            ly, ti, c = listed[d]
            f.write(f"{ly}\t{d}\t{c['all_f'] + c['all_o']}\t{c['all_l']}\t{c['all_d']}\t{c['new_f'] + c['new_o']}\t{c['new_l']}\t{c['new_d']}\t{c['bytes']}\t{os.path.basename(a.traces[ti])}\n")
    with open(od("listed_added.txt"), "w", errors="surrogateescape") as f:
        f.write("# kind\tpath: list entries that exist only by rule listed-by-job (no call of the traced jobs named them)\n")
        for q in sorted(added): f.write(f"{added[q]}\t{q}\n")
    open(od("excludes.txt"), "w").write("".join(f"# {why}\n{x}\n" for x, why in excl))
    with open(od("excluded_files.txt"), "w", errors="surrogateescape") as f:
        f.write("# prefix\tbytes\tpath\n")
        for x, _ in excl:
            for q in sorted(excl_report[x]["files"]): f.write(f"{x}\t{(W.lst(q) or [0, 0])[1]}\t{q}\n")
    open(od("arch.txt"), "w").write(arch + "\n")
    open(od("skipped.txt"), "w", errors="surrogateescape").write("".join(s + "\n" for s in skipped))
    with gzip.open(od("enoent.txt.gz"), "wt", errors="surrogateescape") as f:
        for p in sorted(enoent): f.write(p + "\n")
    with open(od("per_trace.txt"), "w") as f:
        f.write("# input\tsuccessful /cvmfs paths in it\texisting paths first seen in it\tnew files\tnew symlinks\tnew dirs\tnew bytes\tnew whole dirs\tnew sibling dirs\n")
        for ti, t in enumerate(a.traces):
            c = per[ti]
            f.write(f"{t}\t{c['ok_paths']}\t{c['new_paths']}\t{c['files']}\t{c['links']}\t{c['dirs']}\t{c['bytes']}\t{c['whole']}\t{c['siblings']}\n")
    with open(od("unresolved.txt"), "w", errors="surrogateescape") as f:
        f.write("# calls\trelative to\tprogram\t/cvmfs directories the program opened (old traces: where its walk started)\n")
        for (kind, prog, dirs), n in sorted(unres.items(), key=lambda kv: -kv[1]): f.write(f"{n}\t{kind}\t{prog}\t{dirs}\n")
    with open(od("outside.txt"), "w", errors="surrogateescape") as f:
        f.write("# distinct successful absolute paths outside /cvmfs (per input, summed), by top directories; /proc /sys /dev not counted\n")
        for k, n in sorted(outside.items(), key=lambda kv: -kv[1]): f.write(f"{n}\t{k}\n")
    P(f"TOTAL_BYTES {tot['bytes']}")
    open(od("summary.txt"), "w").write("\n".join(L) + "\n")
    print("\n".join(L)); print(f"lists written to {a.outdir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
