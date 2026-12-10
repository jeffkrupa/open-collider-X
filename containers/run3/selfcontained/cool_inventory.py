#!/usr/bin/env python
"""Inventory of the ATLAS COOL folders of atlas_cool_folders.txt, read either from the source (the release's default
replicas: Frontier) or from the SQLite copies made by conditions.sh. Runs in the Athena environment (PyCool).

  cool_inventory.py --folders atlas_cool_folders.txt --global-tag OFLCOND-MC23-SDR-RUN3-11-02 --out inv.txt
                    (--source | --sqlite-dir <dir with COOLOFL_<SCHEMA>.db>) [--schemas A,B] [--payload] [--refs refs.txt]

One output line per folder:  schema folder mode tag objects channels [bytes sha1]
  tag      the tag the data is read with: for mode G the tag the global tag resolves to IN THIS DATABASE, for mode T
           the explicit tag of the list, "-" for single-version folders (mode S)
  objects  number of stored objects (IOV x channel) under that tag, all IOVs
  --payload also reads every object: bytes = size of all payload fields, sha1 = digest over (channel, since, until,
           payload) of all objects, order-independent, over the channel ids and names, and over the folder's
           definition (description, field names and types, versioning and payload mode). Equal sha1 from --source
           and --sqlite-dir = identical content as COOL returns it. Binary payloads (coral::Blob) are read byte for
           byte. Not covered: what a reader never gets (insertion times, tags other than the one read).
           --refs writes the POOL file GUIDs referenced by the payloads ("folder GUID" per line).
A folder that is missing, whose tag is missing or which cannot be read gives "ERROR <reason>" in place of the numbers.

  cool_inventory.py --folders atlas_cool_folders.txt --compare <source inventory> <sqlite inventory> [--schemas A,B]
compares the two (no PyCool needed) and exits 0 only if every listed folder is verified; see compare() below.
With --source the script refuses to run where ./sqlite200/ALLP200.db exists: the release's dblookup.xml lists that
cwd-relative file first, so the "source" would silently be the local file.
"""
import argparse, ctypes, hashlib, os, re, struct, sys

p = argparse.ArgumentParser()
p.add_argument('--folders', required=True); p.add_argument('--global-tag'); p.add_argument('--out')
p.add_argument('--source', action='store_true'); p.add_argument('--sqlite-dir')
p.add_argument('--schemas', default=''); p.add_argument('--payload', action='store_true'); p.add_argument('--refs')
p.add_argument('--compare', nargs=2, metavar=('SOURCE_INV', 'SQLITE_INV'))
a = p.parse_args()


def compare():
    """the copy passes if, for every folder of the list: both inventories have it without error, the tag is the one
    the list expects (in the source: the database still resolves as the reference logs did; in the copy: the job will
    resolve the same), objects and channels are equal and not zero, and, where both inventories carry them, payload
    bytes and digest are equal. Needs no PyCool."""
    want = set(a.schemas.split(',')) if a.schemas else None
    def load(path):
        d = {}
        for l in open(path):
            l = l.split()
            if len(l) >= 5: d[l[1]] = l
        return d
    src, cpy = load(a.compare[0]), load(a.compare[1])
    n = ok = nobj = nbytes = deep = 0
    for line in open(a.folders):
        line = line.split('#')[0].split()
        if len(line) != 4 or (want is not None and line[0] not in want): continue
        schema, folder, mode, tag = line; n += 1; why = []
        s, c = src.get(folder), cpy.get(folder)
        for name, x in (('source', s), ('copy', c)):
            if x is None: why.append('not in the %s inventory' % name)
            elif x[4] == 'ERROR': why.append('%s: %s' % (name, ' '.join(x[5:])))
            elif x[3] != tag: why.append('%s tag %s, expected %s' % (name, x[3], tag))
        if not why:
            if s[4] != c[4]: why.append('objects source %s copy %s' % (s[4], c[4]))
            if s[5] != c[5]: why.append('channels source %s copy %s' % (s[5], c[5]))
            if int(c[4]) == 0: why.append('no objects')
            if len(s) >= 8 and len(c) >= 8:
                deep += 1
                if s[6] != c[6] or s[7] != c[7]: why.append('payload differs: source %s bytes %s, copy %s bytes %s' % (s[6], s[7][:12], c[6], c[7][:12]))
            if len(c) >= 8: nbytes += int(c[6])
            nobj += int(c[4])
        if why: print('  FAILED %s %s: %s' % (schema, folder, '; '.join(why)))
        else: ok += 1
    print('cool_inventory compare%s: folders expected %d, verified %d, content compared with the source %d, objects %d, payload bytes %d: %s'
          % (' ' + a.schemas if a.schemas else '', n, ok, deep, nobj, nbytes, 'OK' if ok == n and n else 'FAILED'))
    return 0 if ok == n and n else 1


if a.compare: sys.exit(compare())
if not a.global_tag or not a.out: sys.exit('--global-tag and --out are needed')
if a.source == bool(a.sqlite_dir): sys.exit('give exactly one of --source, --sqlite-dir')
if a.source and os.path.exists('sqlite200/ALLP200.db'): sys.exit('sqlite200/ALLP200.db in the cwd: refusing to call this the source')

from PyCool import cool
svc = cool.DatabaseSvcFactory.databaseService()
GUID = re.compile(rb'\[DB=([0-9A-Fa-f-]{36})\]')
want = set(a.schemas.split(',')) if a.schemas else None
todo = []
for line in open(a.folders):
    line = line.split('#')[0].split()
    if len(line) == 4 and (want is None or line[0] in want): todo.append(line)


# One object -> one byte string, built in C++ (cling, through cppyy): channel, since, until (8 bytes each, little
# endian), then for every field of every payload record an 8-byte length and the value: integers as 8 bytes, Float and
# Double as an 8-byte double, Bool as 1 byte, strings and blobs as their bytes, NULL as one zero byte.
# Why C++: (1) text that is not UTF-8 exists in the database (Latin-1 in /RPC/CABLING/MAP_SCHEMA) and cppyy cannot
# hand it over as str; (2) binary payloads must be read byte for byte; (3) field-by-field access from Python takes
# tens of minutes and GBs of memory on folders with 10^5 objects of several records (/SCT/DAQ/Config/ChipSlim).
CPP = r"""
#include "CoolKernel/IObject.h"
#include "CoolKernel/IRecordIterator.h"
#include "CoolKernel/IRecord.h"
#include "CoolKernel/IField.h"
#include "CoolKernel/StorageType.h"
#include "CoolKernel/types.h"
#include "CoralBase/Blob.h"
#include <stdexcept>
#include <string>
namespace ocx_inv {
  std::string buf; unsigned long long nbytes = 0;
  inline void put(const void* p, unsigned long long n) { buf.append((const char*)&n, 8); if (n) buf.append((const char*)p, n); nbytes += n; }
  template<class T> inline void num(const cool::IField& f) { long long v = (long long) f.data<T>(); put(&v, 8); }
  void rec(const cool::IRecord& r) {
    for (cool::UInt32 i = 0; i < r.size(); ++i) {
      const cool::IField& f = r[i];
      if (f.isNull()) { const char z = 0; put(&z, 1); continue; }
      switch (f.storageType().id()) {
        case cool::StorageType::Bool:   { unsigned char v = f.data<cool::Bool>() ? 1 : 0; put(&v, 1); break; }
        case cool::StorageType::UChar:  num<cool::UChar>(f); break;
        case cool::StorageType::Int16:  num<cool::Int16>(f); break;
        case cool::StorageType::UInt16: num<cool::UInt16>(f); break;
        case cool::StorageType::Int32:  num<cool::Int32>(f); break;
        case cool::StorageType::UInt32: num<cool::UInt32>(f); break;
        case cool::StorageType::UInt63: num<cool::UInt63>(f); break;
        case cool::StorageType::Int64:  num<cool::Int64>(f); break;
        case cool::StorageType::Float:  { double v = f.data<cool::Float>(); put(&v, 8); break; }
        case cool::StorageType::Double: { double v = f.data<cool::Double>(); put(&v, 8); break; }
        case cool::StorageType::String255: case cool::StorageType::String4k: case cool::StorageType::String64k:
        case cool::StorageType::String16M: case cool::StorageType::String128M:
          { const std::string& s = f.data<std::string>(); put(s.data(), s.size()); break; }
        case cool::StorageType::Blob64k: case cool::StorageType::Blob16M: case cool::StorageType::Blob128M:
          { const coral::Blob& b = f.data<coral::Blob>(); put(b.startingAddress(), b.size()); break; }
        default: throw std::runtime_error("cool_inventory: storage type not handled");
      }
    }
  }
  unsigned long long object(const cool::IObject& o, bool vec) {
    buf.clear(); nbytes = 0;
    unsigned long long h[3] = { o.channelId(), o.since(), o.until() }; buf.append((const char*)h, 24);
    if (vec) { cool::IRecordIterator& it = o.payloadIterator(); while (it.goToNext()) rec(it.currentRef()); }
    else rec(o.payload());
    return buf.size();
  }
  unsigned long long addr() { return (unsigned long long) buf.data(); }
  unsigned long long payload_bytes() { return nbytes; }
}
"""
_helper = None
def helper():
    global _helper
    if _helper is None:
        import cppyy
        cppyy.cppdef(CPP); _helper = cppyy.gbl.ocx_inv
    return _helper


dbs = {}; out = open(a.out, 'w'); refs = open(a.refs, 'w') if a.refs else None; nerr = 0
for schema, folder, mode, tag in todo:
    try:
        if schema not in dbs:
            conn = 'COOLOFL_%s/OFLP200' % schema if a.source else 'sqlite://;schema=%s/COOLOFL_%s.db;dbname=OFLP200' % (a.sqlite_dir, schema)
            if not a.source and not os.path.isfile('%s/COOLOFL_%s.db' % (a.sqlite_dir, schema)): raise RuntimeError('no file COOLOFL_%s.db' % schema)
            dbs[schema] = svc.openDatabase(conn, True)
        db = dbs[schema]
        if not db.existsFolder(folder): raise RuntimeError('folder missing')
        f = db.getFolder(folder)
        mv = f.versioningMode() == cool.FolderVersioning.MULTI_VERSION
        if mode == 'S':
            if mv: raise RuntimeError('listed as single-version but is multi-version')
            leaf = ''
        elif mode == 'G':
            try: leaf = str(f.resolveTag(a.global_tag))
            except Exception: raise RuntimeError('global tag does not resolve')
        elif mode == 'T':
            leaf = tag
            if leaf not in [str(t) for t in f.listTags()]: raise RuntimeError('tag %s missing' % leaf)
        else: raise RuntimeError('unknown mode ' + mode)
        nobj = int(f.countObjects(cool.ValidityKeyMin, cool.ValidityKeyMax, cool.ChannelSelection.all(), leaf))
        nchan = len(f.listChannels())
        extra = ''
        if a.payload:
            vec = f.folderSpecification().payloadMode() == cool.PayloadMode.VECTORPAYLOAD
            total = 0; acc = 0; n = 0; guids = set()
            it = f.browseObjects(cool.ValidityKeyMin, cool.ValidityKeyMax, cool.ChannelSelection.all(), leaf)
            H = helper()
            while it.goToNext():
                size = int(H.object(it.currentRef(), vec))
                b = ctypes.string_at(int(H.addr()), size); total += int(H.payload_bytes())
                acc ^= int.from_bytes(hashlib.sha1(b).digest(), 'big'); n += 1
                if refs is not None and b'[DB=' in b: guids.update(g.decode().upper() for g in GUID.findall(b))
            it.close()
            if n != nobj: raise RuntimeError('countObjects %d but %d objects read' % (nobj, n))
            h = hashlib.sha1(b'channel names'); nn = 0                 # channel ids and names are part of the content
            for p in f.listChannelsWithNames():
                try: name = str(p.second).encode('utf-8', 'surrogateescape')
                except UnicodeDecodeError as e: name = e.object
                h.update(struct.pack('<QQ', int(p.first), len(name))); h.update(name); nn += 1
            if nn != nchan: raise RuntimeError('listChannels %d but %d channels with names' % (nchan, nn))
            acc ^= int.from_bytes(h.digest(), 'big')
            # the folder's own definition, which Athena reads too: description (payload type, time-stamp type, address
            # header), field names and types, single or multi version, single or vector payload
            h = hashlib.sha1(b'folder definition'); spec = f.payloadSpecification()
            parts = [str(f.description()), 'MV' if mv else 'SV', 'vector' if vec else 'single']
            parts += ['%s:%s' % (spec[i].name(), spec[i].storageType().name()) for i in range(int(spec.size()))]
            for s in parts:
                s = s.encode('utf-8', 'surrogateescape'); h.update(struct.pack('<Q', len(s))); h.update(s)
            acc ^= int.from_bytes(h.digest(), 'big')
            extra = ' %d %040x' % (total, acc)
            if refs is not None:
                for g in sorted(guids): refs.write('%s %s\n' % (folder, g))
        out.write('%s %s %s %s %d %d%s\n' % (schema, folder, mode, leaf or '-', nobj, nchan, extra))
    except Exception as e:
        nerr += 1
        out.write('%s %s %s %s ERROR %s\n' % (schema, folder, mode, tag, str(e).replace('\n', ' ')[:200]))
    out.flush()
out.close()
if refs is not None: refs.close()
print('cool_inventory: %d folders, %d errors -> %s' % (len(todo), nerr, a.out))
sys.exit(1 if nerr else 0)
