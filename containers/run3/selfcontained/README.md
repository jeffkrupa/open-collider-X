# multidet-run3: the self-contained ATLAS + CMS simulation image

**Status 2026-12-11: the image has not been built yet.** Every number below was measured with the same chain
outside the image, on the machine named with it (sources [A] to [H] at the end). `PLACEHOLDER` marks what only the built image
can tell. GiB = 2^30 bytes; kB, MB, GB = 10^3, 10^6, 10^9 bytes.

## What this is

The image simulates N proton-proton collisions ("events") at CERN's LHC the way two of its experiments, ATLAS and CMS, do in
production: a generator program makes the collisions, then each experiment simulates its detector, turns that into detector
signals (*digitisation*) and finds the particles again (*reconstruction*). It holds both experiments' software and calibration
data (*conditions*), so it runs with no network, no `/cvmfs` and no extra privileges; there is one image for x86_64 (40.4 GB
unpacked) and one for aarch64 (34.6 GB) [H].

## Load and run

```bash
zstd -dc PLACEHOLDER.tar.zst | docker load      # PLACEHOLDER: archive name. It prints the image's name
IMAGE=multidet-run3:PLACEHOLDER-sc-amd64         # that name: multidet-run3:<commit, 7 characters>-sc-amd64 (aarch64: -sc-arm64)
mkdir -p /data/out /data/scratch                 # any local disk
docker run --rm --network none --cpus 8 -v /data/out:/out -v /data/scratch:/scratch \
  "$IMAGE" ttbar_13p6TeV 150000 200 /out/ttbar_13p6TeV/seed150000 keep=aod > job.log 2>&1
echo "exit code $?"                              # follow a running job with: tail -f job.log
```

Arguments: process, seed, number of events, final directory (a path inside the container), keep level. `ttbar_13p6TeV` (pairs
of top quarks, a busy, typical collision) is the benchmark. The job works in `/scratch` and copies its results to the final
directory at the end. Under docker it runs as root, so the files in `/data/out` belong to root.

| Knob | How |
|---|---|
| Cores | `--cpus N` (the job reads the container's CPU quota) or `-e MULTIDET_CPUS=N` (wins over the quota). With neither it takes every CPU it sees. With 8 or more, ATLAS and CMS run side by side with 4 threads each: **one job never uses more than 8 cores**; fill a larger machine with several containers, each with its own seed and final directory. Below 8: ATLAS, then CMS, each with all cores (not measured). |
| Keep level | 5th argument: `min`, `aod`, `std`, `all`. Measured without pileup on lxplus9110 [C]: `min` 0.12, `std` 0.39, `all` 3.5 MB per event; `aod` `PLACEHOLDER`. |
| Pileup | Off. Pileup is the extra collisions that happen at the same time as each event in real LHC running. `-v <pool>:<dir> -e MULTIDET_PILEUP=1 -e MULTIDET_PILEUP_POOL=<dir>` turns it on, but needs a pool of pre-simulated collisions that is not in the image (see Limits; `docs/CONTAINERS.md`, "Pileup"). |

- SELinux enforcing (`getenforce` prints `Enforcing`): add `--security-opt label=disable`; without it the bound directories
  cannot be written and the job stops at once with exit code 2. Do not use `:z` on the binds instead: it relabels host files.
- podman: `zstd -dc ... | podman load`, then the same `run` line with `podman` (the image is `docker.io/library/multidet-run3:<tag>`).
- This file is in the image: `docker run --rm --entrypoint cat "$IMAGE" /opt/multidet/README.md`.

## What a correct run looks like

While it runs, `job.log` shows (shortened; the format of runs [A] and [E]):

```
[multidet-run3] site offline: CMS_SITE=offline                (4 such lines: calibration data from the image)
[multidet-run3] host x86_64: pins x86_64: LCG_110/x86_64-el9-gcc14-opt, Athena 25.0.72, CMSSW_14_0_21/el9_amd64_gcc12
[multidet-run3] image: tag=... commit=... built=... host=x86_64
[multidet-run3] repository: commit: ...; ttbar_13p6TeV seed 150000 n 200 -> /out/ttbar_13p6TeV/seed150000 keep=aod hepmc=0; cpus 8; ...
klist: No credentials cache found (filename: ...)            (harmless)
[run_all] process=ttbar_13p6TeV seed=150000 nevents=200 arch=x86_64 steps='gen atlas cms'
wrote 200 events to events.hepmc3 / .hepmc2
30abdcd2161ad9d2...  .../gen/events.hepmc3                    (then quiet for most of the job)
[run_all] CMS done
[run_all] ATLAS done
[qa] PASS steps_exit_status: ...                              (15 such lines)
[qa] 15/15 checks passed; wrote .../timing.json and .../qa/
[job] delivered to /out/ttbar_13p6TeV/seed150000
[job] done rc=0 at ...
```

At the end: exit code 0, and in the final directory (keep=aod, as listed in `condor/job.sh` and delivered by a 5-event run [G];
sizes for 200 events without pileup [A]):

| File | What | Size |
|---|---|---|
| `atlas/AOD.pool.root`, `cms/step3_reco.root` | reconstructed events, ATLAS and CMS (AODSIM) | 131 kB per event; CMS `PLACEHOLDER` |
| `atlas/DAOD_PHYSLITE.out.pool.root`, `cms/step4_nano.root` | analysis files, ATLAS and CMS (NanoAOD) | 80 and 35 kB per event |
| `timing.json`; `qa/checks.json`, `qa/physics.png`, `qa/timing.png` | measurements; checks and plots | 6 kB; 0.2 MB [E] |
| `atlas.log`, `cms.log`, `PROVENANCE`, `gen/`, `atlas/*.sh`, `cms/*.sh`, `cms/*_cfg.py` | summaries, commit, generator settings and checksums, the exact commands | small |

A failed job also delivers the step logs, `atlas/log.*` and `cms/log.*`.

`timing.json`, the fields that matter. A step `<S>` is `gen`, `atlas.1_gen` (read the generated events), `atlas.2_sim`
(detector simulation), `atlas.3_reco` (digitisation and reconstruction), `atlas.4_deriv` (analysis file), `cms.1_gensim` (read
and simulate), `cms.2_digiraw` (digitisation), `cms.3_reco`, `cms.4_nano`.

| Field | Meaning |
|---|---|
| `job_wall_s`, `cpus_used`, `concurrency` | whole job, seconds; cores; `concurrent` (ATLAS beside CMS) or `sequential` |
| `<S>.wall_s`, `<S>.wall_s_per_event` | one step |
| `<S>.startup_s`, `<S>.loop_s` | before its first event (loading software and calibration data); its event loop |
| `<S>.cpu_s`, `<S>.threads`, `<S>.cpu_efficiency` | user + system CPU seconds; threads; `cpu_s / (wall_s x threads)` |
| `<S>.peak_rss_kb`, `atlas.<step>.peak_pss_kb` | memory (KiB) of the largest single process; of an ATLAS step summed over its processes |
| `job_peak_mem_estimate_kb` | the job's peak memory added up from the steps; misses what runs around them (13.70 GiB against 14.18 measured [D]) |
| `<S>.out.<file>.bytes_per_event` | output size |
| `machine.*` | CPU model, logical CPUs, CPU quota, memory limit, host name |
| `events_atlas`, `events_cms`, `run_all_rc` | events in the two analysis files (must be N); exit code of the chain |

`qa/checks.json`: 15 checks, all `"passed": true` in a correct run.

- `steps_exit_status`: every step ended with 0
- `atlas_output_opens`, `cms_output_opens`: both analysis files open
- `events_generated`, `events_atlas`, `events_cms`: N events generated, N in each analysis file
- `atlas_collections`, `cms_collections`: the expected objects are stored (tracks, energy clusters, particles, jets, vertices)
- `same_event_numbers`, `event_numbers_unique`: both experiments hold the same events, none twice
- `atlas_finite`, `cms_finite`: no NaN or infinite value
- `atlas_not_empty`, `cms_not_empty`: events have tracks or energy clusters
- `timing_complete`: every timing field is filled

| Exit code | Meaning |
|---|---|
| 0 | the chain ran, every check passed, the results are in the final directory |
| 2 | refused at the start, nothing ran: a wrong argument, a directory that cannot be written, an incomplete image, a pileup switch or pool refused (`MULTIDET_PILEUP`, `MULTIDET_PILEUP_POOL`, the pool limits); the message says which |
| 1 | a step failed, or the seed, process or event count was refused before the generator; what exists is delivered, with the step logs. A step killed for lack of memory shows `exit_status` 137 in `timing.json` |
| 50 | the chain finished but a check failed (or the checks could not run); everything is delivered, with the step logs |
| 100, 101, 150 | 100 + one of the above: the copy to the final directory failed; results left in `/data/scratch/multidet_<process>_seed<seed>_*/keep/` |
| other | not the job's own: docker stopped the container (128 + signal, 137 = killed); partial work stays in `/data/scratch` |

## Reference numbers

200 ttbar events, seed 150000, 8 cores, one run per column, all on shared machines. Step times in minutes.

**x86_64**

| | A: lxplus988 | B: NERSC Perlmutter | C: lxplus9110 | D: lxplus9110, pileup |
|---|---|---|---|---|
| CPU, cores for the job | AMD EPYC-Turin, 8 of 16 | AMD EPYC 7713, 8 = 4 cores x 2 threads | AMD EPYC-Genoa, 8 of 16 | as C |
| how it ran | as the image (its system files, offline calibration, no network), software from `/cvmfs`, under `strace` | an earlier image, software from `/cvmfs` (empty cache), calibration over the network | software from `/cvmfs`, calibration over the network | as C, pileup from a test pool |
| ATLAS 1_gen / 2_sim / 3_reco / 4_deriv | 0.9 / 31.9 / 6.7 / 3.0 | 6.8 / 64.6 / 13.0 / 4.6 | 1.0 / 49.7 / 5.8 / 3.9 | 0.9 / 49.4 / 48.4 / 5.7 |
| CMS 1_gensim / 2_digiraw / 3_reco / 4_nano | 5.9 / 1.6 / 1.1 / 0.4 | 28.7 / 6.8 / 4.1 / 1.8 | 9.3 / 2.2 / 1.8 / 0.6 | 9.1 / 18.8 / 5.5 / 0.7 |
| **whole job** | **42.9 min** | **1 h 30** | **60.9 min** | **105.1 min** |
| per event | 12.9 s | 27 s | 18.3 s | 31.5 s |
| CPU efficiency (CPU time / (8 x whole job)) | 0.46 | 0.46 | 0.51 | 0.57 |
| peak memory, whole job | not measured | 10.7 GiB | 7.3 GiB | 14.2 GiB |
| largest single process | 4.6 GiB | 4.6 GiB | 4.3 GiB | 6.4 GiB |
| AOD / DAOD_PHYSLITE / NanoAOD, kB per event | 131 / 80 / 35 | not kept / 80 / 35 | 131 / 80 / 35 | 333 / 208 / 103 |

**aarch64**

| | E: lxplus936, offline | F: lxplus936, network |
|---|---|---|
| CPU, cores for the job | Neoverse-N1, 8 of 10 | as E |
| how it ran | as A | as A, calibration over the network |
| ATLAS 1_gen / 2_sim / 3_reco / 4_deriv | 2.9 / 66.1 / 9.9 / 7.3 | 1.6 / 65.5 / 8.7 / 7.9 |
| CMS 1_gensim / 2_digiraw / 3_reco / 4_nano | 11.4 / 2.9 / 2.7 / 0.8 | 11.3 / 2.9 / 2.5 / 0.8 |
| **whole job** | **86.7 min** | **84.1 min** |
| per event | 26.0 s | 25.2 s |
| CPU efficiency (CPU time / (8 x whole job)) | 0.48 | 0.49 |
| peak memory, whole job | not measured; ran inside a 17.0 GiB limit | not measured |
| largest single process | 4.6 GiB | 4.6 GiB |
| AOD / DAOD_PHYSLITE / NanoAOD, kB per event | 131 / 81 / 35 | 131 / 81 / 35 |

Pileup on aarch64 (lxplus936, 8 cores, test pool, sequential reading) [I]: 200 events in 152.6 min (1.75 times the no-pileup job;
1.45 times the x86_64 pileup job D), ATLAS 3_reco 73.2 min, CMS 2_digiraw 22.6 min, peak memory 14.6 GiB whole job, inside a
16.98 GiB limit. Disk: scratch held at most 1.1 GB in 2,500 files [B]. Only the built image can give, per
architecture: archive size `PLACEHOLDER` GB; disk used by `docker load` `PLACEHOLDER` GB; `docker load` time `PLACEHOLDER` min;
start-up inside the image (`startup_s` of each step, container start to first event) `PLACEHOLDER`; this job in the image on a
named machine `PLACEHOLDER`; whole-job memory in the image `PLACEHOLDER`; keep=aod output per event `PLACEHOLDER`.

## What is normal

- **Values differ from run to run, distributions do not.** ATLAS: two runs on one machine are bit-identical except three
  bookkeeping entries (`index_ref` and the two members of `METAssoc_AnalysisMETAux.jetLink`) [A]; between two CPU models, 10
  neural-network scores (`GN2v01_*`, `GN2Xv01_*`, `QGTransformer_ConstScore`, `GNTauScoreSigTrans_v0prune`) also differ, by at
  most 4e-5 relative [A]. CMS with 4 threads is not repeatable event by event: about a quarter of its quantities are
  bit-identical and none differs by more than chance (no |z| above 5) [A, E].
- **Generated events**: seed 150000, 200 events gave `30abdcd2161ad9d2...` on both x86_64 CPU models [A, B] and
  `da126e9663f31206...` on aarch64 [E, F]. The two architectures give the same events, rounded differently (median 1.4e-12
  relative) [F]. Report another checksum; it is not by itself a failure (outside the image, two x86_64 machines differed in
  the last digit of momenta in 101 of 200 events [C]).
- **ATLAS sets the length of the job.** With 8 cores CMS is done after 9 to 18 minutes [A, C, E] and its 4 cores wait; the
  ATLAS detector simulation alone takes 72 to 82 % of the job [A, B, C, E]. Hence a CPU efficiency of about 0.5.
- **Timing on shared machines varies by a few per cent**: two pileup runs on one node agreed within 2 % in every step longer
  than a minute [D]; E and F within 4 % in six of eight steps. Machines differ far more: the simulation steps ran about 1.6
  times slower on lxplus9110 than on lxplus988 (C against A).
- **Calibration from files is slower**: ATLAS 3_reco +1.2 min on aarch64 (E against F), nearly all of it reading the
  calibration database files [E]; +2.1 min on x86_64 against a run on the same node over the network [A], cause not checked.

## Limits and known issues (2026-12-11)

- The image has never been built or run; all numbers come from the same chain outside it.
- Pileup is off by default (`MULTIDET_PILEUP=0`). The image holds no pool; only a test pool exists (2 x 250 events per experiment). Pileup jobs have run outside an image, on
  x86_64 and on aarch64 (200 events each [D, I]); none in an image.
- With pileup the job needed 14.2 to 14.7 GiB at 8 cores [D]; it never ran under a memory limit near that.
- Seeds: from 1, digits only, no leading zero (seed 0 never worked and is refused since commit "scripts/common.sh: check_seed refuses seed 0, which never worked"); with pileup at most 12,133,486 and at least 4 events; anything else is refused with exit code 1.
- The same seed gives the same generated events: give every job its own seed.
- One job uses at most 8 cores; fewer than 8 has not been measured.
- A, E and F ran under `strace`, which slows file access; B started each step on an empty software cache (3 to 14 min).
- Only `ttbar_13p6TeV` has 200-event numbers; ten other processes passed 5-event runs on aarch64, offline [E].

## If it fails

Send to `<contact>`:

1. the exit code and the whole `job.log`;
2. the machine: instance type, `lscpu`, `free -g`, `df -h /data/out /data/scratch`, `docker version` (or `podman version`);
3. the final directory without the large files: `tar czf report.tgz --exclude='*.root' -C /data/out ttbar_13p6TeV/seed150000`
   (`timing.json`, `qa/`, `atlas.log`, `cms.log`, and the step logs, which a failed job delivers; for a run that passed but
   looks wrong, run it again with `-e KEEP_LOGS=1`);
4. for exit codes 100 and above, the same from `/data/scratch/multidet_<process>_seed<seed>_*/keep/`. For exit code 2, `job.log` is enough.

## ALTERNATIVE TEXT, NOT TRUE WHILE THE DEFAULT IS 0: if pileup becomes the default

> Replaces the pileup lines above only once the default changes. Pending decision; nothing below is in the image.
>
> - Pileup is on by default (the one default in `scripts/common.sh` set to 1); `-e MULTIDET_PILEUP=0` turns it off. Pool:
>   `PLACEHOLDER` (in the image at `PLACEHOLDER`, or bound with `-v <pool>:<dir> -e MULTIDET_PILEUP_POOL=<dir>`), size
>   `PLACEHOLDER` GB. A missing, unreadable or empty pool, or a setting other than 0 or 1, stops the job at the start with
>   exit code 2.
> - Pool limits, checked at the start from the pool's `pool_manifest.txt`, with commit "Pileup on: default change for
>   pileup-on jobs only, drop with `git revert`: ATLAS thinned reading and pool limits" applied (it is droppable with
>   `git revert`; without it: no limits, sequential reading): at least 4,000 ATLAS and 1,500 CMS events, CMS
>   files of at most 5 events; the ATLAS pool is read thinned (`ATLAS_PILEUP_READ=thin:0.1:1`). For a small test pool:
>   `-e MULTIDET_PILEUP_MIN_POOL=0 -e CMS_PILEUP_MIN_POOL=0 -e CMS_PILEUP_MAX_FILE_EVENTS=0`. A pool without a manifest
>   (or with a file that its manifest does not cover) is refused at the start with exit code 2; `pileup/pool_manifest.sh
>   <pool>` writes one.
> - Cost, x86_64, lxplus9110, 8 cores, test pool [C, D]: whole job 1.73 times longer (1.84 in an earlier run); ATLAS 3_reco
>   8.3 times, CMS 2_digiraw 8.4 times. Memory 14.2 to 14.7 GiB with 4 ATLAS digitisation workers (`ATLAS_PILEUP_WORKERS`,
>   default 4 at 8 cores; other values not measured); give a job at least `PLACEHOLDER` GiB. aarch64 (lxplus936) [I]: 1.75 times
>   longer than without pileup, 14.6 GiB.
> - Seeds from 1 to 12,133,486, at least 4 events. Reconstructed and analysis files 2.5 to 4.5 times larger; three more
>   files: `atlas/pileup_record.root`, `cms/step2_pileup_record.root`, `cms/pileup_files.txt`.
> - 21 checks instead of 15 (`[qa] 21/21 checks passed`): the two record files, the pileup per event against its target
>   distribution in each experiment (a correct job fails one of these with probability below 1e-5), the mu plots, and
>   `pileup_switch` (every chain ran with pileup, as asked).
> - With more than one thread the same seed gives the same pileup values to other events in each run (the order of the
>   simulated events decides); the record files name the pool collisions each event got.

## Sources

`<results>` is the project's results directory `ocx-build` on CERN EOS (ask `<contact>`).

- [A] `<results>/s1b/` (`timing.json`, `launch.log`, `cmp_ref_vs_s1b.txt`, `cmp_s1a_vs_s1b.txt`): lxplus988, 2026-12-10/11,
  commit e380467, keep=std; node load 5.8 at the start, 30 at the end. The network run of the last bullet of "What is normal"
  is `<results>/s1a/`.
- [B] `reference/x86_64/` (README and step logs; CPU efficiency from their `time -v` blocks over 8 x 5,400 s) and
  `docs/CONTAINERS.md` section 4: Perlmutter job 62225057, 2026-11-29, image `multidet-run3:0446a3f-amd64`.
- [C] `<results>/pileup200/rerun/nopu2/timing.json` and `rerun_merged.md` 3a: lxplus9110, commit b2bb104. Memory, keep
  sizes, "101 of 200": `pileup200_results.md` (memory measured on an earlier job on the same node, commit e29547d) and the
  header of `condor/job.sh`.
- [D] `<results>/pileup200/rerun/run3/timing.json` and `rerun_merged.md` 3b: lxplus9110, commit f6b94be, test pool of
  2 x 250 events. 14.7 GiB and the 2 % agreement: runs 1 and 2 in `pileup200_results.md`.
- [E] `<results>/arm_offline/arm_offline_results.md` and run `off200` in `runs_small_files.tar.zst`; slower reconstruction:
  `conditions_read_time.md`. lxplus936, commit dd59025.
- [F] `<results>/arm_native/arm_native_results.md` and `n200/timing.json`: lxplus936, commit 811f03e.
- [G] run `ttbar_aod` (5 events) in `<results>/arm_offline/runs_small_files.tar.zst`.
- [H] `<results>/arm_offline/rule_change.md`: 40.42 and 34.63 GB.
- [I] `<results>/arm_pileup/arm_pileup_results.md` and `pu200seq/timing.json`: lxplus936, commit d98bdbe, test pool of 2 x 250
  events made on x86_64, `ATLAS_PILEUP_READ=seq`; the no-pileup ratio uses the ARM 200-event job of the acceptance test.

Where sources disagree: E and F took 5,200 and 5,048 s by `timing.json` (inside the job) and 5,227 and 5,076 s by their
launcher (around it); the tables use the first. The peak memory of a job without pileup is 10.7 GiB in B and 7.3 GiB in C,
measured in different ways on different machines; not reconciled.
