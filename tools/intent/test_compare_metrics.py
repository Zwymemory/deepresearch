"""Checks for the public replay. No paid receipts or network access."""

import json
import unittest
from unittest.mock import patch

import compare_metrics as metrics


class ComparisonTest(unittest.TestCase):
    def test_boundary_scores(self):
        self.assertEqual(metrics.binary(0.5), "research")
        self.assertEqual(
            [metrics.route(p) for p in (0.1, 0.5, 0.9)], ["chat", "clarify", "research"]
        )
        for invalid in (None, True, -1, 1.1, float("nan")):
            with self.assertRaises(ValueError):
                metrics.route(invalid)

    def test_exact_paired_counts_include_ties_only_in_denominator_of_accuracy(self):
        self.assertEqual(
            metrics.paired([True], [True]), {"gains": 0, "losses": 0, "p": 1.0}
        )
        self.assertEqual(
            metrics.paired([False] * 5, [True] * 5),
            {"gains": 5, "losses": 0, "p": 0.0625},
        )
        self.assertEqual(metrics.paired([True, False], [False, True])["p"], 1.0)

    @patch(
        "compare_metrics.read_jev",
        side_effect=AssertionError("No private scores in public replay"),
    )
    def test_replay_counts_every_case_and_preserves_six_regressions(self, _):
        data = json.loads(metrics.PUBLIC.read_text(encoding="utf-8"))
        report = metrics.summarize(data, False)
        fixed = {
            r["id"]
            for r in data["audit"]
            if r["before"] != r["gold"] and r["after"] == r["gold"]
        }
        self.assertEqual(fixed, metrics.SIX)
        for name, expected in (
            ("audit", (32, 38, 38)),
            ("blind", (55, 59, 65)),
            ("confirm", (58, 60, 63)),
        ):
            group = report[name]
            policies = group["policies"]
            self.assertEqual(
                tuple(policies[k]["correct"] for k in ("before", "scoped", "after")),
                expected,
            )
            for policy in policies.values():
                self.assertEqual(
                    group["n"],
                    sum(
                        policy[k]
                        for k in (
                            "correct",
                            "missed",
                            "unnecessary",
                            "clarify_research",
                            "clarify_chat",
                        )
                    ),
                )
            # The broad local policy only skipped decisions matching full threshold inference on these fixtures.
            self.assertTrue(
                all(r["after"] == metrics.route(r["probability"]) for r in data[name])
            )

    def test_refuses_inconsistent_mask_or_missing_confirm_group(self):
        data = json.loads(metrics.PUBLIC.read_text(encoding="utf-8"))
        row = data["blind"][0]
        row["scoredBefore"], row["scoredScoped"] = True, False
        with self.assertRaises(ValueError):
            metrics.validate([row])
        data["confirm"].pop()
        with self.assertRaises(ValueError):
            metrics.summarize(data, False)

    def test_incomplete_jev_receipts_cannot_be_reported_as_complete(self):
        with patch("compare_metrics.RECEIPTS") as path:
            path.read_text.return_value = ""
            with self.assertRaises(ValueError):
                metrics.read_jev([])
