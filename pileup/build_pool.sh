#!/bin/bash
# Pileup pool, one job: generate <nevents> minimum-bias events and simulate them in one detector or both. No digitisation,
# no reconstruction, no mixing: the pool files are the input of a later pileup step.
#
#   pileup/build_pool.sh <card> <seed> <nevents> <outdir> [detectors]
#   e.g. pileup/build_pool.sh minbias_inelastic_13p6TeV 100001 250 /data/pool/seed100001            # ATLAS and CMS
#        pileup/build_pool.sh minbias_inelastic_13p6TeV 100001 250 /data/pool/seed100001 cms        # "atlas", "cms" or "atlas cms"
#
# Pool files:   <outdir>/atlas/HITS.pool.root      ATLAS HITS
#               <outdir>/cms/step1_gensim.root     CMS GEN-SIM, RAWSIM event content
# Also there:   the usual layout of run_all.sh (gen/ with the HepMC files, atlas/EVNT.pool.root, step logs, cmd.*, the chain
#               scripts, atlas.log, cms.log) and pool_ids.json / pool_ids.txt, the identities read back from the pool files
#               (summary / one line "<detector> <run> <lumi> <event>" per event), and pool_manifest.txt, the events and
#               bytes of each pool file (pileup/pool_manifest.py; the pileup preflight checks the pool floors with it).
#
# This is run_all.sh with the pool knobs of atlas/run_atlas.sh and cms/run_cms.sh set, nothing else: the generator, both
# simulations and every physics setting (geometry, conditions, simulator, ATLAS simulation preset, CMS beam spot, seeds) are
# those of the signal chain, which is stopped after the simulation step. The same events go to both detectors.
#
# Identity of a pool event, unique across pool jobs as long as their seeds differ (a record of the pool events that a signal
# event used then names them without ambiguity):
#     FIRST = <seed> * 10000 + 1
#     ATLAS   event number FIRST .. FIRST+nevents-1 (run number and lumi blocks are set by the simulation preset)
#     CMS     run 1, luminosity block <seed>, event number FIRST .. FIRST+nevents-1
# The pool event with number E is event E - <seed>*10000 of the generator job with seed E / 10000, in both detectors.
# Limits, checked here: nevents <= 10000; <seed> <= 214747, which keeps event numbers below 2^31 (HepMC event numbers are int).
# Random numbers of the CMS simulation: the engines of stream i of a cmsRun job are seeded <configured seed> + i, so two pool
# jobs with consecutive seeds would share engine seeds on all but one stream and repeat primary-vertex positions (seen: 164
# of 250 events of two such files). A pool job therefore sets CMS_SIM_SEED_OFFSET=1 (cms/run_cms.sh): step 1 gets
# eventSeedOffset = 64 * <seed>, and the engines of the vertex smearing and of Geant4 on stream i are seeded
# 65 * <seed> + i, with i < CMS_NTHREADS <= 64 (more threads are refused): different for every (seed, stream), whatever the
# numbers of threads of the pool jobs; any two different pool seeds are then safe, consecutive included.
# Checked here: the step-1 configuration holds the offset. (The signal chain without pileup is not changed by this.)
# POOL SEEDS AND SIGNAL SEEDS MUST NOT COINCIDE: a signal job with MULTIDET_PILEUP=1 gets the same offset on its step 1, so a
# signal job of seed S simulates its events with the engine seeds of the pool job of seed S (65 * S + i), stream by stream:
# its primary-vertex positions would repeat those of the events of that pool file, which it may overlay. Nothing here or in
# the run scripts enforces it (both take any seed from 1; with the offset at most 12,133,486, scripts/common.sh check_seed,
# and here at most 214,747): whoever makes a pool chooses a range of pool seeds and keeps the signal seeds out of it (e.g.
# pool 100001 to 100040, signal from 150000).
# Pool files made before the stride was 64 (commit f6d3585) have other engine seeds (no offset, or threads * <seed>): rebuild
# them, do not mix them with new ones.
# After the run the identities are read back from the pool files and compared with the above (pileup/pool_ids.py): the job
# fails if a pool file does not hold exactly these events.
set -eo pipefail
CARD="${1:?card name, see config/pythia/ (e.g. minbias_inelastic_13p6TeV)}"; SEED="${2:?seed}"; NEV="${3:?nevents}"; OUT="${4:?output directory}"
DETS="${5:-atlas cms}"
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export MULTIDET_PILEUP=0   # a pool job mixes nothing and needs no pool, whatever the caller's environment or the default says;
                           # set before scripts/common.sh, which then sets none of the defaults of a pileup job either
source "${REPO}/scripts/common.sh"
STRIDE=10000
case "${SEED}${NEV}" in *[!0-9]*) echo "[pool] seed and nevents must be non-negative integers"; exit 1;; esac
[ "${NEV}" -ge 1 ] && [ "${NEV}" -le "${STRIDE}" ] || { echo "[pool] nevents=${NEV}: 1 to ${STRIDE} per seed (event numbers are seed*${STRIDE}+k)"; exit 1; }
[ "${SEED}" -ge 1 ] && [ "${SEED}" -le $(( (2147483647 - STRIDE) / STRIDE )) ] || { echo "[pool] seed=${SEED}: 1 to $(( (2147483647 - STRIDE) / STRIDE )) (event numbers must stay below 2^31)"; exit 1; }
FIRST=$(( SEED * STRIDE + 1 ))
STEPS="gen"
for d in ${DETS}; do case "${d}" in atlas|cms) STEPS="${STEPS} ${d}";; *) echo "[pool] unknown detector '${d}' (atlas, cms)"; exit 1;; esac; done
[ "${STEPS}" != gen ] || { echo "[pool] no detector given"; exit 1; }
mkdirp "${OUT}"; OUT="$(cd "${OUT}" && pwd)"
# The chains bind into their containers only their own subdirectory, /tmp and TMPDIR (scripts/common.sh apptainer_binds), and
# the ATLAS chain reads <outdir>/gen/ through a link: with <outdir> anywhere else (e.g. $PSCRATCH, or a directory bound
# into the job image) Gen_tf found no events.hepmc. The whole job directory is therefore bound into every container of
# this job (APPTAINER_BIND, which apptainer and the cmssw-el9 wrapper honour; tested 2026-12-14 in the Run 3 job image).
# No container, no effect (MULTIDET_NATIVE=1).
export APPTAINER_BIND="${APPTAINER_BIND:+${APPTAINER_BIND},}${OUT}"
echo "[pool] card=${CARD} seed=${SEED} nevents=${NEV} detectors='${DETS}' events ${FIRST}..$(( FIRST + NEV - 1 )) (CMS luminosity block ${SEED}) -> ${OUT}"

export ATLAS_STOP_AFTER=sim ATLAS_FIRST_EVENT="${FIRST}"
export CMS_STOP_AFTER=sim CMS_FIRST_LUMI="${SEED}" CMS_FIRST_EVENT="${FIRST}"
export CMS_SIM_SEED_OFFSET=1   # CMS random engines: no seed shared between pool jobs, whatever their seeds (see the header)
STEPS="${STEPS}" "${REPO}/run_all.sh" "${CARD}" "${SEED}" "${NEV}" "${OUT}"
[[ " ${DETS} " != *" cms "* ]] || grep -q 'RandomNumberGeneratorService\.eventSeedOffset = ' "${OUT}/cms/step1_gensim_cfg.py" \
  || { echo "[pool] ${OUT}/cms/step1_gensim_cfg.py has no eventSeedOffset: this pool file may repeat the vertex positions of the neighbouring seeds"; exit 1; }

# Read the identities back (python3 with ROOT from the pinned LCG view: natively on an EL9 host, else in the EL9 image, as
# scripts/qa.sh does) and compare with what was asked for.
ARGS=(--seed "${SEED}" --nevents "${NEV}" --first-event "${FIRST}" --json "${OUT}/pool_ids.json" --list "${OUT}/pool_ids.txt")
[[ " ${DETS} " == *" atlas "* ]] && ARGS+=(--atlas "${OUT}/atlas/HITS.pool.root")
[[ " ${DETS} " == *" cms "* ]] && ARGS+=(--cms "${OUT}/cms/step1_gensim.root")
if grep -qs 'platform:el9' /etc/os-release; then
  ( source "${REPO}/gen/env_lcg.sh" >/dev/null 2>&1; python3 -P "${REPO}/pileup/pool_ids.py" "${ARGS[@]}" )
else
  source "${REPO}/config/versions.env"
  apptainer exec --no-home $(apptainer_binds) -B "${REPO}" -B "${OUT}" "${ATLAS_CONTAINER}" \
    bash -c 'source "$0/gen/env_lcg.sh" >/dev/null 2>&1; exec python3 -P "$0/pileup/pool_ids.py" "$@"' "${REPO}" "${ARGS[@]}"
fi
# The manifest (events and bytes per pool file, ${OUT}/pool_manifest.txt): the pileup preflight reads the pool's size from it
# without opening a ROOT file (scripts/common.sh check_pool_floor)
bash "${REPO}/pileup/pool_manifest.sh" "${OUT}" pileup/build_pool.sh
echo "[pool] done: ${OUT}"
