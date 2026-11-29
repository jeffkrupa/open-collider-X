#!/bin/bash
# One seed through the Run 3 job image on a NERSC Perlmutter CPU node (podman-hpc), as a test of the image before other
# platforms. /cvmfs comes from the host (podman-hpc --cvmfs), the job works in TEST_BASE/scratch and delivers to
# TEST_BASE/out/<process>/seed<SEED>. Build first: containers/run3/build.sh <commit> (it migrates the image for the
# compute nodes).
#
#   IMAGE=multidet-run3:<tag> TEST_BASE=$PSCRATCH/multidet-run3/ctest PROCESS=ttbar_13p6TeV SEED=150000 NEVENTS=200 \
#     sbatch -A <account> -C cpu -q shared containers/run3/nersc.sbatch
#
# NEVENTS (default 100), KEEP (default std), HEPMC (default 1). MULTIDET_SITE (default cdn) picks the conditions route;
# KEEP_LOGS (default 1 here) delivers the step logs. EXTRA_ENV: further "-e NAME=value" options for the container
# (e.g. EXTRA_ENV="-e JOB_STEPS=gen"). Every 2 minutes the scratch use (MB, files) is appended to
# TEST_BASE/scratch_usage_<jobid>.txt.
#SBATCH --job-name=arm_run3_ctest
#SBATCH --cpus-per-task=8
#SBATCH --mem=15200M
#SBATCH --time=06:00:00
#SBATCH --output=%x_%j.out
set -eo pipefail
export LC_ALL=C.UTF-8 LANG=C.UTF-8   # podman-hpc (Python click) refuses an ASCII locale
: "${IMAGE:?image tag}" "${TEST_BASE:?test directory}" "${PROCESS:?card}" "${SEED:?seed}"
[ -e "${TEST_BASE}/out/${PROCESS}/seed${SEED}" ] && { echo "${TEST_BASE}/out/${PROCESS}/seed${SEED} exists: not overwriting"; exit 1; }
mkdir -p "${TEST_BASE}/scratch" "${TEST_BASE}/out"
USAGE="${TEST_BASE}/scratch_usage_${SLURM_JOB_ID:-$$}.txt"
( while sleep 120; do echo "$(date +%s) $(du -sm "${TEST_BASE}/scratch" 2>/dev/null | cut -f1) $(find "${TEST_BASE}/scratch" 2>/dev/null | wc -l)"; done ) > "${USAGE}" &
SAMPLER=$!; trap 'kill ${SAMPLER} 2>/dev/null' EXIT
echo "[nersc.sbatch] $(hostname) $(date); ${IMAGE}; ${PROCESS} seed ${SEED}; out ${TEST_BASE}/out"
rc=0
podman-hpc run --rm --cvmfs \
  -v "${TEST_BASE}/scratch:/scratch" -v "${TEST_BASE}/out:/out" \
  -e PROCESS="${PROCESS}" -e SEED="${SEED}" -e NEVENTS="${NEVENTS:-100}" -e KEEP="${KEEP:-std}" -e HEPMC="${HEPMC:-1}" \
  -e KEEP_LOGS="${KEEP_LOGS:-1}" -e FINAL_BASE="/out/${PROCESS}" -e MULTIDET_SITE="${MULTIDET_SITE:-cdn}" ${EXTRA_ENV:-} \
  "${IMAGE}" || rc=$?
echo "[nersc.sbatch] container rc=${rc} at $(date)"
exit ${rc}
