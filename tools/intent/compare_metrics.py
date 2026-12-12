"""Offline paired comparison of intent policies. --with-jev reads local receipts only."""

import argparse
import json
import math
import statistics
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PUBLIC = ROOT / "frontend/src/demo/routeComparison.json"
RECEIPTS = ROOT / "target/comparison-jev.jsonl"
SIX = {"audit-003", "audit-005", "audit-026", "audit-029", "audit-036", "audit-040"}


def binary(p):
    if type(p) not in (int, float) or not 0 <= p <= 1:
        raise ValueError("Invalid probability")
    return "research" if p >= 0.5 else "chat"


def route(p):
    answer = binary(p)
    return "clarify" if 0.1 < p < 0.9 else answer


def paired(baseline, candidate):
    """Two-sided exact McNemar on paired correctness. Clarification is not a correct prediction."""
    gains = losses = 0
    for old, new in zip(baseline, candidate, strict=True):
        gains += new and not old
        losses += old and not new
    n = gains + losses
    tail = sum(math.comb(n, k) for k in range(min(gains, losses) + 1))
    return {"gains": gains, "losses": losses, "p": min(1.0, 2 * tail / (1 << n))}


def validate(rows):
    if not rows or len({r["id"] for r in rows}) != len(rows):
        raise ValueError("Missing or repeated samples")
    for r in rows:
        if r["gold"] not in ("research", "chat") or r["modelOnly"] != binary(
            r["probability"]
        ):
            raise ValueError("Invalid gold or binary label")
        if r["rules"] not in ("chat", "research"):
            raise ValueError("Invalid rules-only prediction")
        for policy in ("before", "scoped", "after"):
            scored = r["scored" + policy.title()]
            if type(scored) is not bool or r[policy] != (
                route(r["probability"]) if scored else r["rules"]
            ):
                raise ValueError("Inconsistent scoring mask or prediction")
        if not r["scoredBefore"] <= r["scoredScoped"] <= r["scoredAfter"]:
            raise ValueError("Expected nested review policies")


def compare(rows, jev=None):
    """Count simulated per-policy calls, not the cost of collecting the full set of scores."""
    validate(rows)
    policies = {}
    hits = {}
    n = len(rows)
    baseline = [r["before"] == r["gold"] for r in rows]

    def add(name, predict, qwen_calls, jev_calls=0):
        decisions = [predict(r) for r in rows]
        hits[name] = [r["gold"] == d for r, d in zip(rows, decisions, strict=True)]

        def count(gold, predicted):
            return sum(
                r["gold"] == gold and d == predicted
                for r, d in zip(rows, decisions, strict=True)
            )

        policies[name] = {
            "correct": sum(hits[name]),
            "missed": count("research", "chat"),
            "unnecessary": count("chat", "research"),
            "clarify_research": count("research", "clarify"),
            "clarify_chat": count("chat", "clarify"),
            "qwen_calls": qwen_calls,
            "jev_calls": jev_calls,
            **paired(baseline, hits[name]),
        }

    add("rules", lambda r: r["rules"], 0)
    add("qwen_binary", lambda r: r["modelOnly"], n)
    add("qwen_threshold", lambda r: route(r["probability"]), n)
    original = sum(r["scoredBefore"] for r in rows)
    strict = sum(r["scoredScoped"] for r in rows)
    improved = sum(r["scoredAfter"] for r in rows)
    add("before", lambda r: r["before"], original)
    add("scoped", lambda r: r["scoped"], strict)
    add("after", lambda r: r["after"], improved)
    report = {
        "n": n,
        "baseline": "before",
        "policies": policies,
        "paired_extra": {"after_vs_scoped": paired(hits["scoped"], hits["after"])},
    }
    if jev is None:
        return report

    def hosted(r):
        return route(jev[r["id"]]["probability"])

    add("jev_binary", lambda r: binary(jev[r["id"]]["probability"]), 0, n)
    add("jev_threshold", hosted, 0, n)
    add(
        "jev_before",
        lambda r: hosted(r) if r["scoredBefore"] else r["rules"],
        0,
        original,
    )
    add(
        "jev_scoped",
        lambda r: hosted(r) if r["scoredScoped"] else r["rules"],
        0,
        strict,
    )
    add(
        "jev_new_only",
        lambda r: (
            hosted(r) if r["scoredScoped"] and not r["scoredBefore"] else r["before"]
        ),
        original,
        strict - original,
    )
    # Exploratory replay only. The deployed router never silently switches providers.
    add(
        "jev_on_clarify",
        lambda r: hosted(r) if r["after"] == "clarify" else r["after"],
        improved,
        sum(r["after"] == "clarify" for r in rows),
    )
    report["paired_extra"] |= {
        "jev_binary_vs_qwen_binary": paired(hits["qwen_binary"], hits["jev_binary"]),
        "jev_threshold_vs_qwen_threshold": paired(
            hits["qwen_threshold"], hits["jev_threshold"]
        ),
        "jev_scoped_vs_jev_before": paired(hits["jev_before"], hits["jev_scoped"]),
        "jev_new_only_vs_scoped": paired(hits["scoped"], hits["jev_new_only"]),
        "jev_on_clarify_vs_after": paired(hits["after"], hits["jev_on_clarify"]),
    }
    return report


def read_jev(blind):
    expected = SIX | {r["id"] for r in blind}
    scores = {}
    for line in RECEIPTS.read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        key, score = record["id"], record["score"]
        if key not in expected or key in scores or score["state"] != "ok":
            raise ValueError("Unexpected, repeated or unsuccessful Jev receipt")
        binary(score["probability"])
        for field in ("elapsedMs", "inputTokens", "outputTokens"):
            if type(score[field]) is not int or score[field] < 0:
                raise ValueError("Invalid Jev usage")
        scores[key] = score
    if len(scores) != 78 or set(scores) != expected:
        raise ValueError("Incomplete Jev measurements")
    return scores


def usage(scores):
    latency = sorted(s["elapsedMs"] for s in scores)
    return {
        "calls": len(latency),
        "median_ms": statistics.median(latency),
        "p95_ms": latency[math.ceil(0.95 * len(latency)) - 1],  # nearest rank
        "over_8000ms": sum(ms > 8000 for ms in latency),
        "input_tokens": sum(s["inputTokens"] for s in scores),
        "output_tokens": sum(s["outputTokens"] for s in scores),
    }


def summarize(data, with_jev):
    if [len(data[s]) for s in ("audit", "blind", "confirm")] != [40, 72, 80]:
        raise ValueError("Unexpected evaluation set size")
    scores = read_jev(data["blind"]) if with_jev else None
    report = {
        name: compare(data[name], scores if name == "blind" else None)
        for name in ("audit", "blind", "confirm")
    }
    if scores is not None:
        six = [r for r in data["audit"] if r["id"] in SIX]
        if len(six) != 6 or any(
            r["gold"] != "research" or r["before"] != "chat" for r in six
        ):
            raise ValueError("Unexpected targeted audit subset")
        old = [scores[r["id"]] for r in six]
        report["jev_six"] = {
            "n": len(old),
            "binary_correct": sum(binary(s["probability"]) == "research" for s in old),
            "threshold_correct": sum(
                route(s["probability"]) == "research" for s in old
            ),
            "missed": sum(route(s["probability"]) == "chat" for s in old),
            "clarify": sum(route(s["probability"]) == "clarify" for s in old),
        }
        report["jev_usage"] = {
            "six": usage(old),
            "blind": usage([scores[r["id"]] for r in data["blind"]]),
            "all": usage(list(scores.values())),
        }
    return report


def display(report):
    print("配对基线为原版 Qwen 混合策略 before，澄清不算正确。调用数按策略模拟。")
    for name in ("audit", "blind", "confirm"):
        group = report[name]
        print(f"\n{name}  n={group['n']}")
        print(
            "策略              正确 漏判 误报 研究澄清 对话澄清 Qwen调用 Jev调用 改善 退步 双侧精确p"
        )
        for policy, m in group["policies"].items():
            print(
                f"{policy:17} {m['correct']:4} {m['missed']:4} {m['unnecessary']:4} "
                f"{m['clarify_research']:6} {m['clarify_chat']:7} {m['qwen_calls']:7} {m['jev_calls']:6} "
                f"{m['gains']:4} {m['losses']:4} {m['p']:.6g}"
            )
        for label, pair in group.get("paired_extra", {}).items():
            print(label, pair)
    if "jev_six" in report:
        print("\nJev 旧六条", report["jev_six"])
        for label, totals in report["jev_usage"].items():
            print("Jev 实测", label, totals)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--with-jev",
        action="store_true",
        help="Read existing local Jev scores. No network requests.",
    )
    parser.add_argument("--json", action="store_true", help="Print only aggregate JSON")
    args = parser.parse_args()
    try:
        result = summarize(
            json.loads(PUBLIC.read_text(encoding="utf-8")), args.with_jev
        )
    except (OSError, KeyError, TypeError, ValueError) as exc:
        parser.error(
            f"Missing or inconsistent comparison records ({type(exc).__name__})"
        )
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        display(result)
