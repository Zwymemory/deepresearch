"""Union support and source-description scope do not weaken real verification gates."""

import copy
import hashlib
import json
from pathlib import Path

import pytest

from deepresearch_workflow.agent_model import OpenAIAgentModel
from deepresearch_workflow.agent_protocol import ModelRequest
from deepresearch_workflow.agent_verifier import CALIBRATED_RELIABILITY_POLICY
from deepresearch_workflow.evidence_check import canonical, sha

from .test_agent_json_transport import json_settings
from .test_agent_verifier_reliability import scenario
from .test_evidence_coverage_flat import flat_fixture, full_capacity_followup_fixture, run_for


def run5(data, responses=None):
    return scenario(
        responses or [data[1]], fixture_data=data, reliability_policy=CALIBRATED_RELIABILITY_POLICY
    )


async def test_appropriate_original_union_does_not_require_each_fact_in_every_source():
    data = flat_fixture(second_source="The document states release 4.2 as its snapshot version.")
    run = run5(data)
    result = await run.check()
    relations = result["proposal"]["claims"][0]["relations"]
    assert [row["relation"] for row in relations] == ["supports", "supports"]
    assert not result["gaps"]
    assert "do not require every original to repeat every part" in run.calls[0].instruction
    assert "Absence in another original" in run.calls[0].instruction
    assert "A document's stated version is not a claim about the current deployment" in (
        run.calls[0].instruction
    )


@pytest.mark.parametrize("claims_actual_execution", [False, True])
async def test_documented_implementation_and_test_status_is_distinct_from_actual_execution(
    claims_actual_execution,
):
    request, wire, _ = flat_fixture()
    text = (
        "The knowledge base lists implemented stream recovery and test StreamTest; "
        "full acceptance is pending."
    )
    request["evidence"][0]["snapshot"] = {"text": text, "sha256": sha(text)}
    request["claims"][0]["text"] = (
        "StreamTest was successfully executed against the current deployment today."
        if claims_actual_execution
        else "According to this document, stream recovery is implemented, "
        "StreamTest is listed, and full acceptance remains pending."
    )
    if claims_actual_execution:
        wire["factual_coverage"]["claim-controlled"] = {
            "status": "partial",
            "unverified_parts": ["No execution result establishes StreamTest ran today."],
        }
    run = run5((request, wire, sha(canonical(request))))
    result = await run.check()
    relation = result["proposal"]["claims"][0]["relations"][0]
    assert relation["relation"] == ("insufficient" if claims_actual_execution else "supports")
    assert "do not invent an extra execution-proof requirement" in run.calls[0].instruction
    assert "documentation alone does not prove that" in run.calls[0].instruction


async def test_explicit_request_for_real_verification_cannot_be_satisfied_by_document_status():
    request, wire, _ = flat_fixture("partial", ["The document is not a real execution receipt."])
    request["original_context"]["question"] = (
        "Perform real execution verification of the deployment."
    )
    request["original_context"]["constraints"][0]["question_spans"] = [
        {"start": 0, "end": len(request["original_context"]["question"])}
    ]
    run = run5((request, wire, sha(canonical(request))))
    result = await run.check()
    assert result["proposal"]["claims"][0]["relations"][0]["relation"] == "insufficient"
    assert "If the user explicitly asks for real verification" in run.calls[0].instruction
    assert "appropriate execution receipts/results" in run.calls[0].instruction


@pytest.mark.parametrize(
    "extra_fact",
    [
        "An unread release guarantees recovery without duplicate fees.",
        "A retry of the unknown action produces a verified external side effect.",
    ],
)
async def test_calibration_does_not_promote_unread_versions_fee_or_side_effect_clauses(extra_fact):
    run = run5(flat_fixture("partial", [extra_fact]))
    result = await run.check()
    assert result["proposal"]["claims"][0]["relations"][0]["relation"] == "insufficient"
    assert extra_fact in result["follow_up_actions"][0]["query"]
    assert "never excuses unread extras, fee/side-effect assertions" in run.calls[0].instruction


async def test_calibrated_modern_maximum_followup_and_one_repair_keep_bounded_replay():
    data = full_capacity_followup_fixture()
    bad = copy.deepcopy(data[1])
    bad.pop("factual_coverage")
    run = run5(data, [bad, data[1]])
    result = await run.check()
    replay = await run.check()
    assert result == replay and len(run.calls) == 2
    assert result["verifier_repair"]["status"] == "VALIDATED"
    for request in run.calls:
        ModelRequest.model_validate(request.model_dump(by_alias=True))
        assert len(request.instruction) <= 11500
        assert request.request_binding["memory_reliability_policy"] == CALIBRATED_RELIABILITY_POLICY
    failed, settled = run.ledger.rows.values()
    assert failed["result"] is None and settled["result"] is not None
    assert sum(row["usage"]["input_tokens"] for row in run.ledger.rows.values()) == 62


async def test_policy4_provider_bytes_and_identity_remain_frozen_for_fresh_and_repair():
    witness = json.loads(
        (Path(__file__).parent / "fixtures" / "verifier-policies1234-wire-witness.json").read_text()
    )["memory-reliability/4"]
    data = flat_fixture()
    bad = copy.deepcopy(data[1])
    bad.pop("factual_coverage")
    run = run_for(data, [bad, data[1]])
    await run.check()
    adapter = OpenAIAgentModel(json_settings(), None)
    for request, expected in zip(run.calls, witness, strict=True):
        prepared = adapter.prepare(request)
        assert hashlib.sha256(prepared.wire).hexdigest() == expected["wire_sha256"]
        assert hashlib.sha256(prepared.identity).hexdigest() == expected["identity_sha256"]
        assert (
            hashlib.sha256(request.instruction.encode()).hexdigest()
            == expected["instruction_sha256"]
        )


@pytest.mark.parametrize("unsupported_implication", [False, True])
async def test_disjunctive_rejection_does_not_establish_causality_between_independent_conditions(
    unsupported_implication,
):
    request, wire, _ = flat_fixture()
    text = (
        "Checksum and deadline are checked separately. "
        "A record is rejected if its checksum is invalid OR its deadline has expired."
    )
    request["evidence"][0]["snapshot"] = {"text": text, "sha256": sha(text)}
    request["claims"][0]["text"] = (
        "Deadline expiry implies the checksum becomes invalid, causing rejection."
        if unsupported_implication
        else "Checksum validity and deadline expiry are independent rejection conditions; "
        "either failing condition rejects the record."
    )
    if unsupported_implication:
        wire["factual_coverage"]["claim-controlled"] = {
            "status": "partial",
            "unverified_parts": ["Deadline expiry implies an invalid checksum."],
        }
    run = run5((request, wire, sha(canonical(request))))
    result = await run.check()
    assert result["proposal"]["claims"][0]["relations"][0]["relation"] == (
        "insufficient" if unsupported_implication else "supports"
    )
    assert "rejection on A OR B does not establish A implies B" in run.calls[0].instruction
    assert "independently checked conditions remain independent" in run.calls[0].instruction.lower()
