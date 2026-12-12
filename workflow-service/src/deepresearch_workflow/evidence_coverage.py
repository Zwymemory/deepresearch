"""Whole-claim factual coverage gate; semantic assessments remain model proposals.

The encoded MODEL receipt retains every original relation, reason and coverage
assessment. Native projection can only reduce support, never manufacture it.
"""

from __future__ import annotations

import copy
import hashlib
import json

from jsonschema import Draft202012Validator

from .evidence_check import EvidenceCheckError, canonical

VERSION = "claim-factual-coverage/1"
TOP_LEVEL_VERSION = "claim-factual-coverage-map/1"
ENCODINGS = frozenset({VERSION, TOP_LEVEL_VERSION})
PROJECTION = "supports-to-insufficient/1"
INCOMPLETE_REASON = (
    "coverage_incomplete: the whole claim contains unverified factual parts; "
    "see the recorded factual_coverage assessment and follow-up gaps."
)


def schema():
    return {
        "type": "object",
        "properties": {
            "status": {"enum": ["complete", "partial", "uncertain"]},
            "unverified_parts": {
                "type": "array", "items": {
                    "type": "string", "minLength": 1, "maxLength": 500, "pattern": r"\S"
                },
                "maxItems": 8, "uniqueItems": True,
            },
        },
        "required": ["status", "unverified_parts"],
        "additionalProperties": False,
        "allOf": [{
            "if": {"properties": {"status": {"const": "complete"}}},
            "then": {"properties": {"unverified_parts": {"maxItems": 0}}},
            "else": {"properties": {"unverified_parts": {"minItems": 1}}},
        }],
    }


def checked(value):
    if not Draft202012Validator(schema()).is_valid(value):
        raise EvidenceCheckError("CHECK_RESPONSE_INVALID")
    return value


def project(claim):
    """Consume a checked model-only field, leaving native IDs/quotes/claim text intact."""
    coverage = checked(claim.pop("factual_coverage", None))
    if coverage["status"] != "complete":
        for relation in claim["relations"]:
            if relation["relation"] == "supports":
                relation["relation"] = "insufficient"
                relation["reason"] = INCOMPLETE_REASON


def encoding(value):
    if value is None:
        return VERSION
    if value not in ENCODINGS:
        raise EvidenceCheckError("CHECK_REQUEST_INVALID")
    return value


def instruction(*, coverage_encoding=None):
    if encoding(coverage_encoding) == TOP_LEVEL_VERSION:
        return (
            "\nWHOLE-CLAIM FACTUAL COVERAGE: return factual_coverage as a TOP-LEVEL map "
            "with exactly the same claim-ID keys as claims; never nest it inside a claim. "
            "Assess the UNION of ALL CURRENT supplied ORIGINAL snapshots against EVERY "
            "material factual assertion in the ENTIRE claim, including optional details, "
            "numbers/defaults, lifecycle/persistence/recovery behavior, limits/guarantees, "
            "Version/release identifiers, project identity, named standards, claimed test "
            "coverage and facts asserted as known in applicability. A correct core answer "
            "does not cover an unread extra clause. Different originals may jointly cover "
            "all parts. Complete requires every factual part established and no "
            "unverified_parts. Partial/uncertain requires 1-8 distinct nonblank specific "
            "unverified_parts, at most 500 characters each. Saved reports, memory and "
            "conversation history are leads only, never current evidence. Unknown "
            "applicability is not permission to import a version into the claim body. "
            "Clearly labeled hypothetical examples/fictional values/illustrative code "
            "need not occur verbatim in originals, but their mechanism must be grounded; "
            "never falsely claim execution or that an original contains the example. "
            "Preserve contrary evidence/refutes. Coverage is separate from plan, answer "
            "and source alignment. Partial/uncertain only downgrades supports to "
            "insufficient; raw coverage and original reasons remain in the hash-bound "
            "MODEL receipt."
        )
    result = (
        "\nWHOLE-CLAIM FACTUAL COVERAGE: for EACH claim return factual_coverage with "
        "status complete|partial|uncertain and unverified_parts. Assess the UNION of ALL "
        "current supplied ORIGINAL snapshots against EVERY material factual assertion in "
        "the ENTIRE claim text, including optional details, numerical values, defaults, "
        "lifecycle behavior, persistence, recovery, limits and implementation guarantees. "
        "A correct central answer is not enough when another factual clause lacks support. "
        "One source may establish one part and another source the rest; no single source "
        "needs to contain the whole answer. Complete requires every material factual part "
        "to be established across those originals and unverified_parts MUST be empty. "
        "If any real-world factual part is absent or uncertain, use partial or uncertain "
        "and list the specific unverified clauses (1-8 distinct concise strings, at most "
        "500 characters each). Never choose complete merely because the quoted source "
        "supports the requested core mechanism. Do not treat your general knowledge, a "
        "plausible implementation or a named code symbol as read evidence. "
        "Clearly author-labeled hypothetical examples, fictional variable values and "
        "illustrative code need not occur verbatim in the original: verify their underlying "
        "mechanism, clearly keep them illustrative, and reject unsupported assertions that "
        "the code was executed or the source contains those exact examples. "
        "Preserve per-source refutes and contrary evidence even when overall factual "
        "coverage is incomplete. This field assesses factual coverage, separately from "
        "planning_alignment, answer_alignment and source_alignment. Partial/uncertain "
        "coverage conservatively downgrades all proposed supports for that claim to "
        "insufficient; it never changes a refutes relation. The server preserves the raw "
        "coverage and original reasons in the hash-bound encoded MODEL receipt."
    )
    return result


def enclosing_shape(result_schema=None):
    aligned, sources = True, True
    if result_schema is not None:
        aligned = "planning_alignment" in result_schema["properties"]
        claim_schema = next(iter(result_schema["properties"]["claims"]["properties"].values()))
        sources = bool(claim_schema["properties"]["relations"]["properties"])
    relation = {
        "relation": "CHOOSE_RELATION", "quote": {"start_paragraph": 0, "end_paragraph": 0},
        "reason": "PUBLIC_BASIS",
    }
    if aligned:
        relation["source_alignment"] = "CHOOSE_ALIGNMENT"
    claim = {"relations": {"EVIDENCE_ID": relation} if sources else {}, "limitations": []}
    if aligned:
        claim["answer_alignment"] = "CHOOSE_ANSWER_ALIGNMENT"
    shape = {
        "claims": {"CLAIM_ID": claim},
        "factual_coverage": {"CLAIM_ID": {"status": "CHOOSE_COVERAGE", "unverified_parts": []}},
        "follow_up_actions": [],
    }
    if aligned:
        shape["planning_alignment"] = {"status": "CHOOSE_PLAN_STATUS", "reason": "PLAN_BASIS"}
    return (
        "\nEXACT ENCLOSING OBJECT: " + ("FOUR" if aligned else "THREE")
        + " sibling top-level fields: " + ", ".join(shape)
        + ". factual_coverage belongs OUTSIDE each claim, beside claims. Close the "
        "OUTERMOST object only after all siblings; no comma/field/object may follow it. "
        "JSON SYNTAX ONLY, no semantic defaults: replace placeholder keys with EVERY "
        "exact schema ID and choices with independent assessments/actual paragraph IDs. "
        + json.dumps(shape, separators=(",", ":"))
    )


def calibration_instruction():
    return (
        "\nUNION AND PROOF LEVEL: one appropriate CURRENT original can establish each "
        "material part; do not require every original to repeat every part. Absence in "
        "another original, or its unknown metadata, is not a contradiction to an explicit "
        "statement in an applicable original. Preserve actual conflicting versions and "
        "qualifications. Judge the exact claim wording and the user's requested proof level. "
        "A document-qualified description ('the knowledge base states implementation X, "
        "lists test Y, or says acceptance remains pending') describes the read original; "
        "it does not assert that this run independently executed or audited Y. An original "
        "stating that status supports the qualified description; do not invent an extra "
        "execution-proof requirement. A document's stated version is not a claim about "
        "the current deployment. If the user explicitly asks for real verification, or "
        "the claim says a test was actually executed/current deployment verified, require "
        "appropriate execution receipts/results; documentation alone does not prove that. "
        "This calibration never excuses unread extras, fee/side-effect assertions, invented "
        "versions, guarantees or genuine contradictions. Such parts remain partial/uncertain."
        " Preserve causal and alternative conditions: rejection on A OR B does not establish "
        "A implies B, equivalence or shared timing. Independently checked conditions remain "
        "independent; an unsupported causal implication is an unverified factual part."
    )


def entailment_instruction():
    """New-policy-only counterexample guidance; older provider prompts stay byte-identical."""
    return (
        "\nENTAILMENT AUDIT: test EVERY positive/negative clause against the current-original "
        "UNION. Success only if A AND B does not mean failure proves A failed. Preserve "
        "ALL state/time/actor guards, quantifiers and causal direction; never infer a "
        "converse or exclusivity. 'Not guaranteed/tested/described' does not establish "
        "impossible/never/cannot. If any source-compatible counterexample defeats a clause, "
        "mark coverage partial/uncertain and name that gap; complete requires every clause."
    )


def observation(wire, request, *, coverage_encoding=None):
    """Bounded planner leads; full assessments stay in the encoded MODEL receipt."""
    assessments, rows, actions, gaps = {}, [], [], []
    for claim in request["claims"]:
        identity = claim["claim_id"]
        coverage = checked(
            wire["factual_coverage"][identity]
            if encoding(coverage_encoding) == TOP_LEVEL_VERSION
            else wire["claims"][identity]["factual_coverage"]
        )
        assessments[identity] = copy.deepcopy(coverage)
        parts = coverage["unverified_parts"]
        row = {
            "claim_id": identity, "status": coverage["status"], "unverified_part_count": len(parts)
        }
        if parts:
            preview = [part[:180] for part in parts[:3]]
            row.update(
                unverified_parts_preview=preview,
                omitted_unverified_parts=max(0, len(parts) - 3),
                omitted_preview_characters=sum(len(p) - len(p[:180]) for p in parts[:3]),
            )
            gaps.append(
                f"coverage_incomplete ({identity}, {coverage['status']}): "
                + "; ".join(preview)
                + (f"; 另有 {len(parts) - 3} 项, 见核查回执" if len(parts) > 3 else "")
            )
            query = "; ".join(parts)
            omitted = max(0, len(query) - 560)
            query = query[:560] + (f"... (省略 {omitted} 字符, 见核查回执)" if omitted else "")
            actions.append({
                "action": "search", "query": query,
                "reason": "补查整个声明中尚未核实的事实; "
                "这些是模型提出的检索线索, 不是已核验证据。",
            })
        rows.append(row)
    return {
        "factual_coverage": {
            "schema_version": encoding(coverage_encoding), "projection": PROJECTION,
            "assessment_sha256": hashlib.sha256(canonical(assessments).encode()).hexdigest(),
            "claims": rows, "trusted_as_evidence": False,
        },
        "gaps": gaps,
        "follow_up_actions": actions,
    }
