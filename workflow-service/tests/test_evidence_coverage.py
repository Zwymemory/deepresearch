"""The whole claim, not just its central answer, must pass factual coverage."""

import copy
import hashlib
import json

import pytest
from jsonschema import Draft202012Validator

from deepresearch_workflow import evidence_coverage as coverage
from deepresearch_workflow.agent_verifier import (
    GROUNDED_RELIABILITY_POLICY,
    KEYED_RELIABILITY_POLICY,
    RELIABILITY_POLICY,
)
from deepresearch_workflow.evidence_check import canonical, sha
from deepresearch_workflow.evidence_quotes import KEYED_ENCODING, expand, model_schema

from .test_agent_verifier_reliability import mapped_response, scenario
from .test_obligation_alignment import check_fixture


def fixture(status="complete", parts=None, *, second_source=None, second_relation="supports"):
    request, response = check_fixture()
    relation = response["claims"][0]["relations"][0]
    relation["quote"] = {"start_paragraph": 0, "end_paragraph": 0}
    if parts:
        request["claims"][0]["text"] += " " + " ".join(parts)
    if second_source:
        source = copy.deepcopy(request["evidence"][0])
        source["evidence_id"] = "evidence-second"
        source["source"]["locator"]["uri"] = "https://docs.example.test/additional"
        source["snapshot"] = {"text": second_source, "sha256": sha(second_source)}
        request["evidence"].append(source)
        request["claims"][0]["text"] += " " + second_source
        response["claims"][0]["relations"].append({
            **copy.deepcopy(relation), "evidence_id": source["evidence_id"],
            "relation": second_relation, "reason": "Other original supplies its own factual part",
        })
    wire = mapped_response(response)
    wire["claims"]["claim-controlled"]["factual_coverage"] = {
        "status": status, "unverified_parts": parts or [],
    }
    return request, wire, sha(canonical(request))


def run_for(fixture_data, responses=None):
    return scenario(
        responses or [fixture_data[1]], fixture_data=fixture_data,
        reliability_policy=GROUNDED_RELIABILITY_POLICY,
    )


async def test_core_answer_supported_but_optional_unread_fact_cannot_pass_whole_claim():
    missing = "The browser persists the SSE cursor in IndexedDB with exactly-once delivery."
    data = fixture("partial", [missing])
    run = run_for(data)
    result = await run.check()
    native = result["proposal"]
    assert native["claims"][0]["relations"][0]["relation"] == "insufficient"
    assert native["claims"][0]["relations"][0]["reason"] == coverage.INCOMPLETE_REASON
    assert native["claims"][0]["relations"][0]["source_alignment"] == "qualifies"
    assert native["claims"][0]["answer_alignment"] == "answers"
    assert native["planning_alignment"]["status"] == "complete"
    assert "factual_coverage" not in native["claims"][0]
    assert data[0]["claims"][0]["text"].endswith(missing)
    assert result["factual_coverage"]["claims"][0]["status"] == "partial"
    assert result["factual_coverage"]["trusted_as_evidence"] is False
    assert any(missing in gap for gap in result["gaps"])
    assert result["follow_up_actions"][0]["query"] == missing
    assert "EVERY material factual assertion" in run.calls[0].instruction
    assert "A correct central answer is not enough" in run.calls[0].instruction


async def test_union_of_two_read_originals_can_cover_a_complete_whole_claim():
    second_fact = "Retries preserve the original Idempotency-Key and request body."
    request, wire, digest = fixture(second_source=second_fact)
    run = run_for((request, wire, digest))
    result = await run.check()
    relations = result["proposal"]["claims"][0]["relations"]
    assert [r["relation"] for r in relations] == ["supports", "supports"]
    assert relations[0]["quote"]["text"] == request["evidence"][0]["snapshot"]["text"]
    assert relations[1]["quote"]["text"] == second_fact
    assert result["factual_coverage"]["claims"][0]["status"] == "complete"
    assert not result["gaps"] and not result["follow_up_actions"]
    assert "UNION of ALL" in run.calls[0].instruction


async def test_partial_union_keeps_contradicting_source_quote_and_refutes_relation():
    data = fixture(
        "uncertain", ["Heartbeat renewal guarantees at-most-once tool execution."],
        second_source="The original does not permit preview releases in production.",
        second_relation="refutes",
    )
    wire_before = copy.deepcopy(data[1])
    result = await run_for(data).check()
    rows = result["proposal"]["claims"][0]["relations"]
    assert rows[0]["relation"] == "insufficient"
    assert rows[1]["relation"] == "refutes"
    assert rows[1]["reason"] == "Other original supplies its own factual part"
    assert rows[1]["quote"]["text"] == data[0]["evidence"][1]["snapshot"]["text"]
    assert data[1] == wire_before


async def test_raw_coverage_original_support_and_reason_are_auditable_after_replay():
    data = fixture("partial", ["The system charges each external tool exactly once."])
    run = run_for(data)
    first = await run.check()
    second = await run.check()
    assert first == second and len(run.calls) == 1
    row = next(iter(run.ledger.rows.values()))
    receipt = row["result"]
    binding = receipt["request_binding"]
    encoded = binding["encoded_response"]
    original = json.loads(encoded)["claims"]["claim-controlled"]
    assert original["relations"]["evidence-controlled"]["relation"] == "supports"
    assert original["relations"]["evidence-controlled"]["reason"] == "Complete policy paragraph"
    assert original["factual_coverage"]["status"] == "partial"
    assert binding["factual_coverage_encoding"] == coverage.VERSION
    assert binding["factual_coverage_projection"] == coverage.PROJECTION
    assert hashlib.sha256(encoded.encode()).hexdigest() == binding["wire_response_sha256"]
    assert (
        hashlib.sha256(canonical(receipt["value"]).encode()).hexdigest()
        == binding["response_sha256"]
    )
    assert row["usage"]["input_tokens"] == 31 and row["usage"]["output_tokens"] == 17
    assert "encoded_response" not in row["usage"]["request_binding"]


@pytest.mark.parametrize("invalid", [
    {"status": "complete", "unverified_parts": ["Unread optional fact"]},
    {"status": "partial", "unverified_parts": []},
    {"status": "uncertain", "unverified_parts": []},
    {"status": "supported", "unverified_parts": []},
    {"status": "complete", "unverified_parts": [], "confidence": 1},
    {"status": "partial", "unverified_parts": [str(n) for n in range(9)]},
    {"status": "partial", "unverified_parts": ["x" * 501]},
    {"status": "partial", "unverified_parts": [123]},
    {"status": "partial", "unverified_parts": ["same", "same"]},
    {"status": "partial", "unverified_parts": ["   \n\t"]},
    {"status": "partial"}, None,
])
async def test_invalid_coverage_shape_cannot_promote_a_support_and_repair_is_accounted(invalid):
    data = fixture()
    bad = copy.deepcopy(data[1])
    bad["claims"]["claim-controlled"]["factual_coverage"] = invalid
    run = run_for(data, [bad, data[1]])
    result = await run.check()
    assert result["verifier_repair"]["status"] == "VALIDATED"
    assert len(run.calls) == 2 and len(run.completions) == 1
    failed, repaired = run.ledger.rows.values()
    assert failed["result"] is None
    assert failed["usage"]["model_failure"]["error_class"] == "schema_validation"
    assert repaired["result"] is not None
    assert sum(row["usage"]["input_tokens"] for row in run.ledger.rows.values()) == 62
    assert all(len(call.instruction) <= 12000 for call in run.calls)


async def test_labeled_illustration_need_not_occur_verbatim_but_execution_claim_is_not_exempt():
    request, wire, _ = fixture()
    request["claims"][0]["text"] += (
        " Illustrative example (not executed): let mode='preview'; reject production deployment."
    )
    data = (request, wire, sha(canonical(request)))
    run = run_for(data)
    result = await run.check()
    assert result["proposal"]["claims"][0]["relations"][0]["relation"] == "supports"
    assert "Clearly author-labeled hypothetical examples" in run.calls[0].instruction
    assert "reject unsupported assertions that the code was executed" in run.calls[0].instruction
    executed = fixture("partial", ["The illustrative code was executed successfully."])
    rejected = await run_for(executed).check()
    assert rejected["proposal"]["claims"][0]["relations"][0]["relation"] == "insufficient"


async def test_gap_previews_and_search_leads_are_bounded_without_erasing_native_followups():
    parts = [f"Unverified factual part {index}: " + "z" * 460 for index in range(8)]
    data = fixture("partial", parts)
    data[1]["follow_up_actions"] = [
        {"action": "search", "query": f"original source {n}", "reason": "Original model follow-up"}
        for n in range(4)
    ]
    run = run_for(data)
    result = await run.check()
    assert len(run.completions[0]["response"]["follow_up_actions"]) == 4
    assert len(result["follow_up_actions"]) == 5
    assert all(len(action["query"]) <= 600 for action in result["follow_up_actions"])
    summary = result["factual_coverage"]["claims"][0]
    assert summary["omitted_unverified_parts"] == 5
    assert summary["omitted_preview_characters"] > 0
    assert all(len(part) <= 180 for part in summary["unverified_parts_preview"])
    assert "省略" in result["follow_up_actions"][0]["query"]
    receipt = next(iter(run.ledger.rows.values()))["result"]
    assert json.loads(receipt["request_binding"]["encoded_response"])["claims"][
        "claim-controlled"
    ]["factual_coverage"]["unverified_parts"] == parts


@pytest.mark.parametrize("policy", [RELIABILITY_POLICY, KEYED_RELIABILITY_POLICY])
async def test_older_policy_model_requests_have_no_coverage_fields_or_instructions(policy):
    request, wire, digest = fixture()
    native_array = expand(wire, request, digest, encoding=KEYED_ENCODING, factual_coverage=True)
    for row in native_array["claims"]:
        for relation in row["relations"]:
            relation["quote"] = {"start_paragraph": 0, "end_paragraph": 0}
    old_wire = native_array if policy == RELIABILITY_POLICY else mapped_response(native_array)
    run = scenario(
        [old_wire], fixture_data=(request, old_wire, digest), reliability_policy=policy
    )
    await run.check()
    call = run.calls[0]
    assert "WHOLE-CLAIM FACTUAL COVERAGE" not in call.instruction
    assert "factual_coverage_encoding" not in call.request_binding
    assert "factual_coverage" not in canonical(call.result_schema)
    assert "factual_coverage" not in canonical(call.payload)


def test_complete_coverage_is_model_only_and_does_not_change_native_quote_identity():
    request, wire, digest = fixture()
    schema = model_schema(request, encoding=KEYED_ENCODING, factual_coverage=True)
    assert Draft202012Validator(schema).is_valid(wire)
    native = expand(wire, request, digest, encoding=KEYED_ENCODING, factual_coverage=True)
    row = native["claims"][0]["relations"][0]
    quote = row["quote"]
    assert row["evidence_id"] == request["evidence"][0]["evidence_id"]
    assert quote["text"] == request["evidence"][0]["snapshot"]["text"]
    assert quote["sha256"] == sha(quote["text"])
    assert row["relation"] == "supports"
