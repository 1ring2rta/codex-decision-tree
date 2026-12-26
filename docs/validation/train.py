"""Run the two validation splits in 'We held out the wrong thing' on CPU."""

import argparse
import csv
import hashlib
from pathlib import Path
from zipfile import ZipFile

import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from threadpoolctl import threadpool_limits

SHA256 = "2045e435c955214b38145fb5fa00776c72814f01b203fec405152dac7d5bfeb0"
FOLDS = 7


def load_training_set(archive):
    if hashlib.sha256(archive.read_bytes()).hexdigest() != SHA256:
        raise ValueError("Check the UCI HAR archive URL and SHA-256 in README.md.")
    prefix = "UCI HAR Dataset/train/"
    with ZipFile(archive) as data:
        features = np.loadtxt(data.open(prefix + "X_train.txt"))
        labels = np.loadtxt(data.open(prefix + "y_train.txt"), dtype=int)
        people = np.loadtxt(data.open(prefix + "subject_train.txt"), dtype=int)
    assert features.shape == (7352, 561) and len(np.unique(people)) == 21
    return features, labels, people


def make_folds(people, labels):
    random = np.random.default_rng(42)
    by_person = np.full(len(people), -1)
    groups = np.split(random.permutation(np.unique(people)), FOLDS)
    for fold, members in enumerate(groups):
        by_person[np.isin(people, members)] = fold

    # Shuffle the fold labels within each activity. This keeps the same
    # number of windows per activity in each corresponding validation fold.
    by_window = by_person.copy()
    for label in np.unique(labels):
        mask = labels == label
        by_window[mask] = random.permutation(by_person[mask])

    for k in range(FOLDS):
        test_ids = set(people[by_person == k])
        assert len(test_ids) == 3 and test_ids.isdisjoint(people[by_person != k])
        assert np.array_equal(
            np.bincount(labels[by_person == k]), np.bincount(labels[by_window == k])
        )
    return {"window": by_window, "person": by_person}


def predict(features, labels, folds):
    pred = np.zeros_like(labels)
    for k in range(FOLDS):
        valid = folds == k
        model = make_pipeline(StandardScaler(), LogisticRegression(C=1, max_iter=2000))
        model.fit(features[~valid], labels[~valid])
        pred[valid] = model.predict(features[valid])
    assert np.all(pred > 0)
    return pred


def run(archive, output):
    x, y, people = load_training_set(archive)
    rows = {"row": np.arange(1, len(y) + 1), "participant": people, "actual": y}
    walks = (people == 14) & (y == 1)
    for name, folds in make_folds(people, y).items():
        pred = predict(x, y, folds)
        rows[name + "_fold"] = folds + 1
        rows[name + "_prediction"] = pred
        correct = int(np.sum(pred == y))
        print(f"By {name}: {correct}/{len(y)} correct ({correct / len(y):.2%})")
        print(
            f"  Participant 14, walking: {sum(pred[walks] == 1)}/{walks.sum()} correct"
        )
        print(
            f"  Walking called upstairs: {sum((y == 1) & (pred == 2))} overall, "
            f"{sum(pred[walks] == 2)} for participant 14"
        )
    with output.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(rows)
        writer.writerows(zip(*rows.values(), strict=True))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help="Path to UCI HAR Dataset.zip")
    parser.add_argument("--out", type=Path, default=Path("predictions.csv"))
    args = parser.parse_args()
    with threadpool_limits(limits=1):
        run(args.archive, args.out)
