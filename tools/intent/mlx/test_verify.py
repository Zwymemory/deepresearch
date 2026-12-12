"""Offline regression cases for the MLX receipt using temporary copies."""

import io
import json
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from copy import deepcopy
from pathlib import Path

from verify import HERE, SIZES, read_rows, verify_receipt
from weights import digest


def rewrite(path, rows):
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return digest(path)


class ReceiptTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "mlx"
        self.data = self.root.parent / "data"
        self.root.mkdir()
        self.data.mkdir()
        for split in SIZES:
            shutil.copy(HERE.parent / "data" / f"{split}.jsonl", self.data)
        shutil.copy(HERE / "test-predictions.jsonl", self.root)
        self.report = json.loads((HERE / "metrics.json").read_text(encoding="utf-8"))

    def reject(self, report, reason):
        (self.root / "metrics.json").write_text(json.dumps(report), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, reason), redirect_stdout(io.StringIO()):
            verify_receipt(self.root)

    def test_published_receipt_recomputes_without_mlx(self):
        output = io.StringIO()
        with redirect_stdout(output):
            verify_receipt()
        self.assertIn("base [[14, 16], [0, 30]] 0.712919", output.getvalue())
        self.assertIn("lora [[29, 1], [1, 29]] 0.966667", output.getvalue())

    def test_label_mapping_prompt_and_experiment_metadata_are_bound(self):
        for key, value in {
            "choices": {"A": "chat", "B": "research"},
            "matrix_order": "columns=truth",
            "selection": "minimum test cross_entropy",
            "prompt": "different instructions",
            "adapter": {},
            "seed": 0,
            "batch_size": 8,
            "adam_learning_rate": 1.0,
            "counts": {"test": 60},
        }.items():
            with self.subTest(key=key):
                self.reject({**self.report, key: value}, f"Unexpected {key}")

    def test_complete_ordered_history_and_finite_losses_are_required(self):
        epochs = self.report["epochs"]
        self.reject({**self.report, "epochs": epochs[-1:]}, "Incomplete training")
        repeated = [epochs[1], *epochs[1:]]
        self.reject({**self.report, "epochs": repeated}, "Wrong epoch order")
        self.reject({**self.report, "selected_epoch": 5}, "Wrong checkpoint")
        for loss in (-1, True, float("nan"), float("inf")):
            report = deepcopy(self.report)
            report["epochs"][0]["dev"]["cross_entropy"] = loss
            with self.subTest(loss=loss):
                self.reject(report, "Invalid cross entropy")
        self.report["epochs"][0]["train_loss"] = -1
        self.reject(self.report, "Invalid training loss")

    def test_dev_counts_and_metrics_cannot_disagree(self):
        dev = self.report["epochs"][0]["dev"]
        dev["macro_f1"] = 0
        self.reject(self.report, "Wrong macro_f1")
        dev["matrix"][0][0] -= 1
        self.reject(self.report, "Wrong class totals")

    def test_rehashed_splits_cannot_overlap_duplicate_or_change_balance(self):
        path = self.data / "dev.jsonl"
        rows = read_rows(path)
        train = read_rows(self.data / "train.jsonl")[0]
        for field, value, reason in (
            ("id", train["id"], "Overlapping id"),
            ("group", train["group"], "Overlapping group"),
            ("text", " " + train["text"], "Overlapping text"),
            ("text", rows[1]["text"], "Duplicate text"),
            ("label", "chat", "Wrong dev balance"),
        ):
            with self.subTest(field=field, value=value):
                changed = [{**rows[0], field: value}, *rows[1:]]
                self.report["data_sha256"]["dev"] = rewrite(path, changed)
                self.reject(self.report, reason)

    def test_rehashed_predictions_still_require_matching_gold_and_scores(self):
        path = self.root / "test-predictions.jsonl"
        rows = read_rows(path)
        for field, reason in (("gold", "Label drift"), ("scores", "Score mismatch")):
            changed = deepcopy(rows)
            if field == "gold":
                changed[0]["gold"] = "chat"
            else:
                changed[0]["lora"]["scores"]["research"] = 0.5
            self.report["predictions_sha256"] = rewrite(path, changed)
            self.reject(self.report, reason)
