#!/bin/bash
# cross-root.sh <root> <dnf arch: x86_64|aarch64|...> <package>...
#
# Run by Containerfile.cross inside its build stage, which has the build host's architecture. <root> is a copy of the
# target architecture's almalinux:8 root. This script installs EPEL and <package>... into it with the build host's dnf
# (--installroot --forcearch), so it runs nothing of the target architecture and needs no binfmt emulation.
#
# The packages' install scriptlets would run target binaries, so they are skipped (tsflags noscripts, notriggers).
# For the image's packages they do three things (checked 2026-11-28 in the natively built amd64 image):
#   - alternatives (python36: /usr/bin/python3, pip3, ...; fakeroot). Redone here: the build stage installs the same
#     packages natively, and every alternative that install creates or changes is copied into <root>: the admin file,
#     the /etc/alternatives links, and the master and slave links. These hold paths only, and the paths are the same on
#     every architecture (/usr/bin, /usr/lib64).
#   - ldconfig (fuse3-libs). Not redone: all the new libraries are in /usr/lib64, which the loader searches without
#     the cache, so the root keeps the base image's /etc/ld.so.cache.
#   - EPEL's "enable CRB" message and apptainer's singularity-upgrade cleanup. Neither applies to a fresh image.
set -euo pipefail
ROOT="${1:?root}"; ARCH="${2:?dnf arch}"; shift 2
export LC_ALL=C
alt_state() { ( cd /var/lib/alternatives && sha256sum -- * ) | sort; }

before="$(alt_state)"
dnf -y install epel-release && dnf -y install "$@"   # natively, in the build stage: the EPEL key, and the reference alternatives
# into the target root, with its own dnf.conf and repositories (almalinux:8 sets no tsflags, so documentation is
# installed, as in the native build)
D=(dnf -y --installroot="${ROOT}" --forcearch="${ARCH}" --setopt=tsflags=noscripts,notriggers)
"${D[@]}" install epel-release
"${D[@]}" install "$@"
"${D[@]}" clean all; rm -rf "${ROOT}/var/cache/dnf"

# The alternatives that the native install created or changed. Admin file: line 1 auto|manual, line 2 the master link,
# then (slave name, slave link) pairs up to the first empty line.
comm -13 <(echo "${before}") <(alt_state) | awk '{print $2}' | while read -r name; do
  adm="/var/lib/alternatives/${name}"
  cp -p "${adm}" "${ROOT}${adm}"
  awk -v n="${name}" 'NR == 2 {print "link " $0; print "name " n} NR > 2 {if ($0 == "") exit; print ((NR % 2) ? "name " : "link ") $0}' "${adm}" \
  | while read -r kind path; do
      [ "${kind}" = name ] && path="/etc/alternatives/${path}"
      if [ -L "${path}" ]; then mkdir -p "$(dirname "${ROOT}${path}")"; rm -f "${ROOT}${path}"; cp -P "${path}" "${ROOT}${path}"; echo "cross-root: alternative ${path} -> $(readlink "${path}")"; fi
    done
done
