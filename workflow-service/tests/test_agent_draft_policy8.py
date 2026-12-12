"""Policy 8 uses the mature single bounded curation path, never failed critic routes."""

import copy
import hashlib
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from deepresearch_workflow import agent_draft as draft
from deepresearch_workflow.agent_budget import canonical
from deepresearch_workflow.agent_completion import normalized_claim, server_identity
from deepresearch_workflow.agent_model import OpenAIAgentModel
from deepresearch_workflow.agent_obligations import resolve_claims
from deepresearch_workflow.agent_requirements import freeze_requirements
from deepresearch_workflow.graph import ModelCallError, WorkflowExecutionError
from tests.test_agent_draft import fixture, gateway_for, native, native_rows, receipt
from tests.test_agent_json_transport import json_settings


def state8():
    state, task, claims, refs, response = fixture()
    state["context_snapshot"]["memory_reliability_policy"] = draft.MINIMAL_POLICY
    return state, task, claims, refs, response


def test_policy8_changes_only_instruction_and_trusted_binding_with_same_bounded_protocol():
    state, task, claims, refs, _ = fixture()
    state["context_snapshot"]["memory_reliability_policy"] = draft.GROUNDED_POLICY
    oldkey, old, _ = draft.prepare(state, task, claims, refs)
    state["context_snapshot"]["memory_reliability_policy"] = draft.MINIMAL_POLICY
    key, request, skipped = draft.prepare(state, task, claims, refs)
    assert skipped is None and key == oldkey
    assert request.name == old.name == "ClaimDraftCuration"
    assert request.max_output_tokens == old.max_output_tokens == 1024
    assert request.result_schema == old.result_schema and request.payload == old.payload
    assert request.request_binding["memory_reliability_policy"] == draft.MINIMAL_POLICY
    assert request.request_binding["instruction_policy"] == "agent-obligation-instruction/4"
    assert request.request_binding["draft_minimality_policy"] == draft.MINIMAL_AUDIT
    assert request.request_binding["draft_contract"] == draft.VERSION
    assert not any(key.startswith("model_route_") for key in request.request_binding)
    assert "PRIVATE_" not in canonical(request.payload)
    assert request.instruction.startswith(draft.GROUNDED_INSTRUCTION)
    assert "CURRENT USER QUESTION" in request.instruction
    assert "even if you believe a source supports them" in request.instruction
    assert "actors" in request.instruction and "guards" in request.instruction
    assert "never omit requested code/examples" in request.instruction
    assert len(request.instruction) <= 12000


@pytest.mark.parametrize("policy", ["memory-reliability/6", "memory-reliability/7"])
def test_policy6_and7_match_static_request_and_provider_wire_witness(policy):
    frozen = json.loads(
        (Path(__file__).parent / "fixtures" / "draft-policies67-wire-witness.json").read_text()
    )
    witness = next(row for row in frozen["requests"] if row["policy"] == policy)
    state, task, claims, refs, _ = fixture()
    state["context_snapshot"]["memory_reliability_policy"] = policy
    key, request, skip = draft.prepare(state, task, claims, refs)
    assert skip is None and key == witness["operation_key"]
    encoded = OpenAIAgentModel(json_settings(), None).prepare(request)
    actual = {
        "instruction_sha256": hashlib.sha256(request.instruction.encode()).hexdigest(),
        "request_sha256": hashlib.sha256(
            canonical(request.model_dump(mode="json", by_alias=True)).encode()
        ).hexdigest(),
        "wire_sha256": hashlib.sha256(encoded.wire).hexdigest(),
        "identity_sha256": hashlib.sha256(encoded.identity).hexdigest(),
    }
    assert actual == {key: witness[key] for key in actual}


async def test_policy8_one_editor_proposal_preserves_scope_and_old_audit_structure():
    state, task, claims, refs, response = state8()
    before = copy.deepcopy((state, task, claims, refs))
    gateway = native(gateway_for(response))
    curated, audit = await draft.curate_draft(state, task, claims, refs, gateway)
    assert curated[0]["text"] == response["claims"]["0"]
    assert len(gateway.calls) == 1 and gateway.calls[0][2].name == "ClaimDraftCuration"
    assert gateway.calls[0][1] == "DECISION"
    assert audit["schema_version"] == draft.VERSION and audit["status"] == "PROPOSED"
    assert "stages" not in audit and not audit["trusted_as_evidence"]
    assert (state, task, claims, refs) == before
    assert {k: v for k, v in curated[0].items() if k != "text"} == {
        k: v for k, v in claims[0].items() if k != "text"
    }


async def test_required_but_unestablished_point_stays_explicit_and_does_not_become_success():
    state, task, claims, refs, response = state8()
    response["claims"]["0"] += " The requested guarantee remains unverified."
    response["still_required_gaps"]["0"] = ["Requested guarantee lacks a current original."]
    result, audit = await draft.curate_draft(
        state, task, claims, refs, native(gateway_for(response))
    )
    assert "unverified" in result[0]["text"] and audit["still_required_gaps"]["0"]
    assert "decision_status" not in result[0] and not audit["trusted_as_evidence"]
    assert state["original_requirements"]["requirements"][0]["text"] == state["question"]


async def test_db_ahead_exact_settled_editor_replay_matches_native_final_without_new_call():
    state, task, claims, refs, response = state8()
    key, request, _ = draft.prepare(state, task, claims, refs)
    final = draft.apply(response, claims)
    gateway = native(
        gateway_for(response), rows=native_rows(final), stored=receipt(request, response)
    )
    result, audit = await draft.curate_draft(state, task, claims, refs, gateway)
    assert result == final and audit["status"] == "PROPOSED" and audit["model_call_id"] == key
    assert not gateway.calls and gateway.settled_model_receipt.await_count == 1
    assert task["criteria"][0].get("expected_claim") is None


async def test_db_ahead_missing_exact_editor_receipt_skips_without_provider_or_revision():
    state, task, claims, refs, response = state8()
    final = draft.apply(response, claims)
    gateway = native(gateway_for(response), rows=native_rows(final))
    result, audit = await draft.curate_draft(state, task, claims, refs, gateway)
    assert result == claims and audit["reason"] == "native_criterion_already_frozen"
    assert not gateway.calls


@pytest.mark.parametrize("field", ["expected_claim", "investigation_key", "last_call_id"])
async def test_checkpoint_frozen_new_action_keeps_original_scope_guard(field):
    state, task, claims, refs, response = state8()
    task["criteria"][0][field] = "already-frozen"
    gateway = native(gateway_for(response))
    result, audit = await draft.curate_draft(state, task, claims, refs, gateway)
    assert result == claims and audit["reason"] == "not_unfrozen_current_criteria"
    assert not gateway.calls and not gateway.native_criterion_freeze.await_count


def values2():
    state, task, claims, _, response = state8()
    question = state["question"] + " Also explain state fencing."
    state["question"] = question
    manifest = freeze_requirements(
        "run",
        question,
        [
            {
                "text": text,
                "kind": "factual",
                "applicability": copy.deepcopy(claims[0]["applicability"]),
                "question_spans": [{"start": 0, "end": len(question)}],
            }
            for text in ("Explain safe retry.", "Explain state fencing.")
        ],
    )
    state["original_requirements"] = manifest
    task["criteria"] = [{"criterion_id": f"criterion-{i}"} for i in range(2)]
    refs = [
        {"criterion_id": f"criterion-{i}", "requirement_id": req["requirement_id"], "text": text}
        for i, (req, text) in enumerate(
            zip(
                manifest["requirements"],
                ("Keep original key and body.", "Fence stale writers."),
                strict=True,
            )
        )
    ]
    state["requirement_bindings"] = [
        {
            "task_id": "task",
            "criterion_id": r["criterion_id"],
            "requirement_id": r["requirement_id"],
        }
        for r in refs
    ]
    claims, _ = resolve_claims(state, "task", refs)
    response = {
        "claims": {str(i): claim["text"] for i, claim in enumerate(claims)},
        "removed_optional_parts": {"0": [], "1": []},
        "still_required_gaps": {"0": [], "1": []},
    }
    return state, task, claims, refs, response


def rows2(claims=None):
    return [
        {
            "criterion_id": f"criterion-{i}",
            "expected_claim": normalized_claim(claims[i]) if claims else None,
            "expected_hash": draft._digest(normalized_claim(claims[i])) if claims else None,
            "investigation": server_identity(claims) if claims else None,
        }
        for i in range(2)
    ]


@pytest.mark.parametrize("kind", ["mixed", "partial_columns"])
async def test_v8_mixed_native_group_is_rejected_before_editor_admission(kind):
    state, task, claims, refs, response = values2()
    rows = rows2(claims)
    if kind == "mixed":
        rows[1] = rows2()[1]
    else:
        rows[0]["expected_hash"] = None
    gateway = native(gateway_for(response), rows=rows)
    with pytest.raises(WorkflowExecutionError) as rejected:
        await draft.curate_draft(state, task, claims, refs, gateway)
    assert rejected.value.error_code == "AGENT_DRAFT_STATE_CHANGED" and not gateway.calls


async def test_v8_mixed_native_group_appearing_during_editor_rejects_application():
    state, task, claims, refs, response = values2()
    gateway = native(gateway_for(response))
    gateway.native_criterion_freeze = AsyncMock(
        side_effect=[rows2(), [rows2(claims)[0], rows2()[1]]]
    )
    with pytest.raises(WorkflowExecutionError) as rejected:
        await draft.curate_draft(state, task, claims, refs, gateway)
    assert rejected.value.error_code == "AGENT_DRAFT_STATE_CHANGED" and len(gateway.calls) == 1


async def test_two_criterion_settled_final_editor_replays_entire_matching_group():
    state, task, claims, refs, response = values2()
    _, request, _ = draft.prepare(state, task, claims, refs)
    gateway = native(gateway_for(response), rows=rows2(claims), stored=receipt(request, response))
    result, audit = await draft.curate_draft(state, task, claims, refs, gateway)
    assert result == claims and audit["status"] == "PROPOSED" and not gateway.calls


async def test_legacy_native_guard_mixed_row_behavior_is_not_retroactively_changed():
    _, task, claims, refs, response = values2()
    state = values2()[0]
    state["context_snapshot"]["memory_reliability_policy"] = draft.GROUNDED_POLICY
    key, request, _ = draft.prepare(state, task, claims, refs)
    gateway = native(gateway_for(response), rows=[rows2(claims)[0], rows2()[1]])
    assert await draft.native_guard_for(gateway, task, refs, claims, key, request, claims) is None
    with pytest.raises(WorkflowExecutionError):
        await draft.native_guard_for(
            gateway, task, refs, claims, key, request, claims, reject_mixed=True
        )


async def test_v8_known_durable_format_failure_retains_original_proposal_once():
    state, task, claims, refs, response = state8()
    failure = ModelCallError(
        "editor", failure_kind="SCHEMA", retryable=False, error_class="result_json"
    )
    gateway = native(gateway_for(response, fail=failure))
    reader = AsyncMock(
        return_value={"failure_kind": "SCHEMA", "retryable": False, "error_class": "result_json"}
    )
    result, audit = await draft.curate_draft(
        state, task, claims, refs, gateway, recorded_failure=reader
    )
    assert result == claims and audit["status"] == "FORMAT_FAILED"
    assert len(gateway.calls) == 1 and reader.await_count == 1
    assert audit["trusted_as_evidence"] is False


async def test_v8_uncertain_remote_failure_preserves_normal_guard_without_hidden_retry():
    state, task, claims, refs, response = state8()
    failure = WorkflowExecutionError("uncertain", error_code="AGENT_MODEL_NOT_RETRYABLE")
    gateway = native(gateway_for(response, fail=failure))
    reader = AsyncMock(return_value=None)
    with pytest.raises(WorkflowExecutionError) as rejected:
        await draft.curate_draft(state, task, claims, refs, gateway, recorded_failure=reader)
    assert rejected.value is failure and len(gateway.calls) == 1 and reader.await_count == 1
