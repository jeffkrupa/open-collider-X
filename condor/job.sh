#!/bin/bash
# Batch job wrapper (HTCondor or Slurm): one (process, seed, N) through gen + ATLAS + CMS on the node's scratch disk,
# then the results to their final directory (shared filesystem / EOS FUSE, or xrootd if only that is reachable).
#
#   condor/job.sh <process> <seed> <nevents> <final_output_dir_on_eos> [keep=min|aod|std|all] [hepmc=0|1]
#
# keep=min (default): only what analysis needs -- ATLAS DAOD_PHYSLITE (+ pfo_weight.root), CMS NanoAOD, generator provenance
#                     (card, seed, cross-section, checksums), the chain scripts and CMS configs (every command as run) and the
#                     atlas.log / cms.log step summaries.                                (~0.27 MB/event with hepmc=1)
# Step logs, commands and job reports (atlas/log.*, cms/log.*, */cmd.*, jobReport.json, gen/gen.log) are delivered only by a
# job that failed (non-zero exit, so it can be diagnosed) or with KEEP_LOGS=1; in every keep tier.
# hepmc=1           : also keep the generated events as gzipped HepMC3 text (~65 kB/event).
# KEEP_HEPMC2=1     : also keep the HepMC2 file that the CMS chain reads, gzipped (events.hepmc2.gz, ~the HepMC3 size), checked
#                     against gen/SHA256SUMS (a failed check fails the job). Converting the HepMC3 back does not give the same
#                     bytes (HepMC3 renumbers vertices on reading; tested 2026-11-28); regenerating the seed does.
#                     Off by default: the full generator record is already inside the ATLAS file, and the generator is
#                     deterministic (same card + seed + version -> identical file), so it can be regenerated in seconds.
# keep=aod          : min + the AOD tier of both experiments, ATLAS AOD.pool.root and CMS step4_reco.root (AODSIM), and
#                     nothing else (derivations can be redone from them) (Run 2 ttbar: + ~0.35 + ~0.47 MB/event)
# keep=std          : + ATLAS AOD and EVNT, CMS MiniAOD (lets you re-derive / re-dump later) (~0.9 MB/event)
# keep=all          : + ATLAS HITS, CMS GEN-SIM / RAW / AODSIM                                (~4.5 MB/event)
#
# Run 2 cards (13 TeV) run the MC20a / 2016 UL chains with pile-up (run_all.sh): DAOD_PHYSLITE + pfo_weight.root and
# step6_nano.root (min); + AOD, AODSIM (aod); + AOD, EVNT, AODSIM, MiniAOD (std); + HITS and the CMS GEN, SIM, DIGI and
# HLT files (all).
#
# Self-contained: the repository arrives as repo.tar.gz (transfer_input_files) and is unpacked and built on the node, so
# nothing on the worker depends on /eos or /afs being mounted. The final directory is a mounted path (shared filesystem,
# EOS FUSE) or an xrootd location; /eos paths that are not mounted here are written over xrootd (scripts/common.sh deliver:
# Kerberos ticket, e.g. shipped by MY.SendCredential, or an EOS token in EOS_TOKEN_FILE; docs/STORAGE.md).
set -o pipefail
PROC="${1:?process}"; SEED="${2:?seed}"; NEV="${3:?nevents}"; FINAL="${4:?final output dir}"; KEEP="${5:-min}"; HEPMC="${6:-0}"
case "${KEEP}" in 0) KEEP=std;; 1) KEEP=all;; min|aod|std|all) ;; *) echo "[job] keep must be min|aod|std|all"; exit 2;; esac
# scheduler-provided scratch dir and core count: HTCondor, Slurm, or plain shell (TMPDIR, nproc)
SCRATCH="${_CONDOR_SCRATCH_DIR:-${SLURM_TMPDIR:-${TMPDIR:-/tmp}}}"; mkdir -p "${SCRATCH}"; cd "${SCRATCH}"
CPUS="${_CONDOR_JOB_CPUS:-${SLURM_CPUS_PER_TASK:-$(nproc)}}"
echo "[job] host=$(hostname) cpus=${CPUS} scratch=${SCRATCH} start=$(date)"; klist 2>&1 | head -2

# --- repository: the tarball shipped by HTCondor (cwd), or one named in REPO_TARBALL (Slurm), or a visible checkout
[ -f repo.tar.gz ] || { [ -n "${REPO_TARBALL:-}" ] && cp "${REPO_TARBALL}" repo.tar.gz; }
if [ -f repo.tar.gz ]; then rm -rf repo && mkdir -p repo && tar xzf repo.tar.gz -C repo && REPO="${SCRATCH}/repo"; echo "[job] repo from tarball: $(head -1 repo/PROVENANCE)"
elif [ -n "${REPO}" ] && [ -f "${REPO}/run_all.sh" ]; then echo "[job] repo from ${REPO}"
else echo "[job] no repo.tar.gz and no usable REPO"; exit 1; fi
export TMPDIR="${SCRATCH}" CMS_WORK_AREA="${SCRATCH}/cmswork"
source "${REPO}/scripts/common.sh"
OUT="${SCRATCH}/${PROC}_seed${SEED}_n${NEV}"

# --- run: with < 8 cores ATLAS then CMS sequentially using all cores, else concurrently with 4+4 threads.
# JOB_STEPS overrides the step selection for alternate productions (e.g. "gen delphes" for the Delphes fast-sim
# baseline, which regenerates the HepMC and overlays pile-up from the full-sim twin); default keeps gen+atlas+cms.
rc=0
if [ -n "${JOB_STEPS:-}" ]; then
  export ATLAS_NTHREADS="${CPUS}" CMS_NTHREADS="${CPUS}"
  STEPS="${JOB_STEPS}" "${REPO}/run_all.sh" "${PROC}" "${SEED}" "${NEV}" "${OUT}" || rc=$?
elif [ "${CPUS}" -lt 8 ]; then
  export ATLAS_NTHREADS="${CPUS}" CMS_NTHREADS="${CPUS}"
  STEPS="gen atlas" "${REPO}/run_all.sh" "${PROC}" "${SEED}" "${NEV}" "${OUT}" || rc=$?
  STEPS="cms"       "${REPO}/run_all.sh" "${PROC}" "${SEED}" "${NEV}" "${OUT}" || rc=$?
else
  "${REPO}/run_all.sh" "${PROC}" "${SEED}" "${NEV}" "${OUT}" || rc=$?
fi
echo "[job] run_all rc=${rc} at $(date); collecting results"

# --- collect what to keep (step logs only for a failed job or KEEP_LOGS=1, see the header)
LOGS=0; { [ "${rc}" != 0 ] || [ "${KEEP_LOGS:-0}" = 1 ]; } && LOGS=1
KEEPDIR="${SCRATCH}/keep/$(basename "${FINAL}")"; mkdir -p "${KEEPDIR}/gen" "${KEEPDIR}/atlas" "${KEEPDIR}/cms"
cp -f "${OUT}"/gen/events.json "${OUT}"/gen/pythia.cmnd "${OUT}"/gen/SHA256SUMS "${KEEPDIR}/gen/" 2>/dev/null
[ "${LOGS}" = 1 ] && cp -f "${OUT}"/gen/gen.log "${KEEPDIR}/gen/" 2>/dev/null
[ "${HEPMC}" = 1 ] && gzip -c "${OUT}/gen/events.hepmc3" > "${KEEPDIR}/gen/events.hepmc3.gz"
if [ "${KEEP_HEPMC2:-0}" = 1 ]; then
  gzip -c "${OUT}/gen/events.hepmc2" > "${KEEPDIR}/gen/events.hepmc2.gz"
  [ -s "${OUT}/gen/SHA256SUMS" ] && [ "$(gzip -dc "${KEEPDIR}/gen/events.hepmc2.gz" | sha256sum | cut -d' ' -f1)" = "$(awk '/events\.hepmc2$/ {print $1}' "${OUT}/gen/SHA256SUMS")" ] \
    || { echo "[job] events.hepmc2.gz does not match gen/SHA256SUMS"; [ "${rc}" = 0 ] && rc=1; }
fi
for exp in atlas cms; do
  # always: analysis-level outputs, chain scripts and configs; step logs, commands and job reports when LOGS=1
  cp -f "${OUT}/${exp}"/DAOD_*.pool.root "${OUT}/${exp}"/pflow.root "${OUT}/${exp}"/pfo_weight.root "${OUT}/${exp}"/step4_nano.root "${OUT}/${exp}"/step6_nano.root \
        "${OUT}/${exp}"/*_cfg.py "${OUT}/${exp}"/*_chain.sh "${OUT}/${exp}"/random_seeds.txt "${KEEPDIR}/${exp}/" 2>/dev/null
  [ "${LOGS}" = 1 ] && cp -f "${OUT}/${exp}"/log.* "${OUT}/${exp}"/cmd.* "${OUT}/${exp}"/jobReport.json "${KEEPDIR}/${exp}/" 2>/dev/null
  [ "${KEEP}" = aod ] && cp -f "${OUT}/${exp}"/AOD.pool.root "${OUT}/${exp}"/step4_reco.root "${KEEPDIR}/${exp}/" 2>/dev/null
  { [ "${KEEP}" = std ] || [ "${KEEP}" = all ]; } && cp -f "${OUT}/${exp}"/AOD.pool.root "${OUT}/${exp}"/EVNT.pool.root "${OUT}/${exp}"/step3_reco*.root "${OUT}/${exp}"/step4_reco.root "${OUT}/${exp}"/step5_miniaod.root "${KEEPDIR}/${exp}/" 2>/dev/null
  [ "${KEEP}" = all ]  && cp -f "${OUT}/${exp}"/HITS.pool.root "${OUT}/${exp}"/step[0-3]_*.root "${KEEPDIR}/${exp}/" 2>/dev/null
done
# Delphes fast sim (both detector cards): tiny (~10-30 kB/evt), kept in every tier. Different naming than the full-sim
# tiers, so handled outside the loop. Only when the delphes step ran (STEPS included it): no empty delphes/ otherwise.
if ls "${OUT}"/delphes/*_delphes.root >/dev/null 2>&1; then
  mkdir -p "${KEEPDIR}/delphes"; cp -f "${OUT}"/delphes/*_delphes.root "${OUT}"/delphes/*.tcl "${KEEPDIR}/delphes/" 2>/dev/null
  [ "${LOGS}" = 1 ] && cp -f "${OUT}"/delphes/log.* "${OUT}"/delphes/cmd.* "${KEEPDIR}/delphes/" 2>/dev/null
fi
cp -f "${OUT}"/atlas.log "${OUT}"/cms.log "${OUT}"/delphes.log "${REPO}/PROVENANCE" "${KEEPDIR}/" 2>/dev/null
echo "[job] keeping $(du -sh "${KEEPDIR}" | cut -f1)"

# --- deliver: a mounted filesystem (shared FS, EOS FUSE), or xrootd (URL, or an /eos path not mounted here)
if deliver "${KEEPDIR}" "${FINAL}"; then echo "[job] delivered to ${FINAL}"; else echo "[job] delivery to ${FINAL} FAILED"; rc=$((rc + 100)); fi

# --- clean up: HTCondor wipes its scratch dir, Slurm / shared scratch does not. Only what this job created, and only
# once the results are delivered (rc < 100); the scratch dir itself only if it is this job's own and now empty.
if [ "${rc}" -lt 100 ]; then
  rm -rf "${OUT}" "${SCRATCH}/keep" "${SCRATCH}/repo" "${SCRATCH}/repo.tar.gz" "${CMS_WORK_AREA}"
  [ -n "${SLURM_TMPDIR:-}" ] && { cd /; rmdir "${SCRATCH}" 2>/dev/null; }
else
  echo "[job] delivery failed: results left in ${KEEPDIR}"
fi
echo "[job] done rc=${rc} at $(date)"
exit ${rc}
