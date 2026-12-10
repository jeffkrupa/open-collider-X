# reference

The x86_64 run that `containers/run3/acceptance.sh` compares a new host against. It is data, not code: it is not
part of the job image (`.gitattributes`, `export-ignore`) or of the job tarball.

## x86_64/ttbar_13p6TeV/seed150000

One seed, 200 events, through the image `multidet-run3:0446a3f-amd64` on NERSC Perlmutter (job 62225057, 2026-11-29,
AMD EPYC 7713, 8 logical CPUs, conditions through `MULTIDET_SITE=cdn`). It is the "test" run of `docs/CONTAINERS.md`
Section 4. The delivery as the job wrote it (keep=std, HepMC3, step logs), with two changes:

- added: `gen/events.hepmc2.gz`, the HepMC2 file the CMS chain read, so that `GEN_INPUT_DIR` can replay the seed;
- left out, because no test reads them (55 MB): `atlas/AOD.pool.root`, `atlas/EVNT.pool.root`, `cms/step3_reco.root`.

| File | Used by |
|---|---|
| `gen/events.hepmc3.gz`, `gen/events.hepmc2.gz`, `gen/SHA256SUMS`, `gen/pythia.cmnd`, `gen/events.json` | the `gen` verdict, and `GEN_INPUT_DIR` in `same_events` |
| `atlas/DAOD_PHYSLITE.out.pool.root`, `cms/step4_nano.root` | `scripts/compare_seeds.sh` |
| `atlas.log`, `cms.log`, `atlas/log.*`, `cms/log.*` | the step times and memory in `scripts/compare_seeds.sh` |

`gen/SHA256SUMS` holds the checksums of the uncompressed event files:
`30abdcd2...` (HepMC3) and `524e0c8c...` (HepMC2).

## x86_64/comparisons

The output of `scripts/compare_seeds.sh --json` for the three x86_64 pairs of `docs/CONTAINERS.md` Section 4.
`cmp_test_vs_control.json` and `cmp_control_vs_oct.json` are the chain's run-to-run level on one architecture: what a
comparison of another architecture with this reference is to be held against. The "control" and "October" runs
themselves are not stored here.
