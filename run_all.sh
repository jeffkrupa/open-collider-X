#!/bin/bash
# End-to-end driver: Pythia8 -> {ATLAS, CMS} full simulation + reconstruction of the SAME events.
#
#   ./run_all.sh <process> <seed> <nevents> [outdir]
#   e.g. ./run_all.sh zee_13p6TeV 12345 100
#
# Layout of <outdir> (default: output/<process>_seed<seed>_n<nevents>):
#   gen/     events.hepmc3, events.hepmc2, events.json, pythia.cmnd, SHA256SUMS
#   atlas/   EVNT -> HITS -> AOD -> DAOD_PHYSLITE (+ logs)
#   cms/     GEN-SIM -> DIGI-RAW-HLT -> AOD/MiniAOD -> NanoAOD (+ logs)
#
# Each step is a standalone script that can be re-run on its own; the experiment steps
# run in parallel (they are independent given the HepMC file). Set STEPS to restrict, e.g.
#   STEPS="gen cms" ./run_all.sh ...                    # only CMS
#
# Run 3 only (13.6 TeV cards): atlas/run_atlas.sh (MC23e) and cms/run_cms.sh (2024), with or without pile-up (MULTIDET_PILEUP;
# its one default is in scripts/common.sh; docs/CONTAINERS.md "Pileup"). The releases
# and images are picked for the host's architecture, x86_64 or aarch64, in config/versions.env. The Run 2 chains (13 TeV
# cards, MC20a and 2016 UL with pile-up) are in the multidetector-dataset repository; their releases exist for x86_64 only.
set -eo pipefail
PROC="${1:?process name, see config/pythia/}"; SEED="${2:?seed}"; NEV="${3:?nevents}"
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "${REPO}/scripts/common.sh"
check_seed run_all "${SEED}" || exit 1   # here, so that a seed the detector scripts refuse stops the job before the generator
OUT="${4:-${REPO}/output/${PROC}_seed${SEED}_n${NEV}}"
STEPS="${STEPS:-gen atlas cms}"
case "${PROC}" in gun_*) export ATLAS_GEN_JOBCONFIG="${ATLAS_GEN_JOBCONFIG:-999003}";; esac   # single-particle events need the relaxed Gen_tf checks
CARD="${REPO}/config/pythia/${PROC}.cmnd"; [ -f "${CARD}" ] || { echo "[run_all] no card ${CARD}"; exit 1; }
ECM="$(awk -F= '/^[[:space:]]*Beams:eCM/ {v = $2; sub(/!.*/, "", v); print v + 0; exit}' "${CARD}")"
[ "${ECM}" = 13600 ] || { echo "[run_all] ${PROC}: Beams:eCM = ${ECM:-not set}; this repository runs 13.6 TeV (Run 3) cards only"; exit 1; }
for s in ${STEPS}; do case "${s}" in gen|atlas|cms) ;; *) echo "[run_all] unknown step '${s}' (gen, atlas, cms)"; exit 1;; esac; done
# The pileup switch and, with pileup, the pool of the detectors that will mix (scripts/common.sh check_pileup): refused here,
# before the generator runs, with exit status 2; the detector scripts check again
check_pileup run_all "${STEPS}" || exit 2
# MULTIDET_PILEUP=1: the ATLAS chain refuses fewer than 4 events (scripts/common.sh); refused here, before the generator runs
[ "${MULTIDET_PILEUP}" != 1 ] || [[ " ${STEPS} " != *" atlas "* ]] || [ "${ATLAS_STOP_AFTER:-}" = sim ] || check_pileup_nevents run_all "${NEV}" || exit 1
mkdirp "${OUT}"; OUT="$(cd "${OUT}" && pwd)"
echo "[run_all] process=${PROC} seed=${SEED} nevents=${NEV} arch=$(uname -m) steps='${STEPS}'"
echo "[run_all] output: ${OUT}"

if [[ " ${STEPS} " == *" gen "* ]] && [ -n "${GEN_INPUT_DIR:-}" ]; then
  # GEN_INPUT_DIR (default empty): take this seed's generated events from an existing delivery, <dir>/seed<N>/gen/ with
  # events.hepmc3.gz and events.hepmc2.gz (a job run with hepmc=1 and KEEP_HEPMC2=1), instead of running Pythia. Two hosts
  # then simulate byte-identical events, e.g. aarch64 against x86_64, whose generator output can differ in rounding. The
  # files must match that delivery's SHA256SUMS, its card must be this repository's, and it must hold NEV events.
  g="${GEN_INPUT_DIR}/seed${SEED}/gen"; mkdirp "${OUT}/gen"
  for f in events.hepmc3 events.hepmc2; do
    [ -s "${g}/${f}.gz" ] || { echo "[run_all] GEN_INPUT_DIR: no ${g}/${f}.gz"; exit 1; }
    gzip -dc "${g}/${f}.gz" > "${OUT}/gen/${f}"
  done
  [ "$(sha256sum < "${g}/pythia.cmnd")" = "$(sha256sum < "${CARD}")" ] || { echo "[run_all] GEN_INPUT_DIR: ${g}/pythia.cmnd is not ${CARD}"; exit 1; }
  cp -f "${g}/pythia.cmnd" "${g}/events.json" "${OUT}/gen/"
  sha256sum "${OUT}/gen/events.hepmc3" "${OUT}/gen/events.hepmc2" > "${OUT}/gen/SHA256SUMS"
  [ "$(awk '{print $1}' "${g}/SHA256SUMS")" = "$(awk '{print $1}' "${OUT}/gen/SHA256SUMS")" ] || { echo "[run_all] GEN_INPUT_DIR: files do not match ${g}/SHA256SUMS"; exit 1; }
  n="$(grep -c '^E ' "${OUT}/gen/events.hepmc3")"; [ "${n}" = "${NEV}" ] || { echo "[run_all] GEN_INPUT_DIR: ${n} events in ${g}, ${NEV} asked"; exit 1; }
  echo "[gen] generator not run: ${NEV} events from ${g} (GEN_INPUT_DIR), checksums match" | tee "${OUT}/gen/gen.log"; cat "${OUT}/gen/SHA256SUMS"
elif [[ " ${STEPS} " == *" gen "* ]]; then
  "${REPO}/gen/run_gen.sh" "${PROC}" "${SEED}" "${NEV}" "${OUT}/gen"
  # GEN_EXPECT_DIR (default empty): rerunning a chain of an existing production (<dir>/seed<N>/gen/): the regenerated events
  # must be byte-identical to that production's stored events.hepmc3.gz, and both files to its SHA256SUMS (the generator is
  # deterministic), else stop before any chain runs.
  if [ -n "${GEN_EXPECT_DIR:-}" ]; then
    g="${GEN_EXPECT_DIR}/seed${SEED}/gen"; h3="$(sha256sum < "${OUT}/gen/events.hepmc3" | cut -d' ' -f1)"
    [ -s "${g}/SHA256SUMS" ] && [ -s "${g}/events.hepmc3.gz" ] \
      && [ "$(awk '{print $1}' "${g}/SHA256SUMS")" = "$(awk '{print $1}' "${OUT}/gen/SHA256SUMS")" ] \
      && [ "$(gzip -dc "${g}/events.hepmc3.gz" | sha256sum | cut -d' ' -f1)" = "${h3}" ] \
      || { echo "[run_all] regenerated HepMC is not byte-identical to the stored ${g}/events.hepmc3.gz and SHA256SUMS: stopping"; exit 1; }
    echo "[run_all] regenerated HepMC byte-identical to the stored ${g}/events.hepmc3.gz and SHA256SUMS"
  fi
fi

pids=()
if [[ " ${STEPS} " == *" atlas "* ]]; then
  ( "${REPO}/atlas/run_atlas.sh" "${OUT}/gen/events.hepmc3" "${OUT}/atlas" "${SEED}" "${NEV}" > "${OUT}/atlas.log" 2>&1 \
      && echo "[run_all] ATLAS done" || { echo "[run_all] ATLAS FAILED, see ${OUT}/atlas.log"; exit 1; } ) & pids+=($!)
fi
if [[ " ${STEPS} " == *" cms "* ]]; then
  ( "${REPO}/cms/run_cms.sh" "${OUT}/gen/events.hepmc2" "${OUT}/cms" "${SEED}" "${NEV}" > "${OUT}/cms.log" 2>&1 \
      && echo "[run_all] CMS done" || { echo "[run_all] CMS FAILED, see ${OUT}/cms.log"; exit 1; } ) & pids+=($!)
fi
rc=0; for p in "${pids[@]}"; do wait "$p" || rc=1; done
[ $rc -eq 0 ] && echo "[run_all] all steps finished: ${OUT}"
exit $rc
