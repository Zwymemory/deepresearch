"""Recompute the public holdout receipt using only Python's standard library."""

import ast
import json
import math
from collections import Counter
from pathlib import Path

from weights import MODEL, REV, SHA256, digest

HERE = Path(__file__).resolve().parent
LABELS = ("research", "chat")
SIZES = {"train": 160, "dev": 40, "test": 60}


def check(condition, message):
    if not condition:
        raise ValueError(message)


def finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def verify_config(report):
    # Read literal settings without importing the training module or loading MLX.
    settings = {}
    literals = {"LABELS", "SYSTEM", "ADAPTER"}
    tree = ast.parse((HERE / "experiment.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        target = node.targets[0]
        if isinstance(target, ast.Name) and target.id in literals:
            settings[target.id] = ast.literal_eval(node.value)
        elif isinstance(target, ast.Tuple):
            names = [name.id for name in target.elts]
            if "EPOCHS" in names:
                settings.update(zip(names, ast.literal_eval(node.value), strict=True))

    check(settings["LABELS"] == LABELS, "Unexpected training labels")
    expected = {
        "model": MODEL,
        "revision": REV,
        "weights_sha256": SHA256["model.safetensors"],
        "choices": {"A": "research", "B": "chat"},
        "matrix_order": "rows=truth, columns=prediction; research, chat",
        "selection": "minimum dev cross_entropy",
        "prompt": settings["SYSTEM"],
        "adapter": settings["ADAPTER"],
        "seed": settings["SEED"],
        "batch_size": settings["BATCH"],
        "adam_learning_rate": settings["LR"],
        "counts": SIZES,
    }
    for key, value in expected.items():
        check(report.get(key) == value, f"Unexpected {key}")
    return settings["EPOCHS"]


def read_rows(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def verify_splits(root, report):
    seen = {"id": set(), "text": set(), "group": set()}
    splits = {}
    for split, size in SIZES.items():
        path = root.parent / "data" / f"{split}.jsonl"
        check(digest(path) == report["data_sha256"][split], f"Stale {split} split")
        rows = read_rows(path)
        labels = Counter(row["label"] for row in rows)
        expected = {label: size // 2 for label in LABELS}
        check(labels == expected, f"Wrong {split} balance")
        for key, previous in seen.items():
            values = {row[key].strip() for row in rows}
            check("" not in values, f"Empty {key}")
            check(previous.isdisjoint(values), f"Overlapping {key}")
            check(key == "group" or len(values) == size, f"Duplicate {key} in {split}")
            previous.update(values)
        splits[split] = rows
    return splits["test"]


def verify_metrics(metrics, size):
    matrix = metrics["matrix"]
    check(len(matrix) == 2 and metrics["n"] == size, "Wrong matrix size")
    for row in matrix:
        valid = len(row) == 2 and all(type(n) is int and n >= 0 for n in row)
        check(valid, "Bad counts")
        check(sum(row) == size // 2, "Wrong class totals")
    (tp, fn), (fp, tn) = matrix
    for key, value in {
        "accuracy": (tp + tn) / size,
        "research_precision": tp / max(1, tp + fp),
        "research_recall": tp / (tp + fn),
        "macro_f1": sum(k / (2 * k + fp + fn) for k in (tp, tn)),
    }.items():
        actual = metrics[key]
        check(finite(actual) and 0 <= actual <= 1, f"Invalid {key}")
        check(math.isclose(actual, value, abs_tol=2e-6), f"Wrong {key}")
    loss = metrics["cross_entropy"]
    check(finite(loss) and loss >= 0, "Invalid cross entropy")


def verify_epochs(report, count):
    epochs = report["epochs"]
    check(len(epochs) == count, "Incomplete training history")
    for index, row in enumerate(epochs, start=1):
        check(type(row["epoch"]) is int and row["epoch"] == index, "Wrong epoch order")
        loss = row["train_loss"]
        check(finite(loss) and loss >= 0, "Invalid training loss")
        verify_metrics(row["dev"], SIZES["dev"])
    selected = min(epochs, key=lambda row: row["dev"]["cross_entropy"])
    check(selected["epoch"] == report["selected_epoch"], "Wrong checkpoint selection")


def verify_receipt(root=HERE):
    report = json.loads((root / "metrics.json").read_text(encoding="utf-8"))
    epoch_count = verify_config(report)
    gold = verify_splits(root, report)
    verify_epochs(report, epoch_count)
    path = root / "test-predictions.jsonl"
    check(digest(path) == report["predictions_sha256"], "Stale predictions")
    verify_predictions(gold, read_rows(path), report["test"])


def verify_predictions(gold, predictions, metrics):
    results = list(zip(gold, predictions, strict=True))
    for key in ("base", "lora"):
        counts = [[0, 0], [0, 0]]
        loss = 0.0
        for row, result in results:
            expected = (row["id"], row["label"])
            check(expected == (result["id"], result["gold"]), "Label drift")
            pred = result[key]
            left, right = (pred["logits"][label] for label in LABELS)
            check(finite(left) and finite(right), "Invalid logits")
            gap = left - right
            ratio = math.exp(-abs(gap))
            p = (1 if gap >= 0 else ratio) / (1 + ratio)
            for label, prob in zip(LABELS, (p, 1 - p), strict=True):
                score = pred["scores"][label]
                check(finite(score) and 0 <= score <= 1, "Invalid score")
                check(math.isclose(score, prob, abs_tol=1e-6), "Score mismatch")
            index = int(right > left)
            check(LABELS[index] == pred["label"], "Prediction drift")
            target = LABELS.index(row["label"])
            counts[target][index] += 1
            loss += max(0, gap if target else -gap) + math.log1p(ratio)
        expected = metrics[key]
        verify_metrics(expected, len(results))
        check(counts == expected["matrix"], "Count mismatch")
        check(
            math.isclose(expected["cross_entropy"], loss / len(results), abs_tol=2e-6),
            f"Mismatch in {key}.cross_entropy",
        )
    for key in ("base", "lora"):
        result = metrics[key]
        print(key, result["matrix"], result["macro_f1"])


if __name__ == "__main__":
    verify_receipt()
