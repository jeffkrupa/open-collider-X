#!/usr/bin/env python3
"""Compare what two ATLAS runs read from the conditions database, from their Athena step logs.

  compare_iovdb.py <dir A> <dir B> [--label-a ref --label-b new] [--steps EVNTtoHITS,HITtoRDO,RAWtoALL,Derivation]

Each directory holds log.<step> of one run (e.g. reference/x86_64/ttbar_13p6TeV/seed150000/atlas). Per step, taken
from the IOVDbSvc summary at the end of the job and from the tag-resolution lines:
  - the list of folders,
  - per folder: payload type, objects / channels / bytes read, and the tag the global tag was resolved to.
The number of database reads ("db-read n/m") is printed but not compared: it depends on how many events and IOVs the
job crossed, not on where the conditions came from.
Exit code 0 if every step has the same folders with the same type, objects, channels, bytes and resolved tag; 1 if
anything differs; 2 if a log is missing or has no IOVDbSvc summary (a job that died early has none).
"""
import argparse, os, re, sys

FOLDER = re.compile(r'IOVDbFolder\s.*INFO Folder (\S+) \((\w+)\) db-read (\d+)/(\d+) objs/chan/bytes (\d+)/(\d+)/(\d+)')
HVS = re.compile(r'IOVDbFolder\s.*INFO HVS tag (\S+) resolved to (\S+) for folder (\S+)')
TOTAL = re.compile(r'IOVDbSvc\s.*INFO Total payload read from IOVDb: (\d+) bytes')


def read(path):
    folders, tags, total = {}, {}, None
    with open(path, errors='replace') as f:
        for line in f:
            if 'IOVDb' not in line: continue
            m = FOLDER.search(line)
            if m:
                folders[m.group(1)] = dict(type=m.group(2), reads='%s/%s' % (m.group(3), m.group(4)),
                                           objs=int(m.group(5)), chan=int(m.group(6)), bytes=int(m.group(7)))
                continue
            m = HVS.search(line)
            if m: tags[m.group(3)] = (m.group(1), m.group(2)); continue
            m = TOTAL.search(line)
            if m: total = int(m.group(1))
    return folders, tags, total


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('a'); p.add_argument('b')
    p.add_argument('--label-a', default='A'); p.add_argument('--label-b', default='B')
    p.add_argument('--steps', default='EVNTtoHITS,HITtoRDO,RAWtoALL,Derivation')
    p.add_argument('--all', action='store_true', help='print every folder, not only the differing ones')
    a = p.parse_args()
    rc = 0
    for step in a.steps.split(','):
        pa, pb = os.path.join(a.a, 'log.' + step), os.path.join(a.b, 'log.' + step)
        if not (os.path.isfile(pa) and os.path.isfile(pb)):
            print('%-11s MISSING LOG (%s: %s, %s: %s)' % (step, a.label_a, os.path.isfile(pa), a.label_b, os.path.isfile(pb))); rc = max(rc, 2); continue
        fa, ta, tota = read(pa); fb, tb, totb = read(pb)
        if not fa or not fb:
            print('%-11s NO IOVDbSvc SUMMARY (%s: %d folders, %s: %d folders)' % (step, a.label_a, len(fa), a.label_b, len(fb))); rc = max(rc, 2); continue
        only_a, only_b = sorted(set(fa) - set(fb)), sorted(set(fb) - set(fa))
        diff, same, reads = [], 0, 0
        for f in sorted(set(fa) & set(fb)):
            x, y = fa[f], fb[f]
            what = [k for k in ('type', 'objs', 'chan', 'bytes') if x[k] != y[k]]
            if ta.get(f) != tb.get(f): what.append('tag')
            if x['reads'] != y['reads']: reads += 1
            if what: diff.append((f, what, x, y, ta.get(f), tb.get(f)))
            else: same += 1
            if a.all: print('   %s %s %s %d/%d/%d tag %s | %s %d/%d/%d tag %s%s' % (step, f, x['type'], x['objs'], x['chan'], x['bytes'], (ta.get(f) or ('', '-'))[1],
                                                                              y['type'], y['objs'], y['chan'], y['bytes'], (tb.get(f) or ('', '-'))[1], '   <-- ' + ','.join(what) if what else ''))
        ntag = sum(1 for f in set(fa) & set(fb) if f in ta or f in tb)
        print('%-11s folders %s %d, %s %d; identical (type, objs, chan, bytes, resolved tag) %d; differing %d; only in %s %d; only in %s %d; '
              'with a resolved tag %d; db-read counters differing %d; total bytes %s / %s'
              % (step, a.label_a, len(fa), a.label_b, len(fb), same, len(diff), a.label_a, len(only_a), a.label_b, len(only_b), ntag, reads, tota, totb))
        for f in only_a: print('   only in %s: %s' % (a.label_a, f))
        for f in only_b: print('   only in %s: %s' % (a.label_b, f))
        for f, what, x, y, tx, ty in diff:
            print('   DIFF %s [%s]: %s %s %d/%d/%d reads %s tag %s | %s %s %d/%d/%d reads %s tag %s'
                  % (f, ','.join(what), a.label_a, x['type'], x['objs'], x['chan'], x['bytes'], x['reads'], tx and tx[1],
                     a.label_b, y['type'], y['objs'], y['chan'], y['bytes'], y['reads'], ty and ty[1]))
        if only_a or only_b or diff: rc = max(rc, 1)
    return rc


if __name__ == '__main__':
    sys.exit(main())
