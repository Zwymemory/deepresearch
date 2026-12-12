"""One bounded CHECK-format repair, without changing evidence or semantic gates.

Only content-free, persisted failure classifications can authorize the extra call.
The original failed receipt remains UNKNOWN; the repair has its own identity and
passes the original schema, quote and scope validators before native completion.
"""

from __future__ import annotations

import hashlib
import json

from .agent_diagnostics import safe_check_code

REPAIR_VERSION = "evidence-check-repair/1"
PROJECT_REPAIR_PAYLOAD_POLICY = "project-check-repair-payload/1"
RELIABILITY_POLICY = "memory-reliability/1"
KEYED_RELIABILITY_POLICY = "memory-reliability/2"
GROUNDED_RELIABILITY_POLICY = "memory-reliability/3"
FLAT_RELIABILITY_POLICY = "memory-reliability/4"
CALIBRATED_RELIABILITY_POLICY = "memory-reliability/5"
RECOVERABLE_RELIABILITY_POLICY = "memory-reliability/6"
ENTAILMENT_RELIABILITY_POLICY = "memory-reliability/7"
MINIMAL_RELIABILITY_POLICY = "memory-reliability/8"
SOURCE_FIRST_RELIABILITY_POLICY = "memory-reliability/9"
TEXT_ONLY_RELIABILITY_POLICY = "memory-reliability/10"
RELIABILITY_POLICIES = frozenset(
    {
        RELIABILITY_POLICY, KEYED_RELIABILITY_POLICY,
        GROUNDED_RELIABILITY_POLICY, FLAT_RELIABILITY_POLICY,
        CALIBRATED_RELIABILITY_POLICY, RECOVERABLE_RELIABILITY_POLICY,
        ENTAILMENT_RELIABILITY_POLICY,
        MINIMAL_RELIABILITY_POLICY,
        SOURCE_FIRST_RELIABILITY_POLICY,
        TEXT_ONLY_RELIABILITY_POLICY,
    }
)
_WIRE_ERRORS = frozenset(
    {"result_json", "result_shape", "function_json", "function_shape", "output_truncated"}
)
_RESPONSE_ERRORS = frozenset(
    {
        "CHECK_TOO_LARGE",
        "CHECK_JSON_INVALID",
        "CHECK_RESPONSE_INVALID",
        "CHECK_QUOTE_BINDING_INVALID",
        "CHECK_QUOTE_INVALID",
        "CHECK_QUOTE_CONTEXT_INCOMPLETE",
        "CHECK_CLAIM_BINDING_INVALID",
        "CHECK_EVIDENCE_BINDING_INVALID",
        "CHECK_ACTION_INVALID",
    }
)


def repairable_failure(value):
    """Return a stable classification, never model text, IDs or exception messages."""
    if (
        type(value) is not dict
        or value.get("failure_kind") != "SCHEMA"
        or value.get("retryable") is not False
    ):
        return None
    error = value.get("error_class")
    stage = value.get("validation_stage")
    if type(error) is not str or (stage is not None and type(stage) is not str):
        return None
    domain = safe_check_code(value.get("domain_error_code"))
    if error == "schema_validation" and stage == "result_schema":
        return {"error_class": error, "validation_stage": stage}
    if error in _WIRE_ERRORS and stage is None:
        return {"error_class": error}
    if (
        error == "validator_rejected"
        and stage in {"domain_validation", "planning_requirements"}
        and domain in _RESPONSE_ERRORS
    ):
        return {"error_class": error, "validation_stage": stage, "domain_error_code": domain}
    return None


def repair_request(request, failure, model_id):
    """Keep all originals and constraints; ask for a fresh, independently checked proposal."""
    classification = repairable_failure(failure)
    if classification is None:
        raise ValueError("CHECK failure does not authorize format repair")
    from .evidence_quotes import KEYED_ENCODING

    encoded = json.dumps(classification, sort_keys=True, separators=(",", ":"))
    if request.request_binding.get("project_check_repair_policy") == PROJECT_REPAIR_PAYLOAD_POLICY:
        from .evidence_check import PROJECT_PAYLOAD_POLICY

        if (
            request.name != "EvidenceCheck"
            or request.payload.get("protocol_version") != "evidence-check/4"
            or request.request_binding.get("project_check_payload_capacity_policy")
            != PROJECT_PAYLOAD_POLICY
            or "verifier_format_repair" in request.payload
            or "verifier_repair" in request.request_binding
        ):
            raise ValueError("CHECK repair payload requires an original capacity-bound request")
        return request.model_copy(
            update={
                "payload": {
                    **request.payload,
                    "verifier_format_repair": {
                        "version": PROJECT_REPAIR_PAYLOAD_POLICY,
                        "failure": classification,
                        "instruction": (
                            "Server format repair. Return one complete JSON "
                            "object with all schema-required "
                            "siblings, including claims and "
                            "factual_coverage. Use the system's exact enclosing "
                            "shape. Preserve every claim, source and quote "
                            "check. Format grants no factual support."
                        ),
                    },
                },
                "request_binding": {
                    **request.request_binding,
                    "verifier_repair": REPAIR_VERSION,
                    "repair_of": model_id,
                    "repair_failure_sha256": hashlib.sha256(encoded.encode()).hexdigest(),
                },
            }
        )
    if request.request_binding.get("memory_reliability_policy") in {
        FLAT_RELIABILITY_POLICY, CALIBRATED_RELIABILITY_POLICY, RECOVERABLE_RELIABILITY_POLICY,
        ENTAILMENT_RELIABILITY_POLICY,
        MINIMAL_RELIABILITY_POLICY,
        SOURCE_FIRST_RELIABILITY_POLICY,
        TEXT_ONLY_RELIABILITY_POLICY,
    }:
        return request.model_copy(update={
            "instruction": request.instruction + (
                "\nREPAIR OUTER SHAPE: local validator rejected the previous response "
                f"({encoded}). Reassess the SAME frozen request using the exact enclosing "
                "JSON skeleton above. All schema-required siblings, including claims and "
                "factual_coverage, belong inside ONE outer object; never nest coverage "
                "inside claims or append anything after the final brace. Preserve every "
                "claim/source, conditions and contrary material. Concise reasons; original "
                "output cap. This repairs format only, never grants factual support."
            ),
            "request_binding": {
                **request.request_binding, "verifier_repair": REPAIR_VERSION,
                "repair_of": model_id,
                "repair_failure_sha256": hashlib.sha256(encoded.encode()).hexdigest(),
            },
        })
    claims = [row["claim_id"] for row in request.payload["claims"]]
    sources = [row["evidence_id"] for row in request.payload["evidence"]]
    shape = (
        "claims is ONE OBJECT with exactly the supplied claim IDs as keys; relations in "
        "each claim is ONE OBJECT with exactly the supplied evidence IDs as keys. Do not "
        "put claim_id or evidence_id inside their values."
        if request.request_binding.get("evidence_quote_encoding") == KEYED_ENCODING
        else f"claims is ONE ARRAY containing exactly {len(claims)} rows, one per supplied "
        f"claim_id; relations in each claim is ONE ARRAY containing exactly {len(sources)} "
        "rows, one per supplied evidence_id. Do not split one compound claim into multiple "
        "rows, even when it contains several sentences or independently supported points."
    )
    instruction = request.instruction + (
        "\nBOUNDED FORMAT REPAIR: the previous response was rejected by a local validator "
        f"({encoded}). Produce a fresh complete response to the SAME frozen request. "
        + shape
        + " Preserve every supplied claim and source, including contrary and irrelevant "
        "material. Never add or remove a claim/source to satisfy the shape. Use one overall "
        "relation and one complete paragraph range per claim/source pair. Concise public "
        "reasons and limitations keep output within the original cap. The top-level object "
        "also includes follow_up_actions and, when required, planning_alignment. Format "
        "repair does not imply support: assess facts, quotes, source identity, applicability "
        "and answer relevance independently; unsupported material remains insufficient. "
        "planning_alignment judges whether the frozen plan preserves ALL original "
        "substantive questions and correctly classifies source/output constraints. Missing "
        "evidence or an unsupported claim does not itself make that question partition "
        "incomplete. A lost question/condition or misclassified instruction still does."
    )
    return request.model_copy(
        update={
            "instruction": instruction,
            "request_binding": {
                **request.request_binding,
                "verifier_repair": REPAIR_VERSION,
                "repair_of": model_id,
                "repair_failure_sha256": hashlib.sha256(encoded.encode()).hexdigest(),
            },
        }
    )


def reliability_request(request, *, policy=RELIABILITY_POLICY):
    """Fresh-run-only shape and structural/factual alignment guidance."""
    from .evidence_quotes import KEYED_ENCODING

    if policy not in RELIABILITY_POLICIES:
        raise ValueError("Unknown verifier reliability policy")
    if policy in {
        FLAT_RELIABILITY_POLICY, CALIBRATED_RELIABILITY_POLICY, RECOVERABLE_RELIABILITY_POLICY,
        ENTAILMENT_RELIABILITY_POLICY,
        MINIMAL_RELIABILITY_POLICY,
        SOURCE_FIRST_RELIABILITY_POLICY,
        TEXT_ONLY_RELIABILITY_POLICY,
    }:
        return flat_reliability_request(request, policy=policy)
    count = len(request.payload["claims"])
    source_count = len(request.payload["evidence"])
    shape = (
        f"claims is an OBJECT with exactly {count} supplied claim-ID keys, and each "
        f"relations OBJECT has exactly {source_count} supplied evidence-ID keys."
        if request.request_binding.get("evidence_quote_encoding") == KEYED_ENCODING
        else f"claims is an ARRAY with exactly {count} rows, one per supplied claim_id; "
        f"each relations ARRAY has exactly {source_count} rows, one per supplied evidence_id."
    )
    result = request.model_copy(
        update={
            "instruction": request.instruction + (
                "\nCHECK RESPONSE CARDINALITY: " + shape
                + " One compound claim remains one claim row/slot. Do not split it into "
                "sentences or duplicate rows for multiple quoted paragraphs. Each source "
                "slot holds one overall relation and one complete paragraph range. "
                "PLANNING IS SEPARATE FROM EVIDENCE: planning_alignment assesses the frozen "
                "partition of the original question, including all questions/conditions and "
                "source/output constraint classification. For example, a correctly preserved "
                "question with no supporting evidence has planning_alignment=complete and "
                "an insufficient relation; it does not become an omitted question. A "
                "correctly classified knowledge-base restriction remains a plan constraint "
                "even if the currently read knowledge documents cannot support the answer. "
                "Report missing support/identity in relations, answer_alignment, "
                "source_alignment and follow-ups. A truly omitted question/condition or "
                "misclassified factual obligation still requires incomplete/uncertain."
            ),
            "request_binding": {
                **request.request_binding,
                "memory_reliability_policy": policy,
            },
        }
    )
    if policy in {GROUNDED_RELIABILITY_POLICY, FLAT_RELIABILITY_POLICY}:
        from . import evidence_coverage

        coverage_encoding = (
            evidence_coverage.TOP_LEVEL_VERSION
            if policy == FLAT_RELIABILITY_POLICY else evidence_coverage.VERSION
        )
        result = result.model_copy(update={
            "instruction": result.instruction + evidence_coverage.instruction(
                coverage_encoding=coverage_encoding
            ) + (evidence_coverage.enclosing_shape() if policy == FLAT_RELIABILITY_POLICY else ""),
            "request_binding": {
                **result.request_binding,
                "factual_coverage_encoding": coverage_encoding,
                "factual_coverage_projection": evidence_coverage.PROJECTION,
            },
        })
    return result


def flat_reliability_request(request, *, policy=FLAT_RELIABILITY_POLICY):
    """Only v4 compacts repeated IDs and resolves all top-level shape instructions."""
    from . import evidence_coverage

    instruction = request.instruction
    start = instruction.find("\nEXACT RESULT CARDINALITY:")
    if start >= 0:
        marker = "Missing support must be explicit; do not manufacture support to fill a row."
        end = instruction.find(marker, start)
        if end >= 0:
            instruction = instruction[:start] + instruction[end + len(marker):]
    fields = [name for name in (
        "claims", "factual_coverage", "follow_up_actions", "planning_alignment"
    ) if name in request.result_schema["properties"]]
    enumeration = ", ".join(fields[:-1]) + " and " + fields[-1]
    instruction = instruction.replace(
        "matching the supplied schema: claims, follow_up_actions and planning_alignment.",
        "matching the supplied schema: " + enumeration + ".",
    ).replace(
        "matching the supplied schema: claims and follow_up_actions.",
        "matching the supplied schema: " + enumeration + ".",
    ).replace(
        "ALL three top-level keys: claims, follow_up_actions, planning_alignment.",
        "ALL " + str(len(fields)) + " top-level keys: " + ", ".join(fields) + ".",
    )
    instruction += (
        "\nEXACT SLOTS: use every claim/source ID key required by the schema exactly once. "
        "Prior passages/exercise subquestions are not extra claims. One compound claim "
        "stays one slot; one source slot has one overall relation and a complete contiguous "
        "paragraph range including qualifications. Missing support stays insufficient. "
        "Planning alignment judges ALL original questions/conditions and source/output "
        "classification, not evidence completeness. Correctly preserved questions with "
        "missing evidence still have a complete plan; omitted/misclassified questions do not."
    )
    instruction += evidence_coverage.instruction(
        coverage_encoding=evidence_coverage.TOP_LEVEL_VERSION
    )
    instruction += evidence_coverage.enclosing_shape(request.result_schema)
    if policy in {
        CALIBRATED_RELIABILITY_POLICY, RECOVERABLE_RELIABILITY_POLICY,
        ENTAILMENT_RELIABILITY_POLICY,
        MINIMAL_RELIABILITY_POLICY,
        SOURCE_FIRST_RELIABILITY_POLICY,
        TEXT_ONLY_RELIABILITY_POLICY,
    }:
        instruction += evidence_coverage.calibration_instruction()
    if policy in {
        ENTAILMENT_RELIABILITY_POLICY, MINIMAL_RELIABILITY_POLICY, SOURCE_FIRST_RELIABILITY_POLICY,
        TEXT_ONLY_RELIABILITY_POLICY,
    }:
        instruction += evidence_coverage.entailment_instruction()
    return request.model_copy(update={
        "instruction": instruction,
        "request_binding": {
            **request.request_binding, "memory_reliability_policy": policy,
            "factual_coverage_encoding": evidence_coverage.TOP_LEVEL_VERSION,
            "factual_coverage_projection": evidence_coverage.PROJECTION,
        },
    })
