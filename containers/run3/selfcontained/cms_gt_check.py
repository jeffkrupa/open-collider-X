#!/usr/bin/env python3
"""Verify by content the SQLite copy of a CMS global tag made with `conddb copy` (plain python3, no CMSSW needed).

  cms_gt_check.py <gt.db> <global tag> [--extra-tag TAG]... [--source-list <file>] [--summary <file>]

Checks, all on the file itself:
  - the global tag is there, and every (record, label, tag) of its map has the tag, at least one IOV, and every IOV's
    payload; no IOV of a global-tag tag is newer than the copy's snapshot time (it would be invisible to cmsRun);
  - every --extra-tag (tags read by an ESSource of their own, outside the global tag) has an IOV and its payload;
  - every payload's bytes give its hash, sha1(object type + data): the content is what the source named.
With --source-list (the output of `conddb --db pro list <global tag>` at the source, log lines dropped): the
record / label / tag table must be the same, line for line.
Exit code 0 only if all checks pass. Prints the counts; --summary writes them as "key value" lines.
"""
import argparse, hashlib, os, sqlite3, sys


def main():
    p = argparse.ArgumentParser()
    p.add_argument('db'); p.add_argument('gt'); p.add_argument('--extra-tag', action='append', default=[])
    p.add_argument('--source-list'); p.add_argument('--summary')
    a = p.parse_args()
    bad = []
    db = sqlite3.connect('file:%s?mode=ro' % os.path.abspath(a.db), uri=True)
    q = lambda s, *x: db.execute(s, x).fetchall()
    gt = q('select name, snapshot_time from GLOBAL_TAG where name=?', a.gt)
    if not gt: print('FAILED: global tag %s is not in %s' % (a.gt, a.db)); return 1
    snap = gt[0][1]
    gmap = q('select record, label, tag_name from GLOBAL_TAG_MAP where global_tag_name=? order by record, label', a.gt)
    tags = sorted({t for _, _, t in gmap})
    have = {r[0] for r in q('select name from TAG')}
    niov = dict(q('select tag_name, count(*) from IOV group by tag_name'))
    for t in tags + a.extra_tag:
        if t not in have: bad.append('tag %s missing' % t)
        elif not niov.get(t): bad.append('tag %s has no IOV' % t)
    orphan = q('select count(*) from IOV where payload_hash not in (select hash from PAYLOAD)')[0][0]
    if orphan: bad.append('%d IOVs without their payload' % orphan)
    late = q('select count(*) from IOV where tag_name in (select tag_name from GLOBAL_TAG_MAP where global_tag_name=?) and insertion_time > ?', a.gt, snap)[0][0]
    if late: bad.append('%d IOVs of global-tag tags are newer than the snapshot time %s' % (late, snap))
    npay = nbytes = wrong = empty = 0
    for h, t, d in db.execute('select hash, object_type, data from PAYLOAD'):
        npay += 1; nbytes += len(d); empty += (len(d) == 0)
        if hashlib.sha1(t.encode() + d).hexdigest() != h: wrong += 1
    if wrong: bad.append('%d payloads whose bytes do not give their hash' % wrong)
    if empty: bad.append('%d empty payloads' % empty)
    if a.source_list:
        def table(lines): return [tuple(l.split()) for l in lines if l.strip() and not l.startswith('[') and not l.startswith('---') and not l.startswith('Record')]
        src = table(open(a.source_list))
        mine = [(r, l, t) for r, l, t in gmap]
        if sorted(src) != sorted(mine): bad.append('record/label/tag table differs from the source list (%d against %d entries)' % (len(src), len(mine)))
    s = dict(global_tag=a.gt, map_entries=len(gmap), tags=len(tags), extra_tags=len(a.extra_tag), iovs=sum(niov.values()), payloads=npay,
             payload_bytes=nbytes, file_bytes=os.path.getsize(a.db), snapshot_time=snap.replace(' ', 'T'), failed=len(bad))
    print('cms_gt_check: %s: %d map entries, %d tags (+%d extra), %d IOVs, %d payloads, %d payload bytes, hashes %s: %s'
          % (a.gt, s['map_entries'], s['tags'], s['extra_tags'], s['iovs'], npay, nbytes, 'all match' if not wrong else '%d WRONG' % wrong, 'OK' if not bad else 'FAILED'))
    for b in bad: print('  FAILED: ' + b)
    if a.summary:
        with open(a.summary, 'w') as o:
            for k, v in s.items(): o.write('%s %s\n' % (k, v))
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
