#!/bin/bash
# build.sh (stages S4 and S8): build the self-contained Run 3 image on this node from the lists of mklist.py.
#
#   containers/run3/selfcontained/build.sh --dry-run -l LISTDIR -c CONDDIR [-C COMMIT] [-w WORKDIR] [-o OUT.tar.zst] [stage...]
#   containers/run3/selfcontained/build.sh -n lxplus988 -l LISTDIR -c CONDDIR [-C COMMIT] [-w WORKDIR] [-o OUT.tar.zst] [stage...]
#
#   -n NODE     the node this runs on (`hostname -s` must equal it; required unless --dry-run): the build needs about 72 GB
#               free on the disk of that node that holds the podman store and podman's temporary directory (x86_64 lists with
#               real sizes, 36.0 GB of content: 72.1 GB by the dry run; about 66 GB for the aarch64 lists, 30.2 GB; the archive on the same disk adds
#               nothing to these). The script computes the number from the lists, prints it (lines "space:")
#               and stops with exit code 3 if it is not free; --dry-run prints it too. So name the node and run it in tmux.
#   -l LISTDIR  OUTDIR of mklist.py (<layer>.list, layers.txt, dirs_whole.txt, dirs_siblings.txt, excludes.txt, arch.txt,
#               summary.txt). LISTDIR, CONDDIR and WORKDIR must be on a disk of this node, not on EOS or AFS: they are bound into
#               the containers of the build (a real run stops with exit code 2 otherwise; nothing under them is measured there).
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
#   stages      base layers prebuilt final save   (default: all but save, plus save when -o is given), made in this order,
#               each on the image of the one before. Each stage is skipped
#               when its product exists (podman image / the output file), so a failed run is restarted by running it again.
#               Exit codes: 2 arguments or inputs, 3 not enough space, 4 rootfs or a repository not there, 5 an archive or
#               stage image that is not of this build.
#
# Images: multidet-base:alma9-<date>-<key>-<arch> (the pinned ATLAS AlmaLinux 9 rootfs), multidet-stage:{<layer>,prebuilt,
# final}-<key>-<arch>, and the name of the result, multidet-run3:<commit, 7>-sc-<arch>. <arch> is amd64 or arm64 as in
# containers/run3/build.sh. <key> is a short hash of what the stage was made from (lists, conditions set, commit, the scripts
# below: see "keys"), so a stage made from other inputs is never taken for the present one.
# Order: the layers (copied from CVMFS: 36.0 GB of the 38.5 GB of the x86_64 build) depend only on the base and the lists; prebuilt
# (gen_hepmc and the CMSSW work area, built from files of the repository) lies on top of them, so that a change of those files
# (scripts/common.sh is one) makes prebuilt and final again and copies nothing from CVMFS again. Neither depends on the
# other: prebuilt writes only /opt/multidet/gen and /opt/multidet/cmswork (and its own /src, a bind) and reads the host's
# /cvmfs, bound over the image's /cvmfs; a layer writes only /cvmfs, /opt/multidet/cvmfs_skipped/<layer>.txt and
# /tmp/{repos,excl,whole,sib}.txt and reads nothing else of /opt/multidet. So the image holds the same files in either order
# (toy builds, fix-flip-2 item 8).
# Which commands are podman only: `podman import`, `podman commit --format docker --change`, `podman save --format docker-archive`
# and the `podman run` of the build stages are used INSIDE this build only (lxplus has only the podman shim, `docker` there is
# podman). Nothing a user of the image types is podman only: `docker run --rm --network none -v <out>:/out -v <scratch>:/scratch
# multidet-run3:<tag> <process> <seed> <n> <final dir> ...` and `zstd -dc OUT | docker load`. The archive names the image
# docker.io/library/multidet-run3:<tag>: that is multidet-run3:<tag> on docker, and podman finds it by that short name too.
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
# and the direct children of the directories of dirs_siblings.txt. That happens in the `layers` stage; `prebuilt` reads the
# compilers and releases from the host's /cvmfs and copies nothing. Do not run it before the user has confirmed the copy scope.
# A path there that no ordinary user can read (no read bit for others, owner not the build user: editor swap files of mode 0600)
# is left out and named, with mode and owner, in the log and in /opt/multidet/cvmfs_skipped/<layer>.txt of the image (empty
# when none); any other error of tar stops the layer.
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
    base|layers|prebuilt|final|save) STAGES+=("$1"); shift;;
    *) echo "build.sh: unknown argument $1 (see --help)" >&2; exit 2;;
  esac
done
if [ "${PRINT_LAYER}" != 0 ]; then sed -n "/^${PRINT_LAYER}_script() { cat <<'EOS'\$/,/^EOS\$/p" "$0" | sed '1d;$d'; exit 0; fi   # the literal text below
[ -n "${LISTS}" ] && [ -n "${COND}" ] || { echo "build.sh: -l LISTDIR and -c CONDDIR are required (see --help)" >&2; exit 2; }
[ ${#STAGES[@]} -gt 0 ] || { STAGES=(base layers prebuilt final); [ -z "${OUT}" ] || STAGES+=(save); }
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

# ---- what is built from what -------------------------------------------------------------------------------------------------
say "commit ${COMMIT} (${C7}); arch ${LARCH}/${ARCH}; rootfs ${ROOTFS}"
[ "${NAME}" = multidet ] || say "TEST BUILD (BUILD_TEST_ROOTFS / BUILD_TEST_CVMFS are set): rootfs ${ROOTFS}, ${CVMFS} stands for /cvmfs, images ${NAME}-*"
say "lists in ${LISTS} (mklist.py summary follows)"; sed 's/^/#   /' "${LISTS}/summary.txt" 2>/dev/null || true
for l in "${LAYERS[@]}"; do
  nl=0; [ -f "${LISTS}/${l}.list" ] && nl=$(wc -l < "${LISTS}/${l}.list")
  nw=$(awk -F'\t' -v l="$l" '!/^#/ && $1==l' "${LISTS}/dirs_whole.txt" | wc -l); ns=$(awk -F'\t' -v l="$l" '!/^#/ && $1==l' "${LISTS}/dirs_siblings.txt" | wc -l)
  say "layer ${l}: ${nl} list entries, ${nw} whole directories, ${ns} sibling directories"
done

# ---- the lists, the conditions set and the work directory are on a disk of this node -------------------------------------
# They are bound into the containers of the build, and the conditions set is measured with du: neither is done on EOS or AFS.
# is_local <path>: /eos, /afs and /cvmfs are decided by the name alone (the path is not touched); for any other path the type of
# the file system of the path, or of its nearest parent that exists (a link into EOS is seen there).
nearest() { local p="$1"; while [ ! -e "$p" ] && [ "$p" != / ] && [ "$p" != . ]; do p="$(dirname "$p")"; done; echo "$p"; }
is_local() {
  case "$1" in /eos|/eos/*|/afs|/afs/*|/cvmfs|/cvmfs/*) return 1;; esac
  case "$(df --output=fstype "$(nearest "$1")" 2>/dev/null | tail -1)" in fuse*|afs|nfs*|cvmfs|autofs|ceph|lustre|gpfs|cifs|smb*|9p) return 1;; esac
  return 0
}
COND_LOCAL=1
for x in "-c:${COND}:final" "-l:${LISTS}:layers" "-w:${W}:prebuilt layers final"; do
  opt="${x%%:*}"; rest="${x#*:}"; p="${rest%%:*}"; used=0; for s in ${rest#*:}; do ! has_stage "$s" || used=1; done
  is_local "$p" && continue
  [ "${opt}" != -c ] || COND_LOCAL=0
  if [ "${DRY}" = 1 ]; then say "(dry run: ${opt} ${p} is not on a disk of this node; a real run of the stage(s) ${rest#*:} would stop: copy it to a local disk, e.g. under /tmp/${USER:-you})"
  elif [ "${used}" = 1 ]; then echo "build.sh: ${opt} ${p} is not on a disk of this node (EOS, AFS or another network file system). It is bound into the containers of the build: copy it to a local disk, e.g. under /tmp/${USER:-you}, and name that copy" >&2; exit 2; fi
done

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
# (LAYER_LISTS, LAYER_SRC, LAYER_DST, LAYER_TMP, LAYER_SKIPPED replace /lists, /cvmfs-src, /cvmfs, /tmp,
# /opt/multidet/cvmfs_skipped: for the test of this script)
set -euo pipefail
L="$1"; LISTS="${LAYER_LISTS:-/lists}"; SRC="${LAYER_SRC:-/cvmfs-src}"; DST="${LAYER_DST:-/cvmfs}"; TMP="${LAYER_TMP:-/tmp}"
SKIP="${LAYER_SKIPPED:-/opt/multidet/cvmfs_skipped}"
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
# A path that tar cannot read is left out ONLY if no ordinary user can read it either: no read bit for others, and an owner
# that is not the user who runs this (root in the build container, where the files of /cvmfs show the owner 65534). Such
# paths (editor swap files of mode 0600 on /cvmfs) were never read by a job. Each goes with its mode, owner and type to
# $SKIP/<layer>.txt, which is in the image (empty when there is none), and to the log. Any other message of tar stops the layer.
mkdir -p "$SKIP"; : > "$SKIP/${L}.txt"; ME="$(id -u)"
unreadable_only() {   # every message of tar in $TMP/tar.err is such a path: record each; otherwise name the others and return 1
  local m n s mode uid gid typ bad=0
  while IFS= read -r m; do
    case "$m" in
      "tar: Exiting with failure status due to previous errors") continue;;
      "tar: "*": Cannot open: Permission denied"|"tar: "*": Cannot savedir: Permission denied") n="${m#tar: }"; n="${n%: Cannot *}";;
      *) echo "layer ${L}: tar error that is not an unreadable path: $m"; bad=1; continue;;
    esac
    if s="$(LC_ALL=C stat -c '%a %u %g %F' -- "$SRC/$n")" && read -r mode uid gid typ <<< "$s" && [ $(( 8#$mode & 4 )) = 0 ] && [ "$uid" != "$ME" ]; then
      printf '%04o\t%s:%s\t%s\t/cvmfs/%s\n' "$(( 8#$mode ))" "$uid" "$gid" "$typ" "$n" >> "$SKIP/${L}.txt" || bad=1
      echo "layer ${L}: left out, no ordinary user can read it: /cvmfs/$n ($typ, mode $(printf %04o "$(( 8#$mode ))"), owner $uid:$gid)"
    else
      echo "layer ${L}: tar cannot read /cvmfs/$n, which others can read or the user of the build owns (stat: ${s:-failed}): not left out"; bad=1
    fi
  done < "$TMP/tar.err"
  return "$bad"
}
put() {   # names on stdin; tar's exit code 2 is taken only when unreadable_only accepts every message (LC_ALL=C: its words)
  local s
  set +e; LC_ALL=C tar -C "$SRC" "${EX[@]}" "$@" -cf - -T - 2> "$TMP/tar.err" | tar -C "$DST" -xpf - --no-same-owner; s="${PIPESTATUS[*]}"; set -e
  [ ! -s "$TMP/tar.err" ] || cat "$TMP/tar.err" >&2
  case "$s" in
    "0 0") ;;
    "2 0") unreadable_only || { echo "layer ${L}: stopped: tar failed (exit code 2) on more than paths that no ordinary user can read"; exit 2; };;
    *) echo "layer ${L}: stopped: tar failed (exit codes ${s})"; exit 1;;
  esac
  rm -f "$TMP/tar.err"
}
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
echo "layer ${L}: $(wc -l < "$SKIP/${L}.txt") path(s) left out that no ordinary user can read (listed in $SKIP/${L}.txt)"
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
# runs in a container of the last layer's image, the host's /cvmfs bound read-only over its /cvmfs, the repository at /src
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
cp "$CTX/src/containers/run3/selfcontained/README.md" "$R/opt/multidet/README.md"; chmod 0644 "$R/opt/multidet/README.md"   # the users' README, in the image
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
#   <layer>   the stage below (base for the first) + this layer's list, its rows of dirs_whole.txt and dirs_siblings.txt, the
#             paths of excludes.txt and the layer script. Nothing of the repository: a commit leaves every layer as it is.
#   prebuilt  the last layer + the prebuilt script + what gen/build.sh and cms/build.sh read from the commit: gen/,
#             cms/build.sh, cms/HepMCTools/, config/versions.env, scripts/common.sh (their git object names). Not the whole
#             commit, so that another commit with the same files reuses it too.
#   final     prebuilt + the commit + the conditions set (SHA256SUMS, atlas/dblookup.xml, atlas/setup.sh) + the final
#             script, the paths of excludes.txt and the configuration of the image
# The image a user runs keeps its name multidet-run3:<commit, 7>-sc-<arch>: the final stage gives that name to the image
# multidet-stage:final-<key>-<arch> each time it runs, so the name always points to the image made from the present lists,
# conditions and commit. /opt/multidet/IMAGE_INFO in the image has the key (buildkey=).
key() { sha256sum | cut -c1-10; }
excl_paths() { grep '^/cvmfs/' "${LISTS}/excludes.txt" || true; }
BASE_TAR="tar -C '${ROOTFS}' --owner=0 --group=0 --numeric-owner -cf - ."
KEY_BASE="$(echo "${BASE_TAR}" | key)"
BASE_TAG="${NAME}-base:alma9-${ALMA_DATE}-${KEY_BASE}-${ARCH}"
LAYER_TAGS=(); LAYER_CTRS=(); k="${KEY_BASE}"
for l in "${LAYERS[@]}"; do
  k="$( { echo "${k} ${l}"; [ ! -f "${LISTS}/${l}.list" ] || cat "${LISTS}/${l}.list"; echo --
          awk -F'\t' -v l="$l" '!/^#/ && $1==l' "${LISTS}/dirs_whole.txt"; echo --; awk -F'\t' -v l="$l" '!/^#/ && $1==l' "${LISTS}/dirs_siblings.txt"; echo --
          excl_paths; layer_script; } | key)"
  LAYER_TAGS+=("${NAME}-stage:${l}-${k}-${ARCH}"); LAYER_CTRS+=("${NAME}-build-${l}-${k}")
done
PRE_IN=(gen cms/build.sh cms/HepMCTools config/versions.env scripts/common.sh)
PRE_IDS="$(for p in "${PRE_IN[@]}"; do git -C "${REPO}" rev-parse --verify "${COMMIT}:${p}"; done)" || { echo "build.sh: commit ${C7} lacks one of: ${PRE_IN[*]}" >&2; exit 2; }
[ "$(wc -l <<< "${PRE_IDS}")" = "${#PRE_IN[@]}" ] || { echo "build.sh: commit ${C7} lacks one of: ${PRE_IN[*]}" >&2; exit 2; }
KEY_PRE="$( { echo "${k} ${GEN_BIN} ${CMS_WORK_AREA}"; echo "${PRE_IDS}"; prebuilt_script; } | key)"   # k: the last layer's key (base's without layers)
PRE_TAG="${NAME}-stage:prebuilt-${KEY_PRE}-${ARCH}"
FINAL_CONFIG="--change 'ENV MULTIDET_NATIVE=1' --change 'ENV MULTIDET_SITE=offline' --change 'ENV GEN_BIN=${GEN_BIN}' --change 'ENV CMS_WORK_AREA=${CMS_WORK_AREA}' --change 'ENV PATH=/opt/multidet/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin' --change 'WORKDIR /scratch' --change 'ENTRYPOINT [\"/opt/multidet/bin/multidet-run3\"]'"
cond_id() {   # what names the conditions set: its checksum file and the two files that file does not cover. Nothing is read of a set that is not on a local disk.
  [ "${COND_LOCAL}" = 1 ] || { echo "not on a disk of this node: ${COND}"; return 0; }
  local f; for f in SHA256SUMS atlas/dblookup.xml atlas/setup.sh; do echo "$f"; cat "${COND}/$f" 2>/dev/null || echo "(not there)"; done
}
KEY_FINAL="$( { echo "${KEY_PRE} ${COMMIT}"; cond_id; excl_paths; echo "${FINAL_CONFIG}"; final_script; } | key)"
FINAL_STAGE="${NAME}-stage:final-${KEY_FINAL}-${ARCH}"
say "keys: base ${KEY_BASE}, last layer ${k}, prebuilt ${KEY_PRE}, final ${KEY_FINAL} (the image ${FINAL_TAG} of this build is ${FINAL_STAGE})"
if command -v "${PODMAN}" >/dev/null 2>&1; then   # stage images of other lists, conditions or commits: never reused, but they take space
  OLD="$("${PODMAN}" images --format '{{.Repository}}:{{.Tag}}' 2>/dev/null | sed 's|^localhost/||' | grep -E "^${NAME}-(base|stage):" | grep -vxF -e "${BASE_TAG}" -e "${PRE_TAG}" -e "${FINAL_STAGE}" $(printf -- '-e %s ' ${LAYER_TAGS[@]+"${LAYER_TAGS[@]}"}) | tr '\n' ' ' || true)"
  [ -z "${OLD}" ] || say "stage images in the store that this build does not use (made from other lists, conditions or commit; remove them with podman rmi when they are not wanted): ${OLD}"
  OLD="$("${PODMAN}" ps -a --format '{{.Names}}' 2>/dev/null | grep -E "^${NAME}-build-" | grep -vxF -e "${NAME}-build-prebuilt-${KEY_PRE}" -e "${NAME}-build-final-${KEY_FINAL}" $(printf -- '-e %s ' ${LAYER_CTRS[@]+"${LAYER_CTRS[@]}"}) | tr '\n' ' ' || true)"
  [ -z "${OLD}" ] || say "containers of other builds in the store (each holds what its stage had copied; remove them with podman rm when they are not wanted): ${OLD}"
fi

# ---- free space (exit 3), before anything is imported or copied -----------------------------------------------------------
# Measured on lxplus988 with a 300 MB toy layer (review of 2026-12-11, S2): while `podman commit` runs, the new layer is held
# four times: the container's upper directory and the new layer in the store (graph root), and two copies in podman's temporary
# directory (buildah*/layer, container_images_storage*). After the commit it is held twice, after `podman rm` once.
# So the space a stage needs beyond what is free now is: the stages this run has made before it (in the order base, the
# layers, prebuilt, final) + 4 x its own size.
# The largest of these over the stages that this run makes (an existing stage image is in the store already and counts
# nothing), plus a margin, must be free. That the factor 4 holds for a layer of 12.8 GB is assumed, not measured.
# Sizes: base 2.0 GB (the rootfs, 1.97 GB; its import is counted twice, the stream and the layer: assumed), prebuilt 0.5 GB
# (assumed), each layer its "layer GB" of summary.txt, final the conditions set (du, the set is on a local disk), the archive
# of the save stage half of the image (assumed for zstd). Margin 8 GB: 5 for everything assumed here, and 3 that were for the
# directories whose size the lists did not know; those 3 are kept, not needed for that any more.
# The "layer GB" must be real sizes: mklist.py counts a directory of unknown size as 0 (the first lists had 509 of them,
# 65.8 GB in all, of which one calibration directory 57.7 GB). Lists with such directories stop a real run of the layers
# (exit 2); a dry run names them. Make the lists with mklist.py --sizes (and its default --sibling-gb): then column
# "unknown" of summary.txt is 0 in every row. An upper bound in a row (a catalog that covers several platforms) is named too.
GBYTES=1000000000; MARGIN=$((8 * GBYTES)); BASE_B=$((2 * GBYTES)); PRE_B=$((GBYTES / 2))
gb() { awk -v b="$1" 'BEGIN {printf "%.1f", b / 1e9}'; }
free_of() { df -B1 --output=avail "$(nearest "$1")" 2>/dev/null | tail -1 | tr -d ' '; }
dev_of() { stat -c %d "$(nearest "$1")" 2>/dev/null || echo unknown; }
if [ "${COND_LOCAL}" = 1 ]; then
  COND_B=$( { for f in atlas cms inventory SUMMARY.txt SHA256SUMS; do [ ! -e "${COND}/$f" ] || du -sb "${COND}/$f"; done; } | awk '{s += $1} END {printf "%d", s}')
else COND_B=$((5 * GBYTES / 2)); say "space: the conditions set is not on a disk of this node and is not measured: 2.5 GB taken for it"; fi
STG=(base); SZ=("${BASE_B}"); TG=("${BASE_TAG}"); RQ=(base); NOSIZE=""; UNKNOWN=""; BOUND=""
for i in "${!LAYERS[@]}"; do
  u="$(awk -v l="${LAYERS[$i]}" '$1 == "layer" && $NF == "GB" {t = 1; next} $1 == "TOTAL" {t = 0} t && $1 == l && $8 ~ /^[0-9]+$/ {print $8; exit}' "${LISTS}/summary.txt" 2>/dev/null || true)"
  [ "${u:-0}" = 0 ] || UNKNOWN="${UNKNOWN} ${LAYERS[$i]}:${u}"
  ub="$(awk -v l="${LAYERS[$i]}" '$1 == "layer" && $NF == "GB" {t = 1; next} $1 == "TOTAL" {t = 0} t && $1 == l && /GB upper bound/ {print "yes"; exit}' "${LISTS}/summary.txt" 2>/dev/null || true)"
  [ -z "${ub}" ] || BOUND="${BOUND} ${LAYERS[$i]}"
  b="$(awk -v l="${LAYERS[$i]}" '$1 == "layer" && $NF == "GB" {t = 1; next} $1 == "TOTAL" {t = 0} t && $1 == l && $9 ~ /^[0-9.]+$/ {printf "%d", $9 * 1e9; exit}' "${LISTS}/summary.txt" 2>/dev/null || true)"
  [ -n "$b" ] || { NOSIZE="${NOSIZE} ${LAYERS[$i]}"; b=0; }
  STG+=("${LAYERS[$i]}"); SZ+=("$b"); TG+=("${LAYER_TAGS[$i]}"); RQ+=(layers)
done
STG+=(prebuilt final); SZ+=("${PRE_B}" "${COND_B}"); TG+=("${PRE_TAG}" "${FINAL_STAGE}"); RQ+=(prebuilt final)
if [ -n "${NOSIZE}" ]; then
  say "space: summary.txt of the lists has no size (column \"layer GB\") for:${NOSIZE}. The space check cannot be made."
  [ "${DRY}" = 1 ] || ! has_stage layers || { echo "build.sh: ${LISTS}/summary.txt has no size for the layer(s)${NOSIZE}" >&2; exit 2; }
fi
if [ -n "${UNKNOWN}" ]; then
  say "space: the lists count directories of unknown size as 0 (layer:directories):${UNKNOWN}. The need below is too low by their size; make the lists with mklist.py --sizes (and --sibling-gb): then nothing is unknown."
  [ "${DRY}" = 1 ] || ! has_stage layers || { echo "build.sh: ${LISTS}/summary.txt has directories of unknown size (layer:directories:${UNKNOWN}): the space check would be too low" >&2; exit 2; }
fi
[ -z "${BOUND}" ] || say "space: the size of these layers includes an upper bound (a catalog of several platforms), so the need below is too high by the difference:${BOUND}"
GRAPH="$("${PODMAN}" info --format '{{.Store.GraphRoot}}' 2>/dev/null || echo "${W}")"
TMPD="$("${PODMAN}" info --format '{{.Store.ImageCopyTmpDir}}' 2>/dev/null || true)"; TMPD="${TMPD:-${TMPDIR:-/var/tmp}}"
ONE=1; [ "$(dev_of "${GRAPH}")" = "$(dev_of "${TMPD}")" ] || ONE=0
ADDED=0; PEAK=0; PEAK_AT=""; PEAK_T=0; TOTAL_B=0
for i in "${!STG[@]}"; do
  b="${SZ[$i]}"; TOTAL_B=$((TOTAL_B + b))
  if ! has_stage "${RQ[$i]}"; then continue; fi
  if tag_exists "${TG[$i]}"; then say "space: ${STG[$i]}: its image exists, nothing more needed"; continue; fi
  f=4; [ "${STG[$i]}" != base ] || f=2
  g=$((ADDED + f * b)); t=0; [ "${ONE}" = 1 ] || { g=$((ADDED + f * b / 2)); t=$((f * b / 2)); }
  say "space: ${STG[$i]}: $(gb "$b") GB; while it is made, $(gb "$g") GB more than now in the store$([ "${ONE}" = 1 ] || echo " and $(gb "$t") GB in the temporary directory")"
  [ "$g" -le "${PEAK}" ] || { PEAK="$g"; PEAK_AT="${STG[$i]}"; }
  [ "$t" -le "${PEAK_T}" ] || PEAK_T="$t"
  ADDED=$((ADDED + b))
done
if has_stage save && [ -n "${OUT}" ] && [ ! -s "${OUT}" ]; then
  ARCHIVE_B=$((TOTAL_B / 2))
  if ! is_local "${OUT}"; then say "space: the archive, about $(gb "${ARCHIVE_B}") GB, goes to ${OUT}, which is not on a disk of this node: the space there is not checked"
  elif [ "$(dev_of "${OUT}")" = "$(dev_of "${GRAPH}")" ]; then
    g=$((ADDED + ARCHIVE_B)); say "space: save: the archive, about $(gb "${ARCHIVE_B}") GB, on the device of the store: $(gb "$g") GB more than now"
    [ "$g" -le "${PEAK}" ] || { PEAK="$g"; PEAK_AT="save"; }
  else
    FREE_O="$(free_of "${OUT}")"; FREE_O="${FREE_O:-0}"
    if [ "${FREE_O}" -lt "${ARCHIVE_B}" ]; then
      say "NOT ENOUGH SPACE for the archive: about $(gb "${ARCHIVE_B}") GB needed at ${OUT}, $(gb "${FREE_O}") GB free"; [ "${DRY}" = 1 ] && say "(dry run: a real run would stop here)" || exit 3
    else say "space: save: the archive, about $(gb "${ARCHIVE_B}") GB, at ${OUT}: $(gb "${FREE_O}") GB free there: enough"; fi
  fi
fi
space_check() {   # <bytes needed beyond the margin> <path> <what>
  local need=$(( $1 + MARGIN )) free; free="$(free_of "$2")"; free="${free:-0}"
  if [ "${free}" -lt "${need}" ]; then
    say "NOT ENOUGH SPACE: $(gb "${need}") GB needed, $(gb "${free}") GB free on the device of $3 $2. Free space there or use another node (check its /tmp first)."
    [ "${DRY}" = 1 ] && say "(dry run: a real run would stop here)" || exit 3
  else say "space: $(gb "${need}") GB needed, $(gb "${free}") GB free on the device of $3 $2: enough"; fi
}
if [ "${PEAK}" = 0 ]; then say "space: no stage image to make, nothing needed"
elif [ "${ONE}" = 1 ]; then
  say "space: NEEDED $(gb $((PEAK + MARGIN))) GB = peak $(gb "${PEAK}") GB at ${PEAK_AT} (the largest of the lines above: the stages made before + 4 x the stage) + margin $(gb "${MARGIN}") GB; the podman store ${GRAPH} and podman's temporary directory ${TMPD} are on one device"
  space_check "${PEAK}" "${GRAPH}" "the podman store and the temporary directory"
else
  say "space: NEEDED $(gb $((PEAK + MARGIN))) GB in the podman store ${GRAPH} (peak $(gb "${PEAK}") GB at ${PEAK_AT}, the largest of the lines above: the stages made before + 2 x the stage) and $(gb $((PEAK_T + MARGIN))) GB in podman's temporary directory ${TMPD} (2 x the largest stage), each with a margin of $(gb "${MARGIN}") GB; they are on different devices, and which copies lie where is taken from the measurement on one device"
  space_check "${PEAK}" "${GRAPH}" "the podman store"; space_check "${PEAK_T}" "${TMPD}" "podman's temporary directory"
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
PREV="${BASE_TAG}"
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
  [ ${#LAYERS[@]} -eq 0 ] || PREV="${LAYER_TAGS[${#LAYERS[@]}-1]}"
fi

if has_stage prebuilt; then
  say "stage prebuilt: gen_hepmc (${GEN_BIN}) and the CMSSW work area with HepMCTools (${CMS_WORK_AREA}), built in a container of ${PREV} -> ${PRE_TAG}"
  if tag_exists "${PRE_TAG}"; then say "skip: ${PRE_TAG} exists"
  else
    prepare_src; emit_script prebuilt.sh prebuilt_script
    stage_container "${NAME}-build-prebuilt-${KEY_PRE}" "${PRE_TAG}" "--message 'prebuilt gen_hepmc and CMSSW work area'" \
      "${RUNOPTS} -v ${CVMFS}:/cvmfs:ro,rslave -v '${SRC}:/src' -v '${SCR}:/scripts:ro' -e MULTIDET_NATIVE=1 -e GEN_BIN=${GEN_BIN} -e CMS_WORK_AREA=${CMS_WORK_AREA} ${PREV} bash /scripts/prebuilt.sh"
  fi
fi
PREV="${PRE_TAG}"

if has_stage final; then
  say "stage final: conditions from ${COND} and the repository tarball of ${C7} -> ${FINAL_STAGE}, which gets the name ${FINAL_TAG}"
  [ "${COND_LOCAL}" = 0 ] || { [ -s "${COND}/SHA256SUMS" ] && [ -s "${COND}/atlas/setup.sh" ]; } || { say "${COND} is not a verified conditions set (no SHA256SUMS or no atlas/setup.sh): make it with conditions.sh"; [ "${DRY}" = 1 ] || exit 2; }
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
  say "stage save: ${FINAL_STAGE} (${FINAL_TAG}) -> ${OUT} (docker-archive, zstd; load with: zstd -dc ${OUT##*/} | docker load; the image is then ${FINAL_TAG}, in podman docker.io/library/${FINAL_TAG})"
  # ${OUT}.buildkey says which build the archive is of. An archive of another build (or of unknown origin) is neither taken for
  # this one nor overwritten.
  if [ -s "${OUT}" ]; then
    if [ "$(cat "${OUT}.buildkey" 2>/dev/null)" = "${KEY_FINAL}" ]; then say "skip: ${OUT} exists and is of this build (key ${KEY_FINAL})"
    else say "${OUT} exists and is NOT of this build (its key: $(cat "${OUT}.buildkey" 2>/dev/null || echo unknown), this build: ${KEY_FINAL}): move it away or name another file with -o"; [ "${DRY}" = 1 ] || exit 5; fi
  else
    tag_exists "${FINAL_STAGE}" || [ "${DRY}" = 1 ] || { say "no image ${FINAL_STAGE}: run the stage final first (lists, conditions or commit changed since the last build?)"; exit 5; }
    # The name in the archive (RepoTags of its manifest.json) is the name the image has after `docker load`. podman keeps the image
    # as localhost/multidet-run3:<tag> and would write that: on docker `docker run multidet-run3:<tag>` then finds nothing. So the
    # image is saved under docker.io/library/multidet-run3:<tag>, which is what docker means by the short name multidet-run3:<tag>
    # (podman finds it by the short name too). The extra name is taken off the image in the store afterwards.
    DOCKER_NAME="docker.io/library/${FINAL_TAG}"
    doit "${PODMAN} tag ${FINAL_STAGE} ${FINAL_TAG} ${DOCKER_NAME} && ${PODMAN} save --format docker-archive ${DOCKER_NAME} | zstd -T8 > '${OUT}.part' && mv '${OUT}.part' '${OUT}' && echo ${KEY_FINAL} > '${OUT}.buildkey'; rc=\$?; ${PODMAN} untag ${FINAL_STAGE} ${DOCKER_NAME} >/dev/null 2>&1; exit \$rc"
  fi
fi
say "done (${STAGES[*]})$([ "${DRY}" = 1 ] && echo ', dry run: nothing was executed')"
