#!/bin/bash
# Offline conditions for the self-contained image: everything the ATLAS and CMS chains read from a conditions database
# today (Frontier, over the network), as local files, so that the chain runs with no network.
#
#   conditions.sh build <prefix> [<final prefix>]   build or resume the set in <prefix>, verify it, print the table
#   conditions.sh paths <prefix> <final prefix>     only rewrite the path-dependent files for <final prefix>
#   conditions.sh check <prefix>                    no network: checksums, lookup files and paths of an existing set
#
# What ends up in <prefix> (data only, the same files serve x86_64 and aarch64):
#   atlas/geomDB/geomDB_sqlite          geometry database ATLASDD, all tables (geomdb_frontier2sqlite.cxx)
#   atlas/cool/COOLOFL_<SCHEMA>.db      the COOL folders of atlas_cool_folders.txt, whole tags (AtlCoolCopy), 13 files
#   atlas/atlas-condb.cern.ch/...       POOL payload files those folders reference, the ones the job configuration names
#                                       itself (atlas_pool_files_direct.txt) and poolcond/PoolFileCatalog.xml, under the
#                                       paths they have below /cvmfs/atlas-condb.cern.ch (the image puts them there)
#   atlas/poolfiles.txt                 list of those files: path, bytes, GUID, folders (or "direct")
#   atlas/dblookup.xml, atlas/setup.sh  path-dependent: lookup file with ONLY the SQLite replica of each schema, and the
#                                       file to source after asetup (it sets CORAL_DBLOOKUP_PATH to that lookup file's
#                                       directory and FRONTIER_SERVER to a closed local port, 127.0.0.1:9, which is
#                                       never contacted; set, not unset: see the comment in the file's text below)
#   cms/gt.db                           global tag + the L1 uGMT tag (conddb copy)
#   inventory/, SUMMARY.txt, SHA256SUMS what was verified, the table, checksums of every file of the set
#   .build/                             work area and logs (not part of the set)
# The run scripts use it through (config/site/offline):
#   ATLAS_SETUP_EXTRA=<final prefix>/atlas/setup.sh
#   CMS_CONDITIONS=<global tag>,sqlite_file:<final prefix>/cms/gt.db      CMS_LOCAL_CONDITIONS=1
#
# Stages (COND_STAGES, default "geom cool pool cms"): each is skipped when its verified product is there, redone
# otherwise; a COOL schema is one stage. Every stage is verified by content, not by exit code:
#   geom  every source table in the file; then, table by table, the query Athena makes gives the same column types and
#         the same rows from the file as from Frontier; the geometry tag is present
#   cool  per folder: present, tag as expected, objects, channels, payload bytes and digest (every object of the tag,
#         channel names) equal to the source
#   pool  every GUID that a copied folder references or the job configuration names is in the catalog and its file is
#         staged byte for byte; the files a traced run opened (atlas_pool_files_seen.txt) are all among them
#   cms   global tag map equal to the source's; every tag has IOVs and payloads; every payload's bytes give its hash
# Exit code: 0 only if every stage is verified. Needs the network (Frontier) and /cvmfs; run it on a build host.
# Tools run in the pinned ATLAS AlmaLinux 9 image through apptainer (config/versions.env), or directly with
# MULTIDET_NATIVE=1. <prefix> must be node-local disk (SQLite on EOS/AFS is slow and locks badly).
# Tags and versions are not chosen here: ATLAS_GEOMETRY / ATLAS_CONDITIONS / CMS global tag below are the ones of
# atlas/run_atlas.sh and cms/run_cms.sh; the script stops if the database resolves anything differently.
set -o pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "${HERE}/../../.." && pwd)"
source "${REPO}/config/versions.env" || exit 2
source "${REPO}/scripts/common.sh"

ATLAS_GEOMETRY="${ATLAS_GEOMETRY:-ATLAS-R3S-2021-03-02-00}"
ATLAS_CONDITIONS="${ATLAS_CONDITIONS:-OFLCOND-MC23-SDR-RUN3-11-02}"
CMS_GT="${CMS_GT:-140X_mcRun3_2024_realistic_v26}"          # what auto:phase1_2024_realistic is in CMSSW_14_0_21 (checked below)
CMS_GT_AUTOKEY="${CMS_GT_AUTOKEY:-phase1_2024_realistic}"
CMS_EXTRA_TAGS="${CMS_EXTRA_TAGS:-L1TMuonGlobalParamsPrototype_Stage2v0_hlt}"   # ESSource l1ugmtdb of the HLT step, outside the global tag
COOL_FOLDERS="${COOL_FOLDERS:-${HERE}/atlas_cool_folders.txt}"
POOL_SEEN="${POOL_SEEN:-${HERE}/atlas_pool_files_seen.txt}"       # POOL files a traced run opened: all must be in the set
POOL_DIRECT="${POOL_DIRECT:-${HERE}/atlas_pool_files_direct.txt}" # POOL files the job configuration names itself, no COOL folder
COND_STAGES="${COND_STAGES:-geom cool pool cms}"
COND_MAX_GB="${COND_MAX_GB:-5}"                              # a set larger than this is an error (design: about 2 GB)
COND_JOBS="${COND_JOBS:-4}"                                  # COOL schemas copied at the same time
COND_SCRATCH="${COND_SCRATCH:-}"                             # where AtlCoolCopy writes; default /dev/shm if there is one (see stage_cool)

usage() { sed -n '2,9p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 2; }
CMD="${1:-}"; PREFIX="${2:-}"; FINAL="${3:-}"
[ -n "${CMD}" ] && [ -n "${PREFIX}" ] || usage
case "${PREFIX}" in /*) ;; *) echo "conditions.sh: <prefix> must be an absolute path"; exit 2;; esac
FINAL="${FINAL:-${PREFIX}}"
case "${FINAL}" in /*) ;; *) echo "conditions.sh: <final prefix> must be an absolute path"; exit 2;; esac
SCHEMAS="$(grep -v '^#' "${COOL_FOLDERS}" | awk 'NF==4{print $1}' | sort -u | tr '\n' ' ')"
BUILD="${PREFIX}/.build"; LOGS="${BUILD}/logs"; INV="${PREFIX}/inventory"

# ---------------------------------------------------------------- path-dependent files
write_paths() {   # dblookup.xml and setup.sh for ${FINAL}; nothing else in the set depends on where it lives
  mkdir -p "${PREFIX}/atlas"
  { echo '<?xml version="1.0" ?>'
    echo "<!-- written by containers/run3/selfcontained/conditions.sh for prefix ${FINAL}: SQLite replicas only, so a"
    echo '     query for anything that is not in these files fails at once instead of going to the network -->'
    echo '<servicelist>'
    echo '<logicalservice name="ATLASDD">'
    echo " <service name=\"sqlite_file:${FINAL}/atlas/geomDB/geomDB_sqlite\" accessMode=\"read\" />"
    echo '</logicalservice>'
    for s in ${SCHEMAS}; do
      echo "<logicalservice name=\"COOLOFL_${s}\">"
      echo " <service name=\"sqlite_file:${FINAL}/atlas/cool/COOLOFL_${s}.db\" accessMode=\"read\" />"
      echo '</logicalservice>'
    done
    echo '</servicelist>'; } > "${PREFIX}/atlas/dblookup.xml"
  cat > "${PREFIX}/atlas/setup.sh" <<EOF
# ATLAS offline conditions, written by containers/run3/selfcontained/conditions.sh for prefix ${FINAL}.
# Source AFTER asetup (atlas/run_atlas.sh: ATLAS_SETUP_EXTRA). Geometry (ATLASDD) and COOL then come only from the
# SQLite files named in ${FINAL}/atlas/dblookup.xml; POOL payload files and their catalog are read from
# /cvmfs/atlas-condb.cern.ch (ATLAS_POOLCOND_PATH as asetup sets it), where the image holds the staged copies.
# Conditions tag and geometry version are not set here: they stay those of the transform command lines.
for _f in ${FINAL}/atlas/dblookup.xml ${FINAL}/atlas/geomDB/geomDB_sqlite $(for s in ${SCHEMAS}; do printf '%s ' "${FINAL}/atlas/cool/COOLOFL_${s}.db"; done); do
  [ -s "\${_f}" ] || { echo "[conditions] missing \${_f}" >&2; unset _f; return 1 2>/dev/null || exit 1; }
done; unset _f
# FRONTIER_SERVER names a closed local port and is never contacted: dblookup.xml lists SQLite replicas only. It is set, not
# unset, because the release configures itself by it (IOVDbSvc CacheAlign=3 only when it is set): with it the job options
# and the per-folder read counters are those of a run with network; unset, 23 folders are read in other windows (same
# conditions, same output). Measured 2026-12-10, 2 events, network down: 0 connects to it, outputs identical to online.
export FRONTIER_SERVER='(serverurl=http://127.0.0.1:9/offline)'
export CORAL_DBLOOKUP_PATH="${FINAL}/atlas"             # dblookup.xml with SQLite replicas only
echo "[conditions] ATLAS offline conditions: CORAL_DBLOOKUP_PATH=\${CORAL_DBLOOKUP_PATH}, FRONTIER_SERVER=\${FRONTIER_SERVER} (closed local port, not contacted)"
EOF
  echo "[conditions] wrote ${PREFIX}/atlas/dblookup.xml and setup.sh for prefix ${FINAL}"
}

# ---------------------------------------------------------------- helpers
fingerprint() { stat -c '%s %Y' "$@" 2>/dev/null | md5sum | cut -d' ' -f1; }
stage_ok()   { [ -f "${PREFIX}/.stage/$1.ok" ] && [ "$(cat "${PREFIX}/.stage/$1.ok")" = "$(fingerprint "${@:2}")" ]; }
stage_done() { mkdir -p "${PREFIX}/.stage"; fingerprint "${@:2}" > "${PREFIX}/.stage/$1.ok"; }
in_image() {   # run a generated script in the pinned ATLAS AlmaLinux 9 userland (both experiments' tools run there)
  if [ "${MULTIDET_NATIVE:-0}" = 1 ]; then bash "$1"
  else apptainer exec --no-home --pwd "${BUILD}" $(apptainer_binds) -B "${PREFIX}" "${ATLAS_CONTAINER}" bash "$1"; fi   # helpers are copied to .build first: the repository may be on a filesystem the container cannot read
}
ATLAS_ENV='export ATLAS_LOCAL_ROOT_BASE=/cvmfs/atlas.cern.ch/repo/ATLASLocalRootBase
source ${ATLAS_LOCAL_ROOT_BASE}/user/atlasLocalSetup.sh -q
asetup Athena,'"${ATHENA_RELEASE}"' > asetup.log 2>&1
command -v AtlCoolCopy >/dev/null || { echo "[conditions] asetup Athena,'"${ATHENA_RELEASE}"' failed"; cat asetup.log; exit 1; }'

# ---------------------------------------------------------------- stage: ATLAS geometry
stage_geom() {
  local prod="${PREFIX}/atlas/geomDB/geomDB_sqlite"
  if stage_ok geom "${prod}"; then echo "[conditions] geom: verified product exists, skipped"; return 0; fi
  mkdir -p "${PREFIX}/atlas/geomDB" "${BUILD}/geom" "${INV}"
  cp "${HERE}/geomdb_frontier2sqlite.cxx" "${BUILD}/geom/"
  cat > "${BUILD}/geom.sh" <<EOF
set -o pipefail
cd "${BUILD}/geom"
${ATLAS_ENV}
L=\$(ldd "\$(command -v geomdb2sqlite)" | awk '/liblcg_CoralBase/{print \$3}'); CORAL=\$(dirname "\$(dirname "\$(readlink -f "\$L")")")
BL=\$(ldd "\$L" | awk '/libboost/{print \$3; exit}'); BI=\$(dirname "\$(dirname "\$(readlink -f "\$BL")")")/include
g++ -O2 -std=c++20 -o geomdb_frontier2sqlite geomdb_frontier2sqlite.cxx -I\$CORAL/include -isystem \$BI -L\$CORAL/lib -llcg_RelationalAccess -llcg_CoralBase -llcg_CoralKernel > "${LOGS}/geom_build.log" 2>&1 \
  || { echo "[conditions] geom: the replicator did not compile"; tail -20 "${LOGS}/geom_build.log"; exit 1; }
./geomdb_frontier2sqlite "${prod}" > "${LOGS}/geom_copy.log" 2>&1; rc=\$?
tail -1 "${LOGS}/geom_copy.log"; [ \$rc = 0 ] || { grep 'NOT OK\|FATAL' "${LOGS}/geom_copy.log" | head -20; exit 1; }
./geomdb_frontier2sqlite "${prod}" --verify-deep > "${LOGS}/geom_deep.log" 2>&1; rc=\$?
tail -1 "${LOGS}/geom_deep.log"; [ \$rc = 0 ] || { grep 'NOT OK\|FATAL' "${LOGS}/geom_deep.log" | head -20; exit 1; }
python3 - <<PY
import sqlite3, sys
db = sqlite3.connect('file:${prod}?mode=ro', uri=True)
tag = db.execute("select TAG_ID, LOCKED, SUPPORTED from HVS_TAG2NODE where TAG_NAME=?", ('${ATLAS_GEOMETRY}',)).fetchall()
ntab = db.execute("select count(*) from sqlite_master where type='table' and name not like 'coral_%'").fetchone()[0]
if len(tag) != 1: sys.exit('[conditions] geom: geometry tag ${ATLAS_GEOMETRY} is not in HVS_TAG2NODE')
deep = [l for l in open('${LOGS}/geom_deep.log') if l.startswith('SUMMARY')][-1].split()
open('${INV}/geom.txt', 'w').write('geometry_tag ${ATLAS_GEOMETRY}\ntag_id %d\nlocked %d\nsupported %d\ntables %d\ntables_identical_to_source %s\nrows %s\n' % (tag[0] + (ntab, deep[6], deep[10])))
print('[conditions] geom: tag ${ATLAS_GEOMETRY} id %d locked %d supported %d; %d tables' % (tag[0] + (ntab,)))
PY
EOF
  in_image "${BUILD}/geom.sh" && stage_done geom "${prod}"
}

# ---------------------------------------------------------------- stage: ATLAS COOL, one schema = one stage
stage_cool() {
  local todo="" s
  mkdir -p "${PREFIX}/atlas/cool" "${BUILD}/cool" "${INV}"
  for s in ${SCHEMAS}; do
    if stage_ok "cool_${s}" "${PREFIX}/atlas/cool/COOLOFL_${s}.db"; then echo "[conditions] cool ${s}: verified product exists, skipped"; else todo="${todo} ${s}"; fi
  done
  [ -n "${todo}" ] || return 0
  cp "${HERE}/cool_inventory.py" "${COOL_FOLDERS}" "${BUILD}/"; local list="${BUILD}/$(basename "${COOL_FOLDERS}")"
  cat > "${BUILD}/cool.sh" <<EOF
set -o pipefail
cd "${BUILD}/cool"
${ATLAS_ENV}
# AtlCoolCopy writes to scratch and the finished file is then copied into the set. COOL makes one SQLite transaction
# per channel and per tag relation, each with 4 fdatasync: on a disk that is about 0.3 s each (measured: a folder with
# 12,486 channels takes about an hour), on memory-backed /dev/shm it is free (4,088 channels: 30 s in all).
SCR="${COND_SCRATCH}"; [ -n "\$SCR" ] || { [ -d /dev/shm ] && [ -w /dev/shm ] && SCR=/dev/shm || SCR="${BUILD}/cool"; }
SCR=\$(mktemp -d "\$SCR/ocx-conditions.XXXXXX") || exit 1
trap 'rm -rf "\$SCR"' EXIT
echo "[conditions] cool: copying through scratch \$SCR (\$(df -h --output=fstype,avail "\$SCR" | tail -1 | xargs))"
verify_schema() {   # verification by content (AtlCoolCopy's exit code says nothing): inventory of the copy and of the
  local S=\$1 log="${LOGS}/cool_\$S.log" rc       # source (every object of every listed tag), then their comparison
  python "${BUILD}/cool_inventory.py" --folders "${list}" --global-tag ${ATLAS_CONDITIONS} --schemas \$S --sqlite-dir "${PREFIX}/atlas/cool" \
         --payload --refs "${INV}/pool_refs_\$S.txt" --out "${INV}/cool_sqlite_\$S.txt" >> "\$log" 2>&1
  python "${BUILD}/cool_inventory.py" --folders "${list}" --global-tag ${ATLAS_CONDITIONS} --schemas \$S --source \
         --payload --out "${INV}/cool_source_\$S.txt" >> "\$log" 2>&1
  python3 "${BUILD}/cool_inventory.py" --folders "${list}" --schemas \$S --compare "${INV}/cool_source_\$S.txt" "${INV}/cool_sqlite_\$S.txt" > "${BUILD}/cool/\$S.compare" 2>&1; rc=\$?
  cat "${BUILD}/cool/\$S.compare" >> "\$log"; return \$rc
}
one_schema() {
  local S=\$1 s f m t g=() t0=\$SECONDS
  local db="${PREFIX}/atlas/cool/COOLOFL_\$S.db" log="${LOGS}/cool_\$S.log" tmp="\$SCR/COOLOFL_\$S.db"; local dst="sqlite://;schema=\$tmp;dbname=OFLP200"
  rm -f "${PREFIX}/.stage/cool_\$S.ok" "${BUILD}/cool/\$S.verified"; : > "\$log"
  # cwd: an empty directory. The release's dblookup.xml lists the cwd-relative sqlite200/ALLP200.db as first replica of
  # every COOL schema: with such a file in the cwd the SOURCE would be that file, nothing would be copied, exit code 0.
  rm -rf "${BUILD}/cool/cwd_\$S" && mkdir -p "${BUILD}/cool/cwd_\$S" && cd "${BUILD}/cool/cwd_\$S" || return 1
  # a file without its stamp (interrupted run, failed check): keep it if it verifies now, copy again otherwise
  if [ -s "\$db" ] && [ ! -e "\$db-journal" ] && verify_schema \$S; then
    touch "${BUILD}/cool/\$S.verified"; tail -1 "${BUILD}/cool/\$S.compare"
    echo "[conditions] cool \$S: existing file verified against the source and kept, \$(stat -c %s "\$db") bytes, \$((SECONDS-t0)) s, \$(date +%T)"; return 0
  fi
  rm -f "\$db" "\$db-journal"
  while read -r s f m t; do [ "\$s" = "\$S" ] && [ "\$m" = G ] && g+=(-f "\$f"); done < <(grep -v '^#' "${list}")
  # G: folders whose tag the global tag resolves (-hitag copies the tag hierarchy, so the job resolves it the same way)
  [ \${#g[@]} -gt 0 ] && AtlCoolCopy "COOLOFL_\$S/OFLP200" "\$dst" -create "\${g[@]}" -t ${ATLAS_CONDITIONS} -hitag < /dev/null >> "\$log" 2>&1
  while read -r s f m t; do    # T: folder read with an explicit tag; S: single-version folder, no tag
    [ "\$s" = "\$S" ] || continue
    [ "\$m" = T ] && AtlCoolCopy "COOLOFL_\$S/OFLP200" "\$dst" -create -f "\$f" -t "\$t" < /dev/null >> "\$log" 2>&1
    [ "\$m" = S ] && AtlCoolCopy "COOLOFL_\$S/OFLP200" "\$dst" -create -f "\$f" < /dev/null >> "\$log" 2>&1
  done < <(grep -v '^#' "${list}")
  # into the set; what is verified below is the file as it lies in the set
  if [ -s "\$tmp" ] && [ ! -e "\$tmp-journal" ] && cp "\$tmp" "\$db.part" && mv "\$db.part" "\$db"; then rm -f "\$tmp"
  else rm -f "\$tmp" "\$tmp-journal" "\$db.part"; echo "[conditions] cool \$S: FAILED, AtlCoolCopy left no complete file after \$((SECONDS-t0)) s (log \$log)"; return 1; fi
  if verify_schema \$S; then
    touch "${BUILD}/cool/\$S.verified"; tail -1 "${BUILD}/cool/\$S.compare"
    echo "[conditions] cool \$S: verified, \$(stat -c %s "\$db") bytes, \$((SECONDS-t0)) s, \$(date +%T)"
  else
    cat "${BUILD}/cool/\$S.compare"; echo "[conditions] cool \$S: FAILED after \$((SECONDS-t0)) s (log \$log)"
  fi
}
# the copies wait for the database most of the time: ${COND_JOBS} schemas at a time
for S in ${todo}; do
  one_schema \$S &
  while [ "\$(jobs -rp | wc -l)" -ge ${COND_JOBS} ]; do wait -n; done
done
wait
fail=0; for S in ${todo}; do [ -f "${BUILD}/cool/\$S.verified" ] || fail=1; done
exit \$fail
EOF
  in_image "${BUILD}/cool.sh"; local rc=$?
  for s in ${todo}; do [ -f "${BUILD}/cool/${s}.verified" ] && stage_done "cool_${s}" "${PREFIX}/atlas/cool/COOLOFL_${s}.db"; done
  return $rc
}

# ---------------------------------------------------------------- stage: ATLAS POOL payload files + catalog
stage_pool() {
  local list="${PREFIX}/atlas/poolfiles.txt" s refs=()
  for s in ${SCHEMAS}; do
    stage_ok "cool_${s}" "${PREFIX}/atlas/cool/COOLOFL_${s}.db" || { echo "[conditions] pool: COOL schema ${s} is not verified yet, cannot list the files"; return 1; }
    refs+=("${INV}/pool_refs_${s}.txt")
  done
  if stage_ok pool "${list}" "${refs[@]}"; then echo "[conditions] pool: verified product exists, skipped"; return 0; fi
  # two sources of file names: the references in the copied folders, and the files the job configuration names itself
  # (POOL_DIRECT). The files a traced run opened (POOL_SEEN) must all be among them: that is the completeness test.
  cp "${HERE}/pool_stage.py" "${POOL_DIRECT}" "${POOL_SEEN}" "${BUILD}/" || return 1
  rm -f "${list}" "${PREFIX}/.stage/pool.ok"
  cat > "${BUILD}/pool.sh" <<EOF
set -o pipefail
python3 "${BUILD}/pool_stage.py" --refs ${refs[@]} --direct "${BUILD}/$(basename "${POOL_DIRECT}")" --must-have "${BUILD}/$(basename "${POOL_SEEN}")" \
        --dest "${PREFIX}/atlas/atlas-condb.cern.ch" --list "${list}" --max-bytes $(( COND_MAX_GB * 1024 * 1024 * 1024 )) 2>&1 | tee "${LOGS}/pool.log"
EOF
  in_image "${BUILD}/pool.sh" && [ -s "${list}" ] && stage_done pool "${list}" "${refs[@]}"
}

# ---------------------------------------------------------------- stage: CMS global tag
stage_cms() {
  local prod="${PREFIX}/cms/gt.db"
  if stage_ok cms "${prod}"; then echo "[conditions] cms: verified product exists, skipped"; return 0; fi
  mkdir -p "${PREFIX}/cms" "${INV}"; cp "${HERE}/cms_gt_check.py" "${BUILD}/"
  cat > "${BUILD}/cms.sh" <<EOF
set -o pipefail
source /cvmfs/cms.cern.ch/cmsset_default.sh
export SCRAM_ARCH=${SCRAM_ARCH}
cd /cvmfs/cms.cern.ch/${SCRAM_ARCH}/cms/cmssw/${CMSSW_RELEASE}/src && eval \$(scram runtime -sh)
unset FRONTIER_SERVER      # a node may export the ATLAS one; the CMS client would obey it
cd "${BUILD}"
is=\$(python3 -c 'from Configuration.AlCa.autoCond import autoCond; print(autoCond["${CMS_GT_AUTOKEY}"])')
[ "\$is" = "${CMS_GT}" ] || { echo "[conditions] cms: auto:${CMS_GT_AUTOKEY} is '\$is' in ${CMSSW_RELEASE}, not ${CMS_GT}: naming ${CMS_GT} would change the conditions. Stop."; exit 1; }
echo "[conditions] cms: auto:${CMS_GT_AUTOKEY} = \$is in ${CMSSW_RELEASE} (Configuration/AlCa/python/autoCond.py)"
rm -f gt.tmp.db "${prod}"; t0=\$SECONDS
for what in ${CMS_GT} ${CMS_EXTRA_TAGS}; do
  conddb --yes copy \$what --destdb gt.tmp.db 2>&1 | sed 's/\x1b\[[0-9;]*m//g' > "${LOGS}/conddb_copy_\$what.log" || { echo "[conditions] cms: conddb copy \$what failed"; tail -5 "${LOGS}/conddb_copy_\$what.log"; exit 1; }
done
conddb --db pro list ${CMS_GT} 2>&1 | sed 's/\x1b\[[0-9;]*m//g' > "${INV}/cms_gt_source_list.txt" || { echo "[conditions] cms: conddb list at the source failed"; exit 1; }
python3 "${BUILD}/cms_gt_check.py" gt.tmp.db ${CMS_GT} $(for t in ${CMS_EXTRA_TAGS}; do printf -- '--extra-tag %s ' "$t"; done) \
        --source-list "${INV}/cms_gt_source_list.txt" --summary "${INV}/cms_gt.txt" | tee "${LOGS}/cms_check.log" || exit 1
mv gt.tmp.db "${prod}"; echo "[conditions] cms: verified, \$(stat -c %s "${prod}") bytes, \$((SECONDS-t0)) s"
EOF
  in_image "${BUILD}/cms.sh" && stage_done cms "${prod}"
}

# ---------------------------------------------------------------- summary, checksums, check
summary() {
  local rc=0 s line n nok bytes
  { printf '%-30s %-9s %-9s %12s %6s  %s\n' item expected verified bytes files status
    # geometry
    if stage_ok geom "${PREFIX}/atlas/geomDB/geomDB_sqlite"; then
      printf '%-30s %-9s %-9s %12s %6s  %s\n' "ATLAS geometry tables" "$(awk '$1=="tables"{print $2}' "${INV}/geom.txt")" "$(awk '$1=="tables_identical_to_source"{print $2}' "${INV}/geom.txt")" "$(stat -c %s "${PREFIX}/atlas/geomDB/geomDB_sqlite")" 1 "OK (${ATLAS_GEOMETRY})"
    else printf '%-30s %-9s %-9s %12s %6s  %s\n' "ATLAS geometry tables" - - - - "NOT VERIFIED"; rc=1; fi
    # COOL
    local te=0 tv=0 tb=0 tf=0
    for s in ${SCHEMAS}; do
      n=$(grep -v '^#' "${COOL_FOLDERS}" | awk -v s="$s" 'NF==4 && $1==s' | wc -l); te=$((te+n))
      if stage_ok "cool_${s}" "${PREFIX}/atlas/cool/COOLOFL_${s}.db"; then
        nok=$(python3 "${HERE}/cool_inventory.py" --folders "${COOL_FOLDERS}" --schemas "$s" --compare "${INV}/cool_source_${s}.txt" "${INV}/cool_sqlite_${s}.txt" | sed -n 's/.*verified \([0-9]*\),.*/\1/p')
        bytes=$(stat -c %s "${PREFIX}/atlas/cool/COOLOFL_${s}.db"); tv=$((tv+nok)); tb=$((tb+bytes)); tf=$((tf+1))
        printf '%-30s %-9s %-9s %12s %6s  %s\n' "ATLAS COOL ${s} folders" "$n" "$nok" "$bytes" 1 "$([ "$n" = "$nok" ] && echo OK || echo FAILED)"; [ "$n" = "$nok" ] || rc=1
      else printf '%-30s %-9s %-9s %12s %6s  %s\n' "ATLAS COOL ${s} folders" "$n" - - - "NOT VERIFIED"; rc=1; fi
    done
    printf '%-30s %-9s %-9s %12s %6s  %s\n' "ATLAS COOL all folders" "$te" "$tv" "$tb" "$tf" "$([ "$te" = "$tv" ] && echo "OK (${ATLAS_CONDITIONS})" || echo FAILED)"
    # POOL
    if [ -f "${PREFIX}/atlas/poolfiles.txt" ] && stage_ok pool "${PREFIX}/atlas/poolfiles.txt" $(for s in ${SCHEMAS}; do printf '%s ' "${INV}/pool_refs_${s}.txt"; done); then
      n=$( { cat "${INV}"/pool_refs_*.txt | awk '{print $2}'; grep -v '^#' "${POOL_DIRECT}" | awk 'NF{print $1}'; } | tr a-f A-F | sort -u | wc -l); nok=$(wc -l < "${PREFIX}/atlas/poolfiles.txt")
      bytes=$(awk '{b+=$2} END {print b+0}' "${PREFIX}/atlas/poolfiles.txt")
      printf '%-30s %-9s %-9s %12s %6s  %s\n' "ATLAS POOL files (GUIDs)" "$n" "$nok" "$bytes" "$nok" "$([ "$n" = "$nok" ] && echo OK || echo FAILED)"; [ "$n" = "$nok" ] || rc=1
      printf '%-30s %-9s %-9s %12s %6s  %s\n' "ATLAS POOL catalog" 1 1 "$(stat -c %s "${PREFIX}/atlas/atlas-condb.cern.ch/repo/conditions/poolcond/PoolFileCatalog.xml")" 1 OK
    else printf '%-30s %-9s %-9s %12s %6s  %s\n' "ATLAS POOL files (GUIDs)" - - - - "NOT VERIFIED"; rc=1; fi
    # CMS
    if stage_ok cms "${PREFIX}/cms/gt.db"; then
      printf '%-30s %-9s %-9s %12s %6s  %s\n' "CMS global tag tags" "$(( $(awk '$1=="tags"{print $2}' "${INV}/cms_gt.txt") + $(awk '$1=="extra_tags"{print $2}' "${INV}/cms_gt.txt") ))" \
             "$(( $(awk '$1=="tags"{print $2}' "${INV}/cms_gt.txt") + $(awk '$1=="extra_tags"{print $2}' "${INV}/cms_gt.txt") ))" "$(stat -c %s "${PREFIX}/cms/gt.db")" 1 "OK (${CMS_GT}; $(awk '$1=="payloads"{print $2}' "${INV}/cms_gt.txt") payloads)"
    else printf '%-30s %-9s %-9s %12s %6s  %s\n' "CMS global tag tags" - - - - "NOT VERIFIED"; rc=1; fi
  } > "${PREFIX}/SUMMARY.txt.tmp"
  if [ $rc = 0 ]; then
    ( cd "${PREFIX}" && find atlas cms inventory -type f ! -name dblookup.xml ! -name setup.sh | LC_ALL=C sort | xargs sha256sum > SHA256SUMS.tmp && mv SHA256SUMS.tmp SHA256SUMS )
    bytes=$(cd "${PREFIX}" && find atlas cms -type f -printf '%s\n' | awk '{b+=$1} END {print b}')
    printf '%-30s %-9s %-9s %12s %6s  %s\n' "whole set" - - "$bytes" "$(cd "${PREFIX}" && find atlas cms -type f | wc -l)" "$([ "$bytes" -le $(( COND_MAX_GB * 1024 * 1024 * 1024 )) ] && echo OK || echo "FAILED: over ${COND_MAX_GB} GB")" >> "${PREFIX}/SUMMARY.txt.tmp"
    [ "$bytes" -le $(( COND_MAX_GB * 1024 * 1024 * 1024 )) ] || rc=1
  else rm -f "${PREFIX}/SHA256SUMS"    # checksums stand for a verified set only: `check` then says the build did not finish
  fi
  mv "${PREFIX}/SUMMARY.txt.tmp" "${PREFIX}/SUMMARY.txt"
  echo; echo "[conditions] summary of ${PREFIX} ($(date '+%Y-%m-%d %H:%M %Z'), $(hostname), commit $(git -C "${REPO}" rev-parse --short HEAD 2>/dev/null || echo unknown))"; cat "${PREFIX}/SUMMARY.txt"
  return $rc
}

check() {   # no network, no release: is the set at ${PREFIX} complete and unchanged, and do the path files name this prefix?
  local rc=0 f wfor n=0
  [ -f "${PREFIX}/SHA256SUMS" ] || { echo "[conditions] check: no ${PREFIX}/SHA256SUMS (the build did not finish)"; return 1; }
  ( cd "${PREFIX}" && sha256sum --quiet -c SHA256SUMS ) || { echo "[conditions] check: checksum FAILED"; rc=1; }
  for f in atlas/dblookup.xml atlas/setup.sh; do [ -s "${PREFIX}/${f}" ] || { echo "[conditions] check: missing ${f}"; rc=1; }; done
  # the path-dependent files name the prefix they were written for (the image's), which need not be where the set is now
  wfor=$(sed -n 's|^export CORAL_DBLOOKUP_PATH="\(.*\)/atlas".*|\1|p' "${PREFIX}/atlas/setup.sh" 2>/dev/null)
  [ -n "${wfor}" ] || { echo "[conditions] check: setup.sh does not set CORAL_DBLOOKUP_PATH"; rc=1; }
  for f in $(sed -n 's/.*sqlite_file:\([^"]*\)".*/\1/p' "${PREFIX}/atlas/dblookup.xml" 2>/dev/null); do
    n=$((n+1))
    case "${f}" in "${wfor}"/*) [ -s "${PREFIX}${f#"${wfor}"}" ] || { echo "[conditions] check: dblookup.xml names ${f}, but ${PREFIX}${f#"${wfor}"} does not exist"; rc=1; };;
                   *) echo "[conditions] check: dblookup.xml names ${f}, which is not below ${wfor}"; rc=1;; esac
  done
  [ "$n" = "$(( $(echo ${SCHEMAS} | wc -w) + 1 ))" ] || { echo "[conditions] check: dblookup.xml names $n files, expected $(( $(echo ${SCHEMAS} | wc -w) + 1 ))"; rc=1; }
  grep -q 'frontier\|oracle' "${PREFIX}/atlas/dblookup.xml" 2>/dev/null && { echo "[conditions] check: dblookup.xml names a network replica"; rc=1; }
  python3 "${HERE}/pool_stage.py" --check-only --dest "${PREFIX}/atlas/atlas-condb.cern.ch" --list "${PREFIX}/atlas/poolfiles.txt" || rc=1
  echo "[conditions] check of ${PREFIX}: $([ $rc = 0 ] && echo OK || echo FAILED) ($(wc -l < "${PREFIX}/SHA256SUMS") files with checksum; dblookup.xml and setup.sh are written for prefix ${wfor:-?})"
  return $rc
}

# ---------------------------------------------------------------- main
case "${CMD}" in
  paths) [ -d "${PREFIX}/atlas" ] || { echo "conditions.sh: no set at ${PREFIX}"; exit 2; }; write_paths;;
  check) check;;
  build)
    case "${PREFIX}" in /eos/*|/afs/*|/cvmfs/*) [ "${COND_ALLOW_NETFS:-0}" = 1 ] || { echo "conditions.sh: build on node-local disk (e.g. /tmp/...), then copy the set; SQLite on a network filesystem is slow and locks badly (COND_ALLOW_NETFS=1 to insist)"; exit 2; };; esac
    mkdir -p "${LOGS}" "${INV}" || exit 2
    echo "[conditions] build in ${PREFIX} for final prefix ${FINAL}; stages: ${COND_STAGES}; $(date '+%Y-%m-%d %H:%M %Z') on $(hostname)"
    failed=""
    for st in ${COND_STAGES}; do
      t0=$SECONDS
      case "${st}" in geom) stage_geom;; cool) stage_cool;; pool) stage_pool;; cms) stage_cms;; *) echo "conditions.sh: unknown stage ${st}"; exit 2;; esac \
        || { failed="${failed} ${st}"; echo "[conditions] stage ${st}: FAILED after $((SECONDS-t0)) s (logs in ${LOGS})"; }
    done
    write_paths
    summary; rc=$?
    [ -z "${failed}" ] || { echo "[conditions] FAILED stages:${failed}"; rc=1; }
    [ $rc = 0 ] && echo "[conditions] all verified. Use: ATLAS_SETUP_EXTRA=${FINAL}/atlas/setup.sh CMS_CONDITIONS=${CMS_GT},sqlite_file:${FINAL}/cms/gt.db CMS_LOCAL_CONDITIONS=1"
    exit $rc;;
  *) usage;;
esac
