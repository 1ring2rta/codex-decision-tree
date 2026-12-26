# Reproduce the validation example

[Read the post](../../README.md#we-held-out-the-wrong-thing) · [PDF](article.pdf) · [Download the interactive article](https://raw.githubusercontent.com/1ring2rta/codex-decision-tree/main/docs/validation/article.html)

From this directory, use Python 3.12 on CPU.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
curl -fL 'https://archive.ics.uci.edu/ml/machine-learning-databases/00240/UCI%20HAR%20Dataset.zip' -o har.zip
.venv/bin/python train.py har.zip --out rerun.csv
```

The script checks the archive SHA-256 and reads only the published training partition. The archive digest is `2045e435c955214b38145fb5fa00776c72814f01b203fec405152dac7d5bfeb0`.

## What changed

Both runs use the same 7,352 sensor windows from 21 participants, 561 supplied features and seven validation folds. A fresh standardizer and logistic regression model are fitted on the training rows of each fold. Accuracy pools one out-of-fold prediction per window.

For the person split, each fold holds out three people. For the window split, we permute those fold IDs within each activity. This preserves the number of examples per class in each fold while allowing the same participant and overlapping windows on both sides. The official test partition stays untouched.

| Validation unit | Correct windows | Accuracy | Participant 14, walking |
| --- | ---: | ---: | ---: |
| Window | 7,240 / 7,352 | 98.48% | 57 / 59 |
| Person | 6,900 / 7,352 | 93.85% | 0 / 59 |

[Predictions](predictions.csv) use the original one-based row order and activity codes. Codes 1 through 6 mean walking, going upstairs, going downstairs, sitting, standing and lying down. For participant 14, filter for `participant=14` and `actual=1`. Every `person_prediction` in that subset is 2. The interactive article reads the walking predictions for all 21 people from this run.

The terminal screens show a local replay with Codex CLI 0.179.0, scripted model responses and monochrome rendering. The classifier was trained separately by [train.py](train.py).

## Data credit

J. Reyes-Ortiz, D. Anguita, A. Ghio, L. Oneto and X. Parra (2013). [Human Activity Recognition Using Smartphones](https://doi.org/10.24432/C54S4K). UCI Machine Learning Repository. The labels, participant IDs and derived figures are shared under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). We added fold assignments and model predictions.
