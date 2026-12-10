#!/bin/bash
# Acceptance test of the Run 3 job image on one host, from a clone of this repository alone. It runs the reference seed
# (ttbar_13p6TeV, seed 150000, 200 events) and compares it with the x86_64 run of that seed stored in reference/x86_64
# (NERSC, 2026-11-29; reference/README.md). Written for the first ARM host; on an x86_64 host it is a regression test.
#
#   containers/run3/build.sh HEAD            # the image of this commit, for this host's architecture
#   containers/run3/acceptance.sh            # all four steps, about 3.5 hours on 8 cores
#   containers/run3/acceptance.sh gen        # or any of the steps, in the order given
#
# Steps:
#   gen          generator only, a minute. Are this host's generated events the x86_64 ones (same checksums)?
#   same_events  full seed on the reference's generated events (GEN_INPUT_DIR): identical input to both architectures
#   own_gen      full seed with this host's own generator: how a production would run
#   compare      scripts/compare_seeds.sh of same_events and own_gen against the reference; run through the image, so
#                the host needs no python
#
# The host needs /cvmfs, podman (or podman-hpc on NERSC) and WORK on a disk with 5 GB free. Variables:
#   IMAGE          default localhost/multidet-run3:<HEAD, 7 digits>, what `containers/run3/build.sh HEAD` tags
#   WORK           default /scratch/multidet-run3-test: scratch/, out/<step>/..., logs/, cmp_*.json
#   RUNTIME        default podman-hpc if installed, else podman
#   CPUS           default 8: ATLAS and CMS run concurrently with 4 threads each, as in the reference
#   MULTIDET_SITE  default cdn (conditions through the openhtc.io CDN); set it empty on a site with its own squid
#   QUICK=1        same_events and own_gen run their generator step only: checks the plumbing in minutes
# A step whose output directory exists is not run again; remove the directory to rerun it.
set -eo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PROCESS=ttbar_13p6TeV; SEED=150000; NEV=200   # the reference seed: not knobs
REF="${REPO}/reference/x86_64"; REFSEED="${REF}/${PROCESS}/seed${SEED}"
WORK="${WORK:-/scratch/multidet-run3-test}"
RUNTIME="${RUNTIME:-$(command -v podman-hpc || command -v podman || true)}"
IMAGE="${IMAGE:-localhost/multidet-run3:$(git -C "${REPO}" rev-parse --short=7 HEAD)}"
CPUS="${CPUS:-8}"; SITE="${MULTIDET_SITE-cdn}"
STEPS=("$@"); [ ${#STEPS[@]} -gt 0 ] || STEPS=(gen same_events own_gen compare)
for s in "${STEPS[@]}"; do case "${s}" in gen|same_events|own_gen|compare) ;; *) echo "unknown step '${s}' (gen, same_events, own_gen, compare)"; exit 2;; esac; done

[ -n "${RUNTIME}" ] || { echo "[acceptance] no podman-hpc or podman"; exit 2; }
[ -s "${REFSEED}/gen/events.hepmc3.gz" ] || { echo "[acceptance] no reference seed in ${REFSEED}"; exit 2; }
[ -d /cvmfs/atlas.cern.ch/repo ] || { echo "[acceptance] /cvmfs/atlas.cern.ch is not mounted on this host"; exit 2; }
case "${RUNTIME}" in
  *podman-hpc) export LC_ALL=C.UTF-8 LANG=C.UTF-8; HOSTOPTS=(--cvmfs);;   # podman-hpc refuses an ASCII locale
  *)           HOSTOPTS=(--security-opt label=disable -v /cvmfs:/cvmfs:ro);;
esac
# the image must be there; not asked of podman-hpc, whose compute nodes see only the migrated copy, which `image exists` does not list
case "${RUNTIME}" in *podman-hpc) ;; *) "${RUNTIME}" image exists "${IMAGE}" || { echo "[acceptance] no image ${IMAGE}: build it with containers/run3/build.sh HEAD, or set IMAGE"; exit 2; };; esac
mkdir -p "${WORK}/scratch" "${WORK}/out" "${WORK}/logs"
echo "[acceptance] $(hostname) $(uname -m), ${RUNTIME##*/}, image ${IMAGE}, repository $(git -C "${REPO}" rev-parse --short=7 HEAD), work ${WORK}, steps ${STEPS[*]}"

sums() { awk '{print $1}' "$1" | tr '\n' ' '; }   # the checksums of a SHA256SUMS file, without the paths
out_of() { echo "${WORK}/out/$1/${PROCESS}/seed${SEED}"; }

# run <step> <chain steps, or ''> <keep> <hepmc> [container options]: one seed through the image, to WORK/out/<step>
run() {
  local name="$1" steps="$2" keep="$3" hepmc="$4"; shift 4
  local out; out="$(out_of "${name}")"
  if [ -e "${out}" ]; then echo "[acceptance] ${name}: ${out} exists, not run again"; return 0; fi
  local opts=(-e MULTIDET_CPUS="${CPUS}" -e KEEP_LOGS=1)
  [ -n "${SITE}" ] && opts+=(-e MULTIDET_SITE="${SITE}")
  [ -n "${steps}" ] && opts+=(-e JOB_STEPS="${steps}")
  echo "[acceptance] ${name}: start $(date), log ${WORK}/logs/${name}.log"
  local rc=0 t0=${SECONDS}
  "${RUNTIME}" run --rm "${HOSTOPTS[@]}" -v "${WORK}/scratch:/scratch" -v "${WORK}/out:/out" "${opts[@]}" "$@" \
    "${IMAGE}" "${PROCESS}" "${SEED}" "${NEV}" "/out/${name}/${PROCESS}/seed${SEED}" "${keep}" "${hepmc}" > "${WORK}/logs/${name}.log" 2>&1 || rc=$?
  grep -h '^\[multidet-run3\] host\|^\[atlas\] Athena\|^\[atlas\] frontier\|^\[cms\] CMS_SITE\|^\[job\] ' "${WORK}/logs/${name}.log" "${out}/atlas.log" "${out}/cms.log" 2>/dev/null | cut -c1-200 || true
  echo "[acceptance] ${name}: exit code ${rc} after $(( (SECONDS - t0) / 60 )) min"
  [ "${rc}" = 0 ] || { echo "[acceptance] ${name} FAILED; last lines of ${WORK}/logs/${name}.log:"; tail -15 "${WORK}/logs/${name}.log"; exit "${rc}"; }
}
gen_verdict() {   # <step>: the step's generated events against the reference's
  local s="$(out_of "$1")/gen/SHA256SUMS"
  [ -s "${s}" ] || { echo "[acceptance] $1: no ${s}"; return 0; }
  if [ "$(sums "${s}")" = "$(sums "${REFSEED}/gen/SHA256SUMS")" ]; then echo "[acceptance] $1: generated events IDENTICAL to the x86_64 reference (sha256 of HepMC3 and HepMC2)"
  else echo "[acceptance] $1: generated events DIFFER from the x86_64 reference: here $(sums "${s}"), reference $(sums "${REFSEED}/gen/SHA256SUMS")"; fi
}

for s in "${STEPS[@]}"; do
  case "${s}" in
    gen)         run gen gen min 1 -e KEEP_HEPMC2=1; gen_verdict gen;;
    same_events) run same_events "${QUICK:+gen}" std 0 -v "${REF}:/x86:ro" -e GEN_INPUT_DIR="/x86/${PROCESS}"; gen_verdict same_events;;
    own_gen)     run own_gen "${QUICK:+gen}" std 1 -e KEEP_HEPMC2=1; gen_verdict own_gen;;
    compare)
      for name in same_events own_gen; do
        out="$(out_of "${name}")"
        [ -s "${out}/atlas/DAOD_PHYSLITE.out.pool.root" ] && [ -s "${out}/cms/step4_nano.root" ] || { echo "[acceptance] compare: no full seed in ${out}, skipped"; continue; }
        echo "[acceptance] compare: x86_64 reference against ${name}; table in ${WORK}/logs/cmp_${name}.txt, numbers in ${WORK}/cmp_${name}_vs_x86_64.json"
        "${RUNTIME}" run --rm "${HOSTOPTS[@]}" -v "${REPO}:/repo:ro" -v "${WORK}:/work" --entrypoint bash "${IMAGE}" \
          /repo/scripts/compare_seeds.sh "/repo/reference/x86_64/${PROCESS}/seed${SEED}" "/work/out/${name}/${PROCESS}/seed${SEED}" \
          --label-a x86_64 --label-b "$(uname -m)" --json "/work/cmp_${name}_vs_x86_64.json" 2>&1 | tee "${WORK}/logs/cmp_${name}.txt"
      done;;
  esac
done
echo "[acceptance] done: ${STEPS[*]}"
