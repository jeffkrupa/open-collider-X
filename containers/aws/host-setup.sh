#!/bin/bash
# DRAFT, never run (2026-11-29: no AWS instance yet). Host setup for the Run 3 job image on one EC2 instance, x86_64 or
# aarch64 (Graviton), with an Enterprise Linux 9 AMI (AlmaLinux 9 or Rocky 9; the CernVM-FS client packages exist for
# EL9 on both architectures, checked 2026-11-29). Run once as root after boot:  sudo bash host-setup.sh
#
# What it does, and what is still to verify on the first instance:
#   1. /scratch for the jobs' working directories, on the first unused data volume if the instance has one, else on the
#      root volume. A Run 2 job used at most 2.2 GB and 7,000 files (NERSC, 2026-11-28); Run 3 is to be measured.
#   2. CernVM-FS from the CERN package repository, with the repositories mounted statically (no autofs, so that the
#      mounts are there when a container binds /cvmfs). Software over the openhtc.io CDN (CVMFS_USE_CDN=yes, no proxy):
#      the counterpart of config/site/cdn for the conditions. To verify: the cache size one seed fills (CVMFS_CACHE_MB).
#   3. podman, to run the image as on NERSC (rootless; the chain starts apptainer inside the container, which needs
#      unprivileged user namespaces).
# Nothing here depends on the architecture: there is no emulation step, the image and every release are native on both.
set -euxo pipefail
CVMFS_REPOS="${CVMFS_REPOS:-atlas.cern.ch atlas-condb.cern.ch atlas-nightlies.cern.ch cms.cern.ch sft.cern.ch unpacked.cern.ch}"
CVMFS_CACHE_MB="${CVMFS_CACHE_MB:-40000}"   # to be set from the measured cache use of the first seeds

# 1. scratch: the first unused NVMe or EBS data device, else the root volume
mkdir -p /scratch
dev="$(lsblk -dpno NAME,TYPE,MOUNTPOINT | awk '$2 == "disk" && $3 == "" {print $1}' | while read -r d; do lsblk -no MOUNTPOINT "$d" | grep -q . || { echo "$d"; break; }; done)"
if [ -n "${dev}" ]; then mkfs.xfs -f "${dev}" && mount -o noatime "${dev}" /scratch; fi
chmod 1777 /scratch
mkdir -p /scratch/cvmfs-cache

# 2. CernVM-FS client, repositories mounted statically
dnf -y install https://cvmrepo.s3.cern.ch/cvmrepo/yum/cvmfs-release-latest.noarch.rpm
dnf -y install cvmfs
cat > /etc/cvmfs/default.local <<EOF
CVMFS_CLIENT_PROFILE=single
CVMFS_USE_CDN=yes
CVMFS_HTTP_PROXY=DIRECT
CVMFS_QUOTA_LIMIT=${CVMFS_CACHE_MB}
CVMFS_CACHE_BASE=/scratch/cvmfs-cache
CVMFS_REPOSITORIES=$(echo ${CVMFS_REPOS} | tr ' ' ',')
EOF
chown cvmfs:cvmfs /scratch/cvmfs-cache
cvmfs_config setup nouser nostart || true   # creates the cvmfs user and fuse settings; the mounts below do not use autofs
systemctl disable --now autofs 2>/dev/null || true
for r in ${CVMFS_REPOS}; do
  mkdir -p "/cvmfs/${r}"; mountpoint -q "/cvmfs/${r}" || mount -t cvmfs "${r}" "/cvmfs/${r}"
  [ -n "$(ls "/cvmfs/${r}/")" ] || { echo "CVMFS repository ${r} is mounted but empty"; exit 1; }
done

# 3. podman
dnf -y install podman
echo "host ready: $(uname -m), $(cvmfs2 --version 2>&1 | head -1), $(podman --version)"
