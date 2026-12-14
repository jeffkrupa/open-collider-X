# The Run 3 job image: x86_64 and ARM

State on 2026-11-29. The image runs one seed of the Run 3 chain (generator, ATLAS MC23e, CMS 2024; pile-up exists and is
off by default, see "Pileup" in Section 3) natively on x86_64 and on aarch64. It has been run on x86_64 at NERSC. On ARM hardware (lxplus936, Neoverse-N1, 2026-12-10/11) the acceptance test of
Section 5 passed and 200-event jobs ran without and with pileup, outside an image (results in the project's `ocx-build` area:
`arm_native/`, `arm_offline/`, `arm_pileup/`).

| File | What it is | State |
|---|---|---|
| `config/versions.env` | Releases and images, picked for the host's architecture | Paths checked on CVMFS for both; x86_64 run |
| `containers/run3/Containerfile` | The image, built natively | Built and run (amd64) |
| `containers/run3/Containerfile.cross`, `cross-root.sh` | The image for the other architecture, built without emulation | Built (arm64); not run on ARM |
| `containers/run3/build.sh` | Builds the image(s) from one commit | Used |
| `containers/run3/entrypoint.sh` | Entry point: preflight, then `condor/job.sh` | Run (amd64) |
| `containers/run3/nersc.sbatch` | One seed with podman-hpc at NERSC | Used for the tests in Section 4 |
| `config/site/cdn/` | Conditions through the openhtc.io CDN, for hosts without a squid | Used by the tests |
| `scripts/compare_seeds.sh` | Compares two runs of the same seed | Used for Section 4 |
| `containers/aws/host-setup.sh` | Host setup for one EC2 instance | Draft, never run |

## 1. What runs, on each architecture

Every release is an official build of its experiment, read from CVMFS. `config/versions.env` picks the builds of the
host from `uname -m`; `asetup` and the `cmssw-el9` wrapper pick theirs the same way.

| | x86_64 | aarch64 |
|---|---|---|
| Generator: LCG_110 (Pythia 8.317, HepMC3 3.3.1) | `x86_64-el9-gcc14-opt` | `aarch64-el9-gcc14-opt` |
| OS image for the generator and Athena | `x86_64-almalinux9` | `aarch64-almalinux9` |
| ATLAS: Athena 25.0.72 | `x86_64-el9-gcc15-opt` | `aarch64-el9-gcc15-opt` |
| OS image for CMSSW (`cmssw-el9`) | `cmssw/el9:x86_64` | `cmssw/el9:aarch64` |
| CMS: CMSSW 14_0_21 | `el9_amd64_gcc12` | `el9_aarch64_gcc12` |

What the aarch64 builds lack, compared with x86_64 (checked on CVMFS, 2026-11-29); the chain uses none of it:

- Athena 25.0.72: the Epos4 and Powheg-Herwig BB4L generator interfaces (3 libraries of 2,990).
- CMSSW 14_0_21: the ROCm (AMD GPU) plugins, `BeamSpotDipServer`, and the `x86-64-v3` variant libraries.

**CMSSW 14_0_21, not 14_0_25.** `multidetector-dataset` pins 14_0_25, which has no aarch64 build; 14_0_21 (and
14_0_21_patch1) is the last 14_0_X that has one. It carries the same HLT menu (2024v14) and is one of the releases
(14_0_18 to 14_0_21) of the official Run3Summer24 production. This repository uses 14_0_21 on both architectures, so
that an x86_64 and an aarch64 run differ in the hardware only. Section 4 compares the two releases on x86_64.

The Run 2 chains cannot be made native this way: none of their releases (Athena 21.0, 21.6, 22.0, 24.0.21; CMSSW
10_6_17 to 26, 8_0_33_UL) has an aarch64 build.

## 2. The image

A thin launcher: AlmaLinux 8, apptainer 1.5.5 (EPEL), a few shell tools, and the repository tarball of one commit.
All physics software comes from `/cvmfs`, which the host binds into the container; the chain enters the two OS images
of Section 1 itself with the image's apptainer.

    containers/run3/build.sh HEAD                                         # the build host's architecture
    PLATFORMS=linux/amd64,linux/arm64 containers/run3/build.sh HEAD       # both, and a manifest list over them

- **From a commit.** Everything in the image comes from `git archive <commit>`; the working tree is not read.
  Tag: `multidet-run3:<commit, 7 digits>`, with `-amd64` / `-arm64` when both are built.
- **The other architecture is cross-built** with `Containerfile.cross`: the build host's `dnf` installs the target
  architecture's packages into a copy of the target's base image (`cross-root.sh`), so nothing of the target
  architecture is executed and no emulation is needed. The method was checked on 2026-11-28 for the Run 2 image, which
  has the same base and packages: built for amd64 both ways, every installed file is byte-identical; only package
  databases, logs and the loader cache differ.
- **Which image.** An image is named by the commit it was built from; build the commit you have checked out. The
  x86_64 tests of Section 4 ran `0446a3f`. No commit since then changes a file that a job executes, except the
  optional `GEN_INPUT_DIR` branch of `run_all.sh` (`6f48b29`); `reference/` is not in the image.

## 3. Running the image

    <run> multidet-run3:<tag> <process> <seed> <nevents> <final dir> [keep=min|aod|std|all] [hepmc=0|1]
    <run> -e PROCESS=ttbar_13p6TeV -e SEED0=150000 -e FINAL_BASE=/out/ttbar_13p6TeV multidet-run3:<tag>     # array form

`<run>` needs `/cvmfs` bound, a writable `/scratch`, and a container that allows unprivileged user namespaces
(rootless podman does; docker needs a seccomp profile that allows them, or `--privileged`).

`keep` and `hepmc` are written with their names, in either order, or as the values alone in this order (`aod 1` is
`keep=aod hepmc=1`). The entry point stops at its start, with a message and exit code 2, at: another word in their
place, a seventh argument, a final directory that is a relative path or cannot be created and written (an xrootd
destination is not tried), a scratch directory that cannot be written.

Before the job starts, the entry point checks that the pins' paths for this host exist under `/cvmfs` and that
apptainer can enter the EL9 image, and exits 2 with the reason if not.

| Variable | Meaning |
|---|---|
| `MULTIDET_SITE` | `config/site/<name>/site.env`; `cdn` sends ATLAS and CMS conditions through the openhtc.io CDN |
| `SCRATCH_BASE` | Where the job works (default `/scratch`; exit code 2 if it cannot be written, no other place is taken) |
| `MULTIDET_CPUS` | Cores to use (default: the container's CPU quota, else `nproc`); 8 or more runs ATLAS and CMS concurrently |
| `JOB_STEPS` | Steps to run, e.g. `gen`; default generator, ATLAS and CMS |
| `KEEP_LOGS=1` | Also deliver the step logs |
| `KEEP_HEPMC2=1` | Also deliver the HepMC2 file that CMS reads |
| `GEN_INPUT_DIR` | Take the generated events from an existing delivery instead of running Pythia (Section 5) |

Site knobs, added for hosts without a Frontier squid; they change the route to the conditions, not the conditions:

- `ATLAS_FRONTIER_SERVER`: exported as `FRONTIER_SERVER` before `asetup`. The chain prints the route in force.
- `CMS_SITE`: exports `SITECONFIG_PATH=config/site/<name>/siteconf`. CMSSW 14 reads the site configuration from
  `SITECONFIG_PATH`, and needs a `data-access` entry and a `storage.json` in it even when every input is a local file.

### Pileup

Off by default. Details: the headers of `atlas/run_atlas.sh`, `cms/run_cms.sh`, `atlas/python/MultiDetPileup.py`.

- **Switch.** `-e MULTIDET_PILEUP=1` turns it on, `0` (the default) off. The default is written once, in
  `scripts/common.sh`; making pileup the default is the change of its `0` to `1`. Any other value stops the job at the start
  with exit code 2.
- **Pool.** Minimum-bias events simulated beforehand by `pileup/build_pool.sh` (one directory per pool job, or a directory of
  them; `pileup/split_cms_pool.sh` rewrites the CMS files into files of 3 events). Not in the image: bind it,
  `-v <pool>:<dir> -e MULTIDET_PILEUP_POOL=<dir>`. With `/cvmfs` the chain binds `<dir>` into its own EL9 containers; the
  self-contained image (`MULTIDET_NATIVE=1`) enters no inner container and binds nothing, so the `-v` is all it gets. Only
  `A-Za-z0-9_./+=-` in the paths.
- **Checked at the start** (entry point, `condor/job.sh`, `run_all.sh`: `check_pileup` in `scripts/common.sh`; exit code 2,
  nothing runs): the switch is 0 or 1; with 1, the pool directory is readable and holds non-empty pool files of each
  experiment that runs, `CMS_NTHREADS` is at most 64, and the pool limits below hold.
- **Pool limits and reading.** `MULTIDET_PILEUP_MIN_POOL=<n>` (ATLAS events), `CMS_PILEUP_MIN_POOL=<n>` (CMS events),
  `CMS_PILEUP_MAX_FILE_EVENTS=<n>` (events per CMS file: the CMS mixer reads a file's events together); empty or 0: no
  check. `ATLAS_PILEUP_READ` (empty or `seq`: the ATLAS pool in sequence; `thin:<keep>:<group>`: each ATLAS sub-job reads
  groups of `<group>` pool events and skips at random in between, the fraction `<keep>` of the pool positions; `shuffle`,
  `shuffle+thin:<keep>:<group>`: `atlas/run_atlas.sh`). The limits are read from the `pool_manifest.txt` that `pileup/build_pool.sh` and
  `pileup/split_cms_pool.sh` write next to the pool files, without opening them; for a pool without one,
  `pileup/pool_manifest.sh <pool>` writes it; until then a job with a limit set is refused at the start (exit code 2), as
  is a pool with a file that its manifest does not list or lists with another size. The pool files are read once per job
  (`scripts/common.sh` `pool_mark`).
- **Defaults of a pileup job**, with commit "Pileup on: default change for pileup-on jobs only, drop with `git revert`:
  ATLAS thinned reading and pool limits" applied (it is droppable with `git revert`): `MULTIDET_PILEUP_MIN_POOL=4000`,
  `CMS_PILEUP_MIN_POOL=1500`, `CMS_PILEUP_MAX_FILE_EVENTS=5`, `ATLAS_PILEUP_READ=thin:0.1:1` (a random tenth of the pool
  positions per ATLAS sub-job); values from `ocx-build/pool_reuse/pool_reuse.md` sections 4 and 8. Set only with
  `MULTIDET_PILEUP=1`; an empty value means the default. For a test with a small pool:
  `-e MULTIDET_PILEUP_MIN_POOL=0 -e CMS_PILEUP_MIN_POOL=0 -e CMS_PILEUP_MAX_FILE_EVENTS=0`; `-e ATLAS_PILEUP_READ=seq`
  reads the ATLAS pool in sequence. Without that commit (reverted): sequential reading and no limits. Jobs without pileup
  are the same either way. Lines it touched were edited since, so the revert stops with conflicts: keep the newer lines
  without the four defaults (`ocx-build/review_pileup2/fixes_flip2.md`, "Dropping the defaults").
- **Memory.** About 14.5 GiB for a job of 8 cores (lxplus9110, 200 ttbar events, test pool: ATLAS digitisation 14.4 GiB
  summed over its 4 worker processes, whole job 14.7 GiB; `ocx-build/pileup200/pileup200_results.md`; 14.2 GiB in a
  rerun, `ocx-build/pileup200/rerun_merged.md`). `ATLAS_PILEUP_WORKERS=<n>` sets the number of digitisation worker
  processes (default: `ATLAS_NTHREADS`, 4 in a job of 8 cores); each holds its own cache of pool events. Only 4 was
  measured.
- **Run time.** The whole job takes 1.7 to 1.8 times as long as without pileup (same node, lxplus9110, 200 ttbar events,
  8 cores: 1.73 in `rerun_merged.md`, 1.84 in `pileup200_results.md`); the ATLAS digitisation and the CMS step 2 grow most.
- **mu and reproducibility.** Each ATLAS event's mu is drawn from the MC23e profile with the job's seed; inside each of the
  four beam-spot sub-jobs the values are handed to the events in an order drawn from the seed (the release hands them out
  in rising mu). The last sub-job (34 % of the events) has a lower mean mu (about 48) than the other three (about 57):
  that is the campaign profile. Which pool events and which mu an ATLAS event gets is fixed by the seed, the pool file
  list, the number of events and the order of the events in the simulated HITS file; with more than one thread that order
  follows thread timing, so a repeat gives the same values to other events (with 1 thread a repeat is identical). The CMS
  chain with several streams is likewise not repeatable event by event. `atlas/pileup_record.root` and
  `cms/step2_pileup_record.root` name the pool events each event got.
- **Seeds and events.** Seeds from 1 (0 is refused: Pythia would seed from the clock and cmsRun refuses it), digits only,
  no leading zero; with pileup at most 12,133,486 (CMS engine seeds stay below 900,000,000) and at least 4 events. Refused
  before the generator, exit code 1.
- **Checks.** `condor/job.sh` tells the QA the switch: a pileup job has 21 checks (the 15 of a job without pileup, the
  pileup records and mu of each experiment, the mu plots, `pileup_switch`), and fails if a chain ran otherwise than the
  switch says.

## 4. Tests on x86_64 (NERSC Perlmutter, 2026-11-29)

**Passed.** One seed (ttbar_13p6TeV, seed 150000, 200 events) was run twice through the amd64 image and compared with
the same seed of the Oct06_val1 production (commit 161a960 of `multidetector-dataset`, CMSSW 14_0_25):

| Run | CMSSW | Job | Result |
|---|---|---|---|
| test | 14_0_21 (this repository's pin) | 62225057 | exit 0, 1 h 30 |
| control | 14_0_25 (the pin replaced in a copy of the tarball; nothing else differs) | 62225058 | exit 0, 1 h 30 |
| October | 14_0_25 | Oct06_val1 | reference |

Both jobs: image `multidet-run3:0446a3f-amd64`, podman-hpc, conditions through `MULTIDET_SITE=cdn`, 8 logical CPUs
(4 cores of an AMD EPYC 7713), on the same node at the same time. Outputs and comparison files:
`<scratch>/multidet-run3/ctest_2026-11-29/` (`cmp_*.json`).

**Generator.** The checksums of the generated events equal October's in both runs, and when the generator is run
directly from this repository.

**ATLAS: identical.** Events matched by event number, every numeric branch of `DAOD_PHYSLITE` compared:

| Pair | Branches | Identical in all 200 events | Differing |
|---|---:|---:|---|
| test, control | 1,101 | 1,098 | 3 |
| test, October | 1,092 | 1,089 | 3 |

The three are the same in every pair: the file-internal `index_ref`, and the two members of the element link
`METAssoc_AnalysisMETAux.jetLink` (in about 180 events). They differ between any two runs, also of the same code.
October's file lacks the `CSSKGNeutralParticleFlowObjects` branches, which were added to the chain after it.

**CMS: 14_0_21 and 14_0_25 agree as well as 14_0_25 agrees with itself.** A CMS run with several threads is not
reproducible event by event, so the pairs are compared statistically (`scripts/compare_seeds.py`: for each branch, the
paired difference of the per-event sums and counts, as z):

| Pair | Identical branches | Differing | Events that differ, median per differing branch | Largest \|z\| | \|z\| > 5 |
|---|---:|---:|---:|---:|---:|
| control, October (14_0_25 twice) | 559 | 1,623 | 30 of 200 | 3.06 | 0 |
| test, control (14_0_21, 14_0_25) | 516 | 1,666 | 29 of 200 | 2.95 | 0 |
| test, October (14_0_21, 14_0_25) | 540 | 1,642 | 28 of 200 | 3.47 | 0 |

The first row is the chain's run-to-run level; the other two are at the same level. With about 1,650 branches a
largest |z| near 3.5 is what chance gives. The test has 200 events: it would not see a shift much smaller than the
event-to-event spread divided by 14.

**Resources** (test job; the control is the same within 1%): peak memory of the job 10.7 GiB, scratch at most
1.1 GB and 2,500 files, delivered output 97 MB (keep=std, HepMC3, step logs).

**Step times** (minutes). "Wall" is the whole step; "loop" is first to last event. October's cores per job are not
recorded here, so its columns are for orientation; the test column is the x86_64 number to hold an ARM run against.

| Step | Test wall | Test loop | October wall | October loop |
|---|---:|---:|---:|---:|
| ATLAS gen | 6.8 | 0.2 | 1.3 | 0.2 |
| ATLAS sim | 64.6 | 60.1 | 103.0 | 101.2 |
| ATLAS reco | 13.0 | 7.6 | 9.7 | 7.0 |
| ATLAS deriv | 4.6 | 1.4 | 6.1 | 2.4 |
| CMS sim | 28.7 | 14.7 | 18.0 | 17.0 |
| CMS digi, HLT | 6.8 | 3.8 | 3.9 | 3.3 |
| CMS reco, MiniAOD | 4.1 | 2.0 | 2.4 | 1.5 |
| CMS NanoAOD | 1.8 | 0.3 | 1.0 | 0.4 |

**Start-up.** Every step spent 3 to 14 minutes before its first event, more than in October. The two jobs, which share
nothing but the node, began their first CMS event in the same millisecond: both were waiting for the same files to
arrive in the node's CVMFS cache, which was cold for these releases (the node otherwise runs Run 2 jobs). A new host
will show the same on its first jobs; the loop times do not include it.

**Conditions routes in force.**

- ATLAS: `(serverurl=http://atlascern-frontier.openhtc.io:8080/atlr)(proxyurl=http://v4f.hl-lhc.net:6082)`. The
  server is the CDN, as configured. The proxy is added by the ATLAS setup itself (`addBackupFrontier.sh` of
  ATLASLocalRootBase): its public cache for sites without a squid. So the ATLAS route is that cache in front of the
  CDN, not the CDN alone.
- CMS: the site configuration `config/site/cdn` (`cms.log` prints `SITECONFIG_PATH`), whose only Frontier server is
  `http://cms-frontier.openhtc.io:8080/FrontierProd`.

**Image used, and the reference.** The test ran `0446a3f`. Its delivery is stored in `reference/x86_64` (with the
HepMC2 file added and three intermediate files left out, `reference/README.md`), next to the three comparison files of
this section; `containers/run3/acceptance.sh` compares any later run with it. Later images were checked on NERSC with
the generator-only steps of that script: exit 0, the reference's checksums, both with the image's own generator and
with `GEN_INPUT_DIR`.

## 5. ARM acceptance test (not yet run)

Nothing has run on ARM hardware. What has been checked without it: every path of the aarch64 pins exists on CVMFS,
the arm64 image holds aarch64 packages only, and the main binaries of the identically built Run 2 arm64 image ran
under an ARM emulator on a NERSC login node (2026-11-28). The chain itself needs a real ARM host.

**Host.** One ARM machine with Enterprise Linux 9, 8 cores, 32 GB of memory, 100 GB of disk and outbound HTTP.
On AWS: a Graviton instance such as `m7g.2xlarge` with an AlmaLinux 9 aarch64 AMI. A Graviton vCPU is a physical
core, where an x86 vCPU is one of a core's two threads; keep that in mind when comparing prices.

**What the host needs from here:** a clone of this repository, nothing else. The clone holds the image recipe, the
x86_64 reference seed (`reference/x86_64`, 66 MB) and the test script. The image is built on the host, natively.

**Steps.** `containers/aws/host-setup.sh` is a draft that has never run: read its header, and expect to adjust it.

    # 1. host: scratch, CernVM-FS, podman (as root), and git
    sudo bash containers/aws/host-setup.sh && sudo dnf -y install git
    # 2. the image of the commit checked out, for this host's architecture: multidet-run3:<commit, 7 digits>
    containers/run3/build.sh HEAD
    # 3. the test: generator only (a minute), a full seed on the x86_64 run's generated events, a full seed with
    #    this host's own generator, and the comparison of both with the x86_64 reference. About 3.5 hours on 8 cores.
    containers/run3/acceptance.sh
    # or step by step:  containers/run3/acceptance.sh gen ; ... same_events ; ... own_gen ; ... compare

The script works in `/scratch/multidet-run3-test` (`WORK`): `out/<step>/ttbar_13p6TeV/seed150000`, `logs/`, and the
comparisons `cmp_<step>_vs_x86_64.json` with their tables in `logs/cmp_<step>.txt`. Its header lists the variables.
The steps are the image's ordinary interface (Section 3), nothing special to the test:

| Step | What runs |
|---|---|
| `gen` | `JOB_STEPS=gen`: Pythia on this host. Are the events the x86_64 ones? |
| `same_events` | The full chain on the reference's generated events (`GEN_INPUT_DIR`): identical input to both architectures |
| `own_gen` | The full chain with this host's own generator: how a production would run |
| `compare` | `scripts/compare_seeds.sh` of the two full seeds against `reference/x86_64`, run through the image |

**What to look for.**

1. The first line of each run names the aarch64 pins:
   `host aarch64: pins aarch64: LCG_110/aarch64-el9-gcc14-opt, Athena 25.0.72, CMSSW_14_0_21/el9_aarch64_gcc12`.
   If the preflight stops instead, its message says what is missing (a CVMFS repository, or user namespaces).
2. `gen`: the script prints whether the generated events are identical to the reference's (`30abdcd2...`,
   `524e0c8c...`). Identical: the generator is architecture-independent and `same_events` adds nothing over
   `own_gen`. Different: expected to be possible, because compilers contract floating-point operations differently
   on ARM; `same_events` then gives the like-for-like comparison of the detector chains, and `own_gen` can only be
   compared statistically.
3. `same_events` and `own_gen`: exit code 0; `atlas.log` names platform `aarch64-el9-gcc15-opt`, `cms.log` names
   `CMSSW_14_0_21 (el9_aarch64_gcc12)`; 200 events in `DAOD_PHYSLITE` and in `step4_nano.root`.
4. `compare`, for `same_events`: simulation on another architecture is not expected to be identical event by event.
   The measure is the list of flagged branches (paired |z| > 5): compare it with the same list for x86_64 against
   x86_64 in Section 4 (`reference/x86_64/comparisons`), which is the chain's own run-to-run level.
5. The step times, against the x86_64 column of Section 4: with the instance price they give the cost per event.

**Not covered by this test:** other cards (particle guns, minimum bias), more than one job per host, AWS Batch, and
output storage. A CVMFS-free image (the releases copied into the image with `cvmfs_shrinkwrap`) is not built.

## 6. Open items

1. The ARM acceptance test of Section 5, when an ARM host exists.
2. `containers/aws/host-setup.sh` has never run; neither has rootless podman with a CernVM-FS bind on EC2, nor a
   native build of the image on an ARM host (the arm64 image was cross-built on NERSC).
3. Whether a production needs the CVMFS-free image depends on the target platform.
4. The CMS chain seeds `g4SimHits` and `VtxSmeared` per seed (both in step 1) but not the digitisation streams of
   step 2, which keep the CMSSW defaults in every seed. This is as in `multidetector-dataset` at the imported commit
   and is not changed here; whether to seed them (as commit 39d3067 did for the Run 2 chain) is a physics decision.
5. This repository has no remote; nothing is pushed.

## 7. The self-contained image (no `/cvmfs`, no network)

State on 2026-12-11: the tools exist and are tested on toy images; **the image itself has not been built yet**.

The image holds the releases as plain directories at their `/cvmfs` paths, the conditions as local files, and the
prebuilt generator and CMSSW work area. Its tag is `multidet-run3:<commit, 7>-sc-<arch>` (`amd64` or `arm64`). The
interface is that of Section 3; nothing is bound but the two directories the job writes:

    docker run --rm --network none -v <out>:/out -v <scratch>:/scratch multidet-run3:<tag> \
        ttbar_13p6TeV 150001 5 /out/ttbar_13p6TeV/seed150001 keep=std hepmc=1

No extra privilege, no user namespaces, no apptainer. On a host where SELinux is enforcing (`getenforce`; lxplus is
one) the run needs one more option, which podman and docker both have, or the two bound directories cannot be
written and the entry point stops with exit code 2:

    podman run --rm --network none --security-opt label=disable -v <out>:/out -v <scratch>:/scratch multidet-run3:<tag> ...

`zstd -dc <archive> | docker load` gives the image the name `multidet-run3:<tag>`. In podman the same archive
loads as `docker.io/library/multidet-run3:<tag>`, which `podman run multidet-run3:<tag>` finds.

| File (`containers/run3/selfcontained/`) | What it is |
|---|---|
| `trace.sh`, `mklist.py` | Trace a job, and make from the traces the lists of what to copy from CVMFS |
| `conditions.sh` | The conditions as local files (a verified set with `SHA256SUMS`) |
| `build.sh` | Builds the image on one node from the lists and the conditions set; `--help`, `--dry-run` |
| `check.sh` | Is a job that ran in the image missing a file, downloading, or connecting? |
| `accept.sh` | The acceptance steps A1 to A6 for a built image; exit code 0 only if all pass |
| `tests/test_selfcontained.py` | Tests of the above on fake trees and with a podman that runs nothing |

Building (x86_64): `build.sh --dry-run -l <lists> -c <conditions set>` prints every command and the free space the
build needs (lines `space:`; 72.1 GB for the lists `ocx-build/lists_x86_64_v2` in the dry run of 2026-12-11 on
lxplus988, also with the archive on the same disk). The lists, the conditions set and the work directory must be on a
disk of the build node. Stage images are named after what they were made from, so a build after a change of the lists,
the conditions or the commit does not reuse an old stage, and a build that stopped is continued by running the same
command again.

The stages, in this order, each made in a container of the image before: `base` (the pinned rootfs), one per layer of
the lists (copied from CVMFS: 36.0 GB of the 38.5 GB), `prebuilt` (`gen_hepmc` and the CMSSW work area, built from files
of the repository), `final` (the conditions set, the repository tarball, the entry point). A commit that changes what
`prebuilt` is built from (`gen/`, `cms/build.sh`, `cms/HepMCTools/`, `config/versions.env`, `scripts/common.sh`, the last
of which every pileup change touches) makes `prebuilt` and `final` again; any other commit `final` only; neither copies
anything from CVMFS again (unless `config/versions.env` pins another rootfs: then every stage). A change of the lists makes the layers again from the first changed one up, then `prebuilt`
and `final`. The layers and `prebuilt` write disjoint paths (`/cvmfs`; `/opt/multidet`), so the order does not change
what the image holds (`build.sh` header, "Order").

A path on CVMFS that no ordinary user can read (no read bit for others, owner not the build user: the eight editor swap
files of mode 0600 in two ATLAS GroupData directories that stopped the first build at `atlas-3-data` on 2026-12-14) is left
out of its layer and listed, with mode, owner (as the rootless build container sees it: 65534) and type, in the build log
and in `/opt/multidet/cvmfs_skipped/<layer>.txt` in the image (empty when none). Any other error of `tar` stops the layer.
