"""compare_seeds.py <seed dir A> <seed dir B> [--json out.json] [--label-a A --label-b B]

Compare two deliveries of the SAME seed of the same card (same generated events), e.g. an x86_64 and an aarch64 run, or
two releases. Read-only. Run it with scripts/compare_seeds.sh (python3 with uproot from the pinned LCG view).

  gen     SHA256SUMS of the generated HepMC files: identical or not
  ATLAS   atlas/DAOD_PHYSLITE.out.pool.root (CollectionTree)
  CMS     cms/step4_nano.root (Events)
  steps   wall time and peak RSS of every step, from atlas.log and cms.log

For each file, every numeric branch that both files have is compared event by event (events are matched by position;
the event numbers are checked first; struct members count as branches):
  identical    every event has exactly the same values
  same shape   the same number of entries in every event, some values differ
  shape diff   the number of entries differs in some event (e.g. one more jet)
For a branch that is not identical, s_i is the sum of the branch's values in event i and n_i their number; the paired
differences d_i = s_i(A) - s_i(B) and n_i(A) - n_i(B) give z = mean(d) / (std(d) / sqrt(N)). Because both runs
simulate the same generated events, this paired test is far more sensitive than comparing two independent samples.
Branches with |z| > Z_FLAG (5) are listed: with ~1000 branches, |z| > 5 does not happen by chance.
"""
import sys, re, json, argparse
import numpy as np, uproot, awkward as ak

Z_FLAG = 5.0
p = argparse.ArgumentParser(); p.add_argument("a"); p.add_argument("b"); p.add_argument("--json")
p.add_argument("--label-a", default="A"); p.add_argument("--label-b", default="B"); p.add_argument("--max-list", type=int, default=25)
args = p.parse_args()


def numeric(arr):
    """flat per-event (sum, count) of a numeric awkward array of any depth, or None if it is not numeric"""
    try:
        t = ak.type(arr)
        flat = arr
        while flat.ndim > 2: flat = ak.flatten(flat, axis=-1)
        if flat.ndim == 1: flat = flat[:, None]
        v = ak.to_numpy(ak.flatten(flat)).astype("float64", copy=False) if len(ak.flatten(flat)) else np.zeros(0)
        n = ak.to_numpy(ak.num(flat, axis=1))
    except Exception:
        return None
    if v.dtype.kind not in "fiub": return None
    idx = np.repeat(np.arange(len(n)), n)
    s = np.bincount(idx, weights=np.nan_to_num(v, nan=0.0, posinf=0.0, neginf=0.0), minlength=len(n))
    return s, n, v


def zscore(d):
    d = np.asarray(d, dtype="float64")
    sd = d.std(ddof=1) if len(d) > 1 else 0.0
    return 0.0 if sd == 0 else float(d.mean() / (sd / np.sqrt(len(d))))


def compare_tree(fa, fb, tree, evkeys):
    out = {"file_a": fa, "file_b": fb}
    try: ta, tb = uproot.open(fa)[tree], uproot.open(fb)[tree]
    except Exception as e:
        out["error"] = f"cannot open: {e}"; return out
    out["n_a"], out["n_b"] = ta.num_entries, tb.num_entries
    if ta.num_entries != tb.num_entries: out["error"] = "different number of events"; return out
    leaves = lambda t: {k for k in t.keys(recursive=True) if len(t[k].branches) == 0}   # e.g. AnalysisJetsAux.pt, not AnalysisJetsAux.
    ka, kb = leaves(ta), leaves(tb)
    out["only_a"], out["only_b"] = sorted(ka - kb), sorted(kb - ka)
    for k in evkeys:
        if k in ka and k in kb:
            out["event_numbers_equal"] = bool(ak.all(ta[k].array() == tb[k].array())); break
    ident = shape = ragged = skipped = 0; rows = []
    for k in sorted(ka & kb):
        try: xa, xb = ta[k].array(), tb[k].array()
        except Exception: skipped += 1; continue
        for f in (ak.fields(xa) or [None]):   # a branch of structs (e.g. element links: m_persKey, m_persIndex): one row per member
          name = k if f is None else f"{k}:{f.split('.')[-1]}"
          na, nb = numeric(xa if f is None else xa[f]), numeric(xb if f is None else xb[f]) if (f is None or f in ak.fields(xb)) else None
          if na is None or nb is None: skipped += 1; continue
          (sa, ca, va), (sb, cb, vb) = na, nb
          if np.array_equal(ca, cb):
              if np.array_equal(va, vb, equal_nan=True): ident += 1; continue
              shape += 1; kind = "same shape"
              # events whose values differ
              idx = np.repeat(np.arange(len(ca)), ca); neq = ~((va == vb) | (np.isnan(va) & np.isnan(vb)))
              ev_diff = len(np.unique(idx[neq]))
              scale = np.maximum(np.abs(va), np.abs(vb)); rel = np.abs(va - vb)[neq] / np.where(scale[neq] > 0, scale[neq], 1.0)
              maxrel = float(np.nanmax(rel)) if len(rel) else 0.0
          else:
              ragged += 1; kind = "shape diff"; ev_diff = int(np.sum(ca != cb)); maxrel = None
          rows.append({"branch": name, "kind": kind, "events_differ": ev_diff, "max_rel_diff": maxrel,
                       "mean_sum_a": float(sa.mean()), "mean_sum_b": float(sb.mean()), "z_sum": zscore(sa - sb),
                       "mean_n_a": float(ca.mean()), "mean_n_b": float(cb.mean()), "z_n": zscore(ca.astype(float) - cb)})
    out.update(branches=len(ka & kb), identical=ident, same_shape=shape, shape_diff=ragged, not_numeric=skipped, rows=rows)
    return out


def steps(log):
    res = {}
    try: txt = open(log).read()
    except OSError: return res
    for m in re.finditer(r"\[(atlas|cms)\] (\S+) \tElapsed \(wall clock\) time \(h:mm:ss or m:ss\): ([\d:.]+)\n\[\w+\] \S+ \tMaximum resident set size \(kbytes\): (\d+)", txt):
        parts = [float(x) for x in m.group(3).split(":")]; t = sum(x * 60 ** i for i, x in enumerate(reversed(parts)))
        res[m.group(2)] = (t, int(m.group(4)) / 1024 ** 2)
    return res


def sums(d):
    try: return [l.split()[0] for l in open(f"{d}/gen/SHA256SUMS").read().splitlines() if l.strip()]
    except OSError: return None


A, B, la, lb = args.a.rstrip("/"), args.b.rstrip("/"), args.label_a, args.label_b
res = {"a": A, "b": B, "label_a": la, "label_b": lb}
sa, sb = sums(A), sums(B); res["gen_identical"] = (sa is not None and sa == sb)
print(f"{la}: {A}\n{lb}: {B}")
print(f"gen SHA256SUMS identical: {res['gen_identical']}" + ("" if res["gen_identical"] else f"  ({la} {sa}, {lb} {sb})"))
for name, rel, tree, evk in (("ATLAS DAOD_PHYSLITE", "atlas/DAOD_PHYSLITE.out.pool.root", "CollectionTree", ["EventInfoAuxDyn.eventNumber", "EventInfoAux.eventNumber"]),
                             ("CMS NanoAOD", "cms/step4_nano.root", "Events", ["event"])):
    r = compare_tree(f"{A}/{rel}", f"{B}/{rel}", tree, evk); res[name] = r
    print(f"\n{name}")
    if "error" in r: print(f"  ERROR: {r['error']} ({la} {r.get('n_a')}, {lb} {r.get('n_b')} events)"); continue
    print(f"  events {r['n_a']} / {r['n_b']}; event numbers equal: {r.get('event_numbers_equal')}; branches only in {la}: {len(r['only_a'])}, only in {lb}: {len(r['only_b'])}")
    print(f"  branches compared {r['identical'] + r['same_shape'] + r['shape_diff']}: identical {r['identical']}, same shape {r['same_shape']}, shape diff {r['shape_diff']} (not numeric: {r['not_numeric']})")
    flagged = sorted((x for x in r["rows"] if max(abs(x["z_sum"]), abs(x["z_n"])) > Z_FLAG), key=lambda x: -max(abs(x["z_sum"]), abs(x["z_n"])))
    r["flagged"] = [x["branch"] for x in flagged]
    if r["rows"]:
        z = np.array([max(abs(x["z_sum"]), abs(x["z_n"])) for x in r["rows"]])
        print(f"  differing branches: paired |z| median {np.median(z):.2f}, 95% {np.percentile(z, 95):.2f}, max {z.max():.2f}; flagged (|z| > {Z_FLAG:g}): {len(flagged)}")
        ev = np.array([x["events_differ"] for x in r["rows"]]); print(f"  events that differ per differing branch: median {np.median(ev):.0f}, max {ev.max()} of {r['n_a']}")
    for x in flagged[:args.max_list]:
        print(f"    {x['branch']:60s} {x['kind']:10s} z_sum {x['z_sum']:+7.2f} z_n {x['z_n']:+7.2f}  mean sum {x['mean_sum_a']:.6g} / {x['mean_sum_b']:.6g}  mean n {x['mean_n_a']:.4g} / {x['mean_n_b']:.4g}")
    if r["only_a"] or r["only_b"]: print(f"    only in {la}: {r['only_a'][:8]}\n    only in {lb}: {r['only_b'][:8]}")
print(f"\nsteps: wall time (min) and peak RSS (GB)\n  {'step':16s} {la + ' min':>10s} {lb + ' min':>10s} {la + ' GB':>9s} {lb + ' GB':>9s}")
res["steps"] = {}
for exp in ("atlas", "cms"):
    ta, tb = steps(f"{A}/{exp}.log"), steps(f"{B}/{exp}.log")
    for k in sorted(set(ta) | set(tb)):
        a, b = ta.get(k, (float("nan"),) * 2), tb.get(k, (float("nan"),) * 2); res["steps"][f"{exp} {k}"] = [a, b]
        print(f"  {exp + ' ' + k:16s} {a[0] / 60:10.1f} {b[0] / 60:10.1f} {a[1]:9.2f} {b[1]:9.2f}")
if args.json: json.dump(res, open(args.json, "w"), indent=1, default=str)
