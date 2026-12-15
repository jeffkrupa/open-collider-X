# Pileup pools at NERSC Perlmutter

The commands to make the pileup pool at NERSC: at least 10,000 minimum-bias events, each simulated once in ATLAS and once in
CMS. Each event is simulated once per detector, and the same generated events go to both detectors. The result is one
directory, which `MULTIDET_PILEUP_POOL` takes for both chains: ATLAS HITS packed for reading
(`ATLAS_HITS_PACKING=readback`) and CMS GEN-SIM in files of 3 events (ZSTD). It is about 5.0 GB per 10,000 events
(`ocx-build/pool_reuse/pool_reuse.md` section 8.5).

- **Pool jobs.** `pileup/nersc_pool.sbatch` runs a Slurm array. Task *i* runs `pileup/build_pool.sh <card> <200001+i> 1000`
  inside the Run 3 job image, with podman-hpc and `/cvmfs` from the host.
- **Finishing step.** `MODE=finish` runs it. It checks every task, repacks CMS, checks the manifest and prints the totals.
- **Copy.** `MODE=copy` copies the result to EOS.

The options are described in the header of `pileup/nersc_pool.sbatch`.

**Tested on lxplus988 only. Nothing here has run at NERSC.** The lxplus test used rootless podman with `-v /cvmfs`
instead of `podman-hpc --cvmfs`: 2 tasks of 5 events with `minbias_inelastic_13p6TeV`, the skip and refuse paths, the
finishing step, and the copy to EOS with a Kerberos ticket (results:
`ocx-build/nersc_pool/nersc_pool_results.md`). The following are **untested**:
- podman-hpc with `--entrypoint`;
- the time per task and the time of the finishing step at NERSC;
- the copy from NERSC (network, EOS token).

## 0. The card

The image runs only cards that are in its repository (`config/pythia/<card>.cmnd` at the commit it was built from).
The pool card is **`minbias_inelastic_cp5_13p6TeV`** (inelastic minimum bias with CMS's CP5 tune), decided on
2026-12-15. The Monash-tune card `minbias_inelastic_13p6TeV` is also in `config/pythia/` and is the alternative: use it
by setting `CARD=minbias_inelastic_13p6TeV` in section 2.

- **Physics of the card.** CP5 is CMS's Run 3 setting: pythia8CommonSettings + CP5 from CMSSW_14_0_21, PDF NNPDF3.1 NNLO
  through LHAPDF (`NNPDF31_nnlo_as_0118`).
- **ATLAS.** ATLAS's own MC23 pileup uses its A3 tune, so the ATLAS pileup made from this pool uses CMS's tune. This is a
  known difference, accepted on 2026-12-15.
- **Mu profiles.** They do not depend on the card; they are applied at mixing: ATLAS preset `Campaigns.MC23e`, mean mu
  54.07 (`atlas/run_atlas.sh` lines 67-75); CMS scenario `2024_25ns_RunIII2024Summer24_PoissonOOTPU`
  (`cms/run_cms.sh` line 103).

## 1. The image (Perlmutter login node, once per commit)

This branch is not pushed. Get the commit to NERSC either by pushing the branch, or by
`git bundle create ocx.bundle aws-selfcontained` on lxplus, copying the bundle over and running
`git fetch ocx.bundle aws-selfcontained` in the NERSC clone.

```
cd ~/open-collider-X && git checkout <commit>       # the commit that has this file (and the card)
containers/run3/build.sh HEAD                        # podman-hpc: tags multidet-run3:<7 digits>, migrates it for the compute nodes
```

## 2. Submit: 10,000 events per detector

```
export IMAGE=multidet-run3:$(git rev-parse --short=7 HEAD) CARD=minbias_inelastic_cp5_13p6TeV \
       POOL_BASE=$PSCRATCH/multidet-pool/minbias_pool_v1 NTASKS=10
sbatch -A <account> --array=0-$((NTASKS-1)) pileup/nersc_pool.sbatch
```

- **Exports.** Keep them the same for every command below: the finishing step and the copy find the pool through
  `POOL_BASE`, and the copy names the tar after its last part (`minbias_pool_v1.tar`).
- **A larger pool.** Change `NTASKS` and nothing else: `NTASKS=20` gives 20,000 events.
- **Per task.** 1,000 events, pool seed 200001 + *i*. Seeds 200001 and up are reserved for pools: no signal seed may be
  one of them (`pileup/build_pool.sh` header).
- **Resources.** Each task runs in the shared QOS with 8 logical CPUs (4 cores) and 15.2 GB of memory.
- **Time.** Projected at 1.2 to 1.7 h per task (P1 on lxplus9110, x1.3 for Perlmutter). The limit is set to 6 h; the shared
  QOS allows up to 48 h. For scale: a 5-event task took 160 s on lxplus988 (start-up included).
- **Charge.** About 1/32 of a node per task. The 10 tasks come to roughly 0.5 node-hours, which is a projection.

## 3. Watch

```
squeue --me
sacct -j <jobid> --format=JobID%20,State,Elapsed,ExitCode
ls $POOL_BASE/jobs/*/nersc_pool.done | wc -l        # tasks complete
tail $POOL_BASE/jobs/seed200001/atlas.log           # one task's ATLAS chain
```

Each task writes a log, `nersc_pool_<jobid>_<i>.out`, in the directory you submitted from.

**A failed task** leaves `$POOL_BASE/jobs/seed<S>/` without `nersc_pool.done`. That directory is refused, never
overwritten. To recover:

1. Read the task's `.out` file and its `atlas.log` and `cms.log`.
2. Remove the directory with `rm -rf $POOL_BASE/jobs/seed<S>`.
3. Resubmit that task: `sbatch -A <account> --array=<i> pileup/nersc_pool.sbatch`.

Resubmitting the whole array is also safe, because complete tasks exit at once.

**A killed task** can leave a directory under `$POOL_BASE/scratch/`. That directory can be removed once no task is running.

## 4. Finish

Run this after every task is complete, with the same exports as in step 2.

```
MODE=finish sbatch -A <account> -J nersc_pool_finish -o nersc_pool_finish_%j.out pileup/nersc_pool.sbatch
```

The finishing step does the following, in order:

1. It refuses unless all `NTASKS` tasks are complete and `jobs/` holds nothing else.
2. It reads the identities back from every pool file (`pileup/pool_ids.py`) and checks that no identity appears in two tasks.
3. It repacks CMS into files of 3 events (`pileup/split_cms_pool.sh`, ZSTD), about 3,340 files for 10,000 events.
4. It checks the manifest the way the pileup preflight reads it, and runs `check_pileup` with the pool limits of a pileup
   job.
5. It prints a line `[nersc_pool] TOTAL atlas 10000 events in 10 files, ... GB; cms 10000 events in 3340 files ...`.

It exits 0, or 1 with the reason. Expect about 1 to 2 h; that is projected from the split tool's 0.8 s per file on
lxplus950. The result is `$POOL_BASE/pool/`, and its `nersc_pool_summary.txt` records what was made (card, seeds, image,
commit). `$POOL_BASE/jobs/` can be deleted after the copy. The ATLAS files in `pool/` are hard links, so they stay.

## 5. Copy to CERN EOS (untested from NERSC)

**First, an EOS token.** Make it on lxplus as the owner of the directory. Only the owner of the directory can issue one: another account was
refused (`you cannot issue tokens`). Then copy it to NERSC:

```
mkdir /eos/user/<u>/<user>/<dir>
EOS_MGM_URL=root://eoshome-<u>.cern.ch eos token --path /eos/user/<u>/<user>/<dir>/ --permission rwx --tree \
    --expires $(( $(date +%s) + 7*86400 )) > ~/private/eos_pool_token
scp ~/private/eos_pool_token perlmutter.nersc.gov:.eos_pool_token
```

**Then, at NERSC,** with the exports of step 2:

```
MODE=copy EOS_DEST=root://eoshome-<u>.cern.ch//eos/user/<u>/<user>/<dir> EOS_TOKEN_FILE=$HOME/.eos_pool_token \
  sbatch -A <account> -t 02:00:00 -J nersc_pool_copy -o nersc_pool_copy_%j.out pileup/nersc_pool.sbatch
```

This packs `pool/` once into `$POOL_BASE/ship/<name>.tar`, where `<name>` is the basename of `POOL_BASE`, and writes
`<name>.tar.sha256` next to it. It then copies both files with xrdcp from the image and compares each file's adler32 with
the value EOS reports. It exits 0 when both match. Running it again reuses the tar. On lxplus the same command was tested
with `KRB5CCNAME` (a Kerberos ticket cache) in place of the token.

**If xrdcp from NERSC fails** (network or token), pull the tar to CERN from a NERSC data-transfer node. This route is also
untested: it needs an ssh key from NERSC's `sshproxy`, and it assumes that `$PSCRATCH` is visible on the DTNs.

```
scp <nersc user>@dtn01.nersc.gov:<POOL_BASE at NERSC>/ship/<name>.tar* /tmp/$USER/      # on lxplus
cd /tmp/$USER && sha256sum -c <name>.tar.sha256 && xrdcp <name>.tar* root://eoshome-<u>.cern.ch//eos/user/<u>/<user>/<dir>/
```

**At CERN, to use the pool,** unpack it on a node-local disk:

```
tar xf <name>.tar -C /tmp/$USER/
```

The result is `/tmp/$USER/<name>/`, which is the pool directory for `MULTIDET_PILEUP_POOL`.
