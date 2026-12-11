# multidet-run3

The Run 3 chain of the multidetector dataset, on its own, running natively on x86_64 and on ARM (aarch64):
one Pythia 8 sample, simulated and reconstructed by both ATLAS and CMS, the same generated events in each.

| Step | Software | Configuration |
|---|---|---|
| Generator | Pythia 8.317, HepMC3 3.3.1 (LCG_110) | 13.6 TeV cards in `config/pythia/` |
| ATLAS | Athena 25.0.72 | MC23e, full Geant4 simulation, pile-up off by default (`MULTIDET_PILEUP=1`: MC23e pile-up), DAOD_PHYSLITE with constituent-level content |
| CMS | CMSSW 14_0_21 | 2024 conditions, HLT menu 2024v14, pile-up off by default (`MULTIDET_PILEUP=1`: 2024 pile-up), NanoAOD with PF candidates, tracks and clusters |

Every release above is an official build of its experiment for both architectures, read from CVMFS.
`config/versions.env` picks the builds of the host (`uname -m`); nothing is emulated on either.

## Where this comes from

The files were imported unchanged from commit `3a33e21` of `multidetector-dataset` (first commit here), which also
holds the Run 2 chains (MC20a and 2016 UL with pile-up). Those run on x86_64 only: none of their releases has an ARM
build. This repository is separate so that work on the ARM chain cannot touch the Run 2 production.

Changes since the import, none of which is a physics setting except the CMSSW patch release:

- pins by architecture, and CMSSW 14_0_25 -> 14_0_21, the last 14_0_X built for aarch64 (`config/versions.env`);
- `run_all.sh` runs 13.6 TeV cards only;
- site knobs for hosts without a Frontier squid: `ATLAS_FRONTIER_SERVER`, `CMS_SITE` (`config/site/cdn`);
- the job image, `containers/run3/`;
- `scripts/compare_seeds.sh`, which compares two runs of the same seed;
- `reference/x86_64`, one x86_64 seed to compare a new host with, and `containers/run3/acceptance.sh`, which does it.

## Running

    ./run_all.sh ttbar_13p6TeV 150000 100            # one seed, on a host with CVMFS and apptainer
    containers/run3/build.sh HEAD                    # the job image, from a commit
    PLATFORMS=linux/amd64,linux/arm64 containers/run3/build.sh HEAD
    containers/run3/acceptance.sh                    # the image on this host against the x86_64 reference seed

`docs/CONTAINERS.md` describes the image, its tests and the ARM acceptance test.
