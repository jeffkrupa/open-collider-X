#!/bin/bash
set -eo pipefail
cd "/scratch/multidet_ttbar_13p6TeV_seed150000_fvaHBj/ttbar_13p6TeV_seed150000_n200/atlas"
export ATLAS_LOCAL_ROOT_BASE=/cvmfs/atlas.cern.ch/repo/ATLASLocalRootBase
if [ -n '(serverurl=http://atlascern-frontier.openhtc.io:8080/atlr)' ]; then export FRONTIER_SERVER='(serverurl=http://atlascern-frontier.openhtc.io:8080/atlr)'; fi   # site knob, kept by asetup
set +e   # atlasLocalSetup/asetup do not survive errexit
source ${ATLAS_LOCAL_ROOT_BASE}/user/atlasLocalSetup.sh -q
asetup Athena,25.0.72
set -e
command -v Sim_tf.py >/dev/null || { echo "[atlas] asetup Athena,25.0.72 failed"; exit 1; }
unset X509_USER_PROXY
export ATHENA_CORE_NUMBER=4
echo "[atlas] Athena 25.0.72 $(cat $AtlasVersion 2>/dev/null) platform ${CMTCONFIG:-${BINARY_TAG:-?}} on $(hostname) ($(uname -m)), $(date)"
echo "[atlas] frontier ${FRONTIER_SERVER:-not set}"

# Gen_tf.py locates the input as glob('*<name>.*ev*ts') in the CWD -> must be named *.events and live here.
ln -sf "/scratch/multidet_ttbar_13p6TeV_seed150000_fvaHBj/ttbar_13p6TeV_seed150000_n200/gen/events.hepmc3" ./input.events
rm -rf ./999002 && cp -r "/scratch/multidet_ttbar_13p6TeV_seed150000_fvaHBj/repo/atlas/jobconfig/999002" ./999002

step() { local name=$1; shift; echo "[atlas] === $name: $(date) ==="; echo "$@" > "cmd.$name"; /usr/bin/time -v "$@" > "log.$name" 2>&1 || { echo "[atlas] $name FAILED (see /scratch/multidet_ttbar_13p6TeV_seed150000_fvaHBj/ttbar_13p6TeV_seed150000_n200/atlas/log.$name)"; tail -40 "log.$name"; exit 1; }; grep -E "Elapsed \(wall|Maximum resident" "log.$name" | sed "s/^/[atlas] $name /"; }

[ -s EVNT.pool.root ] || step 1_gen  Gen_tf.py --ecmEnergy=13600 --maxEvents=200 --randomSeed=150000       --jobConfig=999002 --inputGeneratorFile=input.events --outputEVNTFile=EVNT.pool.root

[ -s HITS.pool.root ] || step 2_sim  Sim_tf.py --CA --simulator FullG4MT_QS       --conditionsTag default:OFLCOND-MC23-SDR-RUN3-11-02 --geometryVersion default:ATLAS-R3S-2021-03-02-00       --preInclude "EVNTtoHITS:Campaigns.MC23eSimulationMultipleIoV" --postInclude "default:PyJobTransforms.UseFrontier"       --inputEVNTFile EVNT.pool.root --outputHITSFile HITS.pool.root       --maxEvents 200 --jobNumber 150000 --randomSeed 150000 --multithreaded True

[ -s AOD.pool.root ] || step 3_reco Reco_tf.py --CA --inputHITSFile HITS.pool.root --outputAODFile AOD.pool.root       --conditionsTag default:OFLCOND-MC23-SDR-RUN3-11-02 --geometryVersion default:ATLAS-R3S-2021-03-02-00       --preInclude "all:Campaigns.MC23eNoPileUp" --postInclude "all:PyJobTransforms.UseFrontier"       --digiSeedOffset1 150000 --digiSeedOffset2 150000 --maxEvents 200 --multithreaded True

have_all=1; for f in PHYSLITE; do [ -s DAOD_$f.out.pool.root ] || have_all=0; done
export PYTHONPATH="/scratch/multidet_ttbar_13p6TeV_seed150000_fvaHBj/repo/atlas/python:${PYTHONPATH}"; export ATLAS_EXTRA_CONTENT="pflow jetinputs cssk jetlinks elelh truth tracks clusters"
EXTRA=""; [ -n "pflow jetinputs cssk jetlinks elelh truth tracks clusters" ] && EXTRA='--postInclude default:MultiDetPHYSLITE.AddMultiDetContent'
[ $have_all = 1 ] || step 4_deriv Derivation_tf.py --CA --inputAODFile AOD.pool.root       --outputDAODFile out.pool.root --formats PHYSLITE --maxEvents 200 $EXTRA

[ "0" != 1 ] || [ -s pflow.root ] || step 5_pflow python "/scratch/multidet_ttbar_13p6TeV_seed150000_fvaHBj/repo/atlas/dump_pflow.py" AOD.pool.root pflow.root

echo "[atlas] done: $(date)"; ls -la *.pool.root pflow.root 2>/dev/null || true
