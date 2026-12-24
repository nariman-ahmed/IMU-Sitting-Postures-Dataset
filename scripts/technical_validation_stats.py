#!/usr/bin/env python3
"""
Technical Validation statistics for the IMU sitting-posture paper
(reviewer comments R1.8, R1.m2, R2.1, R2.4, R3.5, R3.6, R4.13, E8).

RUN ONCE:
    python technical_validation_stats.py --data-dir "C:/Users/<you>/Desktop/trials"

Needs: numpy pandas scipy   (pip install numpy pandas scipy)

The folder given to --data-dir holds participant_01 ... participant_46.
trials.tsv and sensor_map.csv are looked for in that folder, its parent, and its
grandparent (or give --trials / --sensor-map). If sensor_map.csv is not found, the
four MAC addresses from the Zenodo record are used.

Everything is written to --out-dir (default: stats_out next to the script).
Every stage is wrapped so one failure does not stop the others; read run_log.txt.
Afterwards send back the WHOLE stats_out folder (or at least manuscript_numbers.txt
and the CSV files).
"""
import argparse, re, sys, time, traceback, warnings
from itertools import combinations
from pathlib import Path
import numpy as np
import pandas as pd
from scipy import stats

N_BOOT, SEED = 2000, 42
SENSORS = ["L5", "T4", "T12", "C7"]
DEFAULT_MAP = {"e3:ca:2d:fd:e0:8c": "L5", "ed:40:fe:65:30:6c": "T4",
               "ed:35:33:d3:6c:f8": "C7", "f6:90:cc:01:6d:25": "T12"}
FAMILIES = {"Acceleration": "Acceleration {}", "Angular velocity": "Angular velocity {}",
            "Euler angle": "Angle {}", "Magnetic field": "Magnetic field {}",
            "Quaternion": "Quaternions {}"}
AXES = {f: list("XYZ") for f in FAMILIES}
AXES["Quaternion"] = list("0123")
AXES["Quaternion (unaligned)"] = list("0123")
LABEL = {"0": "W", "1": "X", "2": "Y", "3": "Z", "X": "X", "Y": "Y", "Z": "Z"}
MAIN_FAMILIES = list(FAMILIES)            # the 64 channels reported in the paper
NAMES = {1: "Backward bending", 2: "Upright", 3: "Slouching",
         4: "Forward bending", 5: "Right bending", 6: "Left bending"}
LOG_LINES = []


def log(msg):
    print(msg, flush=True)
    LOG_LINES.append(str(msg))


def num(text):
    return int(re.search(r"(\d+)\s*$", str(text).strip()).group(1))


def wrap(a):
    return (a + 180.0) % 360.0 - 180.0


def circ_mean(a):
    a = a[np.isfinite(a)]
    if not a.size:
        return np.nan
    r = np.radians(a)
    return np.degrees(np.arctan2(np.sin(r).mean(), np.cos(r).mean()))


def hexonly(x):
    return re.sub(r"[^0-9a-f]", "", str(x).lower())


def sensor_rows(df, dev_hex, key):
    """Rows of one sensor: the MAC may be embedded in a longer device name, any case/separator."""
    return df[dev_hex.str.contains(key, regex=False)]


def column(df, stem):
    hits = [c for c in df.columns if c.startswith(stem)]
    if not hits:
        raise KeyError(f"no column starting with '{stem}'")
    return hits[0]


def secs(series):
    """'HH:MM:SS.mmm' -> seconds (handles stray spaces and midnight)."""
    p = series.astype(str).str.strip().str.extract(r"(\d+):(\d+):(\d+(?:\.\d+)?)")
    v = (p[0].astype(float) * 3600 + p[1].astype(float) * 60 + p[2].astype(float)).to_numpy()
    if len(v):
        v = v + 86400 * np.cumsum(np.diff(v, prepend=v[0]) < -43200)
    return v


def find_file(name, explicit, data_dir):
    if explicit:
        return Path(explicit)
    for d in [data_dir, data_dir.parent, data_dir.parent.parent]:
        if (d / name).is_file():
            return d / name
    hits = list(data_dir.glob(f"*/{name}"))
    return hits[0] if hits else None


# ----------------------------------------------------------------------------
# per-participant processing
# ----------------------------------------------------------------------------
MAC_RE = re.compile(r"[0-9a-fA-F]{2}([:\-]?[0-9a-fA-F]{2}){5}")


def read_df(path):
    """Read data_0.csv robustly: any delimiter, trailing/leading extra fields, stray spaces.
    Columns are re-aligned by locating the MAC-address column, so a shifted file still works."""
    with open(path, "r", encoding="utf-8-sig", errors="replace") as fh:
        head = fh.readline()
    delim = "\t" if head.count("\t") > head.count(",") else ","
    header = [h.strip() for h in head.rstrip("\r\n").split(delim)]
    while header and header[-1] == "":
        header.pop()
    raw = pd.read_csv(path, sep=delim, header=None, skiprows=1, dtype=str, index_col=False,
                      skipinitialspace=True, low_memory=False)
    n = len(header)
    h_dev = next(i for i, h in enumerate(header) if h.startswith("Device name"))
    sample = raw.head(50)
    mac_col = None
    for j in range(min(raw.shape[1], n + 3)):
        if sample.iloc[:, j].astype(str).str.strip().map(lambda v: bool(MAC_RE.search(v))).mean() > 0.8:
            mac_col = j
            break
    off = (mac_col - h_dev) if mac_col is not None else 0
    raw = raw.iloc[:, max(off, 0): max(off, 0) + n]
    if raw.shape[1] < n:
        for k in range(n - raw.shape[1]):
            raw[f"_pad{k}"] = np.nan
    raw.columns = header
    for c in raw.columns:
        if raw[c].dtype == object:
            raw[c] = raw[c].astype(str).str.strip().replace({"nan": np.nan, "": np.nan})
    return raw


def smoothness(x, euler):
    v = x[np.isfinite(x)]
    if v.size < 3:
        return np.nan
    if euler:
        v = np.degrees(np.unwrap(np.radians(v)))
    a, b = np.var(v), np.var(np.diff(v))
    return 10 * np.log10(a / b) if a > 1e-12 and b > 1e-12 else np.nan


def quat_euler_check(arr):
    w, x, y, z = (arr[("Quaternion", i)] for i in "0123")
    n = np.sqrt(w * w + x * x + y * y + z * z)
    ok = np.isfinite(n) & (n > 0)
    if not ok.any():
        return None
    w, x, y, z = (v[ok] / n[ok] for v in (w, x, y, z))
    e = {"X": np.arctan2(2 * (w * x + y * z), 1 - 2 * (x * x + y * y)),
         "Y": np.arcsin(np.clip(2 * (w * y - z * x), -1, 1)),
         "Z": np.arctan2(2 * (w * z + x * y), 1 - 2 * (y * y + z * z))}
    out = {"bad_norm_pct": 100 * np.mean(np.abs(n[ok] - 1) > 0.05)}
    for ax, val in e.items():
        out[f"abs_diff_deg_{ax}"] = np.nanmedian(np.abs(wrap(np.degrees(val) - arr[("Euler angle", ax)][ok])))
    return out


def align_quaternions(store):
    """q and -q are the same orientation: put each participant/sensor in one hemisphere."""
    for s in SENSORS:
        keys = [k for k in store if k[1] == s]
        mats = {k: np.column_stack([store[k][("Quaternion", a)] for a in "0123"]) for k in keys}
        allq = np.vstack(list(mats.values())) if mats else np.empty((0, 4))
        allq = allq[np.isfinite(allq).all(axis=1)]
        if len(allq) < 2:
            continue
        ref = np.linalg.eigh(allq.T @ allq)[1][:, -1]
        for k, q in mats.items():
            q = np.where((q @ ref < 0)[:, None], -q, q)
            for i, a in enumerate("0123"):
                store[k][("Quaternion", a)] = q[:, i]


def process_participant(p, files, posture_of, macs, n_win):
    store, quality, timing, qcheck, trial_ok = {}, [], [], [], {}
    for t, path in sorted(files.items()):
        if t not in posture_of:
            continue
        try:
            df = read_df(path)
            cols = {(f, a): column(df, FAMILIES[f].format(a)) for f in FAMILIES for a in AXES[f]}
            dev = df["Device name"].astype(str).map(hexonly)
            tcol = column(df, "Time")
            ccol = column(df, "Chip Time")
        except Exception as e:
            log(f"  !! participant {p} trial {t}: cannot read ({e})")
            continue
        counts = {}
        for mac, loc in macs.items():
            rows = sensor_rows(df, dev, mac)
            counts[loc] = len(rows)
            if rows.empty:
                log(f"  !! participant {p} trial {t}: no rows for sensor {loc}")
                continue
            win = rows.head(n_win) if n_win else rows
            arr = {k: pd.to_numeric(win[c], errors="coerce").to_numpy(float) for k, c in cols.items()}
            store[(t, loc)] = arr
            # ---- timing / structure audit (full recording, not only the window)
            ts = secs(rows[tcol])
            span = ts[-1] - ts[0] if len(ts) > 1 else np.nan
            cov = ts[min(len(ts), n_win or len(ts)) - 1] - ts[0]
            # full-recording acceleration, for the check against the sensor's +-16 g range
            acc = rows[[cols[("Acceleration", a)] for a in "XYZ"]].apply(pd.to_numeric, errors="coerce").to_numpy(float)
            acc = acc[np.isfinite(acc).all(axis=1)]
            kin = rows[[cols[("Acceleration", "X")], cols[("Angular velocity", "X")],
                        cols[("Euler angle", "X")]]].apply(pd.to_numeric, errors="coerce").to_numpy(float)
            timing.append(dict(participant=p, trial=t, sensor=loc, rows=len(rows),
                               host_span_s=span, rows_per_s=len(rows) / span if span else np.nan,
                               unique_host_timestamps=len(np.unique(ts)),
                               rows_per_timestamp=len(rows) / len(np.unique(ts)),
                               seconds_covered_by_window=cov,
                               unique_chip_times=rows[ccol].astype(str).str.strip().nunique(),
                               pct_row_equals_previous=100 * np.mean(np.all(kin[1:] == kin[:-1], axis=1)) if len(kin) > 1 else np.nan,
                               pct_row_equals_two_back=100 * np.mean(np.all(kin[2:] == kin[:-2], axis=1)) if len(kin) > 2 else np.nan,
                               acc_min=acc.min() if len(acc) else np.nan,
                               acc_max=acc.max() if len(acc) else np.nan,
                               acc_samples=len(acc),
                               acc_samples_beyond_2g=int(np.any(np.abs(acc) > 2, axis=1).sum()),
                               acc_norm_median=float(np.median(np.linalg.norm(acc, axis=1))) if len(acc) else np.nan))
            # ---- per-channel quality
            for (f, a), x in arr.items():
                fin = np.isfinite(x)
                ch = 100 * np.mean(np.diff(x[fin]) != 0) if fin.sum() > 1 else np.nan
                quality.append(dict(participant=p, trial=t, posture_code=posture_of[t], sensor=loc,
                                    family=f, axis=LABEL[a], rows_in_window=len(win),
                                    missing_pct=100 * (1 - fin.sum() / (n_win or len(win))),
                                    pct_samples_that_change=ch, smoothness_db=smoothness(x, f == "Euler angle")))
            q = quat_euler_check(arr)
            if q:
                qcheck.append(dict(participant=p, trial=t, sensor=loc, **q))
        if counts:
            trial_ok[t] = counts
    # row-count mismatch between sensors within a trial (matters for sample-index alignment)
    for t, c in trial_ok.items():
        v = list(c.values())
        timing.append(dict(participant=p, trial=t, sensor="ALL", rows=max(v) - min(v)))

    # ---- posture medians (3 trials pooled); angles relative to the participant's circular mean
    for k in store:
        for a in "0123":
            store[k][("Quaternion (unaligned)", a)] = store[k][("Quaternion", a)].copy()
    align_quaternions(store)
    pooled = {}
    for (t, s), arr in store.items():
        for ch, x in arr.items():
            pooled.setdefault((s, ch), {}).setdefault(posture_of[t], []).append(x)
    med = []
    for (s, (f, a)), by_post in pooled.items():
        ref = circ_mean(np.concatenate([x for v in by_post.values() for x in v])) if f == "Euler angle" else 0.0
        for post, vals in by_post.items():
            x = np.concatenate(vals)
            x = x[np.isfinite(x)]
            if f == "Euler angle":
                x = wrap(x - ref)
            med.append((s, f, LABEL[a], p, post, float(np.median(x)) if x.size else np.nan))
    return quality, timing, qcheck, med


# ----------------------------------------------------------------------------
# statistics
# ----------------------------------------------------------------------------
def kendall_w_ci(x, rng):
    n, k = x.shape
    ranks = stats.rankdata(x, axis=1)
    ties = np.array([np.sum(c ** 3 - c) for c in (np.unique(r, return_counts=True)[1] for r in x)], float)

    def w(idx):
        rj = ranks[idx].sum(axis=1)
        den = n * n * (k ** 3 - k) - n * ties[idx].sum(axis=1)
        with np.errstate(invalid="ignore", divide="ignore"):
            return 12 * ((rj - n * (k + 1) / 2) ** 2).sum(axis=1) / den

    point = w(np.arange(n)[None])[0]
    lo, hi = np.nanpercentile(w(rng.integers(0, n, (N_BOOT, n))), [2.5, 97.5])
    return point, lo, hi


def rank_biserial(d):
    d = d[d != 0]
    if not d.size:
        return np.nan
    r = stats.rankdata(np.abs(d))
    return (r[d > 0].sum() - r[d < 0].sum()) / r.sum()


def analyse(med, with_pairs=True):
    rng = np.random.default_rng(SEED)
    omni, pairs = [], []
    for (s, fam, ax), g in med.groupby(["sensor", "family", "axis"], sort=False):
        nfam = len(SENSORS) * len(AXES[fam])
        t = g.pivot(index="participant", columns="posture", values="value").dropna()
        x = t.to_numpy()
        base = dict(sensor=s, family=fam, axis=ax, n=len(t), alpha=0.05 / nfam)
        if len(t) < 3 or t.shape[1] < 6 or np.all(np.ptp(x, axis=1) == 0):
            omni.append(dict(base, chi2=np.nan, p=np.nan, W=np.nan, W_lo=np.nan, W_hi=np.nan,
                             significant=False, testable=False))
            continue
        chi2, p = stats.friedmanchisquare(*x.T)
        w, lo, hi = kendall_w_ci(x, rng)
        omni.append(dict(base, chi2=chi2, p=p, W=w, W_lo=lo, W_hi=hi,
                         significant=bool(p < base["alpha"]), testable=True))
        if not with_pairs:
            continue
        for a, b in combinations(sorted(t.columns), 2):
            d = (t[a] - t[b]).to_numpy()
            if fam == "Euler angle":
                d = wrap(d)
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                pw = stats.wilcoxon(d, zero_method="wilcox").pvalue if np.any(d != 0) else np.nan
            boot = np.median(d[rng.integers(0, len(d), (N_BOOT, len(d)))], axis=1)
            lo, hi = np.percentile(boot, [2.5, 97.5])
            pairs.append(dict(base, posture_a=NAMES[a], posture_b=NAMES[b], median_diff=np.median(d),
                              diff_lo=lo, diff_hi=hi, rank_biserial=rank_biserial(d), p=pw,
                              significant=bool(pw < 0.05 / 15)))
    return pd.DataFrame(omni), pd.DataFrame(pairs)


def fmt_p(p):
    return "n/a" if not np.isfinite(p) else ("< 0.001" if p < 0.001 else f"{p:.3f}")


def joined(vals, f):
    return " / ".join(f(v) for v in vals)


def paper_friedman_table(omni):
    rows = []
    for s in SENSORS:
        for fam in MAIN_FAMILIES:
            g = omni[(omni.sensor == s) & (omni.family == fam)].set_index("axis")
            ax = [LABEL[a] for a in AXES[fam]]
            g = g.reindex(ax)
            sig = ["Yes" if v is True or v == True else "No" for v in g.significant.fillna(False)]
            rows.append({"Sensor": s, "Channel": f"{fam} ({'/'.join(ax)})",
                         "chi2 (df=5)": joined(g.chi2, lambda v: "n/a" if not np.isfinite(v) else f"{v:.2f}"),
                         "p-value": joined(g.p, fmt_p),
                         "Kendall W [95% CI]": joined(zip(g.W, g.W_lo, g.W_hi),
                             lambda v: "n/a" if not np.isfinite(v[0]) else f"{v[0]:.2f} [{v[1]:.2f}, {v[2]:.2f}]"),
                         "Significant": sig[0] if len(set(sig)) == 1 else " / ".join(sig)})
    return pd.DataFrame(rows)


def paper_quality_table(q):
    q = q[q.family.isin(MAIN_FAMILIES)]
    rows = []
    for s in SENSORS:
        for fam in MAIN_FAMILIES:
            ax = [LABEL[a] for a in AXES[fam]]
            g = q[(q.sensor == s) & (q.family == fam)].groupby("axis")[["smoothness_db", "missing_pct", "pct_samples_that_change"]].mean().reindex(ax)
            rows.append({"Sensor": s, "Channel": f"{fam} ({'/'.join(ax)})",
                         "Mean SI (dB)": joined(g.smoothness_db, lambda v: f"{v:.2f}"),
                         "Dropout (%)": f"{g.missing_pct.mean():.2f}",
                         "% samples that change": joined(g.pct_samples_that_change, lambda v: f"{v:.0f}")})
    return pd.DataFrame(rows)


def run_cohort(med, label, out, lines):
    sub = out / label
    sub.mkdir(parents=True, exist_ok=True)
    main = med[med.family.isin(MAIN_FAMILIES)]
    omni, pairs = analyse(main)
    omni.to_csv(sub / "table_friedman_long.csv", index=False)
    paper_friedman_table(omni).to_csv(sub / "table_friedman_paper_format.csv", index=False)
    pairs.to_csv(sub / "Supplementary_Table_S1_pairwise.csv", index=False)
    pairs["abs_r"] = pairs.rank_biserial.abs()
    summ = pairs.groupby(["posture_a", "posture_b"]).agg(
        significant_channels=("significant", "sum"), median_abs_rank_biserial=("abs_r", "median"))
    summ["tested_channels"] = len(omni)
    summ = summ.sort_values("significant_channels", ascending=False)
    summ.to_csv(sub / "table_pairwise_summary.csv")
    un, _ = analyse(med[med.family == "Quaternion (unaligned)"], with_pairs=False)
    un.to_csv(sub / "quaternion_unaligned_friedman.csv", index=False)

    n = main.participant.nunique()
    lines += ["", f"=== COHORT {label}: {n} participants ===",
              f"Channels: {len(omni)}; testable: {int(omni.testable.sum())}; significant: {int(omni.significant.sum())}"]
    for fam in MAIN_FAMILIES:
        o = omni[omni.family == fam]
        lines.append(f"  {fam}: {int(o.significant.sum())}/{len(o)} significant; Kendall W "
                     f"{o.W.min():.2f} to {o.W.max():.2f}; min chi2 {o.chi2.min():.2f}, max {o.chi2.max():.2f}")
    uq = un
    lines.append(f"  Quaternion WITHOUT sign alignment: {int(uq.significant.sum())}/{len(uq)} significant")
    top, bot = summ.iloc[0], summ.iloc[-1]
    lines.append(f"  Pairs: significant channels from {int(bot.significant_channels)}/{len(omni)} "
                 f"({bot.name[0]} vs {bot.name[1]}) to {int(top.significant_channels)}/{len(omni)} "
                 f"({top.name[0]} vs {top.name[1]})")
    lines.append(f"  Median |rank-biserial r| over all pairs and channels: {pairs.abs_r.median():.2f}")
    sig_not = omni[(omni.testable) & (~omni.significant) & (omni.p < 0.05)]
    lines.append("  Significant at 0.05 but not after Bonferroni: " + (", ".join(
        f"{r.sensor} {r.family} {r.axis} (p={r.p:.3f})" for r in sig_not.itertuples()) or "none"))
    lines.append("  Not testable: " + (", ".join(f"{r.sensor} {r.family} {r.axis}" for r in omni[~omni.testable].itertuples()) or "none"))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-dir", required=True, type=Path)
    ap.add_argument("--out-dir", type=Path, default=Path(__file__).resolve().parent / "stats_out")
    ap.add_argument("--trials", type=Path)
    ap.add_argument("--sensor-map", type=Path)
    ap.add_argument("--n-samples", type=int, default=1500, help="rows per sensor used (paper: 1500); 0 = all rows")
    args = ap.parse_args()
    out = args.out_dir
    out.mkdir(parents=True, exist_ok=True)
    t0 = time.time()

    # ---------------- preflight: fail fast, before the long run -----------------
    data_dir = args.data_dir
    if not data_dir.is_dir():
        sys.exit(f"ERROR: folder not found: {data_dir}")
    tpath = find_file("trials.tsv", args.trials, data_dir)
    if tpath is None:
        sys.exit("ERROR: trials.tsv not found. Put it in the data folder or pass --trials PATH")
    trials = pd.read_csv(tpath, sep=None, engine="python")
    trials.columns = [c.strip() for c in trials.columns]
    trials["p"] = trials.participant_id.map(num)
    trials["t"] = trials.trial.astype(int)
    trials["post"] = trials.posture_code.astype(int)
    mpath = find_file("sensor_map.csv", args.sensor_map, data_dir)
    macs = dict(DEFAULT_MAP)
    if mpath is not None:
        sm = pd.read_csv(mpath, sep=None, engine="python")
        sm.columns = [c.strip() for c in sm.columns]
        macs = {str(a).strip().lower(): str(b).strip() for a, b in zip(sm.mac_address, sm.location)}
    macs = {hexonly(k): v for k, v in macs.items()}
    log(f"trials.tsv: {tpath} ({len(trials)} rows); sensor map: {mpath or 'built-in default'}")
    log(f"sensors: {macs}")

    pdirs = {num(d.name): d for d in data_dir.iterdir() if d.is_dir() and re.search(r"\d+\s*$", d.name)}
    log(f"participant folders found: {len(pdirs)}")
    first = next(iter(sorted(pdirs.items())), None)
    if first is None:
        sys.exit("ERROR: no participant_XX folders inside --data-dir")
    probe = next(iter(sorted(first[1].rglob("data_0.csv"))), None)
    if probe is None:
        sys.exit(f"ERROR: no data_0.csv under {first[1]}")
    pdf = read_df(probe)
    for f in FAMILIES:
        for a in AXES[f]:
            column(pdf, FAMILIES[f].format(a))
    column(pdf, "Time"); column(pdf, "Chip Time"); column(pdf, "Device name")
    names = pdf["Device name"].astype(str).str.strip().unique()
    log(f"Device names found in {probe}: {list(names)[:8]}")
    found = {loc: len(sensor_rows(pdf, pdf["Device name"].astype(str).map(hexonly), k)) for k, loc in macs.items()}
    log(f"rows per sensor in that file: {found}")
    if min(found.values()) == 0:
        sys.exit("ERROR: some sensors were not found in the probe file. Send the 'Device names found' "
                 "line above and the contents of sensor_map.csv, then do not continue.")
    log(f"preflight OK; columns look right ({len(pdf.columns)} columns in {probe.name})")

    # ---------------- main loop ------------------------------------------------
    Q, T, QC, MED = [], [], [], []
    for p in sorted(trials.p.unique()):
        if p not in pdirs:
            log(f"!! participant {p}: folder missing")
            continue
        # layout: trials/participant_01/participant_01/participant_01_trial_01/data_0.csv
        # (found recursively, so the doubled participant folder does not matter)
        files = {}
        for f in pdirs[p].rglob("data_0.csv"):
            rel = f.relative_to(pdirs[p]).parts[:-1]
            if any(part.lower() == "matlab" for part in rel):
                continue
            m = re.search(r"(\d+)\s*$", f.parent.name)
            if m:
                files[int(m.group(1))] = f
        if len(files) != 18:
            log(f"!! participant {p}: found {len(files)} trial folders with data_0.csv (expected 18)")
        posture_of = dict(zip(trials[trials.p == p].t, trials[trials.p == p].post))
        try:
            q, t, qc, md = process_participant(p, files, posture_of, macs, args.n_samples)
            Q += q; T += t; QC += qc; MED += md
            if p == sorted(trials.p.unique())[0] and not q:
                sys.exit(f"ERROR: participant {p} produced no data; stopping early. See the '!!' lines above.")
            log(f"participant {p:02d}: {len(files)} trial files, {int(time.time() - t0)} s elapsed")
        except Exception:
            log(f"!! participant {p}: FAILED\n{traceback.format_exc()}")

    if not Q:
        (out / "run_log.txt").write_text("\n".join(LOG_LINES), encoding="utf-8")
        sys.exit("ERROR: no sensor data could be read from any trial. See the '!!' lines above.")
    q = pd.DataFrame(Q); t = pd.DataFrame(T); qc = pd.DataFrame(QC)
    med = pd.DataFrame(MED, columns=["sensor", "family", "axis", "participant", "posture", "value"])
    lines = []

    def stage(name, fn):
        try:
            fn()
        except Exception:
            log(f"!! stage '{name}' FAILED\n{traceback.format_exc()}")
            lines.append(f"[stage {name} failed - see run_log.txt]")

    med.to_csv(out / "participant_posture_medians.csv", index=False)
    q.to_csv(out / "trial_quality.csv", index=False)
    t.to_csv(out / "timing_audit.csv", index=False)
    qc.to_csv(out / "quaternion_vs_euler_check.csv", index=False)

    def quality_stage():
        paper_quality_table(q).to_csv(out / "table_smoothness_dropout_paper_format.csv", index=False)
        mq = q[q.family.isin(MAIN_FAMILIES)]
        lines.append(f"Participants: {mq.participant.nunique()}; trials: {len(mq[['participant', 'trial']].drop_duplicates())}")
        per = mq.groupby(["sensor", "family", "axis"])[["smoothness_db", "missing_pct", "pct_samples_that_change"]].mean()
        for label, fams in [("Acceleration/Angular velocity/Euler/Magnetic", [f for f in MAIN_FAMILIES if f != "Quaternion"]),
                            ("Quaternion", ["Quaternion"])]:
            g = per.loc[per.index.get_level_values("family").isin(fams)]
            lines.append(f"Smoothness index, {label}: {g.smoothness_db.min():.2f} to {g.smoothness_db.max():.2f} dB")
        lines.append(f"Max mean dropout over sensor/channel: {per.missing_pct.max():.2f}%")
        for fam in MAIN_FAMILIES:
            g = per.xs(fam, level="family")
            lines.append(f"  {fam}: mean % of samples that change from one row to the next = {g.pct_samples_that_change.mean():.0f}%")
        cz = mq.smoothness_db.isna().sum()
        lines.append(f"Channel-trials with no SI (constant or too short): {cz} of {len(mq)}")

    def timing_stage():
        tt = t[t.sensor != "ALL"]
        lines.append("")
        lines.append("=== RECORDING STRUCTURE / TIMING AUDIT (check this against the methods text) ===")
        lines.append(f"Rows per sensor per trial: median {tt.rows.median():.0f}, min {tt.rows.min():.0f}, max {tt.rows.max():.0f}")
        lines.append(f"Host time span per trial: median {tt.host_span_s.median():.1f} s")
        lines.append(f"Rows per second per sensor: median {tt.rows_per_s.median():.1f}")
        lines.append(f"Rows per distinct host timestamp: median {tt.rows_per_timestamp.median():.1f}")
        lines.append(f"Seconds of recording covered by the first {args.n_samples} rows: median {tt.seconds_covered_by_window.median():.1f} s "
                     f"(min {tt.seconds_covered_by_window.min():.1f}, max {tt.seconds_covered_by_window.max():.1f}); "
                     f"{100 * (tt.seconds_covered_by_window < 25).mean():.0f}% of sensor-trials cover under 25 s")
        lines.append(f"Rows identical to the previous row (acc, gyro, angle): median {tt.pct_row_equals_previous.median():.1f}%; "
                     f"identical to the row two back: median {tt.pct_row_equals_two_back.median():.1f}%")
        mm = t[t.sensor == "ALL"]
        lines.append(f"Row-count difference between sensors within a trial: median {mm.rows.median():.0f}, max {mm.rows.max():.0f}; "
                     f"trials with a difference above 30 rows: {int((mm.rows > 30).sum())} of {len(mm)}")

    def quat_stage():
        lines.append("")
        lines.append("=== QUATERNION vs EULER CHECK ===")
        lines.append("Median absolute difference between quaternion-derived and recorded Euler angles (deg): " +
                     ", ".join(f"{a}={qc[f'abs_diff_deg_{a}'].median():.2f}" for a in "XYZ") +
                     f"; samples with |q| off by more than 0.05: {qc.bad_norm_pct.mean():.1f}%")

    stage("quality", quality_stage)
    stage("timing", timing_stage)
    def accel_stage():
        # raw acceleration range over the full recordings of all participants
        tt = t[t.sensor != "ALL"]
        lines.append("")
        lines.append("=== RAW ACCELERATION RANGE (full recordings, all participants; sensor range +-16 g) ===")
        lines.append(f"Minimum {tt.acc_min.min():.2f} g, maximum {tt.acc_max.max():.2f} g")
        lines.append(f"Samples with any axis beyond +-2 g: {100 * tt.acc_samples_beyond_2g.sum() / tt.acc_samples.sum():.4f}%")
        big = int(((tt.acc_max > 4) | (tt.acc_min < -4)).sum())
        lines.append(f"Sensor-trials with any axis beyond +-4 g: {big} of {len(tt)}")
        m = tt.acc_norm_median
        lines.append(f"Median acceleration magnitude per sensor-trial: {m.median():.2f} g "
                     f"(IQR {m.quantile(.25):.2f}-{m.quantile(.75):.2f})")

    stage("quaternion", quat_stage)
    stage("acceleration", accel_stage)
    stage("cohort all46", lambda: run_cohort(med, "all_participants", out, lines))
    stage("cohort excl29", lambda: run_cohort(med[med.participant != 29], "excluding_participant_29", out, lines))

    (out / "manuscript_numbers.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    log("\n" + "\n".join(lines))
    log(f"\nDONE in {int(time.time() - t0)} s. Send back the whole folder: {out}")
    (out / "run_log.txt").write_text("\n".join(LOG_LINES), encoding="utf-8")


if __name__ == "__main__":
    main()