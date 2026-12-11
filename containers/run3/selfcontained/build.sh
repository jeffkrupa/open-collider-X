#!/bin/bash
# build.sh (stages S4 and S8): build the self-contained Run 3 image on this node from the lists of mklist.py.
#
#   containers/run3/selfcontained/build.sh --dry-run -l LISTDIR -c CONDDIR [-C COMMIT] [-w WORKDIR] [-o OUT.tar.zst] [stage...]
#   containers/run3/selfcontained/build.sh -n lxplus988 -l LISTDIR -c CONDDIR [-C COMMIT] [-w WORKDIR] [-o OUT.tar.zst] [stage...]
#
#   -n NODE     the node this runs on (`hostname -s` must equal it; required unless --dry-run): the build holds ~36 GB in the
#               podman store of that node (design 5: lxplus988 /tmp has 50 GB, check it), so name it and run it in tmux
#   -l LISTDIR  OUTDIR of mklist.py (<layer>.list, layers.txt, dirs_whole.txt, dirs_siblings.txt, excludes.txt, arch.txt)
#   -c CONDDIR  a verified set of conditions.sh (it has SHA256SUMS), written for prefix /opt/multidet/conditions. Its atlas/, cms/,
#               inventory/, SUMMARY.txt and SHA256SUMS go to /opt/multidet/conditions in the image, except the staged ATLAS POOL
#               payload files and their catalog, atlas/atlas-condb.cern.ch/: they go to /cvmfs/atlas-condb.cern.ch/, where the
#               job reads them, and REPLACE whatever the lists copied there (the offline test runs had the staged tree bound
#               over that path). The checksums of the set are verified in the image.
#   -C COMMIT   repository commit to put in the image (default HEAD); its config/versions.env gives ATLAS_CONTAINER, its
#               gen/build.sh, cms/build.sh and containers/run3/entrypoint.sh are the ones run and installed (they must carry
#               the native path: MULTIDET_NATIVE, GEN_BIN, CMS_WORK_AREA)
#   -w WORKDIR  default /tmp/$USER/ocx-build (repository checkout, scripts, logs; the image store is podman's own)
#   -o OUT      the `save` stage writes `podman save | zstd -T8` there (write to EOS only while the Kerberos ticket is valid)
#   --print-layer-script   print the script that copies one layer (the only part that reads the lists' paths) and exit
#   --print-final-script   print the script of the final stage (conditions, repository, entry point) and exit
#   --dry-run   print every command, the scripts run in the containers and the list sizes; read nothing under /cvmfs (one stat of
#               the rootfs path), create no image, no file
#   stages      base prebuilt layers final save   (default: all but save, plus save when -o is given). Each stage is skipped
#               when its product exists (podman image / the output file), so a failed run is restarted by running it again.
#               Exit codes: 2 arguments or inputs, 3 not enough space, 4 rootfs or a repository not there, 5 an archive or
#               stage image that is not of this build.
#
# Images: multidet-base:alma9-<date>-<key>-<arch> (the pinned ATLAS AlmaLinux 9 rootfs), multidet-stage:{prebuilt,<layer>,
# final}-<key>-<arch>, and the name of the result, multidet-run3:<commit, 7>-sc-<arch>. <arch> is amd64 or arm64 as in
# containers/run3/build.sh. <key> is a short hash of what the stage was made from (lists, conditions set, commit, the scripts
# below: see "keys"), so a stage made from other inputs is never taken for the present one.
# Which commands are podman only: `podman import`, `podman commit --format docker --change`, `podman save --format docker-archive`
# and the `podman run` of the build stages are used INSIDE this build only (lxplus has only the podman shim, `docker` there is
# podman). Nothing a user of the image types is podman only: `docker run --rm --network none -v <out>:/out -v <scratch>:/scratch
# multidet-run3:<tag> <process> <seed> <n> <final dir> ...` and `zstd -dc OUT | docker load`.
# SELinux: where it is enforcing (`getenforce`; lxplus is such a host), a directory bound from /tmp or from a home directory can be
# neither read nor written in the container unless the run has `--security-opt label=disable` (podman and docker both have the
# option). Every `podman run` of this build has it, and a run of the image on such a host needs it too, next to its -v options
# (`podman run --rm --network none --security-opt label=disable -v <out>:/out -v <scratch>:/scratch multidet-run3:<tag> ...`).
# On a host without SELinux it is not needed and changes nothing. Do not use `:z` on a bind instead: it relabels the host's
# directory, which must never happen to /cvmfs.
# /cvmfs is bound `:ro,rslave`. autofs unmounts a repository that is idle for a minute; without rslave a repository that is not
# mounted at the moment the container starts answers "Operation not permitted" in it and is never mounted. Before the first
# stage the build checks on the host that every repository the lists name mounts, and before the first layer that each is
# visible in a container (exit 4 if not), so that a missing repository does not stop a layer at its end.
#
# Reads from CVMFS only what the confirmed lists name: explicit paths (tar -T), the directories of dirs_whole.txt recursively,
# and the direct children of the directories of dirs_siblings.txt. That happens in the `layers` stage and in `prebuilt` (the
# compilers and releases are read from the host's /cvmfs). Do not run it before the user has confirmed the copy scope.
#
# Tests only (tests/test_selfcontained.py, toy builds): BUILD_TEST_ROOTFS=<dir> stands for the pinned rootfs and
# BUILD_TEST_CVMFS=<dir> for the host's /cvmfs. The images are then named ocxtest-* instead of multidet-*, so that a toy
# can never be taken for the real image; nothing else changes.
set -euo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
DRY=0; NODE=""; W="/tmp/${USER:-$(id -un)}/ocx-build"; LISTS=""; COND=""; COMMIT=HEAD; OUT=""; STAGES=(); PRINT_LAYER=0
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY=1; shift;;
    -n) NODE="$2"; shift 2;; -w) W="$2"; shift 2;; -l) LISTS="$2"; shift 2;; -c) COND="$2"; shift 2;;
    -C) COMMIT="$2"; shift 2;; -o) OUT="$2"; shift 2;;
    -h|--help) sed -n '2,/^set -euo/p' "$0" | sed '$d' | sed 's/^# \{0,1\}//'; exit 0;;
    --print-layer-script) PRINT_LAYER=layer; shift;;
    --print-final-script) PRINT_LAYER=final; shift;;
    base|prebuilt|layers|final|save) STAGES+=("$1"); shift;;
    *) echo "build.sh: unknown argument $1 (see --help)" >&2; exit 2;;
  esac
done
if [ "${PRINT_LAYER}" != 0 ]; then sed -n "/^${PRINT_LAYER}_script() { cat <<'EOS'\$/,/^EOS\$/p" "$0" | sed '1d;$d'; exit 0; fi   # the literal text below
[ -n "${LISTS}" ] && [ -n "${COND}" ] || { echo "build.sh: -l LISTDIR and -c CONDDIR are required (see --help)" >&2; exit 2; }
[ ${#STAGES[@]} -gt 0 ] || { STAGES=(base prebuilt layers final); [ -z "${OUT}" ] || STAGES+=(save); }
has_stage() { local s; for s in "${STAGES[@]}"; do [ "$s" = "$1" ] && return 0; done; return 1; }
[ -s "${LISTS}/layers.txt" ] || { echo "build.sh: ${LISTS}/layers.txt missing: run mklist.py first" >&2; exit 2; }
LAYERS=(); while IFS= read -r l; do [ -n "$l" ] && LAYERS+=("$l"); done < "${LISTS}/layers.txt"
LARCH="$(tr -d '\n' < "${LISTS}/arch.txt")"
[ "${LARCH}" = "$(uname -m)" ] || { echo "build.sh: lists are for ${LARCH}, this node is $(uname -m): build each architecture on its own node" >&2; exit 2; }
case "${LARCH}" in x86_64) ARCH=amd64;; aarch64) ARCH=arm64;; *) echo "build.sh: architecture ${LARCH}" >&2; exit 2;; esac
if [ "${DRY}" = 0 ]; then
  [ -n "${NODE}" ] || { echo "build.sh: name the node with -n (it must be this one: $(hostname -s))" >&2; exit 2; }
  [ "$(hostname -s)" = "${NODE}" ] || { echo "build.sh: this is $(hostname -s), not ${NODE}" >&2; exit 2; }
elif [ -n "${NODE}" ] && [ "$(hostname -s)" != "${NODE}" ]; then echo "# (dry run: this is $(hostname -s), not ${NODE}; a real run would stop)"; fi
COMMIT="$(git -C "${REPO}" rev-parse --verify "${COMMIT}^{commit}")"; C7="${COMMIT:0:7}"
VERS="$(git -C "${REPO}" show "${COMMIT}:config/versions.env")"
ROOTFS="$(env -u ATLAS_CONTAINER bash -c "${VERS}"$'\n''echo "${ATLAS_CONTAINER}"')"
ALMA_DATE="$(sed -n 's/.*almalinux9-\([0-9]\{8\}\).*/\1/p' <<< "${ROOTFS}" | head -1)"
NAME=multidet; CVMFS=/cvmfs
if [ -n "${BUILD_TEST_ROOTFS:-}${BUILD_TEST_CVMFS:-}" ]; then NAME=ocxtest; ROOTFS="${BUILD_TEST_ROOTFS:-${ROOTFS}}"; CVMFS="${BUILD_TEST_CVMFS:-/cvmfs}"; fi   # tests only, see the header
FINAL_TAG="${NAME}-run3:${C7}-sc-${ARCH}"   # the names of the stage images carry keys: see "keys" below
for f in dirs_whole.txt dirs_siblings.txt excludes.txt; do
  [ -f "${LISTS}/$f" ] || { echo "build.sh: ${LISTS}/$f missing: not a complete OUTDIR of mklist.py" >&2; exit 2; }
done
GEN_BIN=/opt/multidet/gen/gen_hepmc; CMS_WORK_AREA=/opt/multidet/cmswork
PODMAN="${PODMAN:-podman}"
RUNOPTS="--network none --security-opt label=disable"   # every container of the build: no network; binds readable under SELinux (see the header)

say() { echo "# $*"; }
doit() {   # print the command; run it unless --dry-run (bash -o pipefail -c, so a pipeline fails with its first failing part)
  echo "+ $1"; [ "${DRY}" = 1 ] || bash -o pipefail -c "$1"
}
have_image() { "${PODMAN}" image exists "$1" 2>/dev/null; }
tag_exists() { if [ "${DRY}" = 1 ] && ! command -v "${PODMAN}" >/dev/null 2>&1; then return 1; fi; have_image "$1"; }

# ---- sizes of the lists and the free-space check ----------------------------------------------------------------------
say "commit ${COMMIT} (${C7}); arch ${LARCH}/${ARCH}; rootfs ${ROOTFS}"
[ "${NAME}" = multidet ] || say "TEST BUILD (BUILD_TEST_ROOTFS / BUILD_TEST_CVMFS are set): rootfs ${ROOTFS}, ${CVMFS} stands for /cvmfs, images ${NAME}-*"
say "lists in ${LISTS} (mklist.py summary follows)"; sed 's/^/#   /' "${LISTS}/summary.txt" 2>/dev/null || true
for l in "${LAYERS[@]}"; do
  nl=0; [ -f "${LISTS}/${l}.list" ] && nl=$(wc -l < "${LISTS}/${l}.list")
  nw=$(awk -F'\t' -v l="$l" '!/^#/ && $1==l' "${LISTS}/dirs_whole.txt" | wc -l); ns=$(awk -F'\t' -v l="$l" '!/^#/ && $1==l' "${LISTS}/dirs_siblings.txt" | wc -l)
  say "layer ${l}: ${nl} list entries, ${nw} whole directories, ${ns} sibling directories"
done
LISTED=$(sed -n 's/^TOTAL_BYTES //p' "${LISTS}/summary.txt" | tail -1); LISTED="${LISTED:-0}"
COND_B=$(du -sb "${COND}" 2>/dev/null | cut -f1 || true); COND_B="${COND_B:-0}"
NEED=$(( LISTED + COND_B + 3000000000 + 6000000000 + 3000000000 ))     # lists + conditions + rootfs 3 + unknown-size dirs 3 + commit/prebuilt slack 6 (GB)
free_of() { df -B1 --output=avail "$1" 2>/dev/null | tail -1 | tr -d ' '; }
GRAPH="$("${PODMAN}" info --format '{{.Store.GraphRoot}}' 2>/dev/null || echo "${W}")"
say "space: need about $((NEED / 1000000000)) GB in the podman store ${GRAPH} (lists ${LISTED} B + conditions ${COND_B} B + 12 GB slack)"
FREE="$(free_of "${GRAPH}")"; FREE="${FREE:-0}"
if [ "${FREE}" -lt "${NEED}" ]; then
  say "NOT ENOUGH SPACE: $((FREE / 1000000000)) GB free in ${GRAPH}, $((NEED / 1000000000)) GB needed. Use another node (check its /tmp first) or free space."
  [ "${DRY}" = 1 ] && say "(dry run: a real run would stop here)" || exit 3
else say "free in ${GRAPH}: $((FREE / 1000000000)) GB: enough"; fi

# ---- the repositories the lists name must mount (exit 4), before anything is imported or copied --------------------------
REPOS=(); while IFS= read -r r; do REPOS+=("$r"); done < <(
  { for l in "${LAYERS[@]}"; do [ ! -f "${LISTS}/${l}.list" ] || cat "${LISTS}/${l}.list"; done
    awk -F'\t' '!/^#/ {print $2}' "${LISTS}/dirs_whole.txt" "${LISTS}/dirs_siblings.txt" 2>/dev/null || true; } | awk -F/ '$2 == "cvmfs" && $3 != "" {print $3}' | sort -u)
say "repositories named in the lists: ${REPOS[*]:-none}"
if has_stage prebuilt || has_stage layers; then
  if [ "${DRY}" = 1 ]; then say "(dry run: a real run checks here that each of them mounts under ${CVMFS}, and stops with exit code 4 if one does not)"
  else for r in ${REPOS[@]+"${REPOS[@]}"}; do
    ls -d "${CVMFS}/${r}/." >/dev/null 2>&1 || { say "repository ${r} does not mount: ${CVMFS}/${r} is not there (cvmfs_config probe ${r}). Nothing was imported or copied."; exit 4; }
  done; say "each of them is mounted under ${CVMFS}"; fi
fi

# ---- the scripts that run in the containers ---------------------------------------------------------------------------
layer_script() { cat <<'EOS'
#!/bin/bash
# runs in the container: copy one layer from the host's /cvmfs (bound at /cvmfs-src, read-only) to /cvmfs
# (LAYER_LISTS, LAYER_SRC, LAYER_DST, LAYER_TMP replace /lists, /cvmfs-src, /cvmfs, /tmp: for the test of this script)
set -euo pipefail
L="$1"; LISTS="${LAYER_LISTS:-/lists}"; SRC="${LAYER_SRC:-/cvmfs-src}"; DST="${LAYER_DST:-/cvmfs}"; TMP="${LAYER_TMP:-/tmp}"
mkdir -p "$DST"
# every repository this layer reads must be visible before anything is copied: one that is not (autofs did not mount it, or the
# bind has no rslave) would fail the pass only at its end, after everything else of the layer was copied
{ [ ! -s "$LISTS/${L}.list" ] || cat "$LISTS/${L}.list"; awk -F'\t' -v l="$L" '!/^#/ && $1==l {print $2}' "$LISTS/dirs_whole.txt" "$LISTS/dirs_siblings.txt"; } \
  | awk -F/ '$2 == "cvmfs" && $3 != "" {print $3}' | sort -u > "$TMP/repos.txt"
while IFS= read -r r; do
  ls -d "$SRC/$r/." >/dev/null 2>&1 || { echo "layer ${L}: repository $r is not visible under $SRC (not mounted?): nothing copied"; exit 4; }
done < "$TMP/repos.txt"
# excludes.txt: one file or directory per line (`#` lines are comments). Each is a whole path component: the pattern is
# anchored and stands for the path itself and everything below it, so .../cuda does not take .../cuda-compatible-runtime.
EX=(); if grep -q '^/cvmfs/' "$LISTS/excludes.txt" 2>/dev/null; then
  grep '^/cvmfs/' "$LISTS/excludes.txt" | sed 's|^/cvmfs/||; s|/*$||' | awk '{print; print $0 "/*"}' > "$TMP/excl.txt"
  EX=(--anchored --exclude-from="$TMP/excl.txt")
fi
put() { tar -C "$SRC" "${EX[@]}" "$@" -cf - -T - | tar -C "$DST" -xpf - --no-same-owner; }   # names on stdin
# 1. the explicit list: files, symlinks (as links) and directories (without content)
if [ -s "$LISTS/${L}.list" ]; then sed 's|^/cvmfs/||' "$LISTS/${L}.list" | put --no-recursion; fi
# 2. directories taken whole (recursive)
awk -F'\t' -v l="$L" '!/^#/ && $1==l {print $2}' "$LISTS/dirs_whole.txt" | sed 's|^/cvmfs/||' > "$TMP/whole.txt"
if [ -s "$TMP/whole.txt" ]; then put < "$TMP/whole.txt"; fi
# 3. directories of which the direct children are wanted: the directory and its non-directory entries
awk -F'\t' -v l="$L" '!/^#/ && $1==l {print $2}' "$LISTS/dirs_siblings.txt" | sed 's|^/cvmfs/||' > "$TMP/sib.txt"
if [ -s "$TMP/sib.txt" ]; then
  while IFS= read -r d; do echo "$d"; ( cd "$SRC" && find "$d" -maxdepth 1 ! -type d ); done < "$TMP/sib.txt" | put --no-recursion
fi
echo "layer ${L} done: $(du -sb "$DST" 2>/dev/null | cut -f1) bytes under $DST"
EOS
}
repos_script() { cat <<'EOS'
#!/bin/bash
# runs in a container before the first layer is copied: is every repository that the lists name visible through the bind?
rc=0
for r in "$@"; do
  if ls -d "/cvmfs-src/$r/." >/dev/null 2>&1; then echo "repository $r: visible in the container"; else echo "repository $r: NOT visible in the container under /cvmfs-src"; rc=4; fi
done
exit $rc
EOS
}
prebuilt_script() { cat <<'EOS'
#!/bin/bash
# runs in the container of the base image, the host's /cvmfs bound read-only at /cvmfs, the repository at /src
set -euo pipefail
mkdir -p /opt/multidet/gen /opt/multidet/cmswork
cd /src
bash gen/build.sh                                   # gen/build/gen_hepmc against the pinned LCG view (paths stay /cvmfs/...)
cp gen/build/gen_hepmc /opt/multidet/gen/gen_hepmc
MULTIDET_NATIVE=1 CMS_WORK_AREA=/opt/multidet/cmswork bash cms/build.sh   # scram project + HepMCTools, no apptainer
ls -l /opt/multidet/gen/gen_hepmc /opt/multidet/cmswork
EOS
}
final_script() { cat <<'EOS'
#!/bin/bash
# runs in the container: repository tarball, entry point, conditions (the same layout as containers/run3/Containerfile)
# (IMAGE_ROOT, FINAL_CTX, FINAL_COND replace /, /ctx, /cond: for the test of this script)
set -euo pipefail
R="${IMAGE_ROOT:-}"; CTX="${FINAL_CTX:-/ctx}"; COND="${FINAL_COND:-/cond}"
# /tmp and /var/tmp have mode 0755 in the pinned rootfs: a job that does not run as root could not write there
mkdir -p "$R/opt/multidet/bin" "$R/opt/multidet/conditions" "$R/scratch" "$R/cvmfs" "$R/tmp" "$R/var/tmp"
chmod 1777 "$R/scratch" "$R/tmp" "$R/var/tmp"
cp "$CTX/repo.tar.gz" "$CTX/IMAGE_INFO" "$R/opt/multidet/"; cp "$CTX/entrypoint.sh" "$R/opt/multidet/bin/multidet-run3"
chmod 0755 "$R/opt/multidet/bin/multidet-run3"; chmod 0644 "$R/opt/multidet/repo.tar.gz" "$R/opt/multidet/IMAGE_INFO"
rpm -qa --qf '%{NAME}-%{VERSION}-%{RELEASE}.%{ARCH}\n' | sort > "$R/opt/multidet/RPMS" || true
# The conditions set (conditions.sh): atlas/, cms/, inventory/, SUMMARY.txt, SHA256SUMS to /opt/multidet/conditions; not its
# work area (.build, .stage) nor anything else that lies beside them. The staged ATLAS POOL payload files and their catalog
# (<set>/atlas/atlas-condb.cern.ch) go to /cvmfs/atlas-condb.cern.ch, where the job reads them: the catalog names absolute
# paths, and asetup points ATLAS_POOLCOND_PATH there (the set's atlas/setup.sh says so). The offline test runs had the staged
# tree bound OVER /cvmfs/atlas-condb.cern.ch: what a software layer copied there from the repository is removed first, so
# that the image holds at that path the staged tree and nothing else, as tested. /opt/multidet/conditions/atlas/
# atlas-condb.cern.ch is a link to it: SHA256SUMS and atlas/poolfiles.txt of the set then check the files where they are.
P="$COND/atlas/atlas-condb.cern.ch"; C="$R/cvmfs/atlas-condb.cern.ch"
[ -s "$P/repo/conditions/poolcond/PoolFileCatalog.xml" ] || { echo "final: no staged POOL tree with its catalog at $P: is -c a set made by conditions.sh?"; exit 1; }
[ -s "$COND/SHA256SUMS" ] || { echo "final: no SHA256SUMS in the conditions set: conditions.sh writes it only when every stage is verified"; exit 1; }
grep -q '^export CORAL_DBLOOKUP_PATH="/opt/multidet/conditions/atlas"' "$COND/atlas/setup.sh" \
  || { echo "final: atlas/setup.sh of the conditions set is not written for prefix /opt/multidet/conditions (conditions.sh paths <set> /opt/multidet/conditions)"; exit 1; }
( cd "$COND" && tar --anchored --exclude=./atlas/atlas-condb.cern.ch -cf - ./atlas ./cms ./inventory ./SUMMARY.txt ./SHA256SUMS ) | tar -C "$R/opt/multidet/conditions" -xpf - --no-same-owner
rm -rf "$C"; mkdir -p "$C"; ( cd "$P" && tar -cf - . ) | tar -C "$C" -xpf - --no-same-owner
ln -sfn /cvmfs/atlas-condb.cern.ch "$R/opt/multidet/conditions/atlas/atlas-condb.cern.ch"
# every file of the set, as it now lies in the image, against the set's checksums: the POOL files where the job reads them
( cd "$R/opt/multidet/conditions" && grep -v '  atlas/atlas-condb\.cern\.ch/' SHA256SUMS | sha256sum --quiet -c - ) \
  && ( cd "$R/cvmfs" && sed -n 's|  atlas/atlas-condb\.cern\.ch/|  atlas-condb.cern.ch/|p' "$COND/SHA256SUMS" | sha256sum --quiet -c - ) \
  || { echo "final: the conditions set in the image does not match its SHA256SUMS"; exit 1; }
echo "final: conditions set verified in the image ($(wc -l < "$COND/SHA256SUMS") checksums); $(find "$C" -type f | wc -l) files of the staged POOL tree at /cvmfs/atlas-condb.cern.ch"
# A whole repository that the lists leave out (excludes.txt: /cvmfs/cms-ib.cern.ch, the nightly repositories, unpacked) exists
# in the image as an EMPTY directory: that is the state the test runs had (an empty directory bound over each; scram reads
# /cvmfs/cms-ib.cern.ch in every job). "No such directory" was never tested.
X="${EXCLUDES_FILE:-${CTX:-/ctx}/excludes.txt}"; if [ -s "$X" ]; then grep -E '^/cvmfs/[^/]+/?$' "$X" | sed 's|/*$||' | while read -r d; do mkdir -p "${IMAGE_ROOT:-}$d"; done; fi
true
EOS
}
SCR="${W}/scripts"
emit_script() {   # <name> <function>: dry run prints it, a real run writes it
  if [ "${DRY}" = 1 ]; then echo "# --- script ${SCR}/$1 (runs in the container) ---"; "$2" | sed 's/^/#   /'; else mkdir -p "${SCR}"; "$2" > "${SCR}/$1"; fi
}

# ---- keys: every stage image is named after what it was made from -------------------------------------------------------
# A stage is skipped when its image exists, so the name has to change whenever the content would. Each name carries a key: the
# first 10 hex digits of the sha256 of the stage's inputs. Each key includes the key of the stage below, so a change low in the
# stack renames everything above it.
#   base      the rootfs path and the tar options of the import
#   prebuilt  base + the prebuilt script + what gen/build.sh and cms/build.sh read from the commit: gen/, cms/build.sh,
#             cms/HepMCTools/, config/versions.env, scripts/common.sh (their git object names). Not the whole commit: the layers
#             lie on top of this stage, and a change of any other file would then copy all of them from CVMFS again.
#   <layer>   the stage below + this layer's list, its rows of dirs_whole.txt and dirs_siblings.txt, the paths of excludes.txt
#             and the layer script
#   final     the last layer + the commit + the conditions set (SHA256SUMS, atlas/dblookup.xml, atlas/setup.sh) + the final
#             script, the paths of excludes.txt and the configuration of the image
# The image a user runs keeps its name multidet-run3:<commit, 7>-sc-<arch>: the final stage gives that name to the image
# multidet-stage:final-<key>-<arch> each time it runs, so the name always points to the image made from the present lists,
# conditions and commit. /opt/multidet/IMAGE_INFO in the image has the key (buildkey=).
key() { sha256sum | cut -c1-10; }
excl_paths() { grep '^/cvmfs/' "${LISTS}/excludes.txt" || true; }
BASE_TAR="tar -C '${ROOTFS}' --owner=0 --group=0 --numeric-owner -cf - ."
KEY_BASE="$(echo "${BASE_TAR}" | key)"
BASE_TAG="${NAME}-base:alma9-${ALMA_DATE}-${KEY_BASE}-${ARCH}"
PRE_IN=(gen cms/build.sh cms/HepMCTools config/versions.env scripts/common.sh)
PRE_IDS="$(for p in "${PRE_IN[@]}"; do git -C "${REPO}" rev-parse --verify "${COMMIT}:${p}"; done)" || { echo "build.sh: commit ${C7} lacks one of: ${PRE_IN[*]}" >&2; exit 2; }
[ "$(wc -l <<< "${PRE_IDS}")" = "${#PRE_IN[@]}" ] || { echo "build.sh: commit ${C7} lacks one of: ${PRE_IN[*]}" >&2; exit 2; }
KEY_PRE="$( { echo "${KEY_BASE} ${GEN_BIN} ${CMS_WORK_AREA}"; echo "${PRE_IDS}"; prebuilt_script; } | key)"
PRE_TAG="${NAME}-stage:prebuilt-${KEY_PRE}-${ARCH}"
LAYER_TAGS=(); LAYER_CTRS=(); k="${KEY_PRE}"
for l in "${LAYERS[@]}"; do
  k="$( { echo "${k} ${l}"; [ ! -f "${LISTS}/${l}.list" ] || cat "${LISTS}/${l}.list"; echo --
          awk -F'\t' -v l="$l" '!/^#/ && $1==l' "${LISTS}/dirs_whole.txt"; echo --; awk -F'\t' -v l="$l" '!/^#/ && $1==l' "${LISTS}/dirs_siblings.txt"; echo --
          excl_paths; layer_script; } | key)"
  LAYER_TAGS+=("${NAME}-stage:${l}-${k}-${ARCH}"); LAYER_CTRS+=("${NAME}-build-${l}-${k}")
done
FINAL_CONFIG="--change 'ENV MULTIDET_NATIVE=1' --change 'ENV MULTIDET_SITE=offline' --change 'ENV GEN_BIN=${GEN_BIN}' --change 'ENV CMS_WORK_AREA=${CMS_WORK_AREA}' --change 'ENV PATH=/opt/multidet/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin' --change 'WORKDIR /scratch' --change 'ENTRYPOINT [\"/opt/multidet/bin/multidet-run3\"]'"
KEY_FINAL="$( { echo "${k} ${COMMIT}"; for f in SHA256SUMS atlas/dblookup.xml atlas/setup.sh; do echo "$f"; cat "${COND}/$f" 2>/dev/null || echo "(not there)"; done
                excl_paths; echo "${FINAL_CONFIG}"; final_script; } | key)"
FINAL_STAGE="${NAME}-stage:final-${KEY_FINAL}-${ARCH}"
say "keys: base ${KEY_BASE}, prebuilt ${KEY_PRE}, last layer ${k}, final ${KEY_FINAL} (the image ${FINAL_TAG} of this build is ${FINAL_STAGE})"
if command -v "${PODMAN}" >/dev/null 2>&1; then   # stage images of other lists, conditions or commits: never reused, but they take space
  OLD="$("${PODMAN}" images --format '{{.Repository}}:{{.Tag}}' 2>/dev/null | sed 's|^localhost/||' | grep -E "^${NAME}-(base|stage):" | grep -vxF -e "${BASE_TAG}" -e "${PRE_TAG}" -e "${FINAL_STAGE}" $(printf -- '-e %s ' ${LAYER_TAGS[@]+"${LAYER_TAGS[@]}"}) | tr '\n' ' ' || true)"
  [ -z "${OLD}" ] || say "stage images in the store that this build does not use (made from other lists, conditions or commit; remove them with podman rmi when they are not wanted): ${OLD}"
  OLD="$("${PODMAN}" ps -a --format '{{.Names}}' 2>/dev/null | grep -E "^${NAME}-build-" | grep -vxF -e "${NAME}-build-prebuilt-${KEY_PRE}" -e "${NAME}-build-final-${KEY_FINAL}" $(printf -- '-e %s ' ${LAYER_CTRS[@]+"${LAYER_CTRS[@]}"}) | tr '\n' ' ' || true)"
  [ -z "${OLD}" ] || say "containers of other builds in the store (each holds what its stage had copied; remove them with podman rm when they are not wanted): ${OLD}"
fi

# stage_container <container> <image to make> <options of the commit> <arguments of podman run after --name <container>>
# The container of a stage is named after the stage and its key. When a run stopped between the end of the script in the container
# and the end of the commit (disk full, a kill, a lost session), the container is still there, with exit code 0, and holds all
# the stage had copied: the next run commits it and does not read the layer from CVMFS again. A container that ended in any
# other way is removed and the stage starts from zero.
stage_container() {
  local c="$1" t="$2" opts="$3" args="$4" st=""
  [ "${DRY}" = 1 ] || st="$("${PODMAN}" inspect --type container --format '{{.State.Status}} {{.State.ExitCode}}' "$c" 2>/dev/null || true)"
  case "${st}" in
    "exited 0") say "container ${c} is there and its script ended with exit code 0 (an earlier run stopped at the commit): not run again, commit only";;
    running*) say "container ${c} is running (another build.sh on this node, or the rest of an interrupted one): wait for it, or remove it with podman rm -f ${c}; then run this again"; exit 5;;
    *) doit "${PODMAN} rm -f ${c} >/dev/null 2>&1 || true"
       doit "${PODMAN} run --name ${c} ${args}";;
  esac
  doit "${PODMAN} commit --format docker ${opts} ${c} ${t} && ${PODMAN} rm ${c}"
}

# ---- stages -----------------------------------------------------------------------------------------------------------
if has_stage base; then
  say "stage base: the pinned rootfs becomes ${BASE_TAG} (reads ${ROOTFS}: 1.97 GB, ~63,000 entries; needs the user's confirmation)"
  [ -d "${ROOTFS}" ] || { say "rootfs directory ${ROOTFS} not found"; [ "${DRY}" = 1 ] || exit 4; }
  if tag_exists "${BASE_TAG}"; then say "skip: ${BASE_TAG} exists"
  else
    # Owners: root (0:0) for every entry. CVMFS shows one uid of its own for all files (993:990 on lxplus988); rootless podman
    # hides that (one mapped user), a docker host would not: /tmp and the setuid programs would belong to uid 993 there.
    # The import goes to the name with -part: podman makes the image when its input ends, also when tar failed on the way (one
    # unreadable file). Only a complete import gets the name that a later run accepts.
    doit "${PODMAN} rmi ${BASE_TAG}-part >/dev/null 2>&1 || true"
    doit "${BASE_TAR} | ${PODMAN} import --message 'ATLAS AlmaLinux 9 rootfs ${ALMA_DATE}, imported by selfcontained/build.sh' - ${BASE_TAG}-part && ${PODMAN} tag ${BASE_TAG}-part ${BASE_TAG} && ${PODMAN} rmi ${BASE_TAG}-part || { ${PODMAN} rmi ${BASE_TAG}-part >/dev/null 2>&1; echo 'base: the import failed, no image ${BASE_TAG} was made'; exit 1; }"
  fi
fi

SRC="${W}/src"
prepare_src() {
  doit "mkdir -p '${W}' && rm -rf '${SRC}' && git -C '${REPO}' archive --format=tar --prefix=src/ ${COMMIT} | tar xf - -C '${W}'"
}
if has_stage prebuilt; then
  say "stage prebuilt: gen_hepmc (${GEN_BIN}) and the CMSSW work area with HepMCTools (${CMS_WORK_AREA}), built in a container of ${BASE_TAG} -> ${PRE_TAG}"
  if tag_exists "${PRE_TAG}"; then say "skip: ${PRE_TAG} exists"
  else
    prepare_src; emit_script prebuilt.sh prebuilt_script
    stage_container "${NAME}-build-prebuilt-${KEY_PRE}" "${PRE_TAG}" "--message 'prebuilt gen_hepmc and CMSSW work area'" \
      "${RUNOPTS} -v ${CVMFS}:/cvmfs:ro,rslave -v '${SRC}:/src' -v '${SCR}:/scripts:ro' -e MULTIDET_NATIVE=1 -e GEN_BIN=${GEN_BIN} -e CMS_WORK_AREA=${CMS_WORK_AREA} ${BASE_TAG} bash /scripts/prebuilt.sh"
  fi
fi

PREV="${PRE_TAG}"
if has_stage layers; then
  emit_script layer.sh layer_script; emit_script repos.sh repos_script
  REPOS_SEEN=0
  for i in "${!LAYERS[@]}"; do
    l="${LAYERS[$i]}"; t="${LAYER_TAGS[$i]}"
    say "stage layers: ${l} -> ${t}"
    if tag_exists "${t}"; then say "skip: ${t} exists"; PREV="${t}"; continue; fi
    if [ "${REPOS_SEEN}" = 0 ] && [ ${#REPOS[@]} -gt 0 ]; then   # once, before the first layer that is copied
      doit "${PODMAN} run --rm ${RUNOPTS} -v ${CVMFS}:/cvmfs-src:ro,rslave -v '${SCR}:/scripts:ro' ${PREV} bash /scripts/repos.sh ${REPOS[*]}"; REPOS_SEEN=1
    fi
    stage_container "${LAYER_CTRS[$i]}" "${t}" "--message 'software layer ${l}'" \
      "${RUNOPTS} -v ${CVMFS}:/cvmfs-src:ro,rslave -v '${LISTS}:/lists:ro' -v '${SCR}:/scripts:ro' ${PREV} bash /scripts/layer.sh ${l}"
    PREV="${t}"
  done
else
  [ ${#LAYERS[@]} -gt 0 ] && PREV="${LAYER_TAGS[${#LAYERS[@]}-1]}"
fi

if has_stage final; then
  say "stage final: conditions from ${COND} and the repository tarball of ${C7} -> ${FINAL_STAGE}, which gets the name ${FINAL_TAG}"
  { [ -s "${COND}/SHA256SUMS" ] && [ -s "${COND}/atlas/setup.sh" ]; } || { say "${COND} is not a verified conditions set (no SHA256SUMS or no atlas/setup.sh): make it with conditions.sh"; [ "${DRY}" = 1 ] || exit 2; }
  if tag_exists "${FINAL_STAGE}"; then say "skip: ${FINAL_STAGE} exists"
  else
    CTX="${W}/ctx"
    doit "rm -rf '${CTX}' && mkdir -p '${CTX}' && git -C '${REPO}' archive --format=tar --prefix=src/ ${COMMIT} | tar xf - -C '${CTX}'"
    doit "{ echo 'commit: ${COMMIT}'; echo \"date: \$(date -u +%FT%TZ)\"; echo 'source: git archive ${COMMIT} (containers/run3/selfcontained/build.sh)'; echo 'uncommitted:'; } > '${CTX}/src/PROVENANCE'"
    doit "( cd '${CTX}/src' && tar czf '${CTX}/repo.tar.gz' --owner=0 --group=0 . ) && cp '${CTX}/src/containers/run3/entrypoint.sh' '${CTX}/entrypoint.sh'"
    doit "printf 'tag=%s\ncommit=%s\nbuilt=%s\nbase=%s\nplatform=linux/%s\nrecipe=selfcontained/build.sh (layers: ${LAYERS[*]})\nbuildkey=%s\n' '${FINAL_TAG}' '${COMMIT}' \"\$(date -u +%FT%TZ)\" '${ROOTFS##*/}' ${ARCH} ${KEY_FINAL} > '${CTX}/IMAGE_INFO'"
    doit "cp '${LISTS}/excludes.txt' '${CTX}/excludes.txt'"
    emit_script final.sh final_script
    stage_container "${NAME}-build-final-${KEY_FINAL}" "${FINAL_STAGE}" "--message 'conditions, repository ${C7}' ${FINAL_CONFIG}" \
      "${RUNOPTS} -v '${CTX}:/ctx:ro' -v '${COND}:/cond:ro' -v '${SCR}:/scripts:ro' ${PREV} bash /scripts/final.sh"
  fi
  doit "${PODMAN} tag ${FINAL_STAGE} ${FINAL_TAG}"   # also after "skip": an image of this name from other lists or conditions loses the name
fi

if has_stage save; then
  [ -n "${OUT}" ] || { echo "build.sh: stage save needs -o OUT" >&2; exit 2; }
  say "stage save: ${FINAL_STAGE} (${FINAL_TAG}) -> ${OUT} (docker-archive, zstd; load with: zstd -dc ${OUT##*/} | docker load)"
  # ${OUT}.buildkey says which build the archive is of. An archive of another build (or of unknown origin) is neither taken for
  # this one nor overwritten.
  if [ -s "${OUT}" ]; then
    if [ "$(cat "${OUT}.buildkey" 2>/dev/null)" = "${KEY_FINAL}" ]; then say "skip: ${OUT} exists and is of this build (key ${KEY_FINAL})"
    else say "${OUT} exists and is NOT of this build (its key: $(cat "${OUT}.buildkey" 2>/dev/null || echo unknown), this build: ${KEY_FINAL}): move it away or name another file with -o"; [ "${DRY}" = 1 ] || exit 5; fi
  else
    tag_exists "${FINAL_STAGE}" || [ "${DRY}" = 1 ] || { say "no image ${FINAL_STAGE}: run the stage final first (lists, conditions or commit changed since the last build?)"; exit 5; }
    doit "${PODMAN} tag ${FINAL_STAGE} ${FINAL_TAG} && ${PODMAN} save --format docker-archive ${FINAL_TAG} | zstd -T8 > '${OUT}.part' && mv '${OUT}.part' '${OUT}' && echo ${KEY_FINAL} > '${OUT}.buildkey'"
  fi
fi
say "done (${STAGES[*]})$([ "${DRY}" = 1 ] && echo ', dry run: nothing was executed')"
