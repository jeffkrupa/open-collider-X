#!/bin/bash
# The half of pileup/nersc_pool.sbatch that runs inside the Run 3 job image (containers/run3, the thin image with /cvmfs from
# the host), from the image's own repository. The sbatch starts it with --entrypoint /bin/bash: the image's entry point runs
# condor/job.sh only and is not changed for this. Not meant to be called by hand; the sbatch's header has the knobs.
#
#   nersc_pool.sh task   <card> <seed> <nevents> <job dir>         one pool job: pileup/build_pool.sh, ATLAS and CMS
#   nersc_pool.sh finish <pool base> <card> <nevents> <seed>...    check every pool job, repack CMS, manifest, totals
#   nersc_pool.sh copy   <pool base> <name> <xrootd URL of a dir>   the finished pool as one tar file to EOS
#
# task    <job dir> must not exist. Runs pileup/build_pool.sh <card> <seed> <nevents> <job dir> (both detectors), which fails
#         unless the pool files hold exactly the events asked for (pileup/pool_ids.py). Then, and only then, it writes
#         <job dir>/nersc_pool.done; its first line, "card=<card> seed=<seed> nevents=<n> atlas_hits_packing=<packing>", is
#         what the sbatch compares to skip a complete task. A job dir without it is partial.
# finish  <pool base>/jobs/seed<seed> for each seed given: complete (nersc_pool.done as asked) and nothing else in jobs/;
#         ATLAS HITS packed for reading (atlas_chain.sh); identities read back from both pool files of every job with
#         pileup/pool_ids.py (events numbered seed*10000+1.., each once; CMS run 1, lumi block = seed), and no identity in two
#         jobs; then pileup/split_cms_pool.sh <base>/jobs <base>/pool 3 ZSTD (CMS in files of 3 events, ZSTD; ATLAS files
#         hard-linked), the pool's manifest (written by the split; pileup/pool_manifest.sh only if it is missing), the
#         manifest read back as the pileup preflight reads it (scripts/common.sh pool_counts: every file listed, events per
#         detector = jobs x nevents, CMS files of at most 3 events) and check_pileup on the new pool with the pool limits of
#         a pileup job (the defaults of scripts/common.sh, or MULTIDET_PILEUP_MIN_POOL, CMS_PILEUP_MIN_POOL,
#         CMS_PILEUP_MAX_FILE_EVENTS from the environment). Prints the totals, and writes <base>/pool/nersc_pool_summary.txt
#         last, as the mark of a finished pool. Outputs of the checks: <base>/check/. A <base>/pool that exists without the
#         summary is refused (a finishing step that stopped half-way): remove it to finish again.
# copy    <pool base>/pool, finished, as <pool base>/ship/<name>.tar (members <name>/...; made once, reused by a rerun) and
#         <name>.tar.sha256, delivered to the URL by scripts/common.sh deliver: xrdcp of the LCG view (in the EL9 image), each
#         file's adler32 compared with the one EOS reports, 3 tries. Credentials: an EOS token in EOS_TOKEN_FILE, or a
#         Kerberos ticket cache in KRB5CCNAME (a file under /tmp).
# Exit code: 0 done (or finished already); 1 a check or a tool failed; 2 bad arguments or the preflight failed.
#
# Site knobs as the entry point takes them: MULTIDET_SITE=<name> exports each NAME=value of config/site/<name>/site.env unless
# NAME is set. Preflight as the entry point's, shortened: the pins' paths under /cvmfs and apptainer into the EL9 image.
# The task directory (the unpacked repository, its CMSSW work area and the tools' temporary files, /scratch/nersc_pool_*) is
# removed at the end, whatever the outcome; everything a pool job makes is in its job dir.
set -eo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TASKDIR="$(dirname "${REPO}")"
case "${TASKDIR}" in */nersc_pool_*) trap 'cd /; rm -rf "${TASKDIR}"' EXIT;; esac   # only the directory the sbatch made
say() { echo "[nersc_pool] $*"; }
MODE="${1:-}"; shift || true
case "${MODE}" in
  task)   [ $# -eq 4 ] || { say "usage: nersc_pool.sh task <card> <seed> <nevents> <job dir>"; exit 2; };;
  finish) [ $# -ge 4 ] || { say "usage: nersc_pool.sh finish <pool base> <card> <nevents> <seed>..."; exit 2; };;
  copy)   [ $# -eq 3 ] || { say "usage: nersc_pool.sh copy <pool base> <name> <xrootd URL of a directory>"; exit 2; };;
  *) say "mode '${MODE}': task, finish or copy"; exit 2;;
esac

# site knobs (as containers/run3/entrypoint.sh): variables set by the caller win
if [ -n "${MULTIDET_SITE:-}" ]; then
  SITE_ENV="${REPO}/config/site/${MULTIDET_SITE}/site.env"
  [ -f "${SITE_ENV}" ] || { say "MULTIDET_SITE=${MULTIDET_SITE}: no config/site/${MULTIDET_SITE}/site.env"; exit 2; }
  while IFS= read -r line; do
    case "${line}" in ''|'#'*) continue;; esac
    name="${line%%=*}"; val="${line#*=}"
    [[ "${name}" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || { say "bad line in ${SITE_ENV}: ${line}"; exit 2; }
    if [ -n "${!name+set}" ]; then say "site ${MULTIDET_SITE}: ${name} already set, kept"; continue; fi
    case "${val}" in \'*\') val="${val:1:${#val}-2}";; esac
    export "${name}=${val}"; say "site ${MULTIDET_SITE}: ${name}=${val}"
  done < "${SITE_ENV}"
fi

# preflight (as the entry point's): the pins of this host's architecture under /cvmfs, and apptainer into the EL9 image
source "${REPO}/config/versions.env"
source "${REPO}/scripts/common.sh"
missing=()
for p in "/cvmfs/sft.cern.ch/lcg/views/${LCG_RELEASE}/${LCG_PLATFORM}/setup.sh" "${ATLAS_CONTAINER}/usr/bin/bash" "${CMS_CONTAINER_WRAPPER}" \
         "/cvmfs/cms.cern.ch/${SCRAM_ARCH}/cms/cmssw/${CMSSW_RELEASE}/src" "/cvmfs/atlas-condb.cern.ch/repo"; do
  [ -e "${p}" ] || missing+=("${p}")
done
[ ${#missing[@]} -eq 0 ] || { say "not found (is /cvmfs bound into the container?): ${missing[*]}"; exit 2; }
probe="$(apptainer exec --no-home "${ATLAS_CONTAINER}" uname -m 2>/dev/null)" || true
[ "${probe}" = "$(uname -m)" ] || { say "apptainer cannot enter ${ATLAS_CONTAINER} (uname -m gave '${probe}'): the container must allow unprivileged user namespaces"; exit 2; }
unset _CONDOR_SCRATCH_DIR SLURM_TMPDIR; export TMPDIR="${TASKDIR}"
export USER="${USER:-$(id -un 2>/dev/null || echo multidet)}"
say "$(hostname) $(uname -m), $(date); image: $(tr '\n' ' ' 2>/dev/null < /opt/multidet/IMAGE_INFO || true); repository: $(head -1 "${REPO}/PROVENANCE" 2>/dev/null || echo unknown)"

# ---------------------------------------------------------------------------------------------------------------- task
if [ "${MODE}" = task ]; then
  CARD="$1"; SEED="$2"; NEV="$3"; OUT="$4"
  [ ! -e "${OUT}" ] || { say "${OUT} exists: not overwritten"; exit 1; }
  [ -f "${REPO}/config/pythia/${CARD}.cmnd" ] || { say "no card config/pythia/${CARD}.cmnd in the image's repository: commit the card and build the image at that commit"; exit 2; }
  say "pool job: card ${CARD}, seed ${SEED}, ${NEV} events, ATLAS_HITS_PACKING=${ATLAS_HITS_PACKING:-} -> ${OUT}"
  rc=0; bash "${REPO}/pileup/build_pool.sh" "${CARD}" "${SEED}" "${NEV}" "${OUT}" || rc=$?
  [ "${rc}" = 0 ] || { say "build_pool.sh rc=${rc}: ${OUT} is partial, no nersc_pool.done"; exit 1; }
  { echo "card=${CARD} seed=${SEED} nevents=${NEV} atlas_hits_packing=${ATLAS_HITS_PACKING:-}"
    echo "image: $(tr '\n' ' ' 2>/dev/null < /opt/multidet/IMAGE_INFO || true)"
    echo "repository: $(head -1 "${REPO}/PROVENANCE" 2>/dev/null || echo unknown)"
    echo "card sha256: $(sha256sum < "${REPO}/config/pythia/${CARD}.cmnd" | cut -d' ' -f1)"
    echo "job: ${NERSC_POOL_JOB:-} host $(hostname), done $(date -u +%FT%TZ)"; } > "${OUT}/nersc_pool.done.part"
  mv "${OUT}/nersc_pool.done.part" "${OUT}/nersc_pool.done"
  say "done: ${OUT}"; exit 0
fi

# ---------------------------------------------------------------------------------------------------------------- copy
if [ "${MODE}" = copy ]; then
  BASE="$1"; NAME="$2"; DEST="${3%/}"; SHIP="${BASE}/ship"; TAR="${2}.tar"
  [ -s "${BASE}/pool/nersc_pool_summary.txt" ] || { say "${BASE}/pool is not a finished pool (no nersc_pool_summary.txt): run the finishing step first"; exit 1; }
  case "${DEST}" in root://*|roots://*) ;; *) say "the destination must be an xrootd URL, e.g. root://eoshome-<u>.cern.ch//eos/user/<u>/<user>/<dir>"; exit 2;; esac
  case "${NAME}" in ''|*[!A-Za-z0-9_.+=-]*) say "name '${NAME}': only A-Za-z0-9_.+=-"; exit 2;; esac
  if [ -s "${SHIP}/${TAR}" ] && [ -s "${SHIP}/${TAR}.sha256" ]; then say "${SHIP}/${TAR} made already, reused"
  else
    rm -rf "${SHIP}"; mkdir -p "${SHIP}"
    tar cf "${SHIP}/${TAR}.part" --transform "s,^pool,${NAME}," -C "${BASE}" pool
    mv "${SHIP}/${TAR}.part" "${SHIP}/${TAR}"; ( cd "${SHIP}" && sha256sum "${TAR}" > "${TAR}.sha256" )
  fi
  say "copying ${SHIP}/${TAR} ($(stat -c %s "${SHIP}/${TAR}") bytes, sha256 $(cut -d' ' -f1 "${SHIP}/${TAR}.sha256")) and ${TAR}.sha256 to ${DEST}/"
  cd "${BASE}"   # scripts/common.sh xrd binds the working directory into the EL9 image that has xrdcp
  rc=0; deliver "${SHIP}" "${DEST}" || rc=$?
  [ "${rc}" = 0 ] || { say "FAILED: the copy to ${DEST} (see the deliver lines above)"; exit 1; }
  say "copied: ${DEST}/${TAR} and ${TAR}.sha256, adler32 of both equal to EOS's"; exit 0
fi

# -------------------------------------------------------------------------------------------------------------- finish
BASE="$1"; CARD="$2"; NEV="$3"; shift 3; SEEDS=("$@")
JOBS="${BASE}/jobs"; NEW="${BASE}/pool"; CHK="${BASE}/check"; N=${#SEEDS[@]}; WANT_EV=$(( N * NEV ))
if [ -s "${NEW}/nersc_pool_summary.txt" ]; then say "${NEW} is finished already, nothing done:"; sed -n '1,12p' "${NEW}/nersc_pool_summary.txt"; exit 0; fi
[ ! -e "${NEW}" ] || [ -z "$(ls -A "${NEW}")" ] || { say "${NEW} exists and has no nersc_pool_summary.txt (a finishing step that stopped half-way?): refused; remove it to finish again"; exit 1; }
problems=()
# 1. every task complete, as asked, ATLAS HITS packed for reading, and nothing else in jobs/
names=" "
for s in "${SEEDS[@]}"; do
  d="${JOBS}/seed${s}"; names+="seed${s} "; want="card=${CARD} seed=${s} nevents=${NEV} atlas_hits_packing=readback"
  if [ ! -d "${d}" ]; then problems+=("seed ${s}: no ${d} (task not run)"); continue; fi
  if [ ! -f "${d}/nersc_pool.done" ]; then problems+=("seed ${s}: ${d} has no nersc_pool.done (partial)"); continue; fi
  got="$(head -1 "${d}/nersc_pool.done")"; [ "${got}" = "${want}" ] || problems+=("seed ${s}: made as '${got}', not '${want}'")
  grep -qF 'flags.Output.TreeAutoFlush={"HITS":1}' "${d}/atlas/atlas_chain.sh" 2>/dev/null || problems+=("seed ${s}: ${d}/atlas/atlas_chain.sh does not pack HITS for reading")
done
for e in "${JOBS}"/* "${JOBS}"/.[!.]*; do [ -e "${e}" ] || continue; e="${e##*/}"; [[ "${names}" == *" ${e} "* ]] || problems+=("${JOBS}/${e}: not one of the ${N} tasks of this pool"); done
if [ ${#problems[@]} -gt 0 ]; then for p in "${problems[@]}"; do say "FAILED ${p}"; done; exit 1; fi
say "${N} pool jobs complete in ${JOBS} (seeds ${SEEDS[0]} .. ${SEEDS[N-1]}, ${NEV} events each, card ${CARD})"

# 2. identities read back from both pool files of every job (pileup/pool_ids.py, in the EL9 image with the LCG view, as
#    build_pool.sh reads them), one session for all jobs
rm -rf "${CHK}"; mkdir -p "${CHK}"
cat > "${CHK}/pool_ids_all.sh" <<'INNER'
source "$1/gen/env_lcg.sh" >/dev/null 2>&1; R="$1"; C="$2"; J="$3"; NEV="$4"; shift 4; rc=0
for s in "$@"; do
  python3 -P "$R/pileup/pool_ids.py" --atlas "$J/seed$s/atlas/HITS.pool.root" --cms "$J/seed$s/cms/step1_gensim.root" \
    --seed "$s" --nevents "$NEV" --first-event $(( s * 10000 + 1 )) --json "$C/seed$s.json" --list "$C/seed$s.txt" > "$C/seed$s.log" 2>&1 \
    || { echo "[nersc_pool] FAILED seed $s: pool_ids.py:"; tail -5 "$C/seed$s.log"; rc=1; }
done
exit $rc
INNER
rc=0
if grep -qs 'platform:el9' /etc/os-release; then bash "${CHK}/pool_ids_all.sh" "${REPO}" "${CHK}" "${JOBS}" "${NEV}" "${SEEDS[@]}" || rc=$?
else apptainer exec --no-home $(apptainer_binds) -B "${REPO}" -B "${BASE}" "${ATLAS_CONTAINER}" bash "${CHK}/pool_ids_all.sh" "${REPO}" "${CHK}" "${JOBS}" "${NEV}" "${SEEDS[@]}" || rc=$?; fi
[ "${rc}" = 0 ] || { say "FAILED: the identities of at least one pool job are not as asked (${CHK}/seed*.log)"; exit 1; }
# 3. no identity in two jobs: neither a (detector, run, lumi, event) line nor a (detector, event number) pair twice
lists=(); for s in "${SEEDS[@]}"; do lists+=("${CHK}/seed${s}.txt"); done
dup="$(cat "${lists[@]}" | LC_ALL=C sort | uniq -d | head -3)"; dupn="$(awk '{print $1, $4}' "${lists[@]}" | LC_ALL=C sort | uniq -d | head -3)"
read -r ia ic <<< "$(awk '{n[$1]++} END {print n["atlas"] + 0, n["cms"] + 0}' "${lists[@]}")"
[ -z "${dup}${dupn}" ] || { say "FAILED: identities found in more than one place: ${dup} ${dupn}"; exit 1; }
[ "${ia}" = "${WANT_EV}" ] && [ "${ic}" = "${WANT_EV}" ] || { say "FAILED: ${ia} ATLAS and ${ic} CMS identities read, ${WANT_EV} expected"; exit 1; }
say "identities as asked in all ${N} jobs (pileup/pool_ids.py): ${ia} ATLAS and ${ic} CMS events, no identity twice (${CHK})"

# 4. CMS repacked into files of 3 events, ZSTD (pileup/split_cms_pool.sh; the ATLAS files are hard-linked next to them)
rc=0; bash "${REPO}/pileup/split_cms_pool.sh" "${JOBS}" "${NEW}" 3 ZSTD || rc=$?
[ "${rc}" = 0 ] || { say "FAILED: pileup/split_cms_pool.sh rc=${rc} (${NEW}/log/)"; exit 1; }
# 5. the manifest (written by the split; here only if it is missing)
[ -s "${NEW}/pool_manifest.txt" ] || bash "${REPO}/pileup/pool_manifest.sh" "${NEW}" pileup/nersc_pool.sh
# 6. the manifest as the pileup preflight reads it, and the preflight itself with the pool limits of a pileup job
read -r ae af au _ <<< "$(pool_counts "${NEW}" atlas)"; read -r ce cf cu cm <<< "$(pool_counts "${NEW}" cms)"
[ "${au}" = 0 ] && [ "${cu}" = 0 ] || problems+=("${au} ATLAS and ${cu} CMS pool files of ${NEW} are not in its pool_manifest.txt with their size")
[ "${ae}" = "${WANT_EV}" ] && [ "${ce}" = "${WANT_EV}" ] || problems+=("the manifest counts ${ae} ATLAS and ${ce} CMS events, ${WANT_EV} expected")
[ "${af}" = "${N}" ] || problems+=("${af} ATLAS pool files, ${N} expected")
[ "${cm}" -le 3 ] || problems+=("a CMS pool file holds ${cm} events, more than 3")
pfrc=0; pf="$(MULTIDET_PILEUP=1 MULTIDET_PILEUP_POOL="${NEW}" bash -c 'source "$1/scripts/common.sh"; unset MULTIDET_PILEUP_POOL_CHECKED
  echo "limits MULTIDET_PILEUP_MIN_POOL=${MULTIDET_PILEUP_MIN_POOL} CMS_PILEUP_MIN_POOL=${CMS_PILEUP_MIN_POOL} CMS_PILEUP_MAX_FILE_EVENTS=${CMS_PILEUP_MAX_FILE_EVENTS}"
  check_pileup nersc_pool "gen atlas cms"' check_pileup "${REPO}" 2>&1)" || pfrc=$?
if [ "${pfrc}" = 0 ]; then say "pileup preflight (scripts/common.sh check_pileup) on ${NEW}, ${pf}: accepted"
else say "pileup preflight (scripts/common.sh check_pileup) on ${NEW}: REFUSED: ${pf//$'\n'/; }"; problems+=("check_pileup refuses the pool"); fi
# 7. totals
ab="$(awk '$1 == "atlas" {s += $3} END {printf "%.0f", s}' "${NEW}/pool_manifest.txt")"; cb="$(awk '$1 == "cms" {s += $3} END {printf "%.0f", s}' "${NEW}/pool_manifest.txt")"
gb() { awk -v b="$1" 'BEGIN {printf "%.2f GB (%.0f bytes)", b / 1e9, b}'; }
db="$(du -sb "${NEW}" | cut -f1)"
TOT="atlas ${ae} events in ${af} files, $(gb "${ab}"); cms ${ce} events in ${cf} files (at most ${cm} events each), $(gb "${cb}"); pool files $(gb $(( ab + cb ))), whole directory $(gb "${db}"); GB = 1e9 bytes"
say "TOTAL ${TOT}"
if [ ${#problems[@]} -gt 0 ]; then for p in "${problems[@]}"; do say "FAILED ${p}"; done; exit 1; fi
{ echo "# pileup pool made by pileup/nersc_pool.sbatch; finished $(date -u +%FT%TZ) on $(hostname)"
  echo "card ${CARD}; ${N} pool jobs of ${NEV} events, seeds ${SEEDS[*]}"
  echo "total ${TOT}"
  echo "layout: <job>/atlas/HITS.pool.root (ATLAS_HITS_PACKING=readback), <job>_<k>/cms/step1_gensim.root (pileup/split_cms_pool.sh, files of 3 events, ZSTD); pool_manifest.txt"
  echo "checks: pileup/pool_ids.py on every job (identities as asked, none twice), the split's own check (cms_split.json), the manifest as the preflight reads it, check_pileup ($(head -1 <<< "${pf}"))"
  echo "image of the finishing step: $(tr '\n' ' ' 2>/dev/null < /opt/multidet/IMAGE_INFO || true)"
  echo "repository of the finishing step: $(head -1 "${REPO}/PROVENANCE" 2>/dev/null || echo unknown)"
  for s in "${SEEDS[@]}"; do echo "--- seed${s}/nersc_pool.done"; cat "${JOBS}/seed${s}/nersc_pool.done"; done; } > "${NEW}/nersc_pool_summary.txt.part"
mv "${NEW}/nersc_pool_summary.txt.part" "${NEW}/nersc_pool_summary.txt"
say "finished: ${NEW} (nersc_pool_summary.txt)"
