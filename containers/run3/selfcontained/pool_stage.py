#!/usr/bin/env python3
"""Stage the ATLAS POOL conditions payload files that the jobs open, and the POOL file catalog.

  pool_stage.py --refs <refs file>... --dest <dir standing for /cvmfs/atlas-condb.cern.ch> --list <poolfiles.txt>
                [--direct <file with GUIDs>] [--must-have <file with absolute paths>]
                [--catalog /cvmfs/atlas-condb.cern.ch/repo/conditions/poolcond/PoolFileCatalog.xml]
                [--max-bytes N] [--check-only]

Two kinds of file are staged:
  refs files  lines "folder GUID" written by cool_inventory.py --payload --refs from the SQLite copies: every POOL
              file a copied COOL folder references, all IOVs of the copied tags.
  --direct    GUIDs the job configuration names itself, without any COOL folder (CondProxyProvider "Inputs: FID:<GUID>";
              containers/run3/selfcontained/atlas_pool_files_direct.txt). COOL cannot tell about these.
Each GUID is looked up in the catalog; its physical file is read by explicit path (no directory is listed or searched)
and copied to <dest>/<path below /cvmfs/atlas-condb.cern.ch>; the catalog itself is copied unchanged to
<dest>/repo/conditions/poolcond/PoolFileCatalog.xml. In the image these go to their absolute /cvmfs/atlas-condb.cern.ch
paths: the catalog names absolute paths, and asetup points ATLAS_POOLCOND_PATH there.
--list gets one line per file: "<relative path> <bytes> <GUID> <folder,folder,...|direct>", written only if all checks
pass. --must-have: paths that a traced run opened (atlas_pool_files_seen.txt); each must be in the staged set: this
is the test that the two sources above are complete. --check-only: copy nothing, verify an existing <dest> against --list.
Exit code 1 if a GUID is not in the catalog, a file cannot be read, a staged file is not byte for byte the source
file, a must-have file is not staged, or the total exceeds --max-bytes.
"""
import argparse, collections, filecmp, os, re, shutil, sys

ROOT = '/cvmfs/atlas-condb.cern.ch/'
CAT_REL = 'repo/conditions/poolcond/PoolFileCatalog.xml'


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--refs', nargs='*', default=[]); p.add_argument('--dest', required=True); p.add_argument('--list', required=True)
    p.add_argument('--direct'); p.add_argument('--must-have'); p.add_argument('--catalog', default=ROOT + CAT_REL)
    p.add_argument('--max-bytes', type=int, default=3 * 1024**3); p.add_argument('--check-only', action='store_true')
    a = p.parse_args()
    bad = []

    if a.check_only:
        n = tot = 0
        for line in open(a.list):
            rel, size = line.split()[:2]
            f = os.path.join(a.dest, rel)
            if not os.path.isfile(f) or os.path.getsize(f) != int(size): bad.append('missing or wrong size: ' + rel)
            n += 1; tot += int(size)
        if not os.path.isfile(os.path.join(a.dest, CAT_REL)): bad.append('no catalog')
        print('pool_stage: check of %d files, %d bytes: %s' % (n, tot, 'OK' if not bad else 'FAILED'))
        for b in bad: print('  ' + b)
        return 1 if bad else 0

    folders = collections.defaultdict(set)
    for r in a.refs:
        for line in open(r):
            f, g = line.split(); folders[g.upper()].add(f)
    ncool = len(folders); ndirect = 0
    if a.direct:
        for line in open(a.direct):
            line = line.split('#')[0].split()
            if line: folders[line[0].upper()].add('direct'); ndirect += 1
    cat = open(a.catalog, encoding='utf-8', errors='replace').read()
    pfn = {}
    for m in re.finditer(r'<File ID="([0-9A-Fa-f-]{36})">\s*<physical>\s*<pfn [^>]*name="([^"]+)"', cat):
        pfn[m.group(1).upper()] = m.group(2)
    print('pool_stage: catalog %s: %d files; GUIDs referenced by the copied folders: %d; named directly by the job configuration: %d; distinct: %d'
          % (a.catalog, len(pfn), ncool, ndirect, len(folders)))

    todo = {}
    for g in sorted(folders):
        if g not in pfn: bad.append('GUID %s (%s) is not in the catalog' % (g, ','.join(sorted(folders[g])))); continue
        path = re.sub('/+', '/', pfn[g])
        if not path.startswith(ROOT): bad.append('GUID %s: catalog path %s is not below %s' % (g, path, ROOT)); continue
        if path in todo: bad.append('GUIDs %s and %s name the same file %s' % (todo[path], g, path)); continue
        todo[path] = g
    total = 0; sizes = {}
    for path in sorted(todo):
        try: sizes[path] = os.path.getsize(path); total += sizes[path]
        except OSError as e: bad.append('cannot read %s: %s' % (path, e))
    print('pool_stage: %d files, %d bytes to stage' % (len(sizes), total))
    if total > a.max_bytes: bad.append('total %d bytes exceeds --max-bytes %d: nothing copied' % (total, a.max_bytes))
    staged = set(todo) | {ROOT + CAT_REL}
    if a.must_have:
        want = [re.sub('/+', '/', l.strip()) for l in open(a.must_have) if l.strip() and not l.startswith('#')]
        miss = [w for w in want if w not in staged]
        print('pool_stage: files a traced run opened: %d, of which in the set to stage: %d' % (len(want), len(want) - len(miss)))
        bad += ['opened by a traced run, but neither referenced by a copied folder nor listed as direct: ' + m for m in miss]
    if bad:
        for b in bad: print('  FAILED: ' + b)
        print('pool_stage: FAILED, nothing copied'); return 1

    os.makedirs(os.path.join(a.dest, os.path.dirname(CAT_REL)), exist_ok=True)
    shutil.copyfile(a.catalog, os.path.join(a.dest, CAT_REL))
    if not filecmp.cmp(a.catalog, os.path.join(a.dest, CAT_REL), shallow=False): bad.append('staged catalog differs from the source')
    copied = kept = 0; lines = []
    for path in sorted(sizes):
        rel = path[len(ROOT):]; dst = os.path.join(a.dest, rel)
        if not (os.path.isfile(dst) and os.path.getsize(dst) == sizes[path]):
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copyfile(path, dst + '.part'); os.replace(dst + '.part', dst); copied += 1
        else: kept += 1
        if os.path.getsize(dst) != sizes[path] or not filecmp.cmp(path, dst, shallow=False): bad.append('staged copy differs from the source: ' + rel)
        lines.append('%s %d %s %s\n' % (rel, sizes[path], todo[path], ','.join(sorted(folders[todo[path]]))))
    print('pool_stage: copied %d, already there %d, catalog %d bytes: %s' % (copied, kept, os.path.getsize(os.path.join(a.dest, CAT_REL)), 'OK' if not bad else 'FAILED'))
    for b in bad: print('  FAILED: ' + b)
    if bad: return 1
    with open(a.list + '.tmp', 'w') as out: out.writelines(lines)
    os.replace(a.list + '.tmp', a.list)
    return 0


if __name__ == '__main__':
    sys.exit(main())
