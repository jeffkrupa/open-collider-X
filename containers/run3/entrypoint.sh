#!/bin/bash
# multidet-run3: entry point of the Run 3 job image (containers/run3/Containerfile). Runs one seed through the
# repository's own condor/job.sh, unchanged: generator + ATLAS MC23e + CMS 2024 (no pile-up), keep tier, delivery, cleanup.
#
#   <run> multidet-run3 <process> <seed> <nevents> <final dir> [keep=min|aod|std|all] [hepmc=0|1]      (as condor/job.sh)
#   <run> -e PROCESS=ttbar_13p6TeV -e SEED0=150000 -e FINAL_BASE=/out/ttbar_13p6TeV multidet-run3       (array form)
#
# Array form (no arguments): SEED, or SEED0 + the task index of the scheduler: AWS Batch AWS_BATCH_JOB_ARRAY_INDEX,
# Kubernetes Indexed Job JOB_COMPLETION_INDEX, Slurm SLURM_ARRAY_TASK_ID, or TASK_INDEX. The seed goes to
# FINAL_BASE/seed<SEED>; NEVENTS (default 100), KEEP (default min) and HEPMC (default 0) as in slurm/submit.sbatch.
# Every other variable of the chain (JOB_STEPS, KEEP_LOGS, ATLAS_*, CMS_*, ...) is passed through the environment as on
# any site.
#
# The host provides /cvmfs (bind mount) and a writable scratch directory; the chain enters its CVMFS images itself with
# this image's apptainer, so the container must allow unprivileged user namespaces (podman, or docker with a seccomp
# profile that allows them, or a privileged container). Site knobs, none of which changes a physics setting:
#   MULTIDET_SITE  config/site/<name>/site.env of the repository being run: each NAME=value in it is exported unless NAME
#                  is already set (e.g. cdn: ATLAS and CMS conditions through the openhtc.io CDN, for hosts without a squid)
#   SCRATCH_BASE   where the job works (default /scratch if writable, else /tmp): one directory per task under it, removed
#                  after a successful delivery and kept when the delivery fails (job.sh exit code >= 100)
#   MULTIDET_CPUS  cores the job may use (default: the container's CPU quota from cgroups, else nproc). Set it where the
#                  platform limits CPUs by weight only (AWS Batch vCPUs are CPU shares): nproc then sees the whole host,
#                  and job.sh runs ATLAS and CMS concurrently with 4 threads each for 8 or more cores, one after the other
#                  with all cores below 8.
#   REPO_TARBALL   the repository to run (default: the one built into the image, /opt/multidet/repo.tar.gz)
#
# Self-contained image (containers/run3/selfcontained; its ENV sets MULTIDET_NATIVE=1): the image is itself the EL9
# userland and holds the releases as plain directories at their /cvmfs paths. Nothing is bound and no container is entered
# (no apptainer, no user namespaces): the preflight then checks the pins' paths in the image, not the CVMFS OS images, and
# HOME is the task's scratch directory. With MULTIDET_SITE=offline the conditions are local files too (their paths are
# checked as well), and the job needs no network.
#
# Architecture. The image exists for linux/amd64 and linux/arm64, and so does every release the chain uses
# (config/versions.env picks the builds of the host, `uname -m`): the whole chain is native on both, nothing is emulated.
# Before the job starts, this entry point checks that the host's builds are visible under /cvmfs and that apptainer can
# enter the EL9 image of the host's architecture, and exits 2 with the reason if not.
set -eo pipefail
IMG=/opt/multidet
export REPO_TARBALL="${REPO_TARBALL:-${IMG}/repo.tar.gz}"
[ -s "${REPO_TARBALL}" ] || { echo "[multidet-run3] no repository tarball ${REPO_TARBALL}"; exit 2; }
from_tar() { tar xzf "${REPO_TARBALL}" -O "./$1" 2>/dev/null || tar xzf "${REPO_TARBALL}" -O "$1" 2>/dev/null; }   # one file of the repository tarball

if [ $# -ge 4 ]; then PROCESS=$1; SEED=$2; NEVENTS=$3; FINAL=$4; KEEP="${5:-${KEEP:-min}}"; HEPMC="${6:-${HEPMC:-0}}"
elif [ $# -eq 0 ]; then
  : "${PROCESS:?PROCESS (card name, config/pythia/<card>.cmnd)}"
  if [ -z "${SEED:-}" ]; then
    IDX="${AWS_BATCH_JOB_ARRAY_INDEX:-${JOB_COMPLETION_INDEX:-${SLURM_ARRAY_TASK_ID:-${TASK_INDEX:-}}}}"
    [ -n "${SEED0:-}" ] && [ -n "${IDX}" ] || { echo "[multidet-run3] set SEED, or SEED0 and a task index"; exit 2; }
    SEED=$((SEED0 + IDX))
  fi
  FINAL="${FINAL_BASE:?FINAL_BASE (the card directory; the seed goes to FINAL_BASE/seed<SEED>)}/seed${SEED}"
  NEVENTS="${NEVENTS:-100}"; KEEP="${KEEP:-min}"; HEPMC="${HEPMC:-0}"
else echo "usage: multidet-run3 [<process> <seed> <nevents> <final dir> [keep] [hepmc]]  (none: array form, see the header)"; exit 2
fi

# site knobs from the repository's config/site/<name>/site.env; variables set by the caller win
if [ -n "${MULTIDET_SITE:-}" ]; then
  SITE_ENV="$(from_tar "config/site/${MULTIDET_SITE}/site.env")" || { echo "[multidet-run3] MULTIDET_SITE=${MULTIDET_SITE}: no config/site/${MULTIDET_SITE}/site.env in ${REPO_TARBALL}"; exit 2; }
  while IFS= read -r line; do
    case "${line}" in ''|'#'*) continue;; esac
    name="${line%%=*}"; val="${line#*=}"
    [[ "${name}" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || { echo "[multidet-run3] bad line in site.env: ${line}"; exit 2; }
    if [ -n "${!name+set}" ]; then echo "[multidet-run3] site ${MULTIDET_SITE}: ${name} already set, kept"; continue; fi
    case "${val}" in \'*\') val="${val:1:${#val}-2}";; esac
    export "${name}=${val}"; echo "[multidet-run3] site ${MULTIDET_SITE}: ${name}=${val}"
  done <<< "${SITE_ENV}"
fi

# cores: explicit, else the cgroup CPU quota (docker --cpus, Kubernetes limits), else what the scheduler pinned us to
cgroup_cpus() {
  local q="" p=""
  if [ -r /sys/fs/cgroup/cpu.max ]; then read -r q p < /sys/fs/cgroup/cpu.max
  elif [ -r /sys/fs/cgroup/cpu/cpu.cfs_quota_us ]; then q=$(cat /sys/fs/cgroup/cpu/cpu.cfs_quota_us); p=$(cat /sys/fs/cgroup/cpu/cpu.cfs_period_us); fi
  case "${q}" in ''|max|-1) return 0;; esac
  [ "${p:-0}" -gt 0 ] && [ $((q / p)) -ge 1 ] && echo $((q / p))
  return 0
}

# preflight (see the header): the pins of this host's architecture, their paths under /cvmfs, and apptainer into the EL9 image
# (MULTIDET_NATIVE=1: the pins' paths in this image only), and the files of local conditions if the knobs name any
HOST_ARCH="$(uname -m)"
PINS="$(from_tar config/versions.env)" || { echo "[multidet-run3] no config/versions.env in ${REPO_TARBALL}"; exit 2; }
PIN_CHECK='
echo "pins ${MULTIDET_ARCH}: ${LCG_RELEASE}/${LCG_PLATFORM}, Athena ${ATHENA_RELEASE}, ${CMSSW_RELEASE}/${SCRAM_ARCH}"
echo "image ${ATLAS_CONTAINER}"
for p in "/cvmfs/sft.cern.ch/lcg/views/${LCG_RELEASE}/${LCG_PLATFORM}/setup.sh" "${ATLAS_CONTAINER}/usr/bin/bash" "${CMS_CONTAINER_WRAPPER}" \
         "/cvmfs/cms.cern.ch/${SCRAM_ARCH}/cms/cmssw/${CMSSW_RELEASE}/src" "/cvmfs/unpacked.cern.ch/registry.hub.docker.com/cmssw/el9:${MULTIDET_ARCH}/usr/bin/bash" \
         "/cvmfs/atlas-condb.cern.ch/repo"; do
  # MULTIDET_NATIVE=1: no OS image is entered, and atlas-condb holds only the files the local conditions name
  case "${MULTIDET_NATIVE:-0}${p}" in 1"${ATLAS_CONTAINER}"/*|1"${CMS_CONTAINER_WRAPPER}"|1/cvmfs/unpacked.cern.ch/*|1/cvmfs/atlas-condb.cern.ch/repo) continue;; esac
  [ -e "${p}" ] || echo "missing ${p}"
done
# local conditions (site offline): the file sourced after asetup, and the SQLite file of a CMS_CONDITIONS <tag>,sqlite_file:<path>
SQL=""; case "${CMS_CONDITIONS:-}" in *,sqlite_file:*) SQL="${CMS_CONDITIONS##*,sqlite_file:}";; esac
for p in "${ATLAS_SETUP_EXTRA:-}" "${SQL}"; do [ -z "${p}" ] || [ -e "${p}" ] || echo "missing ${p}"; done
ls -d "/cvmfs/atlas.cern.ch/repo/sw/software/${ATHENA_RELEASE%.*}/Athena/${ATHENA_RELEASE}/InstallArea/${MULTIDET_ARCH}"-* >/dev/null 2>&1 \
  || echo "missing /cvmfs/atlas.cern.ch/repo/sw/software/${ATHENA_RELEASE%.*}/Athena/${ATHENA_RELEASE}/InstallArea/${MULTIDET_ARCH}-*"'
PRE="$(bash -c "${PINS}"$'\n'"${PIN_CHECK}" 2>&1)" || { echo "[multidet-run3] ${PRE}"; exit 2; }
echo "[multidet-run3] host ${HOST_ARCH}: $(sed -n '1p' <<< "${PRE}")"
if grep -q '^missing ' <<< "${PRE}"; then
  hint="is /cvmfs bound into the container, with sft, atlas, atlas-condb, cms and unpacked?"
  [ "${MULTIDET_NATIVE:-0}" != 1 ] || hint="MULTIDET_NATIVE=1: the releases, and with site offline the conditions files, are expected inside this image"
  echo "[multidet-run3] not found (${hint}):"; grep '^missing ' <<< "${PRE}" | sed 's/^missing /  /'; exit 2
fi
EL9="$(sed -n 's/^image //p' <<< "${PRE}")"
probe="${HOST_ARCH}"; [ "${MULTIDET_NATIVE:-0}" = 1 ] || probe="$(apptainer exec --no-home "${EL9}" uname -m 2>/dev/null)" || true   # native: nothing to enter
if [ "${probe}" != "${HOST_ARCH}" ]; then
  echo "[multidet-run3] apptainer cannot enter ${EL9} (\`uname -m\` in it gave '${probe}', expected ${HOST_ARCH})."
  echo "[multidet-run3] The container must allow unprivileged user namespaces (see the header). apptainer:"
  apptainer exec --no-home "${EL9}" true 2>&1 | tail -3 || true
  exit 2
fi

CPUS="${MULTIDET_CPUS:-$(cgroup_cpus)}"; CPUS="${CPUS:-$(nproc)}"
export _CONDOR_JOB_CPUS="${CPUS}"   # job.sh takes its core count from the scheduler's variable; HTCondor's is read first

# scratch: a directory of this task's own, given to job.sh as TMPDIR (it works there and binds it into the chain's images)
SCRATCH_BASE="${SCRATCH_BASE:-/scratch}"; { [ -d "${SCRATCH_BASE}" ] && [ -w "${SCRATCH_BASE}" ]; } || SCRATCH_BASE=/tmp
TASKDIR="$(mktemp -d "${SCRATCH_BASE}/multidet_${PROCESS}_seed${SEED}_XXXXXX")"
unset _CONDOR_SCRATCH_DIR SLURM_TMPDIR; export TMPDIR="${TASKDIR}"
export USER="${USER:-$(id -un 2>/dev/null || echo multidet)}"
[ "${MULTIDET_NATIVE:-0}" != 1 ] || export HOME="${TASKDIR}"   # native: the tools run in this userland; what they write to HOME goes with the task directory

echo "[multidet-run3] image: $(tr '\n' ' ' 2>/dev/null < "${IMG}/IMAGE_INFO")host=${HOST_ARCH}"
echo "[multidet-run3] repository: $(from_tar PROVENANCE | head -1); ${PROCESS} seed ${SEED} n ${NEVENTS} -> ${FINAL} keep=${KEEP} hepmc=${HEPMC}; cpus ${CPUS}; scratch ${TASKDIR}"
from_tar condor/job.sh > "${TASKDIR}/job.sh"
rc=0; bash "${TASKDIR}/job.sh" "${PROCESS}" "${SEED}" "${NEVENTS}" "${FINAL}" "${KEEP}" "${HEPMC}" || rc=$?
cd /
# the task directory is ours alone: remove what is left (tool temp files) unless the delivery failed (results in keep/)
if [ "${rc}" -lt 100 ]; then rm -rf "${TASKDIR}"; else echo "[multidet-run3] delivery failed: results left in ${TASKDIR}/keep"; fi
exit ${rc}
