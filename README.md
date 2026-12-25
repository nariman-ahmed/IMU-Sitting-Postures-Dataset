# IMU Sitting Postures Dataset – code

Code accompanying the paper **"Sitting posture dataset from Egyptian university
students using four wearable inertial measurement units"**.

The dataset itself (raw recordings of 46 participants, with participant, trial and
sensor metadata) is hosted on Zenodo and is **not** stored in this repository:

> **Dataset:** https://doi.org/10.5281/zenodo.25219375 (CC BY 4.0). This is the concept
> DOI, which always resolves to the latest version. The version used in the paper is
> v3, https://doi.org/10.5281/zenodo.25241574

This repository contains the code that converts the raw recordings into a
wide-format, checks their signal integrity, computes the technical-validation
statistics (signal quality and repeated-measures tests across postures), and runs the baseline classifier
(Leave-One-Subject-Out cross-validation). Please cite both the paper and the dataset
(see `CITATION.cff`).

## Repository contents

```
├── scripts/
│   ├── make_wide_and_diagnostics.py       raw -> wide-format files + per-trial diagnostics
│   └── technical_validation_stats.py      signal quality indicators + repeated-measures statistics
├── notebooks/
│   └── loso_evaluation.ipynb              preprocessing + LOSO baseline CNN
├── requirements.txt
├── CITATION.cff
└── LICENSE
```

## Pipeline

**Step 0 – Install** (Python 3.11)
```bash
pip install -r requirements.txt
```

**Step 1 – Download and unzip the Zenodo record.** Put `sensor_map.csv`, `trials.tsv`
and all `participant_XX.zip` archives, unzipped, in one folder:
```
zenodo_files/
├── sensor_map.csv
├── trials.tsv
├── participant_01/participant_01_trial_01/data_0.csv
├── ...
└── participant_46/...
```

**Step 2 – Convert to wide format**
```bash
python scripts/make_wide_and_diagnostics.py --data-dir zenodo_files --out-dir wide_data
```
In the raw `data_0.csv`, the four Bluetooth sensors are interleaved in order of
reception and have no shared clock. The script separates the sensors using their MAC
address (`sensor_map.csv`), keeps the first 1,500 samples (30 s at 50 Hz) of each
sensor, and places the four sensors side by side. Row *k* holds the *k*-th sample of
every sensor, so alignment is **by sample order, not by timestamp**.

It writes:
- `wide_data/<posture_code>_<posture_name>/participant_XX_trial_YY.csv`
- `wide_data/trial_diagnostics.csv`: for every trial, sensor and signal group, the
  percentage of missing samples, the High-Frequency Energy Ratio and the Spike MAD %,
  with flags where the thresholds described in the paper are exceeded.

**Step 3 – Technical-validation statistics**
```bash
python scripts/technical_validation_stats.py --data-dir zenodo_files --out-dir stats_out
```
This script reads the raw `data_0.csv` recordings of all 46 participants (it does not
use the wide files) and computes the statistics reported in the Technical Validation
section of the paper:
- a signal smoothness index and dropout rate for every trial, sensor and channel
  (`trial_quality.csv`, `table_smoothness_dropout_paper_format.csv`);
- Friedman tests across the six postures for every channel, with Kendall's W and
  bootstrap 95% confidence intervals (`table_friedman_paper_format.csv`);
- Wilcoxon signed-rank tests for the 15 posture pairs, with median differences,
  confidence intervals and rank-biserial correlations
  (`Supplementary_Table_S1_pairwise.csv`);
- an audit of recording structure and timing (`timing_audit.csv`) and a check of
  quaternions against Euler angles (`quaternion_vs_euler_check.csv`).

Results are written to `all_participants/` and, as a sensitivity analysis without
Participant 29, to `excluding_participant_29/`. The paper reports the
all-participants results. A summary of the main numbers is in `manuscript_numbers.txt`.

**Step 4 – Run the baseline.** Open `notebooks/loso_evaluation.ipynb`, set the path to
`wide_data` in the first cell, and run all cells. The notebook applies the
preprocessing pipeline of the paper (Table 6), cuts the signals into 4-second windows
(200 samples, 50 % overlap), and evaluates a CNN with Leave-One-Subject-Out
cross-validation. Participant 29 is excluded from the baseline, as described in the
paper. The notebook is stored without outputs; the reported results are in the paper.

## Posture classes

| Code | Posture |
|---|---|
| P1 | Backward bending |
| P2 | Upright |
| P3 | Slouching |
| P4 | Forward bending |
| P5 | Right bending |
| P6 | Left bending |

## Notes

- The released Zenodo files are the **raw** recordings. None of the preprocessing
  steps is applied to them; they are applied inside the notebook.
- The sensor-to-body mapping (C7, T4, T12, L5) is given by `sensor_map.csv` and is the
  same in all trials.
- Random seeds are fixed in the notebook, but results can still differ slightly across
  TensorFlow versions and hardware.

## Licence

The code is released under the MIT licence (`LICENSE`). The dataset on Zenodo is
released under CC BY 4.0.

## Contact

Aliaa Rehan Youssef – Aliaa.rehan@eng.cu.edu.eg
