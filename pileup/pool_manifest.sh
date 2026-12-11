#!/bin/bash
# Write the manifest of a pileup pool (pileup/pool_manifest.py: events and bytes of every pool file, <dir>/pool_manifest.txt),
# for a pool made before pileup/build_pool.sh and pileup/split_cms_pool.sh wrote one:
#
#   pileup/pool_manifest.sh <pool dir> [tool name]
#   e.g. pileup/pool_manifest.sh /data/pool
#
# <pool dir> as MULTIDET_PILEUP_POOL takes it (one job directory, or a directory of them). Opens every pool file once with ROOT
# (python3 of the pinned LCG view: natively on an EL9 host, else in the EL9 image, as build_pool.sh reads the pool identities).
set -eo pipefail
DIR="${1:?pool directory}"; TOOL="${2:-pileup/pool_manifest.sh}"
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source "${REPO}/scripts/common.sh"
[ -d "${DIR}" ] || { echo "[pool_manifest] ${DIR} is not a directory"; exit 1; }
DIR="$(cd "${DIR}" && pwd)"
if grep -qs 'platform:el9' /etc/os-release; then
  ( source "${REPO}/gen/env_lcg.sh" >/dev/null 2>&1; python3 -P "${REPO}/pileup/pool_manifest.py" "${DIR}" --tool "${TOOL}" --repo "${REPO}" )
else
  source "${REPO}/config/versions.env"
  apptainer exec --no-home $(apptainer_binds) -B "${REPO}" -B "${DIR}" "${ATLAS_CONTAINER}" \
    bash -c 'source "$0/gen/env_lcg.sh" >/dev/null 2>&1; exec python3 -P "$0/pileup/pool_manifest.py" "$@"' "${REPO}" "${DIR}" --tool "${TOOL}" --repo "${REPO}"
fi
