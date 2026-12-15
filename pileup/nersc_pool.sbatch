#!/bin/bash
# Pileup pool on NERSC Perlmutter CPU nodes: a Slurm array of pool jobs (pileup/build_pool.sh, ATLAS and CMS, one task each)
# in the Run 3 job image with /cvmfs from the host (podman-hpc --cvmfs), then one finishing job. Like
# containers/run3/nersc.sbatch, but the image is entered with --entrypoint /bin/bash and runs pileup/nersc_pool.sh from its
# own repository (the entry point, for signal jobs, is not changed). Build the image first: containers/run3/build.sh <commit>.
# Step by step, with the copy to CERN: pileup/NERSC_POOLS.md.
#
#   export IMAGE=multidet-run3:<tag> CARD=<card> POOL_BASE=$PSCRATCH/multidet-pool/<name> NTASKS=10
#   sbatch -A <account> --array=0-$((NTASKS-1)) pileup/nersc_pool.sbatch           # the pool jobs
#   MODE=finish sbatch -A <account> pileup/nersc_pool.sbatch                        # after all of them: check, repack, totals
#   MODE=copy EOS_DEST=root://eoshome-<u>.cern.ch//eos/user/<u>/<user>/<dir> EOS_TOKEN_FILE=<file> \
#     sbatch -A <account> pileup/nersc_pool.sbatch                                  # the finished pool as one tar file to EOS
#
# IMAGE      the image (its repository is the one that runs: CARD must be config/pythia/<CARD>.cmnd of that commit)
# CARD       the pool card: minbias_inelastic_cp5_13p6TeV (CP5, the pool card); minbias_inelastic_13p6TeV (Monash) is the alternative
# POOL_BASE  where everything goes: jobs/seed<SEED>/ (one pool job each, build_pool.sh's layout), pool/ (the finished pool:
#            CMS in files of 3 events, ZSTD; ATLAS files hard-linked; pool_manifest.txt; nersc_pool_summary.txt), check/
#            (the finishing step's identity lists), scratch/ (task directories, removed at the end of each task)
# NEVENTS    events per task (default 1000; build_pool.sh takes at most 10000). Sized for the time limit below: at
#            NERSC a task of 1000 events should take 1.2 to 1.7 h [projected, not measured at NERSC: test P1 on lxplus9110,
#            ATLAS simulation 3.11 s wall per event with 4 threads and 3 min per job outside the loop (CMS, 0.52 s per
#            event, runs alongside and ends first): 0.9 h on lxplus9110, times 1.3 for Perlmutter (ATLAS simulation of 200 ttbar events 64.6 min
#            at NERSC on 2026-11-29 against 49.6 min on lxplus9110), plus up to 30 min of start-up with a cold CVMFS cache].
#            --time=06:00:00 leaves a factor of 3.5 or more; the shared QOS allows 48 h (NERSC job policy page, read
#            2026-12-14). A larger pool is more tasks (the array, NTASKS), not more events per task.
# SEED_BASE, SEED_STRIDE   task i is pool seed SEED_BASE + SEED_STRIDE * i (defaults 200001 and 1: seeds 200001 .. 200000 +
#            NTASKS). build_pool.sh's rules: seeds 1 to 214747, any two different seeds give disjoint event numbers
#            (seed * 10000 + 1 ..) and disjoint CMS engine seeds, consecutive ones included. POOL SEEDS MUST NOT BE SIGNAL
#            SEEDS (build_pool.sh header): the signal seeds in use are 150000 and up (tests 150000 to 150003), the test pools
#            100000 to 100004; pools from this script take 200001 and up: keep signal productions below 200001 (or above
#            214747), or move SEED_BASE.
# NTASKS     finish: the number of array tasks (0 .. NTASKS-1); the finishing step checks exactly their seeds
# MODE       task (default, one array task), finish, or copy
# EOS_DEST   copy: the xrootd URL of a directory; POOL_BASE/pool goes there as <basename of POOL_BASE>.tar and .tar.sha256
#            (made once in POOL_BASE/ship/), each file's adler32 compared with EOS's (scripts/common.sh deliver).
#            Credentials: EOS_TOKEN_FILE (a file with an EOS token, `eos token` on lxplus, pileup/NERSC_POOLS.md), or
#            KRB5CCNAME (a Kerberos ticket cache file of a CERN.CH principal); bound read-only into the container
# Also: MULTIDET_SITE (default cdn: conditions through the openhtc.io CDN), SPLIT_JOBS (copy jobs of the finishing step,
# default 4), EXTRA_ENV (further -e NAME=value options for the container), RUNTIME (default podman-hpc if installed, else
# podman: then /cvmfs is bound with -v, as containers/run3/acceptance.sh does).
#
# A task whose job directory holds nersc_pool.done for the same card, seed, events and packing is skipped (exit 0): the
# whole array can be submitted again after a failure. A job directory without it (a task that failed or was killed) is
# refused (exit 1), never overwritten: look at it, remove it, submit that index again. The finishing step refuses unless
# every task is complete; its output is pool/ (exit 0, totals printed), or exit 1 with the reason.
#SBATCH --job-name=nersc_pool
#SBATCH --qos=shared
#SBATCH --constraint=cpu
#SBATCH --cpus-per-task=8
#SBATCH --mem=15200M
#SBATCH --time=06:00:00
#SBATCH --output=%x_%A_%a.out
set -eo pipefail
export LC_ALL=C.UTF-8 LANG=C.UTF-8   # podman-hpc (Python click) refuses an ASCII locale
: "${IMAGE:?image tag}" "${CARD:?pool card (config/pythia/<card>.cmnd in the image)}" "${POOL_BASE:?pool directory}"
MODE="${MODE:-task}"; NEV="${NEVENTS:-1000}"; BASE="${SEED_BASE:-200001}"; STRIDE="${SEED_STRIDE:-1}"
for v in "NEVENTS=${NEV}" "SEED_BASE=${BASE}" "SEED_STRIDE=${STRIDE}"; do case "${v#*=}" in ''|*[!0-9]*|0*) echo "[nersc_pool.sbatch] ${v}: a positive integer"; exit 2;; esac; done
RUNTIME="${RUNTIME:-$(command -v podman-hpc || command -v podman || true)}"
case "${RUNTIME}" in
  *podman-hpc) HOSTOPTS=(--cvmfs);;
  "") echo "[nersc_pool.sbatch] no podman-hpc or podman"; exit 2;;
  *) HOSTOPTS=(--security-opt label=disable -v /cvmfs:/cvmfs:ro)
     "${RUNTIME}" image exists "${IMAGE}" || { echo "[nersc_pool.sbatch] no image ${IMAGE}"; exit 2; };;
esac
mkdir -p "${POOL_BASE}/jobs" "${POOL_BASE}/scratch"; POOL_BASE="$(cd "${POOL_BASE}" && pwd)"
# the image's repository, unpacked into a task directory of the scratch; pileup/nersc_pool.sh removes it at the end
UNPACK='set -e; T="$(mktemp -d /scratch/nersc_pool_XXXXXX)"; mkdir "${T}/repo"; tar xzf "${REPO_TARBALL:-/opt/multidet/repo.tar.gz}" -C "${T}/repo"; exec bash "${T}/repo/pileup/nersc_pool.sh" "$@"'
OPTS=()   # more options for the container (copy: the credentials)
run() {   # run <nersc_pool.sh arguments>: the image with the pool base at /pool
  "${RUNTIME}" run --rm "${HOSTOPTS[@]}" "${OPTS[@]}" -v "${POOL_BASE}/scratch:/scratch" -v "${POOL_BASE}:/pool" \
    -e MULTIDET_SITE="${MULTIDET_SITE-cdn}" -e ATLAS_HITS_PACKING=readback -e NERSC_POOL_JOB="${JOBID}" ${SPLIT_JOBS:+-e SPLIT_JOBS="${SPLIT_JOBS}"} ${EXTRA_ENV:-} \
    --entrypoint /bin/bash "${IMAGE}" -c "${UNPACK}" nersc_pool "$@"
}
rc=0
case "${MODE}" in
  task)
    IDX="${SLURM_ARRAY_TASK_ID:?an array task: sbatch --array=0-<NTASKS-1>}"; SEED=$(( BASE + STRIDE * IDX ))
    JOBID="${SLURM_ARRAY_JOB_ID:-${SLURM_JOB_ID:-$$}}_${IDX}"; JOB="${POOL_BASE}/jobs/seed${SEED}"
    WANT="card=${CARD} seed=${SEED} nevents=${NEV} atlas_hits_packing=readback"
    if [ -e "${JOB}" ]; then
      if [ -f "${JOB}/nersc_pool.done" ] && [ "$(head -1 "${JOB}/nersc_pool.done")" = "${WANT}" ]; then echo "[nersc_pool.sbatch] task ${IDX}: ${JOB} is complete (${WANT}): skipped"; exit 0; fi
      if [ -f "${JOB}/nersc_pool.done" ]; then echo "[nersc_pool.sbatch] task ${IDX}: ${JOB} was made as '$(head -1 "${JOB}/nersc_pool.done")', not '${WANT}': refused"; exit 1; fi
      echo "[nersc_pool.sbatch] task ${IDX}: ${JOB} exists without nersc_pool.done (a task that failed or was killed): refused, not overwritten. Look at it (its atlas.log, cms.log and the task's .out file), remove it, and submit index ${IDX} again"; exit 1
    fi
    echo "[nersc_pool.sbatch] $(hostname) $(date); ${IMAGE}; task ${IDX}: ${CARD} seed ${SEED}, ${NEV} events -> ${JOB}"
    run task "${CARD}" "${SEED}" "${NEV}" "/pool/jobs/seed${SEED}" || rc=$?;;
  finish)
    NT="${NTASKS:?NTASKS, the number of array tasks of this pool}"; case "${NT}" in ''|*[!0-9]*|0*) echo "[nersc_pool.sbatch] NTASKS=${NT}: a positive integer"; exit 2;; esac
    JOBID="${SLURM_JOB_ID:-$$}"; SEEDS=(); for (( i = 0; i < NT; i++ )); do SEEDS+=($(( BASE + STRIDE * i ))); done
    echo "[nersc_pool.sbatch] $(hostname) $(date); ${IMAGE}; finish ${POOL_BASE}: ${NT} tasks, seeds ${SEEDS[0]} .. ${SEEDS[NT-1]}, ${NEV} events each, ${CARD}"
    run finish /pool "${CARD}" "${NEV}" "${SEEDS[@]}" || rc=$?
    [ "${rc}" != 0 ] || echo "[nersc_pool.sbatch] the pool: ${POOL_BASE}/pool";;
  copy)
    DEST="${EOS_DEST:?EOS_DEST, the xrootd URL of a directory on EOS, e.g. root://eoshome-<u>.cern.ch//eos/user/<u>/<user>/<dir>}"; JOBID="${SLURM_JOB_ID:-$$}"
    if [ -n "${EOS_TOKEN_FILE:-}" ]; then [ -s "${EOS_TOKEN_FILE}" ] || { echo "[nersc_pool.sbatch] EOS_TOKEN_FILE=${EOS_TOKEN_FILE}: missing or empty"; exit 2; }
      OPTS+=(-v "$(cd "$(dirname "${EOS_TOKEN_FILE}")" && pwd)/$(basename "${EOS_TOKEN_FILE}"):/tmp/eos_token:ro" -e EOS_TOKEN_FILE=/tmp/eos_token)
    else cc="${KRB5CCNAME:-}"; cc="${cc#FILE:}"; [ -n "${cc}" ] && [ -f "${cc}" ] || { echo "[nersc_pool.sbatch] copy needs EOS_TOKEN_FILE (an EOS token) or KRB5CCNAME (a Kerberos ticket cache file)"; exit 2; }
      OPTS+=(-v "${cc}:/tmp/krb5cc_copy:ro" -e KRB5CCNAME=FILE:/tmp/krb5cc_copy); fi
    echo "[nersc_pool.sbatch] $(hostname) $(date); ${IMAGE}; copy ${POOL_BASE}/pool -> ${DEST}"
    run copy /pool "$(basename "${POOL_BASE}")" "${DEST}" || rc=$?;;
  *) echo "[nersc_pool.sbatch] MODE=${MODE}: task, finish or copy"; exit 2;;
esac
echo "[nersc_pool.sbatch] container rc=${rc} at $(date)"
exit ${rc}
