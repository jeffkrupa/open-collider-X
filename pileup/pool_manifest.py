#!/usr/bin/env python3
"""pool_manifest.py <dir> [--tool NAME] [--repo DIR]

Writes <dir>/pool_manifest.txt: the number of events and of bytes of every pileup-pool file in <dir>, so that the pileup
preflight (scripts/common.sh check_pool_floor, run before anything runs) can check the pool floors without opening a ROOT file.
Needs python3 with ROOT (the pinned LCG view, or the CMSSW environment); no experiment software: only the number of entries of
CollectionTree (ATLAS HITS) and Events (CMS GEN-SIM) is read. Written by pileup/build_pool.sh (one per pool job directory) and
pileup/split_cms_pool.sh (one for the new pool); for a pool that has none: pileup/pool_manifest.sh <pool dir>.

The files are found as atlas/run_atlas.sh and cms/run_cms.sh take them (scripts/common.sh pool_files): <dir>/atlas/HITS.pool.root
and <dir>/cms/step1_gensim.root if they are there and not empty, else every <dir>/*/atlas/HITS.pool.root and
<dir>/*/cms/step1_gensim.root, in sorted order. Format (lines starting with # are comments):

    # pool_manifest.txt of <dir>: written by <tool>, repository <commit>, <UTC time>
    # <detector> <events> <bytes> <path relative to this file's directory>
    atlas 250 1234567890 seed100001/atlas/HITS.pool.root
    cms 3 1234567 seed100001_00000/cms/step1_gensim.root
    ...
    # total atlas <events> events in <files> files, largest file <events>
    # total cms <events> events in <files> files, largest file <events>

A file that is rewritten afterwards no longer has the size of its line: the reader then treats it as not in the manifest.
"""
import argparse, datetime, glob, os, subprocess, sys

FILES = {"atlas": ("atlas/HITS.pool.root", "CollectionTree"), "cms": ("cms/step1_gensim.root", "Events")}


def pool_files(d, det):
    rel = FILES[det][0]; top = os.path.join(d, rel)
    if os.path.isfile(top) and os.path.getsize(top) > 0: return [top]
    return sorted(glob.glob(os.path.join(d, "*", rel)), key=lambda p: p.encode())   # LC_ALL=C order


def entries(path, tree):
    import ROOT
    ROOT.gROOT.SetBatch(True); ROOT.gErrorIgnoreLevel = ROOT.kError
    f = ROOT.TFile.Open(path)
    if not f or f.IsZombie(): raise RuntimeError(f"cannot open {path}")
    t = f.Get(tree)
    if not t: raise RuntimeError(f"no tree {tree} in {path}")
    n = int(t.GetEntries()); f.Close(); return n


def commit(repo):
    try:
        c = subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"], capture_output=True, text=True, timeout=60).stdout.strip()
        if c:
            dirty = subprocess.run(["git", "-C", repo, "status", "--porcelain", "--untracked-files=no"], capture_output=True, text=True, timeout=60).stdout.strip()
            return c + (" (uncommitted changes)" if dirty else "")
    except Exception: pass
    try:   # a repository tarball (condor/make_tarball.sh) has no .git but a PROVENANCE file
        for line in open(os.path.join(repo, "PROVENANCE")):
            if line.startswith("commit:"): return line.split(":", 1)[1].strip() + " (PROVENANCE)"
    except OSError: pass
    return "unknown"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dir"); ap.add_argument("--tool", default="pileup/pool_manifest.py")
    ap.add_argument("--repo", default=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    a = ap.parse_args()
    d = os.path.abspath(a.dir); rows = []
    for det, (rel, tree) in FILES.items():
        for f in pool_files(d, det): rows.append((det, entries(f, tree), os.path.getsize(f), os.path.relpath(f, d)))
    if not rows: print(f"[pool_manifest] no pool file in {d} (atlas/HITS.pool.root, cms/step1_gensim.root, or */...)"); return 1
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    out = [f"# pool_manifest.txt of {d}: written by {a.tool}, repository {commit(a.repo)}, {now}",
           "# <detector> <events> <bytes> <path relative to this file's directory>"]
    out += [f"{det} {n} {b} {p}" for det, n, b, p in rows]
    for det in FILES:
        ns = [n for x, n, _, _ in rows if x == det]
        if ns: out.append(f"# total {det} {sum(ns)} events in {len(ns)} files, largest file {max(ns)}")
    tmp = os.path.join(d, "pool_manifest.txt.part")
    with open(tmp, "w") as fh: fh.write("\n".join(out) + "\n")
    os.replace(tmp, os.path.join(d, "pool_manifest.txt"))
    for line in out[2 + len(rows):]: print(f"[pool_manifest] {d}: {line[2:]}")
    return 0


if __name__ == "__main__": sys.exit(main())
