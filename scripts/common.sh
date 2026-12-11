# Shared shell helpers, sourced by every run script.

# The pileup switch: its default is set here and nowhere else. MULTIDET_PILEUP=0: no pileup; 1: pileup (atlas/run_atlas.sh,
# cms/run_cms.sh); unset or empty: the value below. Every script that reads the switch (run_all.sh, condor/job.sh,
# atlas/run_atlas.sh, cms/run_cms.sh, check_seed below) sources this file before it reads it, and none has a default of its
# own; pileup/build_pool.sh sets 0 itself (a pool job never mixes). Making pileup the default is the change of this 0 to 1.
export MULTIDET_PILEUP="${MULTIDET_PILEUP:-0}"
# Defaults of a pileup job (MULTIDET_PILEUP=1 only; without pileup none of these is set or read). Not physics settings: which
# pool is accepted and which of its events an ATLAS event reads (ocx-build/pool_reuse/pool_reuse.md sections 4 and 8).
#   ATLAS_PILEUP_READ=thin:0.1:1        each ATLAS digitisation sub-job reads a random tenth of the pool positions
#                                       (atlas/run_atlas.sh); ATLAS_PILEUP_READ=seq reads the pool in sequence, as before
#   MULTIDET_PILEUP_MIN_POOL=4000       ATLAS pool events, at least
#   CMS_PILEUP_MIN_POOL=1500            CMS pool events, at least
#   CMS_PILEUP_MAX_FILE_EVENTS=5        CMS events per pool file, at most (pileup/split_cms_pool.sh makes files of 3)
# The three limits are checked from the pool's pool_manifest.txt before anything runs (check_pool_floor below); the ATLAS
# digitisation checks its floor again, also for a pool without a manifest. For a test with a small pool:
# MULTIDET_PILEUP_MIN_POOL=0 CMS_PILEUP_MIN_POOL=0 CMS_PILEUP_MAX_FILE_EVENTS=0 (0: no check). These defaults are one commit
# of their own; `git revert` of it gives sequential reading and no limits again.
if [ "${MULTIDET_PILEUP}" = 1 ]; then
  export ATLAS_PILEUP_READ="${ATLAS_PILEUP_READ:-thin:0.1:1}" MULTIDET_PILEUP_MIN_POOL="${MULTIDET_PILEUP_MIN_POOL:-4000}" \
         CMS_PILEUP_MIN_POOL="${CMS_PILEUP_MIN_POOL:-1500}" CMS_PILEUP_MAX_FILE_EVENTS="${CMS_PILEUP_MAX_FILE_EVENTS:-5}"
fi

# MULTIDET_NATIVE=1 (set by the self-contained image, containers/run3/selfcontained): this userland IS the EL9 image, with
# the releases at their /cvmfs paths, and no script enters a container: el9_exec below runs the chains here, and the two
# flags make gen/run_gen.sh, scripts/qa.sh and scripts/compare_seeds.sh run here whatever /etc/os-release says.
is_native() { [ "${MULTIDET_NATIVE:-0}" = 1 ]; }
is_native && export GEN_IN_CONTAINER=1 CMP_IN_CONTAINER=1

# Sites without a system apptainer (e.g. NERSC Perlmutter): use the unprivileged one distributed on CVMFS.
is_native || command -v apptainer >/dev/null 2>&1 || PATH="${PATH}:/cvmfs/oasis.opensciencegrid.org/mis/apptainer/bin"

# `mkdir -p /eos/...` fails on the EOS FUSE mount when an existing ancestor is only traversable via
# EOS ACLs (coreutils tries chdir/mkdir on each ancestor). Create only the components that are missing.
mkdirp() {
  local d="$1" todo=()
  while [ ! -d "$d" ]; do todo=("$d" "${todo[@]}"); d="$(dirname "$d")"; done
  local x; for x in "${todo[@]}"; do mkdir "$x" 2>/dev/null || [ -d "$x" ] || { echo "mkdirp: cannot create $x" >&2; return 1; }; done   # race-safe: parallel tasks may create the same parent
}

# check_seed <tag> <seed>: the seed of a job as run_all.sh (before anything runs), atlas/run_atlas.sh and cms/run_cms.sh
# accept it: digits only, no leading zero (bash arithmetic stops at 08 and reads 010 as 8; 1e3 or -1 would reach the
# transforms), and not 0: seed 0 never worked. Pythia reads Random:seed = 0 as "seed from the clock" (two runs of seed 0 gave
# different events), and the CMS engines of stream 0 get seed 0 (initialSeed = seed, + 64 x seed with pileup), which
# cmsRun refuses at beginJob ("try seeding with nonzero seed next time"), after the ATLAS chain has been started in parallel.
# For a job whose CMS random engines get the per-seed offset (MULTIDET_PILEUP=1, or the pool jobs' CMS_SIM_SEED_OFFSET=1)
# also at most PILEUP_SEED_MAX, in both detectors because one seed names the job in both: the engine of a module on stream i is seeded initialSeed + 64 x seed + i with i <= 63 (cms/run_cms.sh), the largest initialSeed
# of the release is 123,456,789 (IOMC/RandomEngine/python/IOMC_cff.py), and the service wraps seeds above 900,000,000.
PILEUP_SEED_MAX=$(( (900000000 - 123456789 - 63) / 64 ))   # 12,133,486
check_seed() {
  case "$2" in ''|*[!0-9]*|0?*) echo "[$1] seed '$2': digits only, no leading zero"; return 1;; esac
  [ "$2" != 0 ] || { echo "[$1] seed 0: seeds start at 1 (with 0 Pythia seeds from the clock and cmsRun refuses its engine seed 0)"; return 1; }
  [ "${MULTIDET_PILEUP}" = 1 ] || [ "${CMS_SIM_SEED_OFFSET:-}" = 1 ] || return 0
  [ "${#2}" -le "${#PILEUP_SEED_MAX}" ] && [ "$2" -le "${PILEUP_SEED_MAX}" ] && return 0
  echo "[$1] seed $2: at most ${PILEUP_SEED_MAX} with MULTIDET_PILEUP=1 (or CMS_SIM_SEED_OFFSET=1): above it CMS random-engine seeds pass 900,000,000 and wrap; one bound for both detectors"; return 1
}
# check_pileup_nevents <tag> <nevents>: an ATLAS job with MULTIDET_PILEUP=1 needs at least 4 events. Its digitisation runs
# as four beam-spot sub-jobs (--splitConfig, atlas/run_atlas.sh) of round(0.22 n), round(0.22 n), round(0.22 n) and the
# remaining events, and the release divides by zero in a sub-job without events: n = 1 and 2 failed in the first sub-job,
# n = 3 in the last, after generation and simulation. Called by run_all.sh before the generator and by atlas/run_atlas.sh.
check_pileup_nevents() {
  [ "$2" -ge 4 ] 2>/dev/null && return 0
  echo "[$1] MULTIDET_PILEUP=1: $2 events, at least 4 are needed: the ATLAS digitisation runs as four beam-spot sub-jobs (22, 22, 22 and 34% of the events) and the release fails on a sub-job without events"; return 1
}
# check_pool_paths <tag> <path>...: the pool directory and the pool files are written into the chain scripts unquoted, as
# arguments of the transforms and of cmsDriver.py (CMS: joined by commas). Only A-Za-z0-9_./+=- are accepted in them: with
# ( ' " the chain script did not parse, with ; & $ * it would have run something else, a comma split the CMS file list.
check_pool_paths() {
  local tag="$1" p; shift
  for p in "$@"; do case "$p" in *[!A-Za-z0-9_./+=-]*) echo "[${tag}] MULTIDET_PILEUP_POOL: '$p' has a character outside A-Za-z0-9_./+=- (pool paths are written into the chain script unquoted)"; return 1;; esac; done
}
# pool_files <pool dir> <atlas|cms>: the pool files of one detector, one per line, as atlas/run_atlas.sh and cms/run_cms.sh
# take them: <pool>/atlas/HITS.pool.root (<pool>/cms/step1_gensim.root) if it is there and not empty, else every
# <pool>/*/atlas/HITS.pool.root (<pool>/*/cms/step1_gensim.root) in sorted order; nothing if there is none.
pool_files() {
  local rel=atlas/HITS.pool.root f; [ "$2" = cms ] && rel=cms/step1_gensim.root
  if [ -s "$1/${rel}" ]; then echo "$1/${rel}"; return 0; fi
  for f in "$1"/*/"${rel}"; do [ -e "$f" ] && echo "$f"; done | LC_ALL=C sort
}
# pool_stat <files, one per line>: "F <path> <bytes>" per file, one stat each (the sizes that the manifest check compares and
# that check_pileup's test for an empty file reads)
pool_stat() { echo "$1" | xargs stat -L -c 'F %n %s'; }
# pool_manifests <pool dir>: "M <path>" for <pool>/pool_manifest.txt and each <pool>/*/pool_manifest.txt that is a file
pool_manifests() { local m; for m in "$1/pool_manifest.txt" "$1"/*/pool_manifest.txt; do [ -f "${m}" ] && echo "M ${m}"; done; return 0; }
# pool_limited <atlas|cms>: true when a pool limit of that detector (check_pool_floor) is set, i.e. neither empty nor 0
pool_limited() {
  local v="${MULTIDET_PILEUP_MIN_POOL:-}"; [ "$1" = cms ] && v="${CMS_PILEUP_MIN_POOL:-}${CMS_PILEUP_MAX_FILE_EVENTS:-}"
  [ -n "${v//0/}" ]
}
# pool_counts <pool dir> <atlas|cms> [<pool_stat of its files> [<pool_manifests of the pool>]]: "<events> <files> <files not
# in a manifest> <events of the largest file>" of that detector's pool files (pool_files), from the manifests that
# pileup/pool_manifest.py writes, <pool>/pool_manifest.txt and <pool>/*/pool_manifest.txt (lines "<detector> <events>
# <bytes> <path relative to the manifest's directory>"). No ROOT file is opened. A file whose size is not the one of its line
# (rewritten since) counts as not in a manifest. The optional arguments (check_pileup has them already, for both detectors)
# save listing and stating the files and the manifests again.
pool_counts() {
  local files st="${3:-}" mans="${4:-}"
  if [ -z "${st}" ]; then
    files="$(pool_files "$1" "$2")"
    [ -n "${files}" ] || { echo "0 0 0 0"; return 0; }
    st="$(pool_stat "${files}")"
  fi
  [ -n "${mans}" ] || mans="$(pool_manifests "$1")"
  { [ -z "${mans}" ] || echo "${mans}"; echo "${st}"; } | awk -v det="$2" '
    $1 == "M" { d = $2; sub(/\/[^\/]*$/, "", d)
                while ((getline line < $2) > 0) { if (split(line, a, " ") >= 4 && a[1] == det) { ev[d "/" a[4]] = a[2]; by[d "/" a[4]] = a[3] } }
                close($2); next }
    $1 == "F" { nf++; if (($2 in ev) && by[$2] == $3) { tot += ev[$2]; if (ev[$2] + 0 > mx) mx = ev[$2] + 0 } else unk++ }
    END { printf "%d %d %d %d\n", tot, nf, unk, mx }'
}
# pool_mark <pool dir, as check_pileup resolves it>: what a passed pool check is valid for: the pool's path, the modification
# time of its directory (a job directory added or removed changes it) and the time and size of its top pool_manifest.txt (written
# again by pileup/pool_manifest.sh), and the three pool limits; two stats. check_pileup exports it, with the detectors it
# checked, as MULTIDET_PILEUP_POOL_CHECKED="<pool_mark>|<detectors>". A pool of 3,334 CMS files cost about 64,000 metadata calls
# per check, and a job checked it in the entry point, condor/job.sh, run_all.sh (twice when ATLAS and CMS run one after the
# other) and the two detector scripts. Not noticed: a file rewritten inside a job directory of the pool while the job runs (the
# pool directory does not change). The marker lives in the environment of the job (the entry point drops one it inherits); in
# a shell that called check_pileup itself it stays until unset: unset MULTIDET_PILEUP_POOL_CHECKED to have the pool read again.
pool_mark() {
  printf '%s|%s|%s/%s/%s' "$1" "$(stat -L -c '%.9Y.%s' "$1" "$1/pool_manifest.txt" 2>/dev/null | tr '\n' ' ')" \
    "${MULTIDET_PILEUP_MIN_POOL:-}" "${CMS_PILEUP_MIN_POOL:-}" "${CMS_PILEUP_MAX_FILE_EVENTS:-}"
}
# pool_checked <pool dir> <detector>...: true when MULTIDET_PILEUP_POOL_CHECKED says that this pool, unchanged and with the same
# limits, passed check_pileup for each of these detectors in this job
pool_checked() {
  local m="${MULTIDET_PILEUP_POOL_CHECKED:-}" p="$1" d; shift
  [ -n "${m}" ] && [ "${m%|*}" = "$(pool_mark "${p}")" ] || return 1
  for d in "$@"; do [[ " ${m##*|} " == *" ${d} "* ]] || return 1; done
}
# check_pool_floor <tag> <pool dir> <atlas|cms>: the size limits of a pileup pool, from its manifests (pool_counts), before
# anything runs (check_pileup; atlas/run_atlas.sh and cms/run_cms.sh check again):
#   ATLAS  MULTIDET_PILEUP_MIN_POOL=<n>     at least n events (a signal event at mu 98.5 reads 39 x 98.5 = 3,842 pool events on
#                                           average; with fewer in the pool, the events of a job share pool events)
#   CMS    CMS_PILEUP_MIN_POOL=<n>          at least n events
#          CMS_PILEUP_MAX_FILE_EVENTS=<n>   at most n events in any one file (the CMS mixer reads the events of a file together:
#                                           signal events that pick the same file share its pileup; pileup/split_cms_pool.sh)
# Empty or 0: no such check. With a limit of that detector set, every one of its pool files must have a manifest line of its
# present size: no manifest, an empty one, a file without a line (added later) or with another size (rewritten since) is
# refused, naming pileup/pool_manifest.sh <pool dir> (which writes the manifest) and the escapes NAME=0. Without a limit of
# that detector set, neither the files nor the manifests are looked at. Prints nothing when nothing is checked or all is well;
# returns 1, with the reason, when a limit is not met, cannot be checked, or a value is not a number. Called by the detector
# scripts (three arguments), it checks nothing more when check_pileup of the same job has passed this pool (pool_checked); a
# fourth and fifth argument (from check_pileup) are the pool_stat of the files and the pool_manifests of the pool.
check_pool_floor() {
  local tag="$1" pool="$2" det="$3" st="${4:-}" names n v floor maxf=0 ev nf unk mx
  names=MULTIDET_PILEUP_MIN_POOL; [ "${det}" = cms ] && names="CMS_PILEUP_MIN_POOL CMS_PILEUP_MAX_FILE_EVENTS"
  for n in ${names}; do v="${!n:-}"; case "${v}" in *[!0-9]*) echo "[${tag}] ${n}='${v}': empty or 0 (no check), or a number of events"; return 1;; esac; done
  if [ "${det}" = atlas ]; then floor=$(( 10#${MULTIDET_PILEUP_MIN_POOL:-0} ))
  else floor=$(( 10#${CMS_PILEUP_MIN_POOL:-0} )); maxf=$(( 10#${CMS_PILEUP_MAX_FILE_EVENTS:-0} )); fi
  [ "${floor}" != 0 ] || [ "${maxf}" != 0 ] || return 0
  [ -n "${st}" ] || ! pool_checked "${pool}" "${det}" || return 0
  read -r ev nf unk mx <<< "$(pool_counts "${pool}" "${det}" "${st}" "${5:-}")"
  if [ "${unk}" != 0 ]; then   # fail closed: a limit that is set and cannot be checked refuses the job (the CMS limits have no other check)
    echo "[${tag}] MULTIDET_PILEUP=1: ${unk} of ${nf} ${det} pool file(s) of ${pool} are not in a pool_manifest.txt (or have changed since), so ${names// / and } cannot be checked. A manifest for this pool: pileup/pool_manifest.sh ${pool}; or ${names// /=0 }=0 to run without the check"
    return 1
  fi
  n="${names%% *}"
  [ "${floor}" = 0 ] || [ "${ev}" -ge "${floor}" ] || {
    echo "[${tag}] MULTIDET_PILEUP=1: the ${det} pool ${pool} holds ${ev} events (pool_manifest.txt), fewer than ${n}=${floor}; ${n}=0 for a test with a small pool"; return 1; }
  [ "${maxf}" = 0 ] || [ "${mx}" -le "${maxf}" ] || {
    echo "[${tag}] MULTIDET_PILEUP=1: a cms pool file of ${pool} holds ${mx} events, more than CMS_PILEUP_MAX_FILE_EVENTS=${maxf}: the CMS mixer reads the events of a file together, so signal events that pick the same file share its pileup. Files of 3: pileup/split_cms_pool.sh ${pool} <new pool dir> 3; CMS_PILEUP_MAX_FILE_EVENTS=0 for a test"; return 1; }
  return 0
}
# check_pileup <tag> [<steps>]: the pileup settings of a job, checked before anything runs (run_all.sh before the generator,
# condor/job.sh and containers/run3/entrypoint.sh before the job starts): MULTIDET_PILEUP is 0 or 1, and with 1, for the
# detectors among <steps> (default "gen atlas cms") whose chain will mix (atlas without ATLAS_STOP_AFTER=sim, cms without
# CMS_STOP_AFTER=sim): MULTIDET_PILEUP_POOL is a readable directory, it holds that detector's pool files (pool_files), none
# empty or unreadable, only A-Za-z0-9_./+=- in their paths, the pool's size limits if set (check_pool_floor), and
# CMS_NTHREADS is at most 64. The detector scripts make their own checks as well. Prints the reason and returns 1 when a setting is refused; prints nothing when all is well.
# The files are read once per job and pool: a check that passes exports the marker MULTIDET_PILEUP_POOL_CHECKED (pool_mark), and
# a later check of the same job (condor/job.sh after the entry point, run_all.sh, the detector scripts) for the same pool and
# limits and no other detector skips the files (pool_checked); the switch, the pool directory and CMS_NTHREADS are always checked.
check_pileup() {
  local tag="$1" steps=" ${2-gen atlas cms} " dets="" d pool files f st mans=""
  case "${MULTIDET_PILEUP}" in 0|1) ;; *) echo "[${tag}] MULTIDET_PILEUP='${MULTIDET_PILEUP}': 0 (no pileup) or 1 (pileup)"; return 1;; esac
  [ "${MULTIDET_PILEUP}" = 1 ] || return 0
  [[ "${steps}" != *" atlas "* ]] || [ "${ATLAS_STOP_AFTER:-}" = sim ] || dets="${dets} atlas"
  [[ "${steps}" != *" cms "* ]] || [ "${CMS_STOP_AFTER:-}" = sim ] || dets="${dets} cms"
  [ -n "${dets}" ] || return 0
  pool="${MULTIDET_PILEUP_POOL:-}"
  [ -n "${pool}" ] && [ -d "${pool}" ] && [ -r "${pool}" ] && [ -x "${pool}" ] || {
    echo "[${tag}] MULTIDET_PILEUP=1 needs MULTIDET_PILEUP_POOL=<a readable directory written by pileup/build_pool.sh, or a directory of such directories> (got '${pool}'); MULTIDET_PILEUP=0 turns pileup off"; return 1; }
  pool="$(cd "${pool}" && pwd)"; check_pool_paths "${tag}" "${pool}" || return 1
  pool_checked "${pool}" ${dets} || {
    for d in ${dets}; do
      files="$(pool_files "${pool}" "${d}")"
      [ -n "${files}" ] || { echo "[${tag}] MULTIDET_PILEUP=1: no ${d} pool file in MULTIDET_PILEUP_POOL=${pool} (${d}/$([ "${d}" = cms ] && echo step1_gensim.root || echo HITS.pool.root) or */${d}/...)"; return 1; }
      while IFS= read -r f; do
        check_pool_paths "${tag}" "${f}" || return 1
        [ -r "${f}" ] || { echo "[${tag}] MULTIDET_PILEUP=1: ${d} pool file ${f} is empty or cannot be read"; return 1; }
      done <<< "${files}"
      st="$(pool_stat "${files}" 2>/dev/null)"   # empty: the size of each file, from the one stat that the manifest check reads
      f="$(awk 'NR == FNR { s[$2] = $3; next } !(($0) in s) || s[$0] == 0 { print; exit }' <(echo "${st}") <(echo "${files}"))"
      [ -z "${f}" ] || { echo "[${tag}] MULTIDET_PILEUP=1: ${d} pool file ${f} is empty or cannot be read"; return 1; }
      [ -n "${mans}" ] || ! pool_limited "${d}" || mans="$(pool_manifests "${pool}")"   # listed once for both detectors
      check_pool_floor "${tag}" "${pool}" "${d}" "${st}" "${mans}" || return 1
    done
    export MULTIDET_PILEUP_POOL_CHECKED="$(pool_mark "${pool}")|${dets# }"
  }
  if [[ " ${dets} " == *" cms "* ]] && [ -n "${CMS_NTHREADS:-}" ]; then
    case "${CMS_NTHREADS}" in *[!0-9]*) echo "[${tag}] CMS_NTHREADS='${CMS_NTHREADS}': a positive integer"; return 1;; esac
    [ "${CMS_NTHREADS}" -le 64 ] 2>/dev/null || { echo "[${tag}] MULTIDET_PILEUP=1: CMS_NTHREADS=${CMS_NTHREADS}: at most 64 (a seed has 64 engine seeds per module, one per stream)"; return 1; }
  fi
  return 0
}

# Bind mounts every containerised step needs on this site: CVMFS (software), EOS + the Kerberos
# credential cache (EOS FUSE authorises container processes through the host's krb5 ticket in
# /run/user/<uid>; without that bind, EOS is read/write-denied inside apptainer), and /tmp.
apptainer_binds() {
  local b="-B /cvmfs -B /tmp"
  [ -d /eos ] && b="$b -B /eos"
  # Kerberos cache: on lxplus it is /run/user/<uid>/krb5cc, on HTCondor nodes a file under the job scratch dir.
  local cc="${KRB5CCNAME#FILE:}"; cc="${cc#DIR:}"
  if [ -n "$cc" ] && [ -e "$cc" ]; then
    local d; d="$(dirname "$cc")"; [ -d "$cc" ] && d="$cc"
    case "$d" in /tmp|/tmp/*|/cvmfs/*|/eos/*) ;; *) b="$b -B $d";; esac
  elif [ -d "/run/user/$(id -u)" ]; then b="$b -B /run/user/$(id -u)"; fi
  # job scratch (HTCondor) / TMPDIR, if outside the paths already bound
  local sd; for sd in "${_CONDOR_SCRATCH_DIR:-}" "${TMPDIR:-}"; do
    [ -n "$sd" ] && [ -d "$sd" ] && case "$sd" in /tmp|/tmp/*|/eos/*) ;; *) b="$b -B $sd";; esac
  done
  echo "$b"
}
# el9_exec <atlas|cms> <dir> <script> [<dir to bind>...]: replace this shell by `bash <script>` running in <dir> in the EL9
# userland of that experiment: the ATLAS AlmaLinux 9 image (apptainer) or cmssw/el9 (the cmssw-el9 wrapper), with the
# site's binds and the given directories; with MULTIDET_NATIVE=1, directly here. Needs config/versions.env sourced.
el9_exec() {
  local exp="$1" dir="$2" script="$3" b=() d; shift 3
  if is_native; then echo "[${exp}] MULTIDET_NATIVE=1: no container, ${script} runs in this userland"; cd "${dir}" || return 1; exec bash "${script}"; fi
  for d in "$@"; do b+=(-B "$d"); done
  [ "${exp}" != cms ] || exec "${CMS_CONTAINER_WRAPPER}" --no-home --pwd "${dir}" $(apptainer_binds) "${b[@]}" -- bash "${script}"
  exec apptainer exec --no-home --pwd "${dir}" $(apptainer_binds) "${b[@]}" "${ATLAS_CONTAINER}" bash "${script}"
}

# --- Storage: input and output locations are a path on a mounted filesystem (shared FS, EOS FUSE) or an xrootd URL
# (root://host//path). An /eos/... path that is not mounted on this node (any site outside CERN, e.g. SLAC S3DF) is reached
# over xrootd: /eos/project/... -> root://eosproject.cern.ch, /eos/user/... and /eos/home-?/... -> root://eosuser.cern.ch,
# /eos/opendata/... -> root://eospublic.cern.ch. xrootd authentication: a CERN Kerberos ticket (CERN nodes; elsewhere
# `kinit <user>@CERN.CH`), or an EOS token in the file $EOS_TOKEN_FILE (made on lxplus with `eos token`, docs/STORAGE.md),
# which is appended as ?authz=<token> to every URL except eospublic (open data, no authentication).
xrd_url() {   # <path or URL> -> xrootd URL (fails for paths that have no xrootd equivalent)
  case "$1" in
    root://*|roots://*)            echo "$1";;
    /eos/project/*|/eos/project-*) echo "root://eosproject.cern.ch/$1";;
    /eos/user/*|/eos/home-*)       echo "root://eosuser.cern.ch/$1";;
    /eos/opendata/*)               echo "root://eospublic.cern.ch/$1";;
    *) return 1;;
  esac
}
xrd_authz() {   # <URL> -> "?authz=<token>" when an EOS token is configured and the URL is not open data
  # EOS_TOKEN_FILE holds either one bare token (used for every path) or lines "<path prefix> <token>": EOS issues a token only
  # for a directory the issuing account owns (not for the root-owned project-space top level), so one token per tree, e.g.
  #   /eos/project/o/open-collider-sim/inputs/ zteos64:...
  #   /eos/project/o/open-collider-sim/run2/   zteos64:...
  # The longest prefix that contains the URL's path wins; a bare token is the fallback.
  case "$1" in *eospublic.cern.ch*) return 0;; esac
  [ -n "${EOS_TOKEN_FILE:-}" ] || return 0
  [ -s "${EOS_TOKEN_FILE}" ] || { echo "EOS_TOKEN_FILE=${EOS_TOKEN_FILE} is missing or empty" >&2; return 1; }
  local rest="${1#*://}" path pfx tok best="" bestlen=-1
  path="${rest#*/}"; while [ "${path#/}" != "${path}" ]; do path="${path#/}"; done; path="/${path%%\?*}"
  while read -r pfx tok; do
    [ -n "${pfx}" ] || continue
    if [ -z "${tok}" ]; then [ "${bestlen}" -lt 0 ] && { best="${pfx}"; bestlen=0; }
    else case "${path%/}/" in "${pfx%/}/"*) [ "${#pfx}" -gt "${bestlen}" ] && { best="${tok}"; bestlen=${#pfx}; };; esac; fi
  done < "${EOS_TOKEN_FILE}"
  [ -n "${best}" ] || { echo "xrd_authz: no token in ${EOS_TOKEN_FILE} covers ${path}" >&2; return 0; }
  printf '?authz=%s' "${best}"
}
# xrd <xrdcp|xrdfs> <args...>: the host's xrootd client, or the one of the LCG view (EL9 hosts), or that view inside the
# EL9 image (other hosts, e.g. EL8 or SLES), so that no site needs its own xrootd client.
xrd() {
  local tool=$1; shift
  if command -v "${tool}" >/dev/null 2>&1; then "${tool}" "$@"; return; fi
  local repo; repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
  if is_native || grep -qs 'platform:el9' /etc/os-release; then ( source "${repo}/gen/env_lcg.sh" >/dev/null 2>&1; "${tool}" "$@" ); return; fi
  source "${repo}/config/versions.env"
  apptainer exec --no-home $(apptainer_binds) -B "${repo}" -B "${PWD}" "${ATLAS_CONTAINER}" \
    bash -c 'source "$0/gen/env_lcg.sh" >/dev/null 2>&1; exec "$@"' "${repo}" "${tool}" "$@"
}
adler32() {   # <file> -> 8 hex digits, as EOS reports them (xrdadler32 where installed, else Python's zlib)
  if command -v xrdadler32 >/dev/null 2>&1; then xrdadler32 "$1" | cut -d' ' -f1; return; fi
  python3 -c 'import sys, zlib
a = 1
with open(sys.argv[1], "rb") as f:
    for b in iter(lambda: f.read(1 << 22), b""): a = zlib.adler32(b, a)
print("%08x" % (a & 0xffffffff))' "$1"
}
is_remote() {   # true when <dest> must be reached over xrootd: a URL, or an /eos path that this node does not mount
  case "$1" in root://*|roots://*) return 0;; /eos/*) [ -d /eos ] && mkdirp "$1" 2>/dev/null && [ -d "$1" ] && return 1; return 0;; *) return 1;; esac
}
# deliver <local dir> <destination dir>: copy the tree, creating the destination. Mounted destinations with cp; remote ones
# with xrdcp, each file's adler32 (what EOS stores) compared with the source's, retried 3 times. Returns non-zero if any file failed.
deliver() {
  local src="$1" dst="$2" url az rest host path f d n ok bad=0
  if ! is_remote "${dst}"; then mkdirp "${dst}" && cp -rfL "${src}/." "${dst}/"; return; fi   # -L: links are delivered as files
  url="$(xrd_url "${dst}")" || { echo "deliver: ${dst} is neither mounted nor an xrootd location" >&2; return 1; }
  az="$(xrd_authz "${url}")" || return 1
  rest="${url#*://}"; host="${url%%://*}://${rest%%/*}"; path="${rest#*/}"   # root://h//eos/x -> root://h + /eos/x
  while [ "${path#/}" != "${path}" ]; do path="${path#/}"; done; path="/${path}"
  while read -r d; do xrd xrdfs "${host}" mkdir -p "${path}/${d#./}${az}" >/dev/null 2>&1; done < <(cd "${src}" && find -L . -type d)
  while read -r f; do
    ok=0; for n in 1 2 3; do
      # checksum compared after the copy: xrdcp --cksum queries the destination without the token's ?authz and is refused
      xrd xrdcp -f -s --posc "${src}/${f#./}" "${host}/${path}/${f#./}${az}" \
        && [ "$(adler32 "${src}/${f#./}")" = "$(xrd xrdfs "${host}" query checksum "${path}/${f#./}${az}" | awk '{print $2}')" ] \
        && { ok=1; break; }
      echo "deliver: ${f} attempt ${n} failed" >&2; sleep $((30 * n)); done
    [ "${ok}" = 1 ] || bad=1
  done < <(cd "${src}" && find -L . -type f)
  return ${bad}
}
# fetch <path or URL> <local file>: stage one input file (a mounted path is copied, anything else read over xrootd).
fetch() {
  local src="$1" dst="$2" url
  if [ -r "${src}" ] && [ -f "${src}" ]; then cp -f "${src}" "${dst}"; return; fi
  url="$(xrd_url "${src}")" || { echo "fetch: ${src} is neither readable here nor an xrootd location" >&2; return 1; }
  xrd xrdcp -f -s "${url}$(xrd_authz "${url}")" "${dst}"
}
# xrd_walk <host> <dir> <authz>: "<size> <path>" for every file under dir. Each directory is listed on its own with the token:
# with an EOS token, `xrdfs ls -R` lists only the top level (the deeper requests go without ?authz) and still exits 0, and a
# directory is matched against the token's tree only with a trailing slash. Fails if any listing fails.
xrd_walk() {
  local host="$1" dir="${2%/}" az="$3" out perm size f
  out="$(xrd xrdfs "${host}" ls -l "${dir}/${az}")" || { echo "xrd_walk: cannot list ${dir}" >&2; return 1; }
  while read -r perm _ _ size _ _ f; do
    [ -n "${f}" ] || continue; case "${f}" in */.sys.v#*) continue;; esac
    case "${perm}" in d*) xrd_walk "${host}" "${f}" "${az}" || return 1;; *) echo "${size} ${f}";; esac
  done <<< "${out}"
}
# fetch_tree <dir path or URL> <local dir>: stage a whole directory tree (e.g. the pile-up pool inputs, once per site) with
# each file's adler32 compared with the server's; a mounted source is copied with cp. Files already present with the right
# size are skipped, so an interrupted copy can simply be rerun. Fails if the listing or any file fails.
fetch_tree() {
  local src="$1" dst="$2" url az rest host path list size f rel n ok bad=0
  mkdir -p "${dst}"
  if [ -d "${src}" ] && [ -r "${src}" ] && ls "${src}" >/dev/null 2>&1; then cp -rL "${src}/." "${dst}/"; return; fi
  url="$(xrd_url "${src}")" || { echo "fetch_tree: ${src} is neither readable here nor an xrootd location" >&2; return 1; }
  az="$(xrd_authz "${url}")" || return 1
  rest="${url#*://}"; host="${url%%://*}://${rest%%/*}"; path="${rest#*/}"
  while [ "${path#/}" != "${path}" ]; do path="${path#/}"; done; path="/${path%/}"
  list="$(xrd_walk "${host}" "${path}" "${az}")" || return 1
  [ -n "${list}" ] || { echo "fetch_tree: no files under ${path}" >&2; return 1; }
  while read -r size f; do
    rel="${f#${path}/}"
    [ -f "${dst}/${rel}" ] && [ "$(stat -c %s "${dst}/${rel}")" = "${size}" ] && continue
    mkdir -p "$(dirname "${dst}/${rel}")"
    ok=0; for n in 1 2 3; do
      xrd xrdcp -f -s "${host}/${f}${az}" "${dst}/${rel}" \
        && [ "$(adler32 "${dst}/${rel}")" = "$(xrd xrdfs "${host}" query checksum "${f}${az}" | awk '{print $2}')" ] && { ok=1; break; }
      echo "fetch_tree: ${rel} attempt ${n} failed" >&2; sleep $((30 * n)); done
    [ "${ok}" = 1 ] || bad=1
  done <<< "${list}"
  echo "fetch_tree: $(echo "${list}" | wc -l) files under ${path} -> ${dst}" >&2
  return ${bad}
}
