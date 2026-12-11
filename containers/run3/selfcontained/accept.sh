#!/bin/bash
# accept.sh: acceptance of a built self-contained Run 3 image (the acceptance commands A1 to A6 of the review of the image tools,
# 2026-12-11, corrected for what was fixed since). Exit code 0 only if every step that ran passed; 1 if a step failed; 2 usage.
#
#   containers/run3/selfcontained/accept.sh [-s "STEPS"] [-l LISTDIR] [-b BASELINE.json] [-r REFSEED] [-a ARCHIVE] [-R podman|docker] [-c CPUS] <image> <outdir>
#
#   <image>   the image as the runtime knows it: multidet-run3:<commit, 7>-sc-<arch> (what build.sh names it)
#   <outdir>  a directory on a local disk, made if missing: out/ (the jobs' final directories), scratch/, logs/, and results.txt
#             (every line this script prints). A job whose final directory exists there is not run again.
#   -s STEPS  the steps, in this order (default: "A1 A2 A3 A4 A5", with -R docker: "A6")
#   -l DIR    OUTDIR of mklist.py, for A4 (enoent.txt.gz, excludes.txt) and for the empty directories of A2
#   -b FILE   A5: a comparison (--json of scripts/compare_seeds.sh) whose flagged branches are allowed here too, e.g. the one of
#             the run of the same seed on the node (s1b/cmp_ref_vs_s1b.json: one branch, index_ref). Without it any flagged branch fails.
#   -r DIR    A5: the reference seed (default <repository>/reference/x86_64/ttbar_13p6TeV/seed150000)
#   -a FILE   A6: the archive that build.sh saved (OUT); it is loaded first. Without it the image must be loaded already.
#   -R NAME   the runtime (default podman). Only `run`, `image inspect` and `load` are used, with options both have.
#   -c CPUS   cores for the jobs (MULTIDET_CPUS; default 8: ATLAS and CMS run concurrently with 4 threads each, as the reference did)
#
# Steps. A1 to A5 where the image was built (lxplus, podman); A6 on a machine with docker, because podman on lxplus cannot show
# what docker does with the archive (the name after `docker load`, the owners in the layers, a run as real root).
#   A1  configuration: entry point, no CMD, no user, working directory, the four ENV values, PATH, architecture. Seconds.
#   A2  contents without a job. /tmp, /var/tmp, /scratch 1777 and root's; the staged ATLAS POOL files at /cvmfs/atlas-condb.cern.ch
#       (every line of poolfiles.txt with its size, the catalog, nothing else) and the checksums of the whole conditions set;
#       IMAGE_INFO; the left-out repositories as empty directories (-l). The entry point refuses, with exit code 2 and before
#       any job starts: an unknown keep or hepmc, a seventh argument, a final directory that cannot be written or is relative, a
#       scratch directory that cannot be written. Printed, not judged: links without target, and whether /cvmfs can be written.
#       About a minute (2.5 GB are checksummed, /cvmfs is walked once).
#   A3  the documented job with the documented words, traced: ttbar_13p6TeV, seed 150001 (in no trace the lists were made from),
#       5 events, keep=std hepmc=1, no network. Expect exit code 0, every QA check passed, the HepMC file and both final formats
#       delivered. strace runs in the container; if it is refused there, the step repeats the probe with --cap-add SYS_PTRACE
#       (a capability for this test only: the job itself needs none) and says so.
#   A4  containers/run3/selfcontained/check.sh on the trace and the step logs of A3, on this host's /cvmfs: nothing missing,
#       no PathResolver failure or download, no connection. One path is named as left out on purpose:
#       /cvmfs/atlas-condb.cern.ch/repo/conditions/logDir/lastUpdate. The job looks at it; the image holds the staged conditions
#       tree at that repository and nothing else, as every offline test run did, so it is absent there by design.
#   A5  physics closure: the 200-event reference job (seed 150000, std 1), about 45 minutes on 8 cores. Expect exit code 0, QA
#       passed, the checksums of the generated events identical to the reference, 200 events in both files of both experiments,
#       and no flagged branch beyond those of -b. scripts/compare_seeds.sh runs on this host (it needs the LCG view from /cvmfs).
#   A6  (docker) `zstd -dc ARCHIVE | docker load`: the name it prints is <image>, without localhost/. Owners 0:0 and modes as
#       in A2, seen by a runtime that maps no users. Then the 5-event job of A3, not traced.
#
# On a host where SELinux is enforcing (`getenforce`) every run with a bind gets --security-opt label=disable (see build.sh).
# Nothing here reads /cvmfs except A4 (check.sh: one stat per path the job missed; and one stat of the top directory of each
# repository the lists name, every 20 s while it runs, so that autofs keeps them mounted) and A5 (compare_seeds.sh: python from
# the LCG view).
set -uo pipefail
SC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"; REPO="$(cd "${SC}/../../.." && pwd)"
STEPS=""; LISTS=""; BASE=""; REFSEED="${REPO}/reference/x86_64/ttbar_13p6TeV/seed150000"; ARCHIVE=""; R=podman; CPUS=8
usage() { sed -n '2,/^set -uo/p' "$0" | sed '$d' | sed 's/^# \{0,1\}//'; exit 2; }
while getopts "s:l:b:r:a:R:c:h" o; do
  case "$o" in s) STEPS="$OPTARG";; l) LISTS="$OPTARG";; b) BASE="$OPTARG";; r) REFSEED="$OPTARG";; a) ARCHIVE="$OPTARG";; R) R="$OPTARG";; c) CPUS="$OPTARG";; *) usage;; esac
done
shift $((OPTIND - 1))
[ $# -eq 2 ] || usage
IMG="$1"; O="$2"
[ -n "${STEPS}" ] || { STEPS="A1 A2 A3 A4 A5"; [ "${R##*/}" != docker ] || STEPS="A6"; }
for s in ${STEPS}; do case "$s" in A1|A2|A3|A4|A5|A6) ;; *) echo "accept.sh: unknown step $s (A1 to A6)" >&2; exit 2;; esac; done
command -v "$R" >/dev/null 2>&1 || { echo "accept.sh: no $R on this host" >&2; exit 2; }
case "$O" in /eos/*|/afs/*|/cvmfs/*) echo "accept.sh: <outdir> must be on a local disk (it is bound into the containers), not $O" >&2; exit 2;; esac
mkdir -p "$O/out" "$O/scratch" "$O/logs" || exit 2
O="$(cd "$O" && pwd)"
SEL=(); [ "$(getenforce 2>/dev/null || true)" != Enforcing ] || SEL=(--security-opt label=disable)
PROCESS=ttbar_13p6TeV

say() { echo "[accept] $*" | tee -a "$O/results.txt"; }
FAILED=(); CUR=""; CURFAIL=0
begin() { CUR="$1"; CURFAIL=0; say "== $1: $2"; }
pass() { say "$CUR PASS  $*"; }
fail() { say "$CUR FAIL  $*"; CURFAIL=1; }
info() { say "$CUR info  $*"; }
expect() { if [ "$2" = "$3" ]; then pass "$1: ${2:-(empty)}"; else fail "$1: got '$2', expected '$3'"; fi; }   # <what> <got> <wanted>
end() { if [ "${CURFAIL}" = 0 ]; then say "== ${CUR} passed"; else say "== ${CUR} FAILED"; FAILED+=("${CUR}"); fi; }
failed_before() { local s; for s in ${FAILED[@]+"${FAILED[@]}"}; do [ "$s" != "$1" ] || return 0; done; return 1; }
seed_dir() { echo "$O/out/${PROCESS}/seed$1"; }
qa_verdict() {   # <final directory>: every check of qa/checks.json passed?
  local f="$1/qa/checks.json" n bad
  [ -s "$f" ] || { fail "no qa/checks.json in $1"; return; }
  n=$(grep -c '"passed":' "$f"); bad=$(grep -c '"passed": false' "$f")
  if [ "$n" -gt 0 ] && [ "$bad" = 0 ]; then pass "QA: $n of $n checks passed"; else fail "QA: $bad of $n checks failed ($f)"; fi
}

say "$(date '+%Y-%m-%d %H:%M %Z') $(hostname) $(uname -m); runtime $("$R" --version 2>&1 | tail -1); image ${IMG}; steps ${STEPS}; SELinux $(getenforce 2>/dev/null || echo none); output ${O}"
"$R" --version 2>&1 | grep -qi podman && [ "${R##*/}" = docker ] && say "note: \`docker\` on this host is podman: A6 is to be run where docker is docker"

a1() {
  begin A1 "configuration of the image"
  local env cmd arch
  insp() { "$R" image inspect --format "$1" "${IMG}" 2>&1; }
  "$R" image inspect "${IMG}" >/dev/null 2>&1 || { fail "no image ${IMG} in this ${R}"; end; return; }
  expect "entry point" "$(insp '{{json .Config.Entrypoint}}')" '["/opt/multidet/bin/multidet-run3"]'
  cmd="$(insp '{{json .Config.Cmd}}')"; case "${cmd}" in null|'[]') pass "no CMD (${cmd})";; *) fail "CMD is ${cmd}: the entry point would take it for arguments";; esac
  expect "user" "$(insp '{{.Config.User}}')" ""
  expect "working directory" "$(insp '{{.Config.WorkingDir}}')" "/scratch"
  env="$(insp '{{json .Config.Env}}')"
  for v in MULTIDET_NATIVE=1 MULTIDET_SITE=offline GEN_BIN=/opt/multidet/gen/gen_hepmc CMS_WORK_AREA=/opt/multidet/cmswork; do
    case "${env}" in *"\"$v\""*) pass "ENV $v";; *) fail "ENV $v is not set (${env})";; esac
  done
  case "${env}" in *'"PATH=/opt/multidet/bin:'*) pass "ENV PATH starts with /opt/multidet/bin";; *) fail "ENV PATH does not start with /opt/multidet/bin (${env})";; esac
  case "$(uname -m)" in x86_64) arch=amd64;; aarch64) arch=arm64;; *) arch="$(uname -m)";; esac
  expect "architecture (this host's)" "$(insp '{{.Architecture}}')" "${arch}"
  info "size $(insp '{{.Size}}') bytes"
  end
}

# what A2 (and A6) ask of the image, in a container without network and without binds; prints name=value lines
INSIDE='
st() { stat -c "%a %u:%g" "$1" 2>/dev/null || echo missing; }
echo "tmp=$(st /tmp)"; echo "vartmp=$(st /var/tmp)"; echo "scratch=$(st /scratch)"
echo "own_bash=$(stat -c %u:%g /usr/bin/bash 2>/dev/null)"; echo "own_cvmfs=$(stat -c %u:%g /cvmfs 2>/dev/null)"; echo "entry=$(st /opt/multidet/bin/multidet-run3)"
echo "uid=$(id -u)"; echo "cvmfs_writable=$([ -w /cvmfs ] && echo yes || echo no)"
C=/opt/multidet/conditions; P=/cvmfs/atlas-condb.cern.ch
echo "pool_link=$(readlink "$C/atlas/atlas-condb.cern.ch" 2>/dev/null)"
echo "pool_files=$(find "$P" -type f 2>/dev/null | wc -l)"; echo "pool_listed=$(wc -l < "$C/atlas/poolfiles.txt" 2>/dev/null)"
n=0; while read -r rel size rest; do [ -f "$P/$rel" ] && [ "$(stat -c %s "$P/$rel")" = "$size" ] && n=$((n + 1)); done < "$C/atlas/poolfiles.txt"; echo "pool_right_size=$n"
echo "catalog=$([ -s "$P/repo/conditions/poolcond/PoolFileCatalog.xml" ] && echo there || echo missing)"
echo "lastupdate=$([ -e "$P/repo/conditions/logDir/lastUpdate" ] && echo there || echo absent)"
if [ "${QUICK:-0}" != 1 ]; then
  ( cd "$C" && sha256sum --quiet -c SHA256SUMS >/dev/null 2>&1 ); echo "cond_sha_rc=$?"; echo "cond_sha_n=$(wc -l < "$C/SHA256SUMS" 2>/dev/null)"
  echo "dangling_links=$(find /cvmfs -xtype l 2>/dev/null | wc -l)"
  for d in $EMPTY; do echo "empty $d $( [ -d "$d" ] && ls -A "$d" | wc -l || echo missing)"; done
fi
sed "s/^/info_/" /opt/multidet/IMAGE_INFO 2>/dev/null
'
val() { sed -n "s/^$1=//p" "${INSIDE_OUT}" | head -1; }   # one value of the lines INSIDE printed
contents() {   # <directories that must be empty> <1: leave out the slow parts>: INSIDE into $O/logs/<step>_inside.txt; then the checks both A2 and A6 make
  local v; INSIDE_OUT="$O/logs/${CUR}_inside.txt"
  "$R" run --rm --network none --entrypoint bash -e "EMPTY=${1:-}" -e "QUICK=${2:-0}" "${IMG}" -c "${INSIDE}" > "${INSIDE_OUT}" 2> "${INSIDE_OUT}.err" || fail "the container that looks at the image ended with an error (${INSIDE_OUT}.err)"
  for v in tmp vartmp scratch; do expect "mode and owner of /${v/vartmp/var\/tmp}" "$(val $v)" "1777 0:0"; done
  expect "owner of /usr/bin/bash" "$(val own_bash)" "0:0"; expect "owner of /cvmfs" "$(val own_cvmfs)" "0:0"
  expect "entry point: mode and owner" "$(val entry)" "755 0:0"
  info "the container runs as uid $(val uid); /cvmfs can be written by it: $(val cvmfs_writable) (the image has a plain directory there; no test ran with a writable /cvmfs before, review N1)"
}
a2() {
  begin A2 "contents of the image, and what the entry point refuses"
  local f empty="" d n out rc
  [ -z "${LISTS}" ] || empty="$(grep -E '^/cvmfs/[^/]+/?$' "${LISTS}/excludes.txt" 2>/dev/null | sed 's|/*$||' | tr '\n' ' ')"
  contents "${empty}"; f="${INSIDE_OUT}"
  expect "/opt/multidet/conditions/atlas/atlas-condb.cern.ch is a link to" "$(val pool_link)" "/cvmfs/atlas-condb.cern.ch"
  n="$(val pool_listed)"
  if [ "${n:-0}" -gt 0 ] && [ "$(val pool_right_size)" = "$n" ]; then pass "POOL files of poolfiles.txt at /cvmfs/atlas-condb.cern.ch with their size: $n of $n"
  else fail "POOL files of poolfiles.txt at /cvmfs/atlas-condb.cern.ch with their size: $(val pool_right_size) of ${n:-0}"; fi
  expect "the POOL file catalog" "$(val catalog)" "there"
  expect "files under /cvmfs/atlas-condb.cern.ch (the listed ones and the catalog, nothing else)" "$(val pool_files)" "$(( ${n:-0} + 1 ))"
  expect "logDir/lastUpdate of the repository (absent in every offline test run)" "$(val lastupdate)" "absent"
  if [ "$(val cond_sha_rc)" = 0 ]; then pass "checksums of the conditions set: $(val cond_sha_n) files match SHA256SUMS"; else fail "sha256sum -c SHA256SUMS in /opt/multidet/conditions: exit code $(val cond_sha_rc)"; fi
  if [ -n "${LISTS}" ]; then
    while read -r _ d n; do [ "$n" = 0 ] && pass "left-out repository $d is an empty directory" || fail "left-out repository $d: ${n} (entries; expected an empty directory)"; done < <(grep '^empty ' "$f")
  else info "no -l: the left-out repositories are not looked at"; fi
  info "links under /cvmfs without target: $(val dangling_links) (a number to read: links into what the lists leave out)"
  info "IMAGE_INFO: $(sed -n 's/^info_//p' "$f" | tr '\n' ' ')"
  [ -n "$(sed -n 's/^info_buildkey=//p' "$f")" ] && pass "IMAGE_INFO names the build (buildkey=$(sed -n 's/^info_buildkey=//p' "$f"))" || fail "IMAGE_INFO has no buildkey="
  # the entry point: each of these must end with exit code 2 and its message, and start no job (no line of job.sh)
  refuse() {   # <what> <message> [runtime options --] <arguments of the entry point>
    local what="$1" msg="$2" opts=(); shift 2
    while [ "${1:-}" != -- ]; do opts+=("$1"); shift; done; shift
    out="$("$R" run --rm --network none ${opts[@]+"${opts[@]}"} "${IMG}" "$@" 2>&1)"; rc=$?
    if [ "$rc" = 2 ] && grep -qF -- "${msg}" <<< "${out}" && ! grep -q '^\[job\]' <<< "${out}"; then pass "refused, exit code 2: ${what}"
    else fail "${what}: exit code ${rc}, expected 2 and \"${msg}\"; output: $(tail -2 <<< "${out}" | tr '\n' ' ' | cut -c1-300)"; fi
  }
  refuse "keep=bogus" "keep must be" -- ${PROCESS} 150001 5 /tmp/accept/seed150001 keep=bogus
  refuse "hepmc=yes" "hepmc must be 0 or 1" -- ${PROCESS} 150001 5 /tmp/accept/seed150001 std hepmc=yes
  refuse "a seventh argument" "too many arguments" -- ${PROCESS} 150001 5 /tmp/accept/seed150001 std 1 more
  refuse "a final directory that cannot be made (/proc/accept/seed150001)" "cannot be created or written" -- ${PROCESS} 150001 5 /proc/accept/seed150001 keep=std hepmc=1
  refuse "a relative final directory" "must be an absolute path" -- ${PROCESS} 150001 5 accept/seed150001 keep=std hepmc=1
  refuse "a scratch directory that cannot be written (SCRATCH_BASE=/proc/accept)" "scratch directory /proc/accept cannot be written" -e SCRATCH_BASE=/proc/accept -- ${PROCESS} 150001 5 /tmp/accept/seed150001 keep=std hepmc=1
  end
}

job() {   # <seed> <events> <log> [words before the image: options; `--` ; words after the image]: one job, final directory $O/out/<process>/seed<seed>
  local seed="$1" nev="$2" log="$3"; shift 3
  local pre=() rc=0 t0=${SECONDS}
  while [ "${1:-}" != -- ]; do pre+=("$1"); shift; done; shift
  "$R" run --rm --network none ${SEL[@]+"${SEL[@]}"} -v "$O/out:/out" -v "$O/scratch:/scratch" -e KEEP_LOGS=1 -e "MULTIDET_CPUS=${CPUS}" ${pre[@]+"${pre[@]}"} "${IMG}" "$@" > "${log}" 2>&1 || rc=$?
  info "job seed ${seed}, ${nev} events: exit code ${rc} after $(( (SECONDS - t0) / 60 )) min ($(( SECONDS - t0 )) s); log ${log}"
  return ${rc}
}
delivered() {   # <final directory> <file>...
  local d="$1" f; shift
  for f in "$@"; do [ -s "$d/$f" ] && pass "delivered: $f ($(stat -c %s "$d/$f") bytes)" || fail "not delivered: $f"; done
}
a3() {
  begin A3 "the documented job, 5 events of a seed that is in no trace, with its file and connect calls traced"
  local d cap=() rc=0; d="$(seed_dir 150001)"
  if [ -e "$d" ]; then info "$d exists: the job is not run again"
  else
    mkdir -p "$O/sc" && cp "${SC}/trace.sh" "$O/sc/trace.sh" || { fail "cannot copy trace.sh to $O/sc"; end; return; }
    if ! "$R" run --rm --network none --entrypoint strace "${IMG}" -f -o /dev/null true >/dev/null 2>&1; then
      if "$R" run --rm --network none --cap-add SYS_PTRACE --entrypoint strace "${IMG}" -f -o /dev/null true >/dev/null 2>&1; then
        cap=(--cap-add SYS_PTRACE); info "strace is refused in a plain container and works with --cap-add SYS_PTRACE: the traced job gets that capability (for the trace only)"
      else fail "strace does not run in the image, with or without --cap-add SYS_PTRACE: no trace, so A4 cannot be made"; end; return; fi
    fi
    job 150001 5 "$O/logs/A3_job.log" -v "$O/sc:/sc:ro" ${cap[@]+"${cap[@]}"} --entrypoint bash -- /sc/trace.sh /out/trace.out multidet-run3 ${PROCESS} 150001 5 "/out/${PROCESS}/seed150001" keep=std hepmc=1 || rc=$?
    [ "$rc" = 0 ] && pass "exit code 0" || { fail "exit code ${rc}; last lines of the log: $(tail -5 "$O/logs/A3_job.log" | tr '\n' ' ' | cut -c1-500)"; }
  fi
  grep -q -- "-> /out/${PROCESS}/seed150001 keep=std hepmc=1;" "$O/logs/A3_job.log" 2>/dev/null && pass "the entry point read the words keep=std hepmc=1 as keep std, hepmc 1" || fail "no line of the entry point with \"-> /out/${PROCESS}/seed150001 keep=std hepmc=1;\" in $O/logs/A3_job.log"
  qa_verdict "$d"
  delivered "$d" gen/events.hepmc3.gz atlas/DAOD_PHYSLITE.out.pool.root cms/step4_nano.root
  [ -s "$O/out/trace.out" ] && pass "trace: $(wc -l < "$O/out/trace.out") lines in $O/out/trace.out" || fail "no trace $O/out/trace.out"
  end
}
a4() {
  begin A4 "check.sh: nothing missing, nothing downloaded, no connection (on this host's /cvmfs)"
  local d logs=() l rc=0; d="$(seed_dir 150001)"
  [ -n "${LISTS}" ] && [ -r "${LISTS}/enoent.txt.gz" ] && [ -r "${LISTS}/excludes.txt" ] || { fail "A4 needs -l LISTDIR with enoent.txt.gz and excludes.txt"; end; return; }
  [ -s "$O/out/trace.out" ] || { fail "no trace $O/out/trace.out: run A3 first"; end; return; }
  [ -d /cvmfs/atlas.cern.ch/repo ] || { fail "/cvmfs is not mounted on this host: check.sh has nothing to compare with"; end; return; }
  for l in "$d"/atlas/log.* "$d"/cms/log.* "$d"/atlas.log "$d"/cms.log; do [ ! -f "$l" ] || logs+=(-l "$l"); done
  [ ${#logs[@]} -gt 0 ] || fail "no step logs in $d (the job runs with KEEP_LOGS=1)"
  # check.sh looks a path up only if its repository is a CVMFS mount at that moment (/proc/mounts), and autofs unmounts a repository
  # that is idle for a minute: the repositories the lists name are kept mounted while it runs (one stat each, every 20 s)
  local repos r keeper
  repos="$(cat "${LISTS}"/*.list 2>/dev/null | awk -F/ '$2 == "cvmfs" && $3 != "" {print $3}' | sort -u | tr '\n' ' ')"
  for r in ${repos}; do ls -d "/cvmfs/$r/." >/dev/null 2>&1 || fail "repository $r does not mount on this host (cvmfs_config probe $r)"; done
  ( trap 'kill $! 2>/dev/null; exit 0' TERM; while :; do sleep 20 & wait $!; for r in ${repos}; do ls -d "/cvmfs/$r/." >/dev/null 2>&1; done; done ) & keeper=$!
  bash "${SC}/check.sh" -N "${LISTS}/enoent.txt.gz" -X "${LISTS}/excludes.txt" -x /cvmfs/atlas-condb.cern.ch/repo/conditions/logDir/lastUpdate \
    ${logs[@]+"${logs[@]}"} -o "$O/missing.txt" "$O/out/trace.out" > "$O/logs/A4_check.txt" 2>&1 || rc=$?
  kill "${keeper}" 2>/dev/null; wait "${keeper}" 2>/dev/null
  info "repositories kept mounted for the check: ${repos:-none}"
  info "$(grep '^== ' "$O/logs/A4_check.txt" | cut -c1-260 | tr '\n' '|')"
  [ "$rc" = 0 ] && pass "$(tail -1 "$O/logs/A4_check.txt")" || fail "check.sh exit code ${rc}: $(tail -1 "$O/logs/A4_check.txt"); lists in $O/logs/A4_check.txt, missing paths in $O/missing.txt"
  end
}
a5() {
  begin A5 "physics closure: the 200-event reference job against reference/x86_64"
  local d rc=0 v; d="$(seed_dir 150000)"
  [ -s "${REFSEED}/gen/SHA256SUMS" ] || { fail "no reference seed in ${REFSEED} (-r)"; end; return; }
  [ -z "${BASE}" ] || [ -r "${BASE}" ] || { fail "cannot read the baseline comparison ${BASE} (-b)"; end; return; }
  if [ -e "$d" ]; then info "$d exists: the job is not run again"
  else
    job 150000 200 "$O/logs/A5_job.log" -- ${PROCESS} 150000 200 "/out/${PROCESS}/seed150000" std 1 || rc=$?
    [ "$rc" = 0 ] && pass "exit code 0" || fail "exit code ${rc}; last lines of the log: $(tail -5 "$O/logs/A5_job.log" | tr '\n' ' ' | cut -c1-500)"
  fi
  qa_verdict "$d"
  delivered "$d" gen/events.hepmc3.gz gen/SHA256SUMS atlas/DAOD_PHYSLITE.out.pool.root cms/step4_nano.root
  sums() { awk '{print $1}' "$1" 2>/dev/null | head -1; }   # the HepMC3 checksum (the reference also holds the HepMC2 one)
  [ -n "$(sums "$d/gen/SHA256SUMS")" ] && grep -q "^$(sums "$d/gen/SHA256SUMS") " "${REFSEED}/gen/SHA256SUMS" \
    && pass "generated events identical to the reference (sha256 of the HepMC3 file $(sums "$d/gen/SHA256SUMS" | cut -c1-12)...)" \
    || fail "generated events differ from the reference: here $(sums "$d/gen/SHA256SUMS"), reference $(awk '{print $1}' "${REFSEED}/gen/SHA256SUMS" | tr '\n' ' ')"
  rc=0; bash "${REPO}/scripts/compare_seeds.sh" "${REFSEED}" "$d" --label-a reference --label-b image --json "$O/cmp_reference_vs_image.json" > "$O/logs/A5_compare.txt" 2>&1 || rc=$?
  [ "$rc" = 0 ] && [ -s "$O/cmp_reference_vs_image.json" ] || { fail "scripts/compare_seeds.sh exit code ${rc} ($O/logs/A5_compare.txt); it needs /cvmfs on this host"; end; return; }
  v="$(python3 -I - "$O/cmp_reference_vs_image.json" "${BASE}" <<'PY'
import json, sys
r = json.load(open(sys.argv[1])); base = json.load(open(sys.argv[2])) if sys.argv[2] else {}
bad = []
for k in ("ATLAS DAOD_PHYSLITE", "CMS NanoAOD"):
    t = r.get(k, {}); allowed = set(base.get(k, {}).get("flagged", []))
    if "error" in t or not t: bad.append(f"{k}: {t.get('error', 'not compared')}"); continue
    new = [b for b in t.get("flagged", []) if b not in allowed]
    line = f"{k}: events {t['n_a']} / {t['n_b']}, identical branches {t['identical']}, same shape {t['same_shape']}, shape diff {t['shape_diff']}, flagged {len(t.get('flagged', []))}, of which not in the baseline {len(new)}"
    print("info " + line)
    if t["n_a"] != 200 or t["n_b"] != 200: bad.append(f"{k}: {t['n_a']} / {t['n_b']} events, expected 200 / 200")
    if new: bad.append(f"{k}: flagged beyond the baseline: {', '.join(new[:10])}")
print("gen " + str(r.get("gen_identical")))
for b in bad: print("bad " + b)
PY
)" || { fail "cannot read $O/cmp_reference_vs_image.json"; end; return; }
  while IFS= read -r l; do case "$l" in "info "*) info "${l#info }";; "bad "*) fail "${l#bad }";; esac; done <<< "$v"
  grep -q '^bad ' <<< "$v" || pass "comparison with the reference: 200 events in every file, no flagged branch beyond $([ -n "${BASE}" ] && echo "those of ${BASE}" || echo "none allowed (no -b)"); table in $O/logs/A5_compare.txt"
  end
}
a6() {
  begin A6 "on docker: the name after the load, owners and modes as a runtime without user mapping sees them, the 5-event job"
  local name d rc=0 short="${IMG#docker.io/library/}"
  if [ -n "${ARCHIVE}" ]; then
    [ -r "${ARCHIVE}" ] || { fail "cannot read ${ARCHIVE}"; end; return; }
    name="$(zstd -dc "${ARCHIVE}" | "$R" load 2>&1 | sed -n 's/^Loaded image\(s\)\{0,1\}: //p' | tail -1)"
    case "${name}" in
      "") fail "\`$R load\` printed no image name";;
      localhost/*) fail "the archive names the image ${name}: docker does not find it as ${short}";;
      "${short}") pass "loaded as ${name}";;
      "docker.io/library/${short}") pass "loaded as ${name} (podman writes the short name ${short} in full)";;
      *) fail "loaded as ${name}, expected ${short}";;
    esac
  else info "no -a: the image is taken as loaded"; fi
  contents "" 1
  d="$(seed_dir 150001)"
  if [ -e "$d" ]; then info "$d exists: the job is not run again"
  else
    job 150001 5 "$O/logs/A6_job.log" -- ${PROCESS} 150001 5 "/out/${PROCESS}/seed150001" keep=std hepmc=1 || rc=$?
    [ "$rc" = 0 ] && pass "exit code 0" || fail "exit code ${rc}; last lines of the log: $(tail -5 "$O/logs/A6_job.log" | tr '\n' ' ' | cut -c1-500)"
  fi
  qa_verdict "$d"
  delivered "$d" gen/events.hepmc3.gz atlas/DAOD_PHYSLITE.out.pool.root cms/step4_nano.root
  end
}

for s in ${STEPS}; do
  case "$s" in
    A1) a1;; A2) a2;; A3) a3;; A5) a5;; A6) a6;;
    A4) if failed_before A3; then begin A4 "check.sh"; fail "A3 failed: its trace is not that of a finished job"; end; else a4; fi;;
  esac
done
if [ ${#FAILED[@]} -eq 0 ]; then say "ALL PASSED: ${STEPS}"; exit 0; fi
say "FAILED: ${FAILED[*]} (of: ${STEPS})"; exit 1
