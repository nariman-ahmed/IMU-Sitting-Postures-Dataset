#!/usr/bin/env python3
"""
make_wide_and_diagnostics.py
============================
Converts the raw Zenodo recordings of the sitting-posture dataset into
"wide-format" trial files and writes a signal-integrity report for every trial.

This script implements two steps described in the manuscript:
  (1) Raw-to-wide conversion (Methods, "Synchronization and standardization";
      Table 6, step 2 "Sample Truncation").
  (2) Automated diagnostic assessment of each wide-format file
      (Methods, "Data preprocessing"): missing data, High-Frequency Energy
      Ratio (> 0.45) and Spike MAD % (> 2.0 %).

It does NOT apply any other step of Table 6 (interpolation, quaternion
re-normalisation, mean-centering, Hampel filter, low-pass filter, coordinate
rotation). Those steps are performed in the accompanying notebook.

WHY A WIDE FORMAT?
------------------
In the raw data_0.csv the four Bluetooth sensors are interleaved in the order
in which their packets were received, and there is no shared clock between them
(see the "Sensor synchronization" paragraph in the paper). The wide format
separates the sensors and puts them side by side:

    Index | C7_Acceleration X(g) | ... | T4_Acceleration X(g) | ... | T12_... | L5_...
    0     |  ...
    1     |  ...

Row k therefore holds the k-th sample of every sensor. Alignment is by SAMPLE
ORDER, not by timestamp. This assumes all sensors ran at the same nominal rate
(50 Hz), started at about the same time and rarely lost packets. Residual
offsets were not independently quantified (stated as a limitation in the paper).

EXPECTED INPUT (the unzipped Zenodo record in one folder)
---------------------------------------------------------
    <data-dir>/
        sensor_map.csv                  columns: mac_address, location
        trials.tsv                      columns: participant_id, trial, posture_code, posture_name, ...
        participant_01/
            participant_01_trial_01/data_0.csv
            ...
            participant_01_trial_18/data_0.csv
        participant_02/ ...

OUTPUT
------
    <out-dir>/
        <posture_code>_<posture_name>/participant_01_trial_03.csv   (wide files)
        trial_diagnostics.csv           (one row per trial x sensor x signal group)

USAGE
-----
    python make_wide_and_diagnostics.py --data-dir path/to/zenodo_files --out-dir wide_data
"""

import argparse
import re
import time
from pathlib import Path

import numpy as np
import pandas as pd

# ============================== SETTINGS ===================================
# Number of samples kept per sensor per trial: 30 s x 50 Hz (Table 6, step 2).
TRIM_SAMPLES = 1500

# Raw columns that are not carried into the wide files (the paper states that
# timestamp columns were not carried over). "Index" is added by this script.
NON_SIGNAL_COLUMNS = {"Time", "Chip Time()", "Device name", "Index"}

# Which raw columns belong to which signal group (matched on the column name).
SIGNAL_GROUPS = {
    "acceleration":     "Acceleration",
    "angular_velocity": "Angular velocity",
    "magnetic_field":   "Magnetic field",
    "euler_angles":     "Angle",
    "quaternions":      "Quaternions",
}

# Diagnostic thresholds. The first two are quoted in the manuscript.
HF_RATIO_THRESHOLD = 0.45      # High-Frequency Energy Ratio flagged if > 0.45
SPIKE_MAD_THRESHOLD = 2.0      # Spike MAD % flagged if > 2.0 %
# The two settings below define how those two metrics are computed.
HF_CUTOFF = 0.20               # cycles/sample (= 10 Hz at 50 Hz; Nyquist = 0.5)
SPIKE_MAD_K = 8.0              # a sample step is a spike if |diff| > K * MAD(diff)


# ============================ LOADING HELPERS ==============================
def make_unique(names):
    """Give repeated column names a suffix (name, name__2, name__3, ...)."""
    seen, out = {}, []
    for name in names:
        seen[name] = seen.get(name, 0) + 1
        out.append(name if seen[name] == 1 else f"{name}__{seen[name]}")
    return out


def read_raw_trial(csv_path: Path) -> pd.DataFrame:
    """Read one data_0.csv and remove stray whitespace in headers and text cells
    (e.g. the leading space in some Time values)."""
    df = pd.read_csv(csv_path)
    df.columns = make_unique([str(c).strip() for c in df.columns])
    for col in df.columns:
        if df[col].dtype == object:
            df[col] = df[col].astype(str).str.strip()
    return df


def load_sensor_map(path: Path) -> dict:
    """Return {mac address (lower case): anatomical location} from sensor_map.csv."""
    table = pd.read_csv(path)
    return {str(mac).strip().lower(): str(loc).strip()
            for mac, loc in zip(table["mac_address"], table["location"])}


def participant_number(text) -> int:
    """Extract the participant number from e.g. 'participant_07' or 7."""
    return int(re.search(r"\d+", str(text)).group())


def load_trial_table(path: Path) -> dict:
    """Return {(participant number, trial number): (posture_code, posture_name)}."""
    table = pd.read_csv(path, sep="\t")
    return {(participant_number(r.participant_id), int(r.trial)):
            (int(r.posture_code), str(r.posture_name).strip())
            for r in table.itertuples()}


def posture_folder_name(code: int, name: str) -> str:
    """Folder name such as '3_slouching' (safe for any operating system)."""
    safe = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    return f"{code}_{safe}"


# ============================ WIDE CONVERSION ==============================
def build_wide_trial(raw: pd.DataFrame, mac_to_location: dict) -> pd.DataFrame:
    """Turn one raw (interleaved) trial into a wide-format table.

    For each sensor: select its rows by MAC address, keep the original order,
    keep the first TRIM_SAMPLES samples, and prefix every column with the
    sensor location. The sensors are then joined on the sample index.
    """
    device = raw["Device name"].astype(str).str.strip().str.lower()
    signal_columns = [c for c in raw.columns if c.split("__")[0] not in NON_SIGNAL_COLUMNS]

    per_sensor = []
    for mac, location in mac_to_location.items():
        rows = raw.loc[device == mac, signal_columns].head(TRIM_SAMPLES)
        if rows.empty:
            continue  # this sensor sent nothing in this trial
        rows = rows.apply(pd.to_numeric, errors="coerce").reset_index(drop=True)
        rows.columns = [f"{location}_{c}" for c in rows.columns]
        per_sensor.append(rows)  # row number in `rows` = sample index

    # axis=1 joins on the sample index; a sensor with fewer samples is padded with NaN
    wide = pd.concat(per_sensor, axis=1) if per_sensor else pd.DataFrame()
    wide.insert(0, "Index", np.arange(len(wide), dtype=int))
    return wide


# ============================== DIAGNOSTICS ================================
def fill_nan_with_column_mean(x: np.ndarray) -> np.ndarray:
    """Replace NaNs by the mean of their column (0 if the column is all NaN)."""
    x = x.copy()
    for j in range(x.shape[1]):
        finite = np.isfinite(x[:, j])
        x[~finite, j] = x[finite, j].mean() if finite.any() else 0.0
    return x


def mad(values: np.ndarray) -> float:
    """Median absolute deviation."""
    return float(np.median(np.abs(values - np.median(values))))


def missing_percent(block: np.ndarray) -> float:
    """% of expected values that are NaN, counted over the full length of the
    wide file (so a sensor that delivered fewer samples than the others is
    reported as having missing data)."""
    return 100.0 * float(np.mean(~np.isfinite(block)))


def spike_mad_percent(block: np.ndarray, k: float = SPIKE_MAD_K) -> float:
    """Spike MAD %: percentage of sample-to-sample steps whose size exceeds
    k times the median absolute deviation of that axis' steps (per axis, then
    pooled over all axes of the signal group)."""
    if block.shape[0] < 4:
        return np.nan
    steps = np.diff(block, axis=0)
    n_spikes, n_total = 0, 0
    for j in range(steps.shape[1]):
        s = steps[np.isfinite(steps[:, j]), j]
        if s.size < 10:
            continue
        spread = mad(s)
        if spread == 0:
            continue  # constant/quantised axis: threshold would be zero
        n_spikes += int(np.sum(np.abs(s) > k * spread))
        n_total += s.size
    return 100.0 * n_spikes / n_total if n_total else np.nan


def high_frequency_energy_ratio(block: np.ndarray, cutoff: float = HF_CUTOFF) -> float:
    """Share of spectral power at or above `cutoff` (cycles/sample), averaged
    over axes. The mean (DC) is removed first. Needs at least 64 samples."""
    if block.shape[0] < 64:
        return np.nan
    x = fill_nan_with_column_mean(block)
    x = x - x.mean(axis=0, keepdims=True)
    high = np.fft.rfftfreq(x.shape[0], d=1.0) >= cutoff
    ratios = []
    for j in range(x.shape[1]):
        power = np.abs(np.fft.rfft(x[:, j])) ** 2
        if power.sum() > 0:
            ratios.append(power[high].sum() / power.sum())
    return float(np.mean(ratios)) if ratios else np.nan


def diagnose_trial(wide: pd.DataFrame, locations: list) -> list:
    """Compute the three diagnostics for every sensor x signal group of one trial."""
    rows = []
    for loc in locations:
        for group, keyword in SIGNAL_GROUPS.items():
            cols = [c for c in wide.columns if c.startswith(f"{loc}_") and keyword in c]
            if not cols:
                continue
            block = wide[cols].to_numpy(dtype=float)
            valid = block[np.any(np.isfinite(block), axis=1)]  # drop all-NaN rows

            hf = high_frequency_energy_ratio(valid)
            spike = spike_mad_percent(valid)
            miss = missing_percent(block)
            rows.append({
                "sensor": loc,
                "signal_group": group,
                "n_samples": len(wide),
                "missing_pct": miss,
                "hf_energy_ratio": hf,
                "spike_mad_pct": spike,
                "flag_missing": bool(miss > 0),
                "flag_hf_energy": bool(np.isfinite(hf) and hf > HF_RATIO_THRESHOLD),
                "flag_spikes": bool(np.isfinite(spike) and spike > SPIKE_MAD_THRESHOLD),
            })
    return rows


# ================================= MAIN ====================================
def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data-dir", required=True, type=Path,
                        help="Folder with sensor_map.csv, trials.tsv and the unzipped participant_XX folders")
    parser.add_argument("--out-dir", default=Path("wide_data"), type=Path,
                        help="Where wide files and trial_diagnostics.csv are written (default: wide_data)")
    args = parser.parse_args()

    mac_to_location = load_sensor_map(args.data_dir / "sensor_map.csv")
    trial_table = load_trial_table(args.data_dir / "trials.tsv")
    locations = list(mac_to_location.values())

    args.out_dir.mkdir(parents=True, exist_ok=True)
    report, start = [], time.time()

    trial_files = sorted(args.data_dir.glob("participant_*/participant_*_trial_*/data_0.csv"))
    if not trial_files:
        raise FileNotFoundError(f"No participant_XX/participant_XX_trial_YY/data_0.csv found in {args.data_dir}")

    for i, csv_path in enumerate(trial_files, 1):
        trial_name = csv_path.parent.name                 # e.g. participant_07_trial_03
        numbers = re.findall(r"\d+", trial_name)
        key = (int(numbers[0]), int(numbers[1]))          # (participant, trial)
        if key not in trial_table:
            print(f"  skipped {trial_name}: not listed in trials.tsv")
            continue
        code, name = trial_table[key]
        posture = posture_folder_name(code, name)

        wide = build_wide_trial(read_raw_trial(csv_path), mac_to_location)
        out_folder = args.out_dir / posture
        out_folder.mkdir(exist_ok=True)
        wide.to_csv(out_folder / f"{trial_name}.csv", index=False)

        for row in diagnose_trial(wide, locations):
            report.append({"participant": key[0], "trial": key[1], "posture": posture,
                           "file": f"{posture}/{trial_name}.csv", **row})
        print(f"[{i}/{len(trial_files)}] {trial_name} -> {posture}")

    diagnostics = pd.DataFrame(report)
    diagnostics.to_csv(args.out_dir / "trial_diagnostics.csv", index=False)

    flags = ["flag_missing", "flag_hf_energy", "flag_spikes"]
    print(f"\nWide files and trial_diagnostics.csv written to: {args.out_dir}")
    print(f"Elapsed: {time.time() - start:.1f} s")
    print("Number of flagged (trial x sensor x signal group) entries:")
    print(diagnostics[flags].sum().to_string())


if __name__ == "__main__":
    main()
