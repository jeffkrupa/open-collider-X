#!/bin/bash
set -eo pipefail
source /cvmfs/cms.cern.ch/cmsset_default.sh
export SITECONFIG_PATH="/scratch/multidet_ttbar_13p6TeV_seed150000_fvaHBj/repo/config/site/cdn/siteconf"; echo "[cms] CMS_SITE=cdn: SITECONFIG_PATH=${SITECONFIG_PATH}"   # site knob: SITECONFIG_PATH for CMS_SITE (no-op otherwise); must precede cmsRun
export SCRAM_ARCH=el9_amd64_gcc12
cd "/scratch/multidet_ttbar_13p6TeV_seed150000_fvaHBj/cmswork/CMSSW_14_0_21/src" && eval $(scram runtime -sh)
# Work on node-local scratch: ROOT/CMSSW opening files on the EOS FUSE mount from inside the container is
# unreliable (xrootd fallback with a broken URL), and local disk is faster. Results are copied to OUT at the end;
# existing step outputs in OUT are copied in first so that finished steps are skipped and used as inputs.
WORK="${CMS_SCRATCH:-${TMPDIR:-/tmp}}/cms_$(basename "/scratch/multidet_ttbar_13p6TeV_seed150000_fvaHBj/ttbar_13p6TeV_seed150000_n200")_$$"; mkdir -p "${WORK}"
trap 'cp -f "${WORK}"/step*.root "${WORK}"/*_cfg.py "${WORK}"/log.* "${WORK}"/cmd.* "/scratch/multidet_ttbar_13p6TeV_seed150000_fvaHBj/ttbar_13p6TeV_seed150000_n200/cms/" 2>/dev/null; rm -rf "${WORK}"' EXIT
cp -f "/scratch/multidet_ttbar_13p6TeV_seed150000_fvaHBj/ttbar_13p6TeV_seed150000_n200/cms"/step*.root "${WORK}/" 2>/dev/null || true
cd "${WORK}"
echo "[cms] $CMSSW_VERSION ($SCRAM_ARCH) on $(hostname), $(date); scratch ${WORK}"
ln -sf "/scratch/multidet_ttbar_13p6TeV_seed150000_fvaHBj/ttbar_13p6TeV_seed150000_n200/gen/events.hepmc2" ./events.hepmc          # hepmc_customise.py reads file:events.hepmc from the CWD (plain ASCII read, fine on EOS)
COMMON="--conditions auto:phase1_2024_realistic --era Run3_2024 --geometry DB:Extended --mc -n 200 --nThreads 4 --no_exec"

step() { local name=$1; shift; echo "[cms] === $name: $(date) ==="; echo "$@" > "cmd.$name"; /usr/bin/time -v "$@" > "log.$name" 2>&1 || { echo "[cms] $name FAILED (see /scratch/multidet_ttbar_13p6TeV_seed150000_fvaHBj/ttbar_13p6TeV_seed150000_n200/cms/log.$name)"; grep -B2 -A12 -m1 "Exception\|Fatal\|Error" "log.$name" | head -40; exit 1; }; grep -E "Elapsed \(wall|Maximum resident" "log.$name" | sed "s/^/[cms] $name /"; }

if [ ! -s step1_gensim.root ]; then
  cmsDriver.py SingleMuPt10_pythia8_cfi -s GEN,SIM $COMMON --beamspot DBrealistic \
      --datatier GEN-SIM --eventcontent RAWSIM \
      --customise HepMCTools/Relabel/hepmc_customise.customise \
      --customise_commands "process.RandomNumberGeneratorService.g4SimHits.initialSeed = 150000; process.RandomNumberGeneratorService.VtxSmeared.initialSeed = 150000" \
      --fileout file:step1_gensim.root --python_filename step1_gensim_cfg.py
  step 1_gensim cmsRun step1_gensim_cfg.py
fi
if [ ! -s step2_digiraw.root ]; then
  cmsDriver.py step2 -s DIGI,L1,DIGI2RAW,HLT:2024v14 $COMMON --pileup NoPileUp \
      --datatier GEN-SIM-RAW --eventcontent RAWSIM \
      --filein file:step1_gensim.root --fileout file:step2_digiraw.root --python_filename step2_digiraw_cfg.py
  step 2_digiraw cmsRun step2_digiraw_cfg.py
fi
MINI=step3_reco_inMINIAODSIM.root; [ "0" = "1" ] || MINI=step3_reco.root
if [ ! -s $MINI ]; then
  cmsDriver.py step3 -s RAW2DIGI,L1Reco,RECO,RECOSIM,PAT $COMMON \
      --datatier MINIAODSIM --eventcontent MINIAODSIM --customise HepMCTools/Relabel/pfnano_customise.keepTracksClusters \
      --filein file:step2_digiraw.root --fileout file:step3_reco.root --python_filename step3_reco_cfg.py
  step 3_reco cmsRun step3_reco_cfg.py
fi
if [ ! -s step4_nano.root ]; then
  cmsDriver.py step4 -s NANO $COMMON --scenario pp --datatier NANOAODSIM --eventcontent NANOAODSIM --customise HepMCTools/Relabel/pfnano_customise.allPF --customise HepMCTools/Relabel/pfnano_customise.tracksClusters \
      --filein file:$MINI --fileout file:step4_nano.root --python_filename step4_nano_cfg.py
  step 4_nano cmsRun step4_nano_cfg.py
fi
echo "[cms] done: $(date)"; ls -la *.root; cp -f step*.root *_cfg.py log.* cmd.* "/scratch/multidet_ttbar_13p6TeV_seed150000_fvaHBj/ttbar_13p6TeV_seed150000_n200/cms/"
