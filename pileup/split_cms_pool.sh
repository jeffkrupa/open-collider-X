#!/bin/bash
# Re-split the CMS files of a pileup pool into files of a few events. Nothing is simulated: the events are copied.
#
#   pileup/split_cms_pool.sh <pool dir> <new pool dir> [events per file, default 3] [ZSTD|LZMA, default ZSTD]
#   e.g. pileup/split_cms_pool.sh /data/pool /data/pool_split           # files of 3 events, ZSTD
#        pileup/split_cms_pool.sh /data/pool /data/pool_split5 5 LZMA
#
# Why: the CMS mixer of cms/run_cms.sh (classical mixing) picks a pool FILE at random and reads all of its events, from an
# entry drawn at random round to that entry again, before it picks the next file. The events of one file therefore always
# come together and in the same order, and two signal events that read the same file get the same pileup from it. The
# reader has no option that changes this; the size of the files is the only handle: with files of N events two events
# share at most N consecutive pool events per file they have in common.
#
# <pool dir>      what MULTIDET_PILEUP_POOL takes: one job directory of pileup/build_pool.sh (<pool dir>/cms/step1_gensim.root)
#                 or a directory of them (<pool dir>/<job>/cms/step1_gensim.root, in sorted order). It is only read.
# <new pool dir>  must be empty or absent. Written there, and usable as MULTIDET_PILEUP_POOL for both chains:
#                   <job>_<kkkkk>/cms/step1_gensim.root   events k*N+1 .. (k+1)*N of the job's file, in the file's order (the last
#                                                         file of a job holds what is left); sorted order = the pool's order
#                   <job>/atlas/HITS.pool.root            the ATLAS file of the job, when the pool has one: a hard link, or a
#                                                         copy when the two directories are on different filesystems. The ATLAS
#                                                         reader does not work file by file: its files stay as they are.
#                   cms_split.json, cms_split_inputs.txt  the summary of the check below; "<job> <file> <events>" per input file
#                   cms_split_chain.sh, log/              the commands as run, and one cmsRun log per output file
#                   pool_manifest.txt                     events and bytes of every file of the new pool (pileup/pool_manifest.py),
#                                                         what the pileup preflight reads to check the floors
# Compression     of the new files (pileup/split_cms_pool_cfg.py): ZSTD level 4 (the default of the release's output module)
#                 unless LZMA is asked for; LZMA level 1 is what the pool's own production step writes (event content
#                 RAWSIM). Not a physics setting: the events are the same with either (compared on a test pool,
#                 2026-12-11: numbers and exact sums of the simulated tracks, vertices and hits of 500 of 500 events equal
#                 to the originals' in files of 3, for both; the check below compares the identities only). What the default
#                 changes against the pool as produced: the files are packed differently, take 7.6% more disk than the
#                 same files in LZMA, and are much cheaper to read, which is what a pool file is for (a job of 200 events
#                 reads about 140,000 pool events): step 2 of such a job took 37 and 39% less CPU with ZSTD than with LZMA
#                 in files of 3 (two seeds, same signal file, one node), 30 to 31% less than with the pool as produced.
# SPLIT_JOBS      copy jobs running at a time (default 4). One cmsRun per output file.
#
# Check (the tool fails, exit status 1, if it does not hold): the identities (run, luminosity block, event) of the new files, read
# back in sorted order with pileup/pool_ids.py's reader, are exactly those of the input files in their order; no new file
# holds more than N events; every new file has the ROOT compression setting asked for (201 LZMA, 504 ZSTD).
# Runs in the CMSSW work area of cms/run_cms.sh (CMS_WORK_AREA, default cms/build; built by cms/build.sh if missing), inside
# the cmssw-el9 wrapper. Only A-Za-z0-9_./+=- in the paths (they are written into the chain scripts unquoted).
set -eo pipefail
IN="${1:?pool directory (what MULTIDET_PILEUP_POOL takes)}"; NEW="${2:?new pool directory (empty or absent)}"; PER="${3:-3}"; COMP="${4:-ZSTD}"
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source "${REPO}/config/versions.env"; source "${REPO}/scripts/common.sh"
JOBS="${SPLIT_JOBS:-4}"
case "${PER}" in ""|*[!0-9]*|0) echo "[split] events per file '${PER}': a positive integer"; exit 1;; esac
case "${JOBS}" in ""|*[!0-9]*|0) echo "[split] SPLIT_JOBS='${JOBS}': a positive integer"; exit 1;; esac
case "${COMP}" in LZMA|ZSTD) ;; *) echo "[split] compression '${COMP}': LZMA or ZSTD"; exit 1;; esac
[ -d "${IN}" ] || { echo "[split] ${IN} is not a directory"; exit 1; }
IN="$(cd "${IN}" && pwd)"
# the input files, "<job> <file>" per line, in the order cms/run_cms.sh takes them
if [ -s "${IN}/cms/step1_gensim.root" ]; then LIST="$(basename "${IN}") ${IN}/cms/step1_gensim.root"
else LIST="$({ ls "${IN}"/*/cms/step1_gensim.root 2>/dev/null || true; } | LC_ALL=C sort | while IFS= read -r f; do d="${f%/cms/step1_gensim.root}"; echo "${d##*/} ${f}"; done)"; fi
[ -n "${LIST}" ] || { echo "[split] no cms/step1_gensim.root or */cms/step1_gensim.root in ${IN}"; exit 1; }
mkdirp "${NEW}"; NEW="$(cd "${NEW}" && pwd)"
[ -z "$(ls -A "${NEW}")" ] || { echo "[split] ${NEW} is not empty"; exit 1; }
check_pool_paths split "${IN}" "${NEW}" || exit 1
while read -r job f; do check_pool_paths split "${f}" || exit 1; done <<< "${LIST}"
WORK="${CMS_WORK_AREA:-${REPO}/cms/build}"
[ -d "${WORK}/${CMSSW_RELEASE}/src/HepMCTools" ] || bash "${REPO}/cms/build.sh"
WORK="$(cd "${WORK}" && pwd)"
echo "${LIST}" > "${NEW}/cms_split_inputs.txt"
echo "[split] $(wc -l < "${NEW}/cms_split_inputs.txt") CMS pool file(s) of ${IN} -> ${NEW}, files of ${PER} events, ${COMP}, ${JOBS} copy jobs at a time"

# the ATLAS files: linked (same filesystem) or copied, under the name of their job
while read -r job f; do
  a="${f%/cms/step1_gensim.root}/atlas/HITS.pool.root"; [ -s "${a}" ] || continue
  mkdir -p "${NEW}/${job}/atlas"; ln "${a}" "${NEW}/${job}/atlas/HITS.pool.root" 2>/dev/null || cp "${a}" "${NEW}/${job}/atlas/HITS.pool.root"
  echo "[split] ATLAS file of ${job}: ${NEW}/${job}/atlas/HITS.pool.root"
done <<< "${LIST}"

# The inner script runs in the CMSSW environment. It is written next to the results so that the commands used are kept.
cat > "${NEW}/cms_split_chain.sh" <<INNER
#!/bin/bash
set -eo pipefail
source /cvmfs/cms.cern.ch/cmsset_default.sh
export SCRAM_ARCH=${SCRAM_ARCH}
cd "${WORK}/${CMSSW_RELEASE}/src" && eval \$(scram runtime -sh)
cd "${NEW}"; mkdir -p log
echo "[split] \$CMSSW_VERSION (\$SCRAM_ARCH) on \$(hostname), \$(date)"
# events of every input file: "<job> <file> <events>"
python3 - "${REPO}" <<'PY'
import sys
sys.path.insert(0, sys.argv[1] + "/pileup"); from pool_ids import read, CMS_EXPRS
rows = [l.split() for l in open("cms_split_inputs.txt") if l.strip()]
open("cms_split_inputs.txt", "w").write("".join(f"{job} {f} {len(read(f, 'Events', CMS_EXPRS))}\n" for job, f in rows))
PY
while read -r job file n; do
  k=0; skip=0
  while [ \$skip -lt \$n ]; do
    d=\$(printf '%s_%05d' "\$job" \$k); mkdir -p "\$d/cms"
    ( cmsRun "${REPO}/pileup/split_cms_pool_cfg.py" "\$file" "\$d/cms/step1_gensim.root" \$skip ${PER} ${COMP} > "log/\$d.log" 2>&1 \\
        || { echo "[split] FAILED \$d (see ${NEW}/log/\$d.log)"; touch log/FAILED; } ) &
    k=\$((k + 1)); skip=\$((skip + ${PER}))
    while [ \$(jobs -rp | wc -l) -ge ${JOBS} ]; do wait -n || true; done
  done
done < cms_split_inputs.txt
wait
[ ! -e log/FAILED ] || { echo "[split] at least one copy job failed"; exit 1; }
echo "[split] copies done, \$(date); reading them back"
python3 - "${REPO}" ${PER} ${COMP} "${IN}" <<'PY'
import glob, json, os, sys
import ROOT
sys.path.insert(0, sys.argv[1] + "/pileup"); from pool_ids import read, CMS_EXPRS
per, comp, pool = int(sys.argv[2]), sys.argv[3], sys.argv[4]; setting = {"LZMA": 201, "ZSTD": 504}[comp]
inputs = [l.split() for l in open("cms_split_inputs.txt") if l.strip()]
want = []; bytes_in = 0
for job, f, n in inputs: want += read(f, "Events", CMS_EXPRS); bytes_in += os.path.getsize(f)
outs = sorted(glob.glob("*/cms/step1_gensim.root")); got = []; sizes = []; bytes_out = 0; settings = set()   # sorted(): the order of LC_ALL=C sort
for f in outs:
    ids = read(f, "Events", CMS_EXPRS); got += ids; sizes.append(len(ids)); bytes_out += os.path.getsize(f)
    t = ROOT.TFile.Open(f); settings.add(int(t.GetCompressionSettings())); t.Close()
problems = []
if got != want: problems.append(f"the {len(got)} events of the new files, in sorted order, are not the {len(want)} events of the pool in its order")
if len(set(want)) != len(want): problems.append(f"the pool holds {len(want) - len(set(want))} repeated event identities")
if sizes and max(sizes) > per: problems.append(f"a new file holds {max(sizes)} events, more than {per}")
if settings != {setting}: problems.append(f"ROOT compression settings {sorted(settings)}, expected {setting} ({comp})")
out = {"pool": pool, "new_pool": os.getcwd(),
       "events_per_file": per, "compression": comp, "root_compression_settings": sorted(settings), "input_files": len(inputs), "files": len(outs),
       "events": len(got), "files_with_fewer_events": sum(1 for s in sizes if s < per), "bytes_in": bytes_in, "bytes_out": bytes_out,
       "bytes_per_event_in": bytes_in / max(len(want), 1), "bytes_per_event_out": bytes_out / max(len(got), 1), "problems": problems}
open("cms_split.json", "w").write(json.dumps(out, indent=1) + "\n")
print(f"[split] {len(outs)} files, {len(got)} events, {bytes_out} bytes ({out['bytes_per_event_out']:.0f} per event; the pool: {out['bytes_per_event_in']:.0f}), ROOT compression {sorted(settings)}")
for p in problems: print(f"[split] MISMATCH {p}")
if not problems: print("[split] same events in the same order as the pool")
sys.exit(1 if problems else 0)
PY
# the manifest of the new pool (events and bytes per file, pool_manifest.txt; read by the pileup preflight, scripts/common.sh)
python3 "${REPO}/pileup/pool_manifest.py" "${NEW}" --tool pileup/split_cms_pool.sh --repo "${REPO}"
echo "[split] done: \$(date)"
INNER
chmod +x "${NEW}/cms_split_chain.sh"
el9_exec cms "${NEW}" "${NEW}/cms_split_chain.sh" "${REPO}" "${IN}" "${NEW}"   # the cmssw-el9 wrapper; MULTIDET_NATIVE=1: directly (scripts/common.sh)
