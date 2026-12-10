#!/usr/bin/env python3
"""mklist.py (stage S3): strace outputs -> the lists the image build (build.sh) consumes.

  mklist.py [-o OUTDIR] [-x PREFIX]... [--max-gb 45] [--max-dirs 300] [--cache FILE] TRACE...
  mklist.py --explain /cvmfs/... [...]      print the symlink chain of each path and stop (no lists)

TRACE is an strace output (`strace -f --seccomp-bpf -e trace=%file,connect -o F ...`, as containers/run3/selfcontained/
trace.sh makes) or a plain list of paths, one per line (the .pi/step1_probes/*_traced_paths_1event.txt.gz lists, gzip ok).
Kept from a trace: paths under /cvmfs/ that were successfully opened, exec'd, stat'ed, access'ed or readlink'ed and exist.
For each such path every component is resolved physically (`//`, `/./`, `..` normalised; each symlink on the way is
emitted, its target followed until a real file or directory, which is emitted too). Directories that were opened are
emitted (to be written without their content: tar --no-recursion). The architecture is read from the paths (arch.txt).

Output in OUTDIR (default /tmp/$USER/ocx-lists/out), all paths absolute /cvmfs/...:
  <layer>.list         files, symlinks and directories of one layer (build: tar --no-recursion -T)
  layers.txt           layer names in build order
  dirs_whole.txt       TSV layer, dir, rule, regular, symlinks, dirs, bytes, how   (build: recursive tar of each dir)
  dirs_siblings.txt    TSV layer, dir, rule, ...                                   (build: the direct children of each dir)
  excludes.txt         the --exclude prefixes (build: tar --exclude-from, check.sh -X)
  summary.txt arch.txt skipped.txt
This script never walks CVMFS: it looks up explicit traced paths (lstat/readlink, cached with --cache) and, for the
whole/sibling directories, `attr -q -g catalog_counters <dir>` (one lookup per directory; "unknown" when the directory has no
catalog of its own). The recursive read of those directories happens only in build.sh, after the user has confirmed.
Exit codes: 0 ok, 2 bad input, 3 over a cap (nothing written).
"""
import argparse, collections, gzip, json, os, re, stat, subprocess, sys

# ---------------------------------------------------------------------------------------------------------------------
# EDIT HERE. Whole-directory rules, tried in this order on the REAL path of each traced file; first match wins.
#   whole      : the directory (regex group 1) is copied whole (named = a release the user confirms by name: not counted in --max-dirs)
#   whole-small: whole if the directory has a catalog of its own and it is smaller than --small-gb; else traced files only
#                (names in traced_only are never whole: too big to be worth it)
#   siblings   : the direct children (files, symlinks) of the directory that holds the traced file (regex group 1 = that
#                directory is dirname(path); the regex must match for the rule to apply)
#   pydir      : the top-level python package directory that holds the traced file (regex group 1)
# bound=True : if the directory has no catalog of its own, use the size of the catalog above it as an upper bound (releases
#              whose platform directories share one catalog); otherwise "unknown" and 0 in the caps.
RULES = [
    dict(name="athena-installarea", mode="whole", named=True, bound=True,
         pat=r"^(/cvmfs/atlas\.cern\.ch/repo/sw/software/[^/]+/Athena/[^/]+/InstallArea/[^/]+)(?:/|$)"),
    dict(name="athenaexternals-installarea", mode="whole", named=True, bound=True,
         pat=r"^(/cvmfs/atlas\.cern\.ch/repo/sw/software/[^/]+/AthenaExternals/[^/]+/InstallArea/[^/]+)(?:/|$)"),
    dict(name="cmssw-release", mode="whole", named=True, bound=True,
         pat=r"^(/cvmfs/cms\.cern\.ch/[^/]+/cms/cmssw/CMSSW_[^/]+)(?:/|$)"),
    dict(name="cms-package-small", mode="whole-small", named=True, traced_only=("rocm", "cudnn", "cuda", "llvm"),
         pat=r"^(/cvmfs/cms\.cern\.ch/[a-z0-9]+_[a-z0-9_]+_gcc\d+/(?:external|lcg|cms)/([^/]+)/[^/]+)(?:/|$)"),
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
# ---------------------------------------------------------------------------------------------------------------------

AT_NAMES = {"openat", "openat2", "newfstatat", "fstatat64", "statx", "faccessat", "faccessat2", "readlinkat", "execveat", "name_to_handle_at"}
PLAIN_NAMES = {"open", "execve", "stat", "lstat", "stat64", "lstat64", "access", "readlink", "chdir", "statfs", "statfs64",
               "getxattr", "lgetxattr", "listxattr", "llistxattr", "utimensat_none"}
LINE = re.compile(r'^(?:\[pid\s+(\d+)\]\s+|(\d+)\s+)?(\w+)\((.*)$')
RESUMED = re.compile(r'^(?:\[pid\s+(\d+)\]\s+|(\d+)\s+)?<\.\.\. (\w+) resumed>.*\)\s+=\s+(-?\d+|\?)')
RET = re.compile(r'\)\s+=\s+(-?\d+|\?)')
ESC = re.compile(r'\\(x[0-9a-fA-F]{2}|[0-7]{1,3}|.)')


def unescape(s):
    if "\\" not in s:
        return s
    simple = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\", "a": "\a", "b": "\b", "f": "\f", "v": "\v"}
    def rep(m):
        g = m.group(1)
        if g[0] == "x": return chr(int(g[1:], 16))
        if g[0].isdigit(): return chr(int(g, 8))
        return simple.get(g, g)
    return ESC.sub(rep, s)


def first_string(args):
    """(dirfd_text, path) from the argument text after 'name(': dirfd is the text before the first quote when it is an *at call."""
    i = args.find('"')
    if i < 0: return None, None
    j = i + 1
    while j < len(args):
        if args[j] == "\\": j += 2; continue
        if args[j] == '"': break
        j += 1
    return args[:i], unescape(args[i + 1:j])


def parse_strace(fh, stats):
    """Yield successful /cvmfs-or-relative paths of one strace file (also unfinished/resumed pairs, per-pid cwd)."""
    pending, cwd = {}, {}
    for line in fh:
        line = line.rstrip("\n")
        if not line or line[0] in "+-": continue
        m = RESUMED.match(line)
        if m:
            pid = m.group(1) or m.group(2) or "0"
            p = pending.pop((pid, m.group(3)), None)
            if p and m.group(4) not in ("?",) and int(m.group(4)) >= 0:
                yield from emit(p[0], p[1], pid, cwd, stats)
            continue
        m = LINE.match(line)
        if not m: continue
        pid = m.group(1) or m.group(2) or "0"
        name, rest = m.group(3), m.group(4)
        if name not in AT_NAMES and name not in PLAIN_NAMES: continue
        pre, path = first_string(rest)
        if path is None: continue
        if name in AT_NAMES and pre and "AT_FDCWD" not in pre and not path.startswith("/"):
            stats["dirfd_relative_skipped"] += 1; continue
        if rest.rstrip().endswith("<unfinished ...>"):
            pending[(pid, name)] = (name, path); continue
        r = RET.search(rest)
        if not r or r.group(1) == "?" or int(r.group(1)) < 0: continue
        yield from emit(name, path, pid, cwd, stats)


def emit(name, path, pid, cwd, stats):
    if not path.startswith("/"):
        base = cwd.get(pid)
        if base is None: stats["relative_skipped"] += 1; return
        path = base + "/" + path
    if name == "chdir": cwd[pid] = path
    yield path


def read_inputs(files, stats):
    paths = []
    for f in files:
        op = gzip.open if f.endswith(".gz") else open
        with op(f, "rt", errors="replace") as fh:
            first = fh.readline(); fh.seek(0)
            plain = first.startswith("/") and "(" not in first
            if plain:
                for l in fh:
                    l = l.rstrip("\n")
                    if l: paths.append(l)
            else:
                paths.extend(parse_strace(fh, stats))
    return paths


class Walker:
    """Physical path resolution with cached lstat/readlink; emits every symlink on the way (rec: (kind, size, ino, target))."""
    def __init__(self, cache):
        self.cache, self.memo, self.nlookup = cache, {}, 0
    def lst(self, p):
        r = self.cache.get(p, 0)
        if r != 0: return r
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
        for e in em + [(real, k[0])]:
            if e not in seen: seen.add(e); out.append(e)
        return real, out


def counters(path, cache):
    """catalog counters of the catalog that holds path: dict or None. One `attr` lookup per directory, cached."""
    if path in cache: return cache[path]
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


def human(b):
    return "unknown" if b is None else f"{b / 1e9:.2f} GB"


def main():
    ap = argparse.ArgumentParser(description="strace outputs -> per-layer lists for build.sh (see the header of this file)")
    ap.add_argument("traces", nargs="+", help="strace outputs or path lists (gzip ok); with --explain: /cvmfs paths")
    ap.add_argument("-o", "--outdir", default="/tmp/%s/ocx-lists/out" % os.environ.get("USER", "user"))
    ap.add_argument("-x", "--exclude", action="append", default=[], metavar="PREFIX", help="leave out every path chain with this prefix (repeatable)")
    ap.add_argument("--max-gb", type=float, default=45.0, help="cap on the total (traced + whole dirs of known size), default 45")
    ap.add_argument("--max-dirs", type=int, default=300, help="cap on whole/sibling directories outside the named releases, default 300")
    ap.add_argument("--layer-gb", type=float, default=8.5, help="warn when a layer is larger (default 8.5)")
    ap.add_argument("--small-gb", type=float, default=1.0, help="whole-small rule: packages below this size are taken whole (default 1)")
    ap.add_argument("--cache", default="/tmp/%s/ocx-lists/statcache.json" % os.environ.get("USER", "user"), help="lstat/readlink/counters cache (reused between runs)")
    ap.add_argument("--arch", help="override the architecture read from the paths")
    ap.add_argument("--no-counters", action="store_true", help="do not call attr: every directory size is unknown")
    ap.add_argument("--no-rules", action="store_true", help="traced files only: ignore the whole/sibling rules (for comparison with a plain trace total)")
    ap.add_argument("--explain", action="store_true", help="print the symlink chain of each given path and exit")
    a = ap.parse_args()

    cache = {}
    if os.path.exists(a.cache):
        try: cache = json.load(open(a.cache))
        except Exception: cache = {}
    ccache = cache.setdefault("__counters__", {})
    lcache = {k: v for k, v in cache.items() if k != "__counters__"}
    W = Walker(lcache)

    def save():
        os.makedirs(os.path.dirname(a.cache) or ".", exist_ok=True)
        lcache["__counters__"] = ccache
        json.dump(lcache, open(a.cache + ".tmp", "w")); os.replace(a.cache + ".tmp", a.cache)
        lcache.pop("__counters__", None)

    if a.explain:
        for p in a.traces:
            real, chain = W.resolve(p)
            print(f"{p}")
            if real is None: print("   -> does not exist or loop"); continue
            for q, k in chain:
                print(f"   {k}  {q}" + (f"  -> {W.lst(q)[3]}" if k == "l" else ""))
        save(); return 0

    stats = collections.Counter()
    raw = read_inputs(a.traces, stats)
    stats["trace_paths"] = len(raw)
    origins, seen = [], set()
    for p in raw:
        if not (p.startswith("/cvmfs/") or p == "/cvmfs"): stats["outside_cvmfs"] += 1; continue
        if p in seen: continue
        seen.add(p); origins.append(p)
    stats["distinct_origins"] = len(origins)

    # architecture from the paths (never fixed in this script)
    nx = sum(1 for p in origins if re.search(r"x86_64|amd64", p)); na = sum(1 for p in origins if re.search(r"aarch64|arm64", p))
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
    chains, skipped = [], []
    for o in origins:
        real, chain = W.resolve(o)
        if real is None: skipped.append(o); continue
        chain = [(q, k) for q, k in chain if q.startswith("/cvmfs/")]
        if not chain: continue
        chains.append((o, "generator" if gen_re.search(o) else None, chain))
    save()
    layers = [n for n, _ in LAYERS]

    # exclusions: a chain with any path under a prefix is dropped as a whole (a link to an excluded file would dangle)
    excl_report = {x: dict(chains=0, files=set(), bytes=0, links=0) for x in a.exclude}
    kept, attributed = [], set()
    for o, ly, chain in chains:
        hit = next((x for x in a.exclude if any(q == x.rstrip("/") or q.startswith(x) for q, _ in chain)), None)
        if hit is None: kept.append((o, ly, chain)); continue
        e = excl_report[hit]; e["chains"] += 1
        for q, k in chain:
            if k == "f" and q not in attributed: e["files"].add(q); attributed.add(q)
            elif k == "l": e["links"] += 1
    kept_files = {q for _, _, ch in kept for q, k in ch if k == "f"}
    for x, e in excl_report.items():
        e["files"] -= kept_files                       # a file still wanted through another path is not removed
        e["bytes"] = sum((W.lst(q) or [0, 0])[1] for q in e["files"])

    # claim entries by layer (in layer order); whole/sibling rules
    entries = {}                                       # path -> (kind, layer)
    wholes, sibs, ext_pending = {}, {}, {}
    rules = [] if a.no_rules else [(r, re.compile(r["pat"])) for r in RULES]
    order = sorted(range(len(kept)), key=lambda i: (kept[i][1] is None, i))   # generator chains claim first
    for i in order:
        o, gly, chain = kept[i]
        for q, k in chain:
            ly = gly or layer_of(q)
            if q not in entries: entries[q] = (k, ly)
            for r, rx in rules:
                if k == "l" or (k == "d" and r["mode"] != "whole"): continue   # a directory alone triggers only the named-release rules
                m = rx.match(q)
                if not m: continue
                mode = r["mode"]
                if mode == "siblings":
                    d = os.path.dirname(q)
                    sibs.setdefault(d, (ly, r["name"]))
                    break
                d = m.group(1)
                if mode == "pydir":
                    if os.path.basename(d) in r["skip"] or not W.is_dir(d): continue
                    wholes.setdefault(d, (ly, r["name"], r)); break
                if mode == "whole":
                    wholes.setdefault(d, (ly, r["name"], r)); break
                if mode == "whole-small":
                    if m.group(2) in r["traced_only"]: continue
                    ext_pending.setdefault(d, (ly, r["name"], r)); break
                break

    # sizes of directories from catalog counters (explicit single lookups); decide whole-small
    def dir_size(d, r):
        """-> dict(regular, symlink, dirs, bytes, how)"""
        c = None if a.no_counters else counters(d, ccache)
        if c and own_catalog(d, c):
            return dict(regular=c["regular"], symlink=c["symlink"], dirs=c["dirs"], bytes=c["bytes"], how="exact")
        if c and r and r.get("bound"):
            return dict(regular=c["regular"], symlink=c["symlink"], dirs=c["dirs"], bytes=c["bytes"], how=f"upper bound (catalog {c['mount']}, all platforms)")
        return dict(regular=None, symlink=None, dirs=None, bytes=None, how="unknown")
    for d, (ly, name, r) in list(ext_pending.items()):
        s = dir_size(d, None)
        if s["how"] == "exact" and s["bytes"] < a.small_gb * 1e9: wholes.setdefault(d, (ly, name, r))
        else: stats["cms_pkg_traced_only"] += 1
    # exclusion applies to whole/sibling directories too
    def excluded(d): return any(d == x.rstrip("/") or d.startswith(x) for x in a.exclude)
    for d in [d for d in wholes if excluded(d)]: del wholes[d]
    for d in [d for d in sibs if excluded(d)]: del sibs[d]
    # outermost directory wins
    def nested(d, group): return any(d != o and d.startswith(o + "/") for o in group)
    for d in [d for d in wholes if nested(d, wholes)]: del wholes[d]
    for d in [d for d in sibs if nested(d, wholes)]: del sibs[d]
    whole_info = {d: dir_size(d, r) for d, (ly, n, r) in wholes.items()}
    sib_info = {d: dir_size(d, None) for d in sibs}
    save()

    # drop entries covered by a whole dir (anything inside) or a sibling dir (direct non-directory children)
    wl = sorted(wholes, key=len)
    def covered(q, k):
        if any(q == d or q.startswith(d + "/") for d in wl): return True
        return k != "d" and os.path.dirname(q) in sibs
    entries = {q: v for q, v in entries.items() if not covered(q, v[0])}

    # per layer counts and bytes (unique inodes)
    per = {n: dict(files=0, links=0, dirs=0, bytes=0) for n in layers}
    inos = set()
    for q, (k, ly) in entries.items():
        P = per[ly]
        if k == "f":
            ino = W.lst(q)[2]
            P["files"] += 1
            if ino not in inos: inos.add(ino); P["bytes"] += W.lst(q)[1]
        elif k == "l": P["links"] += 1
        elif k == "d": P["dirs"] += 1
        else: P["files"] += 1
    wsum = {n: dict(n=0, bytes=0, unknown=0, files=0, bound=0) for n in layers}
    for d, (ly, nm, r) in wholes.items():
        s = whole_info[d]; w = wsum[ly]; w["n"] += 1
        if s["bytes"] is None: w["unknown"] += 1
        else:
            w["bytes"] += s["bytes"]; w["files"] += s["regular"] or 0
            if s["how"].startswith("upper"): w["bound"] += s["bytes"]
    for d, (ly, nm) in sibs.items():      # the catalog of a sibling dir covers its whole subtree, not only the children: never counted
        wsum[ly]["n"] += 1; wsum[ly]["unknown"] += 1
        if sib_info[d]["bytes"] is not None: sib_info[d]["how"] = "catalog of the subtree (upper bound for the children, not counted)"
    total_bytes = sum(per[n]["bytes"] + wsum[n]["bytes"] for n in layers)
    counted = [d for d, (ly, nm, r) in wholes.items() if not r.get("named")] + list(sibs)

    # report
    L = []
    P = L.append
    P(f"architecture {arch}; inputs {', '.join(a.traces)}")
    P(f"trace paths {stats['trace_paths']}, distinct under /cvmfs {stats['distinct_origins']}, outside /cvmfs {stats['outside_cvmfs']}, "
      f"relative paths skipped {stats['relative_skipped']}, dirfd-relative skipped {stats['dirfd_relative_skipped']}, "
      f"not existing {len(skipped)}; lstat lookups this run {W.nlookup}")
    P(f"{'layer':<16}{'files':>9}{'symlinks':>10}{'dirs':>8}{'traced GB':>11}  {'whole/sibling dirs':>19}{'known GB':>10}{'unknown':>9}{'layer GB':>10}")
    tot = collections.Counter()
    for n in layers:
        p, w = per[n], wsum[n]
        if not (p["files"] or p["links"] or p["dirs"] or w["n"]): continue
        lg = (p["bytes"] + w["bytes"]) / 1e9
        P(f"{n:<16}{p['files']:>9}{p['links']:>10}{p['dirs']:>8}{p['bytes']/1e9:>11.2f}  {w['n']:>19}{w['bytes']/1e9:>10.2f}{w['unknown']:>9}{lg:>10.2f}"
          + (f"   (includes {w['bound']/1e9:.2f} GB upper bound: catalog covers all platforms)" if w["bound"] else "")
          + ("   WARNING: above --layer-gb" if lg > a.layer_gb else ""))
        for k2, v in (("files", p["files"]), ("links", p["links"]), ("dirs", p["dirs"]), ("bytes", p["bytes"] + w["bytes"]), ("wdirs", w["n"]), ("unk", w["unknown"])): tot[k2] += v
    P(f"{'TOTAL':<16}{tot['files']:>9}{tot['links']:>10}{tot['dirs']:>8}{'':>11}  {tot['wdirs']:>19}{'':>10}{tot['unk']:>9}{tot['bytes']/1e9:>10.2f}")
    P(f"whole/sibling directories outside the named releases: {len(counted)} (cap {a.max_dirs}); total {tot['bytes']/1e9:.2f} GB (cap {a.max_gb:g}); "
      f"{tot['unk']} directories of unknown size count 0")
    if a.exclude:
        P("exclusions (chains dropped; files and bytes = distinct real files not wanted through another path):")
        for x, e in excl_report.items():
            P(f"  {x}: {e['chains']} traced paths, {len(e['files'])} files, {e['links']} links, {e['bytes']/1e9:.3f} GB removed")
    over = []
    if tot["bytes"] > a.max_gb * 1e9: over.append(f"total {tot['bytes']/1e9:.2f} GB > --max-gb {a.max_gb:g}")
    if len(counted) > a.max_dirs: over.append(f"{len(counted)} whole/sibling directories > --max-dirs {a.max_dirs}")
    if over:
        P("OVER CAP: " + "; ".join(over) + "; no lists written")
        print("\n".join(L)); return 3

    os.makedirs(a.outdir, exist_ok=True)
    for n in layers:
        qs = sorted(q for q, (k, ly) in entries.items() if ly == n)
        if qs: open(os.path.join(a.outdir, n + ".list"), "w").write("\n".join(qs) + "\n")
        else:
            try: os.remove(os.path.join(a.outdir, n + ".list"))
            except OSError: pass
    used = [n for n in layers if os.path.exists(os.path.join(a.outdir, n + ".list")) or wsum[n]["n"]]
    open(os.path.join(a.outdir, "layers.txt"), "w").write("\n".join(used) + "\n")
    def fmt(v): return "unknown" if v is None else str(v)
    with open(os.path.join(a.outdir, "dirs_whole.txt"), "w") as f:
        f.write("# layer\tdir\trule\tregular\tsymlinks\tdirs\tbytes\tsize\n")
        for d in sorted(wholes, key=lambda d: (layers.index(wholes[d][0]), d)):
            ly, nm, r = wholes[d]; s = whole_info[d]
            f.write(f"{ly}\t{d}\t{nm}\t{fmt(s['regular'])}\t{fmt(s['symlink'])}\t{fmt(s['dirs'])}\t{fmt(s['bytes'])}\t{s['how']}\n")
    with open(os.path.join(a.outdir, "dirs_siblings.txt"), "w") as f:
        f.write("# layer\tdir\trule\tregular\tsymlinks\tdirs\tbytes\tsize\n")
        for d in sorted(sibs, key=lambda d: (layers.index(sibs[d][0]), d)):
            ly, nm = sibs[d]; s = sib_info[d]
            f.write(f"{ly}\t{d}\t{nm}\t{fmt(s['regular'])}\t{fmt(s['symlink'])}\t{fmt(s['dirs'])}\t{fmt(s['bytes'])}\t{s['how']}\n")
    open(os.path.join(a.outdir, "excludes.txt"), "w").write("".join(x + "\n" for x in a.exclude))
    open(os.path.join(a.outdir, "arch.txt"), "w").write(arch + "\n")
    open(os.path.join(a.outdir, "skipped.txt"), "w").write("".join(s + "\n" for s in skipped))
    P(f"TOTAL_BYTES {tot['bytes']}")
    open(os.path.join(a.outdir, "summary.txt"), "w").write("\n".join(L) + "\n")
    print("\n".join(L)); print(f"lists written to {a.outdir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
