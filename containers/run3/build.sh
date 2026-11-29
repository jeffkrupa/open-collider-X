#!/bin/bash
# Build the Run 3 job image (containers/run3/Containerfile) from one commit of this repository.
#
#   containers/run3/build.sh <commit> [image tag]                         e.g. containers/run3/build.sh HEAD
#   PLATFORMS=linux/amd64,linux/arm64 containers/run3/build.sh <commit>    x86_64 and ARM images, and a manifest list over both
#
# Everything in the image comes from `git archive <commit>`: the repository tarball, the recipe and the entry point. The
# working tree is not read, so uncommitted changes are never in an image. Default tag: multidet-run3:<commit, 7>.
#
# Platforms: PLATFORMS (comma-separated, default: the build host's). The build host's own platform is built natively
# with Containerfile; any other is cross-built with Containerfile.cross, which runs nothing of the target architecture and
# so needs no binfmt emulation (NERSC Perlmutter has none). One platform: the image is <tag>. Several: one image per
# platform, <tag>-<arch> (e.g. multidet-run3:1a2b3c4-amd64, -arm64), and with podman a manifest list <tag> over them,
# which a runtime resolves to its own architecture; with docker, make the list when pushing (docker buildx imagetools
# create). IMAGE_INFO in each image names its platform and recipe.
# Builder: BUILDER (default podman-hpc, else podman, else docker). On NERSC (podman-hpc) the image of the build host's
# platform is migrated for the compute nodes.
set -eo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"; cd "${REPO}"
COMMIT="$(git rev-parse --verify "${1:?usage: build.sh <commit> [tag]}^{commit}")"
BUILDER="${BUILDER:-$(command -v podman-hpc || command -v podman || command -v docker || true)}"
[ -n "${BUILDER}" ] || { echo "no podman-hpc, podman or docker"; exit 1; }
case "$(uname -m)" in x86_64) HOSTP=linux/amd64;; aarch64|arm64) HOSTP=linux/arm64;; *) HOSTP="linux/$(uname -m)";; esac
IFS=, read -r -a PLATS <<< "${PLATFORMS:-${HOSTP}}"
CTX="$(mktemp -d "${TMPDIR:-/tmp}/multidet-run3-build.XXXXXX")"; trap 'rm -rf "${CTX}"' EXIT

git archive --format=tar --prefix=src/ "${COMMIT}" | tar xf - -C "${CTX}"
{ echo "commit: ${COMMIT}"; echo "date: $(date -u +%FT%TZ)"; echo "source: git archive ${COMMIT} (containers/run3/build.sh)"; echo "uncommitted:"; } > "${CTX}/src/PROVENANCE"
TAG="${2:-multidet-run3:${COMMIT:0:7}}"
( cd "${CTX}/src" && tar czf "${CTX}/repo.tar.gz" --owner=0 --group=0 . )
cp "${CTX}/src/containers/run3/"{Containerfile,Containerfile.cross,cross-root.sh,entrypoint.sh} "${CTX}/"
BASE="$(sed -n 's/^ARG BASE=//p' "${CTX}/Containerfile")"
[ "${BASE}" = "$(sed -n 's/^ARG BASE=//p' "${CTX}/Containerfile.cross")" ] || { echo "Containerfile and Containerfile.cross pin different bases"; exit 1; }

echo "building ${TAG} for ${PLATS[*]} with ${BUILDER}: commit ${COMMIT:0:7}, repo.tar.gz $(du -h "${CTX}/repo.tar.gz" | cut -f1)"
built=()
for p in "${PLATS[@]}"; do
  arch="${p#*/}"; arch="${arch%%/*}"
  t="${TAG}"; [ ${#PLATS[@]} -gt 1 ] && t="${TAG}-${arch}"
  if [ "${p}" = "${HOSTP}" ]; then cf=Containerfile; else cf=Containerfile.cross; fi
  printf 'tag=%s\ncommit=%s\nbuilt=%s\nbase=%s\nplatform=%s\nrecipe=%s\n' "${t}" "${COMMIT}" "$(date -u +%FT%TZ)" "${BASE}" "${p}" "${cf}" > "${CTX}/IMAGE_INFO"
  echo "== ${t}: ${p} with ${cf}"
  case "${BUILDER}" in
    *docker) "${BUILDER}" buildx build --platform "${p}" --load -t "${t}" -f "${CTX}/${cf}" "${CTX}";;
    *)       "${BUILDER}" build --platform "${p}" -t "${t}" -f "${CTX}/${cf}" "${CTX}";;
  esac
  built+=("${t}")
  case "${BUILDER}" in *podman-hpc) [ "${p}" = "${HOSTP}" ] && "${BUILDER}" migrate "${t}";; esac   # NERSC: squashed copy for the compute nodes
done
if [ ${#PLATS[@]} -gt 1 ]; then
  case "${BUILDER}" in
    *docker) echo "docker: images ${built[*]}; make the multi-arch tag when pushing: docker buildx imagetools create -t <registry>/${TAG} <registry>/${built[0]} ...";;
    *) "${BUILDER}" manifest rm "${TAG}" >/dev/null 2>&1 || true
       "${BUILDER}" manifest create "${TAG}"
       for t in "${built[@]}"; do "${BUILDER}" manifest add "${TAG}" "containers-storage:localhost/${t}"; done
       echo "manifest list ${TAG}: ${built[*]}";;
  esac
fi
