# Pinned LCG software stack for the generator step (Pythia8 + HepMC3 + gcc14, EL9), for the host's architecture
# (config/versions.env). Source this; it is used both on a bare EL9 host with CVMFS and inside the EL9 apptainer image.
source "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/config/versions.env"
export LCG_RELEASE LCG_PLATFORM
export LCG_VIEW=/cvmfs/sft.cern.ch/lcg/views/${LCG_RELEASE}/${LCG_PLATFORM}
source "${LCG_VIEW}/setup.sh"
