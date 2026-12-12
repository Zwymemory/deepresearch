"""Offline source-first proposal bounds and replay; never a live semantic-success claim."""

import copy
import hashlib
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from jsonschema import Draft202012Validator

from deepresearch_workflow import agent_draft as draft
from deepresearch_workflow.agent_budget import canonical
from deepresearch_workflow.agent_model import OpenAIAgentModel
from deepresearch_workflow.agent_obligations import resolve_claims
from deepresearch_workflow.agent_requirements import freeze_requirements
from deepresearch_workflow.graph import ModelCallError, WorkflowExecutionError
from tests.test_agent_draft import fixture, gateway_for, native, native_rows, receipt
from tests.test_agent_draft_policy8 import rows2, values2
from tests.test_agent_json_transport import json_settings


def state9(question=None, required=None):
    state, task, claims, refs, _ = fixture()
    state["context_snapshot"]["memory_reliability_policy"] = draft.SOURCE_FIRST_POLICY
    if question:
        state["question"] = question
        manifest = freeze_requirements(
            "run",
            question,
            [
                {
                    "text": required or question,
                    "kind": claims[0]["kind"],
                    "applicability": copy.deepcopy(claims[0]["applicability"]),
                    "question_spans": [{"start": 0, "end": len(question)}],
                }
            ],
        )
        state["original_requirements"] = manifest
        identity = manifest["requirements"][0]["requirement_id"]
        refs[0]["requirement_id"] = identity
        state["requirement_bindings"][0]["requirement_id"] = identity
        claims, _ = resolve_claims(state, "task", refs)
    response = {
        "claims": {"0": "Preserve the same key and body to replay the original run."},
        "removed_optional_parts": {"0": []},
        "still_required_gaps": {"0": []},
    }
    return state, task, claims, refs, response


def test_source_first_payload_omits_proposal_text_but_preserves_exact_audit_bindings_and_scope():
    state, task, claims, refs, _ = state9()
    key, request, skipped = draft.prepare(state, task, claims, refs)
    assert skipped is None and request.name == "ClaimDraftCuration"
    assert request.max_output_tokens == 1024 and key.startswith("model:agent:curate-")
    encoded = canonical(request.payload)
    assert claims[0]["text"] not in encoded and "Fees use a conservative estimate" not in encoded
    assert "PRIVATE_" not in encoded and "claim" not in request.payload["drafts"][0]
    entry = request.payload["drafts"][0]
    assert entry["claim_scope"] == {k: claims[0][k] for k in ("kind", "applicability")}
    assert entry["required_question"] == state["original_requirements"]["requirements"][0]["text"]
    assert request.payload["current_originals"][0]["snapshot"] == state["evidence"][0]["snapshot"]
    assert request.request_binding["draft_sha256"] == draft._digest(claims)
    assert (
        request.request_binding["requirements_sha256"]
        == state["original_requirements"]["manifest_sha256"]
    )
    assert request.request_binding["memory_reliability_policy"] == draft.SOURCE_FIRST_POLICY
    assert request.request_binding["draft_contract"] == draft.VERSION
    assert request.request_binding["instruction_policy"] == "agent-obligation-instruction/4"
    assert not any(k.startswith("model_route_") for k in request.request_binding)
    assert (
        request.instruction == draft.SOURCE_FIRST_INSTRUCTION and len(request.instruction) <= 12000
    )


def test_changed_unseen_original_draft_has_same_payload_but_conflicting_exact_request_identity():
    state, task, claims, refs, _ = state9()
    key, request, _ = draft.prepare(state, task, claims, refs)
    changed = copy.deepcopy(claims)
    changed[0]["text"] = "A different unseen original proposal."
    refs = [{**refs[0], "text": changed[0]["text"]}]
    newkey, other, _ = draft.prepare(state, task, changed, refs)
    assert key == newkey and request.payload == other.payload
    assert request.request_binding["draft_sha256"] != other.request_binding["draft_sha256"]
    assert canonical(request.model_dump(by_alias=True)) != canonical(
        other.model_dump(by_alias=True)
    )


def test_deictic_question_still_supplies_registered_resolved_requirement_and_criterion():
    state, task, claims, refs, _ = state9(
        "那它有什么作用?",
        "解释当前研究任务创建的 Idempotency-Key 有什么作用。",
    )
    task["criteria"][0]["text"] = "说明当前研究任务的幂等创建机制。"
    _, request, _ = draft.prepare(state, task, claims, refs)
    entry = request.payload["drafts"][0]
    assert "Idempotency-Key" in entry["required_question"]
    assert entry["criterion_text"] == task["criteria"][0]["text"]
    assert entry["claim_scope"]["applicability"]["subject"] == claims[0]["applicability"]["subject"]
    assert request.payload["question"] == "那它有什么作用?"


@pytest.mark.parametrize(
    "question",
    [
        "给一个正确重试和一个错误重试的简短例子。",
        "请给出代码说明重试。",
        "说明如何进行完整验证。",
        "请逐步列出验收步骤。",
        "详细解释并给出测试通过率。",
        "Explain which version applies.",
        "Give a code example of a retry.",
    ],
)
def test_explicit_extended_deliverables_retain_full_capacity(question):
    state, task, claims, refs, _ = state9(question)
    _, request, _ = draft.prepare(state, task, claims, refs)
    assert request.payload["answer_shape"]["mode"] == "extended"
    assert request.result_schema["properties"]["claims"]["properties"]["0"]["maxLength"] == 4000
    assert request.max_output_tokens == 1024


def test_simple_single_explanation_has_hard_short_single_paragraph_schema_and_empty_deletions():
    state, task, claims, refs, _ = state9("简要解释这两种心跳为什么不同。")
    _, request, _ = draft.prepare(state, task, claims, refs)
    assert request.payload["answer_shape"]["mode"] == "compact"
    field = request.result_schema["properties"]["claims"]["properties"]["0"]
    assert field["maxLength"] == draft.COMPACT_LIMIT == 360
    notes = request.result_schema["properties"]["removed_optional_parts"]["properties"]["0"]
    assert notes["maxItems"] == 0
    assert "did NOT see the original draft text" in request.instruction


@pytest.mark.parametrize("bad_text", ["x" * 361, "first paragraph\nsecond paragraph"])
def test_same_admitted_schema_governs_application_not_legacy_four_thousand_limit(bad_text):
    state, task, claims, refs, response = state9()
    _, request, _ = draft.prepare(state, task, claims, refs)
    response["claims"]["0"] = bad_text
    assert Draft202012Validator(draft.output_schema(1)).is_valid(response)
    assert not Draft202012Validator(request.result_schema).is_valid(response)
    with pytest.raises(ValueError):
        draft._apply_for(request, response, claims)


def test_source_first_cannot_invent_removed_parts_while_requested_gaps_remain_allowed():
    state, task, claims, refs, response = state9()
    _, request, _ = draft.prepare(state, task, claims, refs)
    response["removed_optional_parts"]["0"] = ["A made-up deletion from an unseen draft."]
    with pytest.raises(ValueError):
        draft._apply_for(request, response, claims)
    response["removed_optional_parts"]["0"] = []
    response["claims"]["0"] += " The requested guarantee remains unverified."
    response["still_required_gaps"]["0"] = ["Requested guarantee lacks a current original."]
    result = draft._apply_for(request, response, claims)
    assert "unverified" in result[0]["text"]
    assert result[0]["applicability"] == claims[0]["applicability"]


@pytest.mark.parametrize(
    "policy", ["memory-reliability/6", "memory-reliability/7", "memory-reliability/8"]
)
def test_static_old_requests_provider_wire_and_identity_remain_byte_exact(policy):
    frozen = json.loads(
        (Path(__file__).parent / "fixtures" / "draft-policies678-wire-witness.json").read_text()
    )
    expected = next(row for row in frozen["requests"] if row["policy"] == policy)
    state, task, claims, refs, _ = fixture()
    state["context_snapshot"]["memory_reliability_policy"] = policy
    key, request, skipped = draft.prepare(state, task, claims, refs)
    wire = OpenAIAgentModel(json_settings(), None).prepare(request)
    actual = {
        "instruction_sha256": hashlib.sha256(request.instruction.encode()).hexdigest(),
        "request_sha256": hashlib.sha256(
            canonical(request.model_dump(mode="json", by_alias=True)).encode()
        ).hexdigest(),
        "wire_sha256": hashlib.sha256(wire.wire).hexdigest(),
        "identity_sha256": hashlib.sha256(wire.identity).hexdigest(),
    }
    assert skipped is None and key == expected["operation_key"]
    assert actual == {key: expected[key] for key in actual}


async def test_one_call_text_only_source_first_proposal_is_not_fact_or_completion_proof():
    state, task, claims, refs, response = state9()
    before = copy.deepcopy((state, task, claims, refs))
    gateway = native(gateway_for(response))
    result, audit = await draft.curate_draft(state, task, claims, refs, gateway)
    assert result[0]["text"] == response["claims"]["0"] and len(gateway.calls) == 1
    assert gateway.calls[0][2].name == "ClaimDraftCuration" and gateway.calls[0][1] == "DECISION"
    assert audit["compact_applied"] and audit["source_first_applied"]
    assert not audit["trusted_as_evidence"] and "decision_status" not in result[0]
    assert (state, task, claims, refs) == before
    assert {k: v for k, v in result[0].items() if k != "text"} == {
        k: v for k, v in claims[0].items() if k != "text"
    }


async def test_db_ahead_exact_settled_compact_proposal_replays_with_no_new_call():
    state, task, claims, refs, response = state9()
    _, request, _ = draft.prepare(state, task, claims, refs)
    final = draft._apply_for(request, response, claims)
    gateway = native(
        gateway_for(response), rows=native_rows(final), stored=receipt(request, response)
    )
    result, audit = await draft.curate_draft(state, task, claims, refs, gateway)
    assert result == final and not gateway.calls and audit["compact_applied"]
    assert task["criteria"][0].get("expected_claim") is None


@pytest.mark.parametrize("invalid", ["too_long", "invented_deletion"])
async def test_db_ahead_stored_response_cannot_bypass_compact_or_notes_schema(invalid):
    state, task, claims, refs, response = state9()
    _, request, _ = draft.prepare(state, task, claims, refs)
    if invalid == "too_long":
        response["claims"]["0"] = "x" * 361
    else:
        response["removed_optional_parts"]["0"] = ["Unseen deletion"]
    final = draft.apply(response, claims)  # Legacy4000 permits this; admitted9 schema must reject.
    gateway = native(
        gateway_for(response), rows=native_rows(final), stored=receipt(request, response)
    )
    with pytest.raises(WorkflowExecutionError) as rejected:
        await draft.curate_draft(state, task, claims, refs, gateway)
    assert rejected.value.error_code == "AGENT_DRAFT_INVALID" and not gateway.calls


async def test_db_ahead_missing_receipt_skips_without_claiming_compact_applied():
    state, task, claims, refs, response = state9()
    final = draft.apply(response, claims)
    gateway = native(gateway_for(response), rows=native_rows(final))
    result, audit = await draft.curate_draft(state, task, claims, refs, gateway)
    assert result == claims and not gateway.calls
    assert not audit["compact_applied"] and not audit["source_first_applied"]


async def test_fresh_overlength_is_durable_format_failure_not_truncation_or_hidden_retry():
    state, task, claims, refs, response = state9()
    response["claims"]["0"] = "x" * 361
    calls = []

    async def model_call(key, purpose, request, validate):
        calls.append((key, purpose, request))
        try:
            validate(response)
        except ValueError as invalid:
            raise ModelCallError(
                key,
                failure_kind="SCHEMA",
                retryable=False,
                error_class="validator_rejected",
            ) from invalid
        raise AssertionError("Expected exact admitted schema to reject long response")

    gateway = native(gateway_for(response))
    gateway.model_call = model_call
    reader = AsyncMock(
        return_value={
            "failure_kind": "SCHEMA",
            "retryable": False,
            "error_class": "validator_rejected",
        }
    )
    result, audit = await draft.curate_draft(
        state, task, claims, refs, gateway, recorded_failure=reader
    )
    assert result == claims and audit["status"] == "FORMAT_FAILED" and len(calls) == 1
    assert audit["compact_requested"] and not audit["compact_applied"]
    assert not audit["source_first_applied"] and not audit["trusted_as_evidence"]
    assert result[0]["text"] == claims[0]["text"]  # No truncation of any text.


async def test_native_mixed_group_is_rejected_before_source_first_admission():
    state, task, claims, refs, response = values2()
    state["context_snapshot"]["memory_reliability_policy"] = draft.SOURCE_FIRST_POLICY
    gateway = native(gateway_for(response), rows=[rows2(claims)[0], rows2()[1]])
    with pytest.raises(WorkflowExecutionError) as rejected:
        await draft.curate_draft(state, task, claims, refs, gateway)
    assert rejected.value.error_code == "AGENT_DRAFT_STATE_CHANGED" and not gateway.calls


async def test_checkpoint_frozen_new_action_is_still_skipped_not_rewritten():
    state, task, claims, refs, response = state9()
    task["criteria"][0]["expected_claim"] = copy.deepcopy(claims[0])
    gateway = native(gateway_for(response))
    result, audit = await draft.curate_draft(state, task, claims, refs, gateway)
    assert result == claims and audit["reason"] == "not_unfrozen_current_criteria"
    assert not gateway.calls
