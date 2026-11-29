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
#   delphes/ HepMC -> Delphes fast sim (ATLAS + CMS cards): atlas_delphes.root, cms_delphes.root (+ logs)  [opt-in]
#
# Each step is a standalone script that can be re-run on its own; the experiment steps
# run in parallel (they are independent given the HepMC file). Set STEPS to restrict or extend, e.g.
#   STEPS="gen cms" ./run_all.sh ...                    # only CMS
#   STEPS="gen atlas cms delphes" ./run_all.sh ...      # also the Delphes fast-sim modality (off by default)
#
# Era, from the card's Beams:eCM (override with ERA=run2|run3):
#   13.6 TeV -> run3: atlas/run_atlas.sh (MC23-style, no pile-up) and cms/run_cms.sh (2024, no pile-up)
#   13 TeV   -> run2: the chains certified against each experiment's open simulation, with pile-up:
#     ATLAS atlas/run_atlas_mc20a.sh (MC20a), presampled background slice ((seed-1+MC20A_BKG_SHIFT) * MC20A_BKG_STRIDE mod MC20A_BKG_NSLICES) + 1 of
#           MC20A_BKG_POOL (<pool>/seed<k>/RDO_BKG.pool.root, a path or xrootd location, staged to the output dir), or the
#           file MC20A_RDO_BKG; derivation content ATLAS_EXTRA_CONTENT (default: all groups of MultiDetPHYSLITE.py)
#     CMS   cms/run_cms_ul16.sh (2016 UL), premix files UL16_PREMIX_LIST (default cms/ul16/premix_UL16_30595.txt, open
#           record 30595 streamed from eospublic), PF-candidate tables in the NanoAOD (UL16_PFNANO, default 1), and with them
#           every track and PF cluster (Track_*, PFCluster{ECAL,HCAL,HF,HO}_*; UL16_TRACKS_CLUSTERS, default = UL16_PFNANO)
set -eo pipefail
PROC="${1:?process name, see config/pythia/}"; SEED="${2:?seed}"; NEV="${3:?nevents}"
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "${REPO}/scripts/common.sh"
OUT="${4:-${REPO}/output/${PROC}_seed${SEED}_n${NEV}}"
STEPS="${STEPS:-gen atlas cms}"
case "${PROC}" in gun_*) export ATLAS_GEN_JOBCONFIG="${ATLAS_GEN_JOBCONFIG:-999003}";; esac   # single-particle events need the relaxed Gen_tf checks
CARD="${REPO}/config/pythia/${PROC}.cmnd"; [ -f "${CARD}" ] || { echo "[run_all] no card ${CARD}"; exit 1; }
ERA="${ERA:-$(awk -F= '/^[[:space:]]*Beams:eCM/ {v = $2; sub(/!.*/, "", v); print (v + 0 == 13000 ? "run2" : "run3"); exit}' "${CARD}")}"
case "${ERA}" in run2|run3) ;; *) echo "[run_all] ERA must be run2 or run3 (got '${ERA}')"; exit 1;; esac
# one ATLAS job overlays one presampled slice (100 events, each used once): more events per job would run out of background
if [ "${ERA}" = run2 ] && [[ " ${STEPS} " == *" atlas "* ]] && [ -z "${MC20A_RDO_BKG:-}" ] && [ "${NEV}" -gt "${MC20A_BKG_EVENTS:-100}" ]; then
  echo "[run_all] Run 2: at most ${MC20A_BKG_EVENTS:-100} events per job (one presampled pile-up slice); got ${NEV}"; exit 1; fi
mkdirp "${OUT}"; OUT="$(cd "${OUT}" && pwd)"
echo "[run_all] process=${PROC} seed=${SEED} nevents=${NEV} era=${ERA} steps='${STEPS}'"
echo "[run_all] output: ${OUT}"

if [[ " ${STEPS} " == *" gen "* ]]; then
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

atlas_run2() {
  if [ -z "${MC20A_RDO_BKG:-}" ]; then   # this seed's presampled pile-up slice, staged next to the chain's output
    # slice k = ((seed - 1) * stride mod N) + 1. Slices are consecutive stretches of the mu profile (paired from its high and low
    # ends), so with a large pool a stride coprime to N (MC20A_BKG_STRIDE, e.g. 389 for N = 1000) spreads the consecutive seeds
    # of one card over the whole profile; stride 1 (default) is the mapping of the 20-slice pool. MC20A_BKG_SHIFT (default 0, any
    # sign) moves a card along that sequence: with one stride for all cards and shift = (card's first ordinal) - (first seed - 1),
    # the cards take consecutive stretches of one ordinal 0..M-1, so each slice gets exactly M/N seeds (M a multiple of N).
    local pool="${MC20A_BKG_POOL:-/eos/project/o/open-collider-sim/inputs/mc20a_pileup_EPOS/presample}" n=${MC20A_BKG_NSLICES:-20}
    local k=$(( ( (SEED - 1 + ${MC20A_BKG_SHIFT:-0}) * ${MC20A_BKG_STRIDE:-1} % n + n ) % n + 1 ))
    mkdirp "${OUT}/atlas"; echo "[run_all] ATLAS pile-up: ${pool}/seed${k}/RDO_BKG.pool.root"
    fetch "${pool}/seed${k}/RDO_BKG.pool.root" "${OUT}/atlas/RDO_BKG.pool.root" || { echo "[run_all] cannot stage the pile-up slice"; return 1; }
    export MC20A_RDO_BKG="${OUT}/atlas/RDO_BKG.pool.root"
  fi
  MC20A_NPROC="${ATLAS_NTHREADS:-4}" MC20A_GEN_JOBCONFIG="${ATLAS_GEN_JOBCONFIG:-999002}" \
  ATLAS_EXTRA_CONTENT="${ATLAS_EXTRA_CONTENT-pflow jetinputs cssk jetlinks elelh truth tracks clusters}" \
    "${REPO}/atlas/run_atlas_mc20a.sh" "${OUT}/gen/events.hepmc2" "${OUT}/atlas" "${SEED}" "${NEV}" 0
}
cms_run2() {
  UL16_PFNANO="${UL16_PFNANO:-1}" UL16_NTHREADS="${CMS_NTHREADS:-4}" UL16_WORK_AREA="${UL16_WORK_AREA:-${CMS_WORK_AREA:-${TMPDIR:-/tmp}/ul16_work}}" \
  UL16_PREMIX_LIST="${UL16_PREMIX_LIST:-${REPO}/cms/ul16/premix_UL16_30595.txt}" \
    "${REPO}/cms/run_cms_ul16.sh" "${OUT}/cms" "${SEED}" "${NEV}" "hepmc:${OUT}/gen/events.hepmc2"
}
# Delphes fast sim: ERA-independent (no pile-up, no conditions), runs both detector cards on the same HepMC3.
delphes_run() { "${REPO}/delphes/run_delphes.sh" "${OUT}/gen/events.hepmc3" "${OUT}/delphes" "${SEED}" "${NEV}"; }
pids=()
if [[ " ${STEPS} " == *" atlas "* ]]; then
  ( if [ "${ERA}" = run2 ]; then atlas_run2; else "${REPO}/atlas/run_atlas.sh" "${OUT}/gen/events.hepmc3" "${OUT}/atlas" "${SEED}" "${NEV}"; fi > "${OUT}/atlas.log" 2>&1 \
      && echo "[run_all] ATLAS done" || { echo "[run_all] ATLAS FAILED, see ${OUT}/atlas.log"; exit 1; } ) & pids+=($!)
fi
if [[ " ${STEPS} " == *" cms "* ]]; then
  ( if [ "${ERA}" = run2 ]; then cms_run2; else "${REPO}/cms/run_cms.sh" "${OUT}/gen/events.hepmc2" "${OUT}/cms" "${SEED}" "${NEV}"; fi > "${OUT}/cms.log" 2>&1 \
      && echo "[run_all] CMS done" || { echo "[run_all] CMS FAILED, see ${OUT}/cms.log"; exit 1; } ) & pids+=($!)
fi
if [[ " ${STEPS} " == *" delphes "* ]]; then
  ( delphes_run > "${OUT}/delphes.log" 2>&1 \
      && echo "[run_all] Delphes done" || { echo "[run_all] Delphes FAILED, see ${OUT}/delphes.log"; exit 1; } ) & pids+=($!)
fi
rc=0; for p in "${pids[@]}"; do wait "$p" || rc=1; done
[ $rc -eq 0 ] && echo "[run_all] all steps finished: ${OUT}"
exit $rc
