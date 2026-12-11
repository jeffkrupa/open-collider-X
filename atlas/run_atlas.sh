#!/bin/bash
# Step 2a: ATLAS full Geant4 simulation + reconstruction of an external HepMC file.
#
#   atlas/run_atlas.sh <events.hepmc3|hepmc2> <outdir> <seed> <nevents>
#
# Chain (Athena ${ATHENA_RELEASE}, Run-3 MC23 geometry/conditions, no trigger; NO pile-up unless MULTIDET_PILEUP=1, see below):
#   HepMC --Gen_tf.py--> EVNT --Sim_tf.py (FullG4MT_QS)--> HITS --Reco_tf.py--> AOD --Derivation_tf.py--> DAOD_PHYSLITE
#   The single DAOD_PHYSLITE also carries the constituent-level content (particle-flow objects before overlap removal,
#   full truth, all tracks, topoclusters) added by atlas/python/MultiDetPHYSLITE.py (ATLAS_EXTRA_CONTENT).
# Runs inside the ATLAS AlmaLinux9 apptainer image of the host's architecture with CVMFS; conditions come from Frontier (no grid proxy needed).
# Every step writes log.<step> and a full transform report in <outdir>.
set -eo pipefail
HEPMC="${1:?input HepMC file}"; OUT="${2:?output dir}"; SEED="${3:?seed}"; NEV="${4:?nevents}"
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source "${REPO}/scripts/common.sh"
source "${REPO}/config/versions.env"
check_seed atlas "${SEED}" || exit 1   # digits only; with the pileup switch also the upper bound (scripts/common.sh)
mkdirp "${OUT}"; OUT="$(cd "${OUT}" && pwd)"; HEPMC="$(readlink -f "${HEPMC}")"

# ---- physics/conditions configuration (edit here, not in the commands below) ----
ATLAS_GEOMETRY="${ATLAS_GEOMETRY:-ATLAS-R3S-2021-03-02-00}"
ATLAS_CONDITIONS="${ATLAS_CONDITIONS:-OFLCOND-MC23-SDR-RUN3-11-02}"
ATLAS_SIMULATOR="${ATLAS_SIMULATOR:-FullG4MT_QS}"
ATLAS_SIM_PREINCLUDE="${ATLAS_SIM_PREINCLUDE:-Campaigns.MC23eSimulationMultipleIoV}"
ATLAS_RECO_PREINCLUDE="${ATLAS_RECO_PREINCLUDE:-$([ "${MULTIDET_PILEUP}" = 1 ] && [ "${ATLAS_STOP_AFTER:-}" != sim ] && echo Campaigns.MC23e || echo Campaigns.MC23eNoPileUp)}"   # MULTIDET_PILEUP: below
ATLAS_ECM_GEV="${ATLAS_ECM_GEV:-13600}"
ATLAS_NTHREADS="${ATLAS_NTHREADS:-4}"   # AthenaMT for Sim_tf/Reco_tf; output is identical to 1 thread (verified, without pileup), sim wall time 2.4x faster. With MULTIDET_PILEUP=1 not event by event: the order of HITS (thread timing) decides which event gets which pileup and mu (below)
ATLAS_GEN_JOBCONFIG="${ATLAS_GEN_JOBCONFIG:-999002}"         # atlas/jobconfig/<DSID>: 999002 Pythia processes, 999003 particle gun (run_all.sh picks it for gun_* cards)
ATLAS_DERIV_FORMATS="${ATLAS_DERIV_FORMATS:-PHYSLITE}"         # add FTAG1 for the official flavour-tagging format (post-overlap-removal FlowElements)
ATLAS_EXTRA_CONTENT="${ATLAS_EXTRA_CONTENT:-pflow jetinputs cssk jetlinks elelh truth tracks clusters}"   # constituent-level content added to DAOD_PHYSLITE (atlas/python/MultiDetPHYSLITE.py); "" = plain PHYSLITE
ATLAS_PFLOW_DUMP="${ATLAS_PFLOW_DUMP:-0}"                        # 1: also write the flat pflow.root via atlas/dump_pflow.py (same content as the pflow+truth groups above)
# Site knob (NOT physics): ATLAS_FRONTIER_SERVER (default empty) is a FRONTIER_SERVER string exported before asetup, for
# hosts with no Frontier squid of their own (e.g. config/site/cdn: the openhtc.io CDN). asetup keeps a FRONTIER_SERVER that
# is already set; the value in force is printed after asetup. Empty leaves the default of asetup for this host. The
# conditions tag and geometry are unchanged, only the route to the conditions.
ATLAS_FRONTIER_SERVER="${ATLAS_FRONTIER_SERVER:-}"
# Conditions knob (NOT physics): ATLAS_SETUP_EXTRA (default empty) is a file sourced right after asetup. config/site/offline
# names the one that comes with a local replica of the conditions (containers/run3/selfcontained/conditions.sh: it sets
# FRONTIER_SERVER to a closed local port, which is never contacted, and points CORAL_DBLOOKUP_PATH at SQLite files), so the
# same tags are read from files, without network.
SETUP_EXTRA=""; [ -z "${ATLAS_SETUP_EXTRA:-}" ] || SETUP_EXTRA=$'\n'"[ -r '${ATLAS_SETUP_EXTRA}' ] || { echo '[atlas] ATLAS_SETUP_EXTRA: cannot read ${ATLAS_SETUP_EXTRA}'; exit 1; }; source '${ATLAS_SETUP_EXTRA}'; echo '[atlas] sourced ${ATLAS_SETUP_EXTRA} (ATLAS_SETUP_EXTRA)'"
# Pileup-pool knobs (NOT physics; used by pileup/build_pool.sh). All empty by default, and then atlas_chain.sh is
# byte-identical to the one written before the knobs existed.
#   ATLAS_STOP_AFTER=sim    stop after Sim_tf: EVNT and HITS only, no Reco_tf, no Derivation_tf.
#   ATLAS_FIRST_EVENT=<n>   number of the first event, passed as Gen_tf --firstEvent (the transform's default is 1): events are
#                           numbered n, n+1, ... in EVNT (EventInfo and the HepMC record) and keep that number in HITS.
#   ATLAS_HITS_PACKING=readback   how Sim_tf packs HITS.pool.root, for a file that is read back many times (a pileup pool): ZSTD
#                           level 1 and one event per basket, by the release's own flags Output.TemporaryStreams and
#                           Output.TreeAutoFlush, in place of its default for HITS (LZMA level 1, baskets flushed after at
#                           most 10 events: 4 to 5 minimum-bias events each). The events are the same; the file is 17 to
#                           18% larger. Why: the pileup digitisation unpacks a whole basket for every pool event it reads,
#                           and LZMA is slow to unpack. Measured (200 ttbar events, 4 sub-jobs x 4 workers, one node,
#                           2026-12-11, pool of 500 events as Sim_tf writes it by default and re-packed this way),
#                           digitisation CPU: read in sequence 7,411 s and 6,581 s; a random 5% of the positions
#                           (ATLAS_PILEUP_READ=thin:0.05:1) 11,364 s and 6,612 s.
ATLAS_STOP_AFTER="${ATLAS_STOP_AFTER:-}"; ATLAS_FIRST_EVENT="${ATLAS_FIRST_EVENT:-}"; ATLAS_HITS_PACKING="${ATLAS_HITS_PACKING:-}"
case "${ATLAS_STOP_AFTER}" in ""|sim) ;; *) echo "[atlas] ATLAS_STOP_AFTER='${ATLAS_STOP_AFTER}': empty or 'sim'"; exit 1;; esac
case "${ATLAS_FIRST_EVENT}" in *[!0-9]*|0) echo "[atlas] ATLAS_FIRST_EVENT='${ATLAS_FIRST_EVENT}': a positive integer"; exit 1;; esac
case "${ATLAS_HITS_PACKING}" in ""|readback) ;; *) echo "[atlas] ATLAS_HITS_PACKING='${ATLAS_HITS_PACKING}': empty or 'readback'"; exit 1;; esac
SIM_PACKING=""   # text added to the Sim_tf line of atlas_chain.sh
[ "${ATLAS_HITS_PACKING}" != readback ] || SIM_PACKING=$' --preExec \'EVNTtoHITS:flags.Output.TemporaryStreams=["HITS"]; flags.Output.TreeAutoFlush={"HITS":1}\''
GEN_FIRST_EVENT=""; [ -z "${ATLAS_FIRST_EVENT}" ] || GEN_FIRST_EVENT=" --firstEvent=${ATLAS_FIRST_EVENT}"
STOP_AFTER_SIM=""   # text appended after the Sim_tf line of atlas_chain.sh ($'..': nothing in it is expanded here)
[ "${ATLAS_STOP_AFTER}" != sim ] || STOP_AFTER_SIM=$'\necho "[atlas] ATLAS_STOP_AFTER=sim: no Reco_tf, no Derivation_tf"; echo "[atlas] done: $(date)"; ls -la *.pool.root; exit 0'
# Pileup switch (same two names in cms/run_cms.sh). MULTIDET_PILEUP=0 (default, set in scripts/common.sh): no pileup; atlas_chain.sh and cmd.* are then
# byte-identical to those written before the switch existed. MULTIDET_PILEUP=1: the digitisation step of Reco_tf.py overlays
# minimum-bias events mixed directly from simulated HITS, with the release's MC23e settings (preset Campaigns.MC23e: the 2024
# pileup profile, mean mu 54.07 and sd 15.15; 39 bunch crossings from -800 to +150 ns):
#   MULTIDET_PILEUP_POOL=<dir>  the pool: an output directory of pileup/build_pool.sh (<dir>/atlas/HITS.pool.root) or a directory
#                               of such directories (<dir>/*/atlas/HITS.pool.root, taken in sorted order). One inclusive pool,
#                               given as the low-pT minimum-bias input; no separate high-pT sample (number 0). Only
#                               A-Za-z0-9_./+=- in the path and the file names (they are written into atlas_chain.sh).
#   mu                          the mu of every event is drawn at random from the profile, with the release's own function and a
#                               seed made of <seed> and the sub-job (atlas/python/MultiDetPileup.py, random_mu, a preExec of the
#                               digitisation): the mu values of one job are a random sample of the profile. (The release's
#                               default, slices of the profile by --jobNumber, gives one 200-event job a mean mu of 51.9 to 54.9
#                               and an sd of 5 to 35, and the profile only to 20 consecutive job numbers together.) 98.5 is
#                               the profile's highest mu. The drawn values are handed to the events of a sub-job in an order
#                               drawn from <seed> and the sub-job (MultiDetPileup.mu_order): the release's order is rising mu.
#   reproducibility             what fixes the pileup and the mu of an event is (<seed>, the pool file list, the number of events,
#                               the order of the events in HITS.pool.root). With ATLAS_NTHREADS > 1 that order follows the
#                               simulation threads' timing: a repeat gives the same values to other events. With 1 thread a
#                               repeat is identical.
#   beam spot                   the digitisation runs as four sub-jobs, one per beam-spot interval of the simulation (--splitConfig,
#                               same event fractions as the simulation preset from 50 events on); all four use the one pool.
#   per job                     atlas/python/MultiDetPileup.py (postExec of the digitisation) makes the start position in the
#                               pool, the random stream of the collisions per crossing and the bunch position depend on <seed>.
#   record                      pileup_record.root (atlas/pileup_record.py, from the temporary RDO): the pool events of every
#                               signal event with their bunch crossing, the sampled mu, and the mu values this seed must give.
#   memory                      Reco_tf.py runs a pileup digitisation as worker PROCESSES (AthenaMP), ATLAS_NTHREADS of them, and
#                               each holds its own cache of pool events. ATLAS_PILEUP_WORKERS=<n> (default empty = ATLAS_NTHREADS)
#                               sets the number of digitisation processes; the reconstruction keeps ATLAS_NTHREADS threads.
# Truth: of the signal event only (--digiSteeringConf StandardSignalOnlyTruth, as the release's MC23 pileup tests).
# Ignored with ATLAS_STOP_AFTER=sim (no digitisation runs).
MULTIDET_PILEUP_POOL="${MULTIDET_PILEUP_POOL:-}"; ATLAS_PILEUP_WORKERS="${ATLAS_PILEUP_WORKERS:-}"
# Reading knobs (NOT physics settings of the detector simulation; they change WHICH pool events an event gets). Ignored without
# MULTIDET_PILEUP=1. With it, scripts/common.sh sets ATLAS_PILEUP_READ=thin:0.1:1 and MULTIDET_PILEUP_MIN_POOL=4000 unless they
# are set; with ATLAS_PILEUP_READ=seq and MULTIDET_PILEUP_MIN_POOL=0 atlas_chain.sh is byte-identical to the one written before
# the knobs existed.
#   ATLAS_PILEUP_READ=<mode>        how a digitisation sub-job goes through the pool (atlas/python/MultiDetPileup.py parse_read):
#                                   empty or seq: in list order from the job's start position (as before).
#                                   thin:<keep>:<group>   read groups of <group> pool events and skip at random in between, so
#                                                         that the fraction <keep> of the pool positions is read (0 < keep < 1),
#                                                         from a start drawn uniformly over the pool; e.g. thin:0.05:1
#                                   shuffle               the pool files in an order drawn for every sub-job and pass
#                                   shuffle+thin:<keep>:<group>   both
#                                   The record tool is told the mode (--read) and checks the record against the same plan.
#   MULTIDET_PILEUP_MIN_POOL=<n>    the ATLAS pool must hold at least <n> events: checked from the pool's manifest before anything
#                                   runs (scripts/common.sh check_pool_floor; a pool file the manifest does not cover: refused)
#                                   and by the digitisation,
#                                   which stops with an error. Empty or 0: no floor. The CMS floor is CMS_PILEUP_MIN_POOL.
ATLAS_PILEUP_READ="${ATLAS_PILEUP_READ:-}"; MULTIDET_PILEUP_MIN_POOL="${MULTIDET_PILEUP_MIN_POOL:-}"
[[ "${ATLAS_PILEUP_READ}" =~ ^(|seq|shuffle|(shuffle\+)?thin:0?\.[0-9]*[1-9][0-9]*:[1-9][0-9]*)$ ]] || { echo "[atlas] ATLAS_PILEUP_READ='${ATLAS_PILEUP_READ}': empty or seq, shuffle, thin:<keep fraction, e.g. 0.05>:<group size> or shuffle+thin:<keep fraction>:<group size>"; exit 1; }
[ "${ATLAS_PILEUP_READ}" != seq ] || ATLAS_PILEUP_READ=""   # seq: the sequential reading, as with the knob empty
case "${MULTIDET_PILEUP_MIN_POOL}" in *[!0-9]*) echo "[atlas] MULTIDET_PILEUP_MIN_POOL='${MULTIDET_PILEUP_MIN_POOL}': empty or 0 (no floor), or a number of events"; exit 1;; esac
PU_READ_SETUP=""; PU_READ_RECORD=""   # text added to the postExec of the digitisation and to the record tool's command
[ -z "${ATLAS_PILEUP_READ}" ] || { PU_READ_SETUP=", read=\"${ATLAS_PILEUP_READ}\""; PU_READ_RECORD=" --read ${ATLAS_PILEUP_READ}"; }
[ "$(( 10#${MULTIDET_PILEUP_MIN_POOL:-0} ))" = 0 ] || PU_READ_SETUP+=", min_pool=$(( 10#${MULTIDET_PILEUP_MIN_POOL} ))"
case "${MULTIDET_PILEUP}" in 0|1) ;; *) echo "[atlas] MULTIDET_PILEUP='${MULTIDET_PILEUP}': 0 or 1"; exit 1;; esac
case "${ATLAS_PILEUP_WORKERS}" in *[!0-9]*|0) echo "[atlas] ATLAS_PILEUP_WORKERS='${ATLAS_PILEUP_WORKERS}': empty or a positive integer"; exit 1;; esac
PU_RECO=""; PU_RECORD=""; PU_POOL=""   # text appended to / after the Reco_tf line of atlas_chain.sh; the pool directory to bind
if [ "${MULTIDET_PILEUP}" = 1 ] && [ "${ATLAS_STOP_AFTER}" != sim ]; then
  check_pileup_nevents atlas "${NEV}" || exit 1   # fewer than 4 events: a digitisation sub-job would have none (scripts/common.sh)
  case "${ATLAS_RECO_PREINCLUDE}" in *NoPileUp*) echo "[atlas] MULTIDET_PILEUP=1 with ATLAS_RECO_PREINCLUDE=${ATLAS_RECO_PREINCLUDE}, a preset without pileup: unset one of the two"; exit 1;; esac
  [ -n "${MULTIDET_PILEUP_POOL}" ] && [ -d "${MULTIDET_PILEUP_POOL}" ] || { echo "[atlas] MULTIDET_PILEUP=1 needs MULTIDET_PILEUP_POOL=<directory written by pileup/build_pool.sh, or a directory of such directories> (got '${MULTIDET_PILEUP_POOL}')"; exit 1; }
  PU_POOL="$(cd "${MULTIDET_PILEUP_POOL}" && pwd)"
  check_pool_paths atlas "${PU_POOL}" || exit 1   # the pool path, and below the pool files, are written into atlas_chain.sh unquoted
  if [ -s "${PU_POOL}/atlas/HITS.pool.root" ]; then PU_FILES="${PU_POOL}/atlas/HITS.pool.root"
  else PU_FILES="$(printf '%s\n' "${PU_POOL}"/*/atlas/HITS.pool.root | LC_ALL=C sort | tr '\n' ' ')"; PU_FILES="${PU_FILES% }"; fi
  for f in ${PU_FILES}; do [ -s "$f" ] || { echo "[atlas] MULTIDET_PILEUP_POOL=${PU_POOL}: no atlas/HITS.pool.root and no */atlas/HITS.pool.root in it (paths with blanks are not supported)"; exit 1; }; done
  check_pool_paths atlas ${PU_FILES} || exit 1
  check_pool_floor atlas "${PU_POOL}" atlas || exit 1   # MULTIDET_PILEUP_MIN_POOL, from the pool's manifest (scripts/common.sh)
  PU_RECO=" --inputLowPtMinbiasHitsFile ${PU_FILES} --numberOfLowPtMinBias 98.5 --numberOfHighPtMinBias 0 --jobNumber ${SEED} --skipEvents 0"
  PU_RECO+=" --splitConfig 'HITtoRDO:Campaigns.BeamspotSplitMC23e' --digiSteeringConf StandardSignalOnlyTruth"
  PU_RECO+=" --preExec 'HITtoRDO:import sys; sys.path.insert(0, \"${REPO}/atlas/python\"); from MultiDetPileup import random_mu; random_mu(flags, seed=${SEED})'"
  PU_RECO+=" --postExec 'HITtoRDO:import sys; sys.path.insert(0, \"${REPO}/atlas/python\"); from MultiDetPileup import setup; setup(flags, cfg, seed=${SEED}${PU_READ_SETUP})'"
  [ -z "${ATLAS_PILEUP_WORKERS}" ] || PU_RECO+=" --athenaopts 'HITtoRDO:--nprocs=${ATLAS_PILEUP_WORKERS}'"
  PU_RECORD=$'\n'"[ -s pileup_record.root ] || { echo \"[atlas] pileup record (atlas/pileup_record.py), \$(date)\"; python \"${REPO}/atlas/pileup_record.py\" --rdo tmp.RDO* --out pileup_record.root --seed ${SEED} --nevents ${NEV} --random-mu --hits HITS.pool.root --pool-dir ${PU_POOL} --pool ${PU_FILES}${PU_READ_RECORD} > log.pileup_record 2>&1 || { echo \"[atlas] pileup record FAILED (see ${OUT}/log.pileup_record)\"; tail -20 log.pileup_record; exit 1; }; grep '^\\[pileup_record\\]' log.pileup_record | sed 's/^/[atlas] /'; }"
fi
export ATLAS_GEOMETRY ATLAS_CONDITIONS ATLAS_SIMULATOR ATLAS_SIM_PREINCLUDE ATLAS_RECO_PREINCLUDE ATLAS_ECM_GEV ATLAS_NTHREADS ATLAS_DERIV_FORMATS ATLAS_EXTRA_CONTENT ATLAS_PFLOW_DUMP

# The inner script runs inside the container. It is written to the output dir so the exact
# commands used are preserved next to the results. A step that fails removes its output file (the one whose presence makes
# a rerun skip the step) before it exits: a transform that fails can leave it behind, and a rerun would take it as done.
cat > "${OUT}/atlas_chain.sh" <<INNER
#!/bin/bash
set -eo pipefail
cd "${OUT}"
export ATLAS_LOCAL_ROOT_BASE=/cvmfs/atlas.cern.ch/repo/ATLASLocalRootBase
if [ -n '${ATLAS_FRONTIER_SERVER}' ]; then export FRONTIER_SERVER='${ATLAS_FRONTIER_SERVER}'; fi   # site knob, kept by asetup
set +e   # atlasLocalSetup/asetup do not survive errexit
source \${ATLAS_LOCAL_ROOT_BASE}/user/atlasLocalSetup.sh -q
asetup Athena,${ATHENA_RELEASE}${SETUP_EXTRA}
set -e
command -v Sim_tf.py >/dev/null || { echo "[atlas] asetup Athena,${ATHENA_RELEASE} failed"; exit 1; }
unset X509_USER_PROXY
export ATHENA_CORE_NUMBER=${ATLAS_NTHREADS}
echo "[atlas] Athena ${ATHENA_RELEASE} \$(cat \$AtlasVersion 2>/dev/null) platform \${CMTCONFIG:-\${BINARY_TAG:-?}} on \$(hostname) (\$(uname -m)), \$(date)"
echo "[atlas] frontier \${FRONTIER_SERVER:-not set}"

# Gen_tf.py locates the input as glob('*<name>.*ev*ts') in the CWD -> must be named *.events and live here.
ln -sf "${HEPMC}" ./input.events
rm -rf ./${ATLAS_GEN_JOBCONFIG} && cp -r "${REPO}/atlas/jobconfig/${ATLAS_GEN_JOBCONFIG}" ./${ATLAS_GEN_JOBCONFIG}

step() { local name=\$1; shift; echo "[atlas] === \$name: \$(date) ==="; echo "\$@" > "cmd.\$name"; /usr/bin/time -v "\$@" > "log.\$name" 2>&1 || { echo "[atlas] \$name FAILED (see ${OUT}/log.\$name)"; case \$name in 1_gen) rm -f EVNT.pool.root;; 2_sim) rm -f HITS.pool.root;; 3_reco) rm -f AOD.pool.root pileup_record.root;; 4_deriv) rm -f DAOD_*.out.pool.root;; 5_pflow) rm -f pflow.root;; esac; echo "[atlas] \$name: its output file is removed"; tail -40 "log.\$name"; exit 1; }; grep -E "Elapsed \(wall|Maximum resident" "log.\$name" | sed "s/^/[atlas] \$name /"; }

[ -s EVNT.pool.root ] || step 1_gen  Gen_tf.py --ecmEnergy=${ATLAS_ECM_GEV} --maxEvents=${NEV} --randomSeed=${SEED} \
      --jobConfig=${ATLAS_GEN_JOBCONFIG} --inputGeneratorFile=input.events --outputEVNTFile=EVNT.pool.root${GEN_FIRST_EVENT}

[ -s HITS.pool.root ] || step 2_sim  Sim_tf.py --CA --simulator ${ATLAS_SIMULATOR} \
      --conditionsTag default:${ATLAS_CONDITIONS} --geometryVersion default:${ATLAS_GEOMETRY} \
      --preInclude "EVNTtoHITS:${ATLAS_SIM_PREINCLUDE}" --postInclude "default:PyJobTransforms.UseFrontier" \
      --inputEVNTFile EVNT.pool.root --outputHITSFile HITS.pool.root \
      --maxEvents ${NEV} --jobNumber ${SEED} --randomSeed ${SEED} --multithreaded $( [ ${ATLAS_NTHREADS} -gt 1 ] && echo True || echo False )${SIM_PACKING}${STOP_AFTER_SIM}

[ -s AOD.pool.root ] || step 3_reco Reco_tf.py --CA --inputHITSFile HITS.pool.root --outputAODFile AOD.pool.root \
      --conditionsTag default:${ATLAS_CONDITIONS} --geometryVersion default:${ATLAS_GEOMETRY} \
      --preInclude "all:${ATLAS_RECO_PREINCLUDE}" --postInclude "all:PyJobTransforms.UseFrontier" \
      --digiSeedOffset1 ${SEED} --digiSeedOffset2 ${SEED} --maxEvents ${NEV} --multithreaded $( [ ${ATLAS_NTHREADS} -gt 1 ] && echo True || echo False )${PU_RECO}${PU_RECORD}

have_all=1; for f in ${ATLAS_DERIV_FORMATS}; do [ -s DAOD_\$f.out.pool.root ] || have_all=0; done
export PYTHONPATH="${REPO}/atlas/python:\${PYTHONPATH}"; export ATLAS_EXTRA_CONTENT="${ATLAS_EXTRA_CONTENT}"
EXTRA=""; [ -n "${ATLAS_EXTRA_CONTENT}" ] && EXTRA='--postInclude default:MultiDetPHYSLITE.AddMultiDetContent'
[ \$have_all = 1 ] || step 4_deriv Derivation_tf.py --CA --inputAODFile AOD.pool.root \
      --outputDAODFile out.pool.root --formats ${ATLAS_DERIV_FORMATS} --maxEvents ${NEV} \$EXTRA

[ "${ATLAS_PFLOW_DUMP}" != 1 ] || [ -s pflow.root ] || step 5_pflow python "${REPO}/atlas/dump_pflow.py" AOD.pool.root pflow.root

echo "[atlas] done: \$(date)"; ls -la *.pool.root pflow.root 2>/dev/null || true
INNER
chmod +x "${OUT}/atlas_chain.sh"

echo "[atlas] container=${ATLAS_CONTAINER} release=Athena,${ATHENA_RELEASE} input=${HEPMC} out=${OUT}"
el9_exec atlas "${OUT}" "${OUT}/atlas_chain.sh" "${REPO}" "${OUT}" ${PU_POOL:+"${PU_POOL}"}   # apptainer into ATLAS_CONTAINER; MULTIDET_NATIVE=1: directly (scripts/common.sh)
