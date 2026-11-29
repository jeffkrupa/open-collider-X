#!/bin/bash
# scripts/compare_seeds.sh <seed dir A> <seed dir B> [--json out.json] [--label-a A --label-b B]
# Runs scripts/compare_seeds.py (see its header) with the python3 of the pinned LCG view (uproot, awkward, numpy):
# natively on an EL9 host, else inside the EL9 image of the host's architecture, as gen/run_gen.sh does.
set -eo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source "${REPO}/scripts/common.sh"
if [ -z "${CMP_IN_CONTAINER:-}" ] && ! grep -qs 'platform:el9' /etc/os-release; then
  source "${REPO}/config/versions.env"
  binds=""; for a in "$@"; do case "${a}" in /*) d="${a}"; [ -d "${d}" ] || d="$(dirname "${d}")"; [ -d "${d}" ] && binds="${binds} -B ${d}";; esac; done
  CMP_IN_CONTAINER=1 exec apptainer exec --no-home $(apptainer_binds) -B "${REPO}" ${binds} "${ATLAS_CONTAINER}" bash "${REPO}/scripts/compare_seeds.sh" "$@"
fi
source "${REPO}/gen/env_lcg.sh" >/dev/null 2>&1
exec python3 -P "${REPO}/scripts/compare_seeds.py" "$@"
