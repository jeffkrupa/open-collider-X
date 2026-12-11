#!/bin/bash
# scripts/qa.sh <run dir> [--out DIR] [--requested N] [--rc RC] [--concurrency MODE] [--cpus-used N] [--job-wall S] [--steps "gen atlas cms"] [--allow-missing-timing] [--pileup-expected 0|1]
# QA and timing of one run: runs scripts/qa.py (see its header) with the python3 of the pinned LCG view (uproot, awkward, numpy,
# matplotlib): natively on an EL9 host, else inside the EL9 image of the host's architecture, as scripts/compare_seeds.sh does.
# Writes <out>/timing.json and <out>/qa/ (default <out> = the run dir). Exit status 1 if a check failed; 2, and nothing written,
# if no --out is given and the run dir already has a timing.json (a delivery: give --out to redo its QA elsewhere); 3, and
# nothing written, if the LCG view cannot be set up.
set -eo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source "${REPO}/scripts/common.sh"
if [ -z "${CMP_IN_CONTAINER:-}" ] && ! grep -qs 'platform:el9' /etc/os-release; then
  source "${REPO}/config/versions.env"
  binds=""; for a in "$@"; do case "${a}" in /*) d="${a}"; [ -d "${d}" ] || d="$(dirname "${d}")"; [ -d "${d}" ] && binds="${binds} -B ${d}";; esac; done
  CMP_IN_CONTAINER=1 exec apptainer exec --no-home $(apptainer_binds) -B "${REPO}" ${binds} "${ATLAS_CONTAINER}" bash "${REPO}/scripts/qa.sh" "$@"
fi
source "${REPO}/gen/env_lcg.sh" >/dev/null 2>&1 || {   # also sources config/versions.env
  echo "[qa] no QA done: the LCG view could not be set up (${LCG_VIEW:-gen/env_lcg.sh}/setup.sh); nothing written" >&2; exit 3; }
export ATHENA_RELEASE CMSSW_RELEASE SCRAM_ARCH LCG_RELEASE   # release pins recorded in timing.json
exec python3 -P "${REPO}/scripts/qa.py" "$@"
