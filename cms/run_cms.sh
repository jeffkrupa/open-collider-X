#!/bin/bash
# Step 2b: CMS full Geant4 simulation + reconstruction of an external HepMC2 file.
#
#   cms/run_cms.sh <events.hepmc2> <outdir> <seed> <nevents>
#
# Chain (CMSSW ${CMSSW_RELEASE}, Run-3 2024 geometry/conditions, NO pile-up unless MULTIDET_PILEUP=1 (see below), 2024 HLT menu):
#   HepMC2 --MCFileSource--> GEN-SIM --DIGI,L1,DIGI2RAW,HLT:2024v14--> GEN-SIM-RAW
#          --RAW2DIGI,L1Reco,RECO,RECOSIM,PAT--> AODSIM + MINIAODSIM --NANO(+PF candidates, tracks, PF clusters)--> NANOAODSIM
# Runs inside the cmssw-el9 apptainer wrapper (the image of the host's architecture) with CVMFS, on node-local scratch (CMS_SCRATCH, default \$TMPDIR or /tmp). Conditions from the CMS Frontier/CVMFS setup done by
# cmsset_default (no proxy needed). Every step keeps its full cmsDriver config (step*_cfg.py) and log in <outdir>.
set -eo pipefail
HEPMC="${1:?input HepMC2 file}"; OUT="${2:?output dir}"; SEED="${3:?seed}"; NEV="${4:?nevents}"
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
source "${REPO}/config/versions.env"; source "${REPO}/scripts/common.sh"
check_seed cms "${SEED}" || exit 1   # digits only; with the pileup switch or the pool knob also the upper bound (scripts/common.sh)
# Site knob (NOT physics): CMS_SITE picks a repo-shipped CMS site configuration, config/site/<name>/siteconf, for hosts
# where /cvmfs/cms.cern.ch/SITECONF/local does not resolve to a usable site (cloud instances; e.g. cdn: conditions through
# the openhtc.io CDN). CMSSW 14 reads $SITECONFIG_PATH/JobConfig/site-local-config.xml and the storage description
# $SITECONFIG_PATH/storage.json (cmsset_default.sh sets SITECONFIG_PATH to $CMS_PATH/SITECONF/local only if it is unset),
# so the knob exports SITECONFIG_PATH. Empty (default) keeps CMSSW's own resolution. Global tags, era and beamspot are
# unchanged.
SITECONF_SETUP=":"
if [ -n "${CMS_SITE:-}" ]; then
  SITECONF_DIR="${REPO}/config/site/${CMS_SITE}/siteconf"
  for f in JobConfig/site-local-config.xml storage.json; do [ -f "${SITECONF_DIR}/${f}" ] || { echo "[cms] CMS_SITE=${CMS_SITE}: no ${SITECONF_DIR}/${f}"; exit 1; }; done
  SITECONF_SETUP="export SITECONFIG_PATH=\"${SITECONF_DIR}\"; echo \"[cms] CMS_SITE=${CMS_SITE}: SITECONFIG_PATH=\${SITECONFIG_PATH}\""
fi
# Conditions knob (NOT physics): CMS_LOCAL_CONDITIONS=1 (config/site/offline) goes with a CMS_CONDITIONS of the form
# <global tag>,sqlite_file:<path>, a local copy of that tag. The customise points every other conditions source of a step
# at the same file (cms/HepMCTools/Relabel/python/offline_customise.py), and FRONTIER_SERVER, which the Frontier client
# obeys when it is set, is unset: nothing is read over the network, and a record missing from the file fails at once.
LOCAL_COND=""
if [ "${CMS_LOCAL_CONDITIONS:-0}" = 1 ]; then LOCAL_COND=" --customise HepMCTools/Relabel/offline_customise.localConditions"; SITECONF_SETUP="unset FRONTIER_SERVER; ${SITECONF_SETUP}"; fi
mkdirp "${OUT}"; OUT="$(cd "${OUT}" && pwd)"; HEPMC="$(readlink -f "${HEPMC}")"
WORK="${CMS_WORK_AREA:-${REPO}/cms/build}"
[ -d "${WORK}/${CMSSW_RELEASE}/src/HepMCTools" ] || bash "${REPO}/cms/build.sh"
WORK="$(cd "${WORK}" && pwd)"

# ---- physics/conditions configuration (edit here, not in the commands below) ----
CMS_CONDITIONS="${CMS_CONDITIONS:-auto:phase1_2024_realistic}"   # production GT: 140X_mcRun3_2024_realistic_v26
CMS_ERA="${CMS_ERA:-Run3_2024}"
CMS_HLT_MENU="${CMS_HLT_MENU:-2024v14}"
CMS_BEAMSPOT="${CMS_BEAMSPOT:-DBrealistic}"
CMS_NTHREADS="${CMS_NTHREADS:-4}"
CMS_WRITE_AODSIM="${CMS_WRITE_AODSIM:-0}"   # 1: also write the full AODSIM (step3_reco.root, ~0.4 MB/event); NanoAOD only needs MiniAOD
CMS_PFNANO="${CMS_PFNANO:-1}"       # 1: add ALL PF candidates to NanoAOD (cms/HepMCTools/Relabel/python/pfnano_customise.py)
CMS_TIERS="MINIAODSIM"; [ "${CMS_WRITE_AODSIM}" = "1" ] && CMS_TIERS="AODSIM,MINIAODSIM"
CMS_TRACKS_CLUSTERS="${CMS_TRACKS_CLUSTERS:-1}"   # 1: keep generalTracks + ECAL/HCAL/HF PF clusters in MiniAOD (step 3) and store them as Track_*, PFCluster{ECAL,HCAL,HF}_* in NanoAOD (step 4)
NANO_CUSTOMISE=""; [ "${CMS_PFNANO}" = "1" ] && NANO_CUSTOMISE="--customise HepMCTools/Relabel/pfnano_customise.allPF"
RECO_CUSTOMISE=""
if [ "${CMS_TRACKS_CLUSTERS}" = "1" ]; then   # the keep statements and the tables go together: the tables need the kept collections
  RECO_CUSTOMISE="--customise HepMCTools/Relabel/pfnano_customise.keepTracksClusters"
  NANO_CUSTOMISE="${NANO_CUSTOMISE} --customise HepMCTools/Relabel/pfnano_customise.tracksClusters"
fi
# Pileup-pool knobs (NOT physics; used by pileup/build_pool.sh). All empty by default, and then cms_chain.sh and the step
# configurations are byte-identical to the ones written before the knobs existed.
#   CMS_STOP_AFTER=sim     stop after step 1: step1_gensim.root (GEN-SIM, RAWSIM content) only.
#   CMS_FIRST_LUMI=<n>     luminosity block of the events (process.source.firstLuminosityBlock; the source's default is 1)
#   CMS_FIRST_EVENT=<n>    number of the first event (process.source.firstEvent; default 1); events are n, n+1, ...
# MCFileSource takes run, luminosity block and event number from these source parameters, not from the HepMC file. The run stays 1.
CMS_STOP_AFTER="${CMS_STOP_AFTER:-}"; CMS_FIRST_LUMI="${CMS_FIRST_LUMI:-}"; CMS_FIRST_EVENT="${CMS_FIRST_EVENT:-}"
case "${CMS_STOP_AFTER}" in ""|sim) ;; *) echo "[cms] CMS_STOP_AFTER='${CMS_STOP_AFTER}': empty or 'sim'"; exit 1;; esac
case "${CMS_FIRST_LUMI}${CMS_FIRST_EVENT}" in *[!0-9]*) echo "[cms] CMS_FIRST_LUMI='${CMS_FIRST_LUMI}' CMS_FIRST_EVENT='${CMS_FIRST_EVENT}': positive integers"; exit 1;; esac
SOURCE_IDS=""   # appended to the --customise_commands of step 1
[ -z "${CMS_FIRST_LUMI}" ] || SOURCE_IDS="${SOURCE_IDS}; process.source.firstLuminosityBlock = cms.untracked.uint32(${CMS_FIRST_LUMI})"
[ -z "${CMS_FIRST_EVENT}" ] || SOURCE_IDS="${SOURCE_IDS}; process.source.firstEvent = cms.untracked.uint32(${CMS_FIRST_EVENT})"
STOP_AFTER_SIM=""   # text appended after step 1 of cms_chain.sh ($'..': nothing in it is expanded here); the EXIT trap copies the results
[ "${CMS_STOP_AFTER}" != sim ] || STOP_AFTER_SIM=$'\necho "[cms] CMS_STOP_AFTER=sim: no DIGI, RECO, NANO"; echo "[cms] done: $(date)"; ls -la *.root; exit 0'
# Pileup switch (the same two variables as atlas/run_atlas.sh). MULTIDET_PILEUP=0 (the default, set in scripts/common.sh): no pileup, and
# cms_chain.sh, cmd.* and the step configurations are byte-identical to the ones written before the switch existed.
# MULTIDET_PILEUP=1: step 2 overlays simulated minimum-bias events on every event (classical mixing of GEN-SIM hits, no
# premixing), scenario CMS_PILEUP_SCENARIO: the official 2024 profile (table mean 44.9; crossings -12..+3 at 25 ns, Poisson).
#   MULTIDET_PILEUP_POOL=<dir>  the pool, the same two layouts as atlas/run_atlas.sh accepts: one job directory of
#                               pileup/build_pool.sh (<dir>/cms/step1_gensim.root; then that file alone is the pool) or a
#                               directory of them (<dir>/<job>/cms/step1_gensim.root, every such file, in sorted order). On
#                               local disk (not EOS). Only A-Za-z0-9_./+=- in the path and the file names; an empty file is
#                               refused. The list is written to <outdir>/pileup_files.txt (one "file:<path>" per line), which
#                               the step-2 configuration reads: any number of pool files (a pool in files of a few events
#                               has thousands). cmsDriver.py itself is given the first file only.
#   CMS_PILEUP_MIN_POOL=<n>, CMS_PILEUP_MAX_FILE_EVENTS=<n>   the pool must hold at least <n> events, and no file more than <n>
#                               (the mixer reads a file's events together: pileup/split_cms_pool.sh makes files of a few),
#                               checked from the pool's manifest before anything runs (scripts/common.sh check_pool_floor; a
#                               pool file the manifest does not cover: refused). 0: no such check. Defaults with MULTIDET_PILEUP=1: 1500 and 5
#                               (scripts/common.sh). Not physics settings: which pool is accepted.
#   Seeds: process.RandomNumberGeneratorService.eventSeedOffset = 64 x SEED on steps 1, 2 and 3. The engine of a module on
#     stream i is then seeded initialSeed + 64 x SEED + i, and i < CMS_NTHREADS <= 64 (more threads are refused): two jobs
#     with different seeds share no engine seed of a module, whatever their numbers of threads. (The stride was CMS_NTHREADS:
#     seed 30 with 1 thread then had the engine seeds of stream 2 of seed 7 with 4 threads, and the same overlay. Without
#     any offset steps 2 and 3 use the release's default seeds, the same pileup in every job, and stream i of job S shares
#     its step-1 seeds with stream i-1 of job S+1.) Pool jobs get the same offset on step 1 (CMS_SIM_SEED_OFFSET below), so
#     a pool job and a signal job share engine seeds if and only if they have the same seed: keep the seeds of the pool
#     jobs and of the signal jobs apart. The service wraps engine seeds above 900,000,000: check_seed (scripts/common.sh)
#     refuses the seeds that would reach it.
#     Step 1 has the offset too, so the simulated signal of a seed (vertex position, Geant4) with MULTIDET_PILEUP=1 is NOT
#     the signal of the same seed with MULTIDET_PILEUP=0; the generated events are the same. (In ATLAS it is the same.)
#   Record: step2_pileup_record.root, a second output of step 2 (EDM file, one entry per event; with more than one stream
#     NOT in the order of step2_digiraw.root, seen 1,3,2,4,7,5,6,8 against 2,3,1,4,7,5,6,8: match the two files by event
#     number):
#     CrossingFramePlaybackInfoNew_mix (the pool events of every crossing, what mix.playback replays) and
#     PileupSummaryInfos_addPileupInfo (per crossing: number of collisions, true mean, z, and run:lumi:event of every pool
#     event). With more than one stream the seeds alone do not fix which pool events an event gets (events reach the
#     streams in scheduling order); this file does. condor/job.sh delivers it at every keep level.
CMS_PILEUP_SCENARIO="${CMS_PILEUP_SCENARIO:-2024_25ns_RunIII2024Summer24_PoissonOOTPU}"
case "${MULTIDET_PILEUP}" in 0|1) ;; *) echo "[cms] MULTIDET_PILEUP='${MULTIDET_PILEUP}': 0 or 1"; exit 1;; esac
PILEUP_STEP2="--pileup NoPileUp"; SEED_OFFSET=""; POOL_DIR=""   # SEED_OFFSET: one python statement, empty without pileup
if [ "${MULTIDET_PILEUP}" = 1 ]; then
  [ "${CMS_PILEUP_SCENARIO}" != NoPileUp ] || { echo "[cms] MULTIDET_PILEUP=1 with CMS_PILEUP_SCENARIO=NoPileUp: unset one of the two"; exit 1; }
  [ -d "${MULTIDET_PILEUP_POOL:-}" ] || { echo "[cms] MULTIDET_PILEUP=1: MULTIDET_PILEUP_POOL='${MULTIDET_PILEUP_POOL:-}' is not a directory"; exit 1; }
  POOL_DIR="$(cd "${MULTIDET_PILEUP_POOL}" && pwd)"
  POOL_LIST="${POOL_DIR}/cms/step1_gensim.root"   # one file per line: this one, or else those of the job directories below
  [ -s "${POOL_LIST}" ] || POOL_LIST="$({ ls "${POOL_DIR}"/*/cms/step1_gensim.root 2>/dev/null || true; } | LC_ALL=C sort)"
  [ -n "${POOL_LIST}" ] || { echo "[cms] MULTIDET_PILEUP=1: no cms/step1_gensim.root or */cms/step1_gensim.root in ${POOL_DIR}"; exit 1; }
  while IFS= read -r f; do   # the mixer opens a pool file only when it picks it: an empty one would stop step 2 at some event
    check_pool_paths cms "$f" || exit 1
    [ -s "$f" ] || { echo "[cms] MULTIDET_PILEUP=1: pool file ${f} is empty"; exit 1; }
  done <<< "${POOL_LIST}"
  check_pool_floor cms "${POOL_DIR}" cms || exit 1   # CMS_PILEUP_MIN_POOL, CMS_PILEUP_MAX_FILE_EVENTS, from the pool's manifest (scripts/common.sh)
  # The pool list goes to the step-2 configuration through a file (pileup_files.txt in the output directory, one "file:<path>" per
  # line). As ONE argument of cmsDriver.py (--pileup_input a,b,...) it is limited to 131,072 bytes by the kernel: a list of 2,000
  # pool files failed with "Argument list too long", and a pool in files of a few events has more files than that.
  POOL_LIST_FILE="${OUT}/pileup_files.txt"; echo "${POOL_LIST}" | sed 's/^/file:/' > "${POOL_LIST_FILE}"
  ! grep -q '[[:space:]]' "${POOL_LIST_FILE}" || { echo "[cms] MULTIDET_PILEUP=1: blank in a pool file name under ${POOL_DIR}"; exit 1; }
  POOL_FILES="$(head -1 "${POOL_LIST_FILE}")"   # cmsDriver.py gets the first file; the customise command below puts the whole list in
  [ "${CMS_NTHREADS}" -le 64 ] || { echo "[cms] MULTIDET_PILEUP=1: CMS_NTHREADS=${CMS_NTHREADS}: at most 64 (a seed has 64 engine seeds per module, one per stream)"; exit 1; }
  SEED_OFFSET="process.RandomNumberGeneratorService.eventSeedOffset = cms.untracked.uint32($(( 64 * SEED )))"
  PILEUP_STEP2="--pileup ${CMS_PILEUP_SCENARIO} --pileup_input ${POOL_FILES} --customise_commands \"${SEED_OFFSET}; process.mix.input.fileNames = cms.untracked.vstring([l.strip() for l in open('${POOL_LIST_FILE}') if l.strip()]); process.pileupRecord = cms.OutputModule('PoolOutputModule', fileName = cms.untracked.string('file:step2_pileup_record.root'), outputCommands = cms.untracked.vstring('drop *', 'keep CrossingFramePlaybackInfoNew_mix_*_*', 'keep PileupSummaryInfos_addPileupInfo_*_*')); process.pileupRecord_step = cms.EndPath(process.pileupRecord); process.schedule.append(process.pileupRecord_step)\""
  RECO_CUSTOMISE="${RECO_CUSTOMISE} --customise_commands \"${SEED_OFFSET}\""
  SEED_OFFSET="; ${SEED_OFFSET}"   # as appended to the --customise_commands of step 1
  echo "[cms] MULTIDET_PILEUP=1: ${CMS_PILEUP_SCENARIO}, $(wc -l < "${POOL_LIST_FILE}") pool file(s) in ${POOL_DIR}, eventSeedOffset $(( 64 * SEED ))"
fi
# Pool knob (NOT physics; set by pileup/build_pool.sh). CMS_SIM_SEED_OFFSET=1: step 1 gets the eventSeedOffset described above
# (64 x SEED; the engines are seeded 65 x SEED + i) and nothing else changes; no mixing. Without it the engines of stream i are
# seeded SEED + i, so stream i of job S and stream i-1 of job S+1 draw the same primary-vertex positions (two 250-event pool
# files of consecutive seeds had 164 positions in common). Empty (default): nothing is added. MULTIDET_PILEUP=1 sets the same
# offset itself, on steps 1 to 3.
CMS_SIM_SEED_OFFSET="${CMS_SIM_SEED_OFFSET:-}"
case "${CMS_SIM_SEED_OFFSET}" in ""|1) ;; *) echo "[cms] CMS_SIM_SEED_OFFSET='${CMS_SIM_SEED_OFFSET}': empty or 1"; exit 1;; esac
if [ "${CMS_SIM_SEED_OFFSET}" = 1 ] && [ -z "${SEED_OFFSET}" ]; then
  [ "${CMS_NTHREADS}" -le 64 ] || { echo "[cms] CMS_SIM_SEED_OFFSET=1: CMS_NTHREADS=${CMS_NTHREADS}: at most 64 (a seed has 64 engine seeds per module, one per stream)"; exit 1; }
  SEED_OFFSET="; process.RandomNumberGeneratorService.eventSeedOffset = cms.untracked.uint32($(( 64 * SEED )))"
  echo "[cms] CMS_SIM_SEED_OFFSET=1: eventSeedOffset $(( 64 * SEED )) on step 1"
fi

# In cms_chain.sh a step that fails removes its output files (step<n>_*.root, on scratch and in the output directory) before it
# exits: cmsRun closes them properly on an exception, with the events done so far, and a rerun in the same directory would take
# them for a finished step (seen: a failed step 2, then a rerun with exit status 0 and an empty NanoAOD).
cat > "${OUT}/cms_chain.sh" <<INNER
#!/bin/bash
set -eo pipefail
source /cvmfs/cms.cern.ch/cmsset_default.sh
${SITECONF_SETUP}   # site knob: SITECONFIG_PATH for CMS_SITE (no-op otherwise); must precede cmsRun
export SCRAM_ARCH=${SCRAM_ARCH}
cd "${WORK}/${CMSSW_RELEASE}/src" && eval \$(scram runtime -sh)
# Work on node-local scratch: ROOT/CMSSW opening files on the EOS FUSE mount from inside the container is
# unreliable (xrootd fallback with a broken URL), and local disk is faster. Results are copied to OUT at the end;
# existing step outputs in OUT are copied in first so that finished steps are skipped and used as inputs.
WORK="\${CMS_SCRATCH:-\${TMPDIR:-/tmp}}/cms_\$(basename "$(dirname "${OUT}")")_\$\$"; mkdir -p "\${WORK}"
trap 'cp -f "\${WORK}"/step*.root "\${WORK}"/*_cfg.py "\${WORK}"/log.* "\${WORK}"/cmd.* "${OUT}/" 2>/dev/null; rm -rf "\${WORK}"' EXIT
cp -f "${OUT}"/step*.root "\${WORK}/" 2>/dev/null || true
cd "\${WORK}"
echo "[cms] \$CMSSW_VERSION (\$SCRAM_ARCH) on \$(hostname), \$(date); scratch \${WORK}"
ln -sf "${HEPMC}" ./events.hepmc          # hepmc_customise.py reads file:events.hepmc from the CWD (plain ASCII read, fine on EOS)
COMMON="--conditions ${CMS_CONDITIONS} --era ${CMS_ERA} --geometry DB:Extended --mc -n ${NEV} --nThreads ${CMS_NTHREADS} --no_exec${LOCAL_COND}"

step() { local name=\$1; shift; echo "[cms] === \$name: \$(date) ==="; echo "\$@" > "cmd.\$name"; /usr/bin/time -v "\$@" > "log.\$name" 2>&1 || { echo "[cms] \$name FAILED (see ${OUT}/log.\$name)"; rm -f step\${name%%_*}_*.root "${OUT}"/step\${name%%_*}_*.root; echo "[cms] \$name: its output files step\${name%%_*}_*.root are removed"; grep -B2 -A12 -m1 "Exception\|Fatal\|Error" "log.\$name" | head -40; exit 1; }; grep -E "Elapsed \(wall|Maximum resident" "log.\$name" | sed "s/^/[cms] \$name /"; }

if [ ! -s step1_gensim.root ]; then
  cmsDriver.py SingleMuPt10_pythia8_cfi -s GEN,SIM \$COMMON --beamspot ${CMS_BEAMSPOT} \\
      --datatier GEN-SIM --eventcontent RAWSIM \\
      --customise HepMCTools/Relabel/hepmc_customise.customise \\
      --customise_commands "process.RandomNumberGeneratorService.g4SimHits.initialSeed = ${SEED}; process.RandomNumberGeneratorService.VtxSmeared.initialSeed = ${SEED}${SOURCE_IDS}${SEED_OFFSET}" \\
      --fileout file:step1_gensim.root --python_filename step1_gensim_cfg.py
  step 1_gensim cmsRun step1_gensim_cfg.py
fi${STOP_AFTER_SIM}
if [ ! -s step2_digiraw.root ]; then
  cmsDriver.py step2 -s DIGI,L1,DIGI2RAW,HLT:${CMS_HLT_MENU} \$COMMON ${PILEUP_STEP2} \\
      --datatier GEN-SIM-RAW --eventcontent RAWSIM \\
      --filein file:step1_gensim.root --fileout file:step2_digiraw.root --python_filename step2_digiraw_cfg.py
  step 2_digiraw cmsRun step2_digiraw_cfg.py
fi
MINI=step3_reco_inMINIAODSIM.root; [ "${CMS_WRITE_AODSIM}" = "1" ] || MINI=step3_reco.root
if [ ! -s \$MINI ]; then
  cmsDriver.py step3 -s RAW2DIGI,L1Reco,RECO,RECOSIM,PAT \$COMMON \\
      --datatier ${CMS_TIERS} --eventcontent ${CMS_TIERS} ${RECO_CUSTOMISE} \\
      --filein file:step2_digiraw.root --fileout file:step3_reco.root --python_filename step3_reco_cfg.py
  step 3_reco cmsRun step3_reco_cfg.py
fi
if [ ! -s step4_nano.root ]; then
  cmsDriver.py step4 -s NANO \$COMMON --scenario pp --datatier NANOAODSIM --eventcontent NANOAODSIM ${NANO_CUSTOMISE} \\
      --filein file:\$MINI --fileout file:step4_nano.root --python_filename step4_nano_cfg.py
  step 4_nano cmsRun step4_nano_cfg.py
fi
echo "[cms] done: \$(date)"; ls -la *.root; cp -f step*.root *_cfg.py log.* cmd.* "${OUT}/"
INNER
chmod +x "${OUT}/cms_chain.sh"
echo "[cms] wrapper=${CMS_CONTAINER_WRAPPER} release=${CMSSW_RELEASE}/${SCRAM_ARCH} input=${HEPMC} out=${OUT}"
el9_exec cms "${OUT}" "${OUT}/cms_chain.sh" "${REPO}" "${OUT}" ${POOL_DIR:+"${POOL_DIR}"}   # the cmssw-el9 wrapper; MULTIDET_NATIVE=1: directly (scripts/common.sh)
