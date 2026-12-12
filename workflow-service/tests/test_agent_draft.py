"""Offline pre-freeze curation contracts; no external model or source calls."""

import copy
import hashlib
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from jsonschema import Draft202012Validator

from deepresearch_workflow import agent_draft as draft
from deepresearch_workflow.agent_budget import canonical
from deepresearch_workflow.agent_completion import normalized_claim, server_identity
from deepresearch_workflow.agent_decision_instruction import POLICY_VERSION
from deepresearch_workflow.agent_obligations import resolve_claims
from deepresearch_workflow.agent_protocol import ModelResult
from deepresearch_workflow.agent_requirements import freeze_requirements
from deepresearch_workflow.graph import ModelCallError, RunTimedOutError, WorkflowExecutionError


def fixture():
    question = "Explain why unknown research creation retries preserve the same key and body."
    unknown = {"status": "unknown", "value": None, "reason": "Not independently established"}
    scope = {
        "subject": "Research creation retry",
        "version": unknown,
        "valid_at": copy.deepcopy(unknown),
        "conditions": ["Project knowledge only"],
    }
    manifest = freeze_requirements(
        "run",
        question,
        [
            {
                "text": question,
                "kind": "factual",
                "applicability": scope,
                "question_spans": [{"start": 0, "end": len(question)}],
            }
        ],
    )
    requirement = manifest["requirements"][0]["requirement_id"]
    task = {"task_id": "task", "status": "running", "criteria": [{"criterion_id": "criterion"}]}
    refs = [
        {
            "criterion_id": "criterion",
            "requirement_id": requirement,
            "text": "Preserve the same key and body. Fees use a conservative estimate.",
        }
    ]
    text = "Unknown-result retries keep the same key and body and replay the original run."
    state = {
        "run_id": "run",
        "question": question,
        "decision_steps": 3,
        "instruction_policy": POLICY_VERSION,
        "context_snapshot": {
            "memory_reliability_policy": draft.POLICY,
            "personal_memory": {"content": "PRIVATE_SAVED_PREFERENCE"},
        },
        "original_requirements": manifest,
        "tasks": [task],
        "requirement_bindings": [
            {"task_id": "task", "criterion_id": "criterion", "requirement_id": requirement}
        ],
        "conversation_context": {"answer": "PRIVATE_OLD_ANSWER"},
        "evidence": [
            {
                "record_type": "Evidence",
                "run_id": "run",
                "evidence_id": "original",
                "availability": "available",
                "freshness": "fresh",
                "validity": "unassessed",
                "source": {
                    "kind": "knowledge",
                    "title": "Retry contract",
                    "locator": {"chunk_id": "one"},
                },
                "snapshot": {"text": text, "sha256": hashlib.sha256(text.encode()).hexdigest()},
            }
        ],
    }
    claims, _ = resolve_claims(state, "task", refs)
    response = {
        "claims": {"0": "Preserve the same key and body to replay the original run."},
        "removed_optional_parts": {"0": ["Unrequested unsupported fee estimate."]},
        "still_required_gaps": {"0": []},
    }
    return state, task, claims, refs, response


def receipt(request, value):
    return ModelResult(
        value=copy.deepcopy(value),
        input_tokens=31,
        output_tokens=17,
        request_binding={
            **request.request_binding,
            "response_sha256": hashlib.sha256(canonical(value).encode()).hexdigest(),
        },
    )


def gateway_for(response, *, mutate=None, fail=None):
    calls = []

    async def model_call(key, purpose, request, validate):
        calls.append((key, purpose, request))
        if mutate:
            mutate()
        if fail:
            raise fail
        validate(response)
        return receipt(request, response)

    return SimpleNamespace(model_call=model_call, calls=calls)


def native_rows(claims=None):
    return [
        {
            "criterion_id": "criterion",
            "expected_claim": normalized_claim(claims[0]) if claims else None,
            "expected_hash": hashlib.sha256(
                canonical(normalized_claim(claims[0])).encode()
            ).hexdigest()
            if claims
            else None,
            "investigation": server_identity(claims) if claims else None,
        }
    ]


def native(gateway, rows=None, stored=None):
    gateway.native_criterion_freeze = AsyncMock(return_value=rows or native_rows())
    gateway.settled_model_receipt = AsyncMock(return_value=stored)
    return gateway


def test_request_binds_exact_drafts_originals_goals_without_history_or_personal_notes():
    state, task, claims, refs, _ = fixture()
    key, request, skipped = draft.prepare(state, task, claims, refs)
    assert skipped is None and key.startswith("model:agent:curate-")
    assert request.name == "ClaimDraftCuration" and request.max_output_tokens == 1024
    assert (
        request.request_binding["draft_sha256"]
        == hashlib.sha256(canonical(claims).encode()).hexdigest()
    )
    assert (
        request.request_binding["requirements_sha256"]
        == state["original_requirements"]["manifest_sha256"]
    )
    assert "PRIVATE_" not in canonical(request.payload)
    assert request.payload["current_originals"][0]["snapshot"] == state["evidence"][0]["snapshot"]
    assert len(request.instruction) <= 12000
    changed = copy.deepcopy(claims)
    changed[0]["text"] += " Changed draft"
    changed_refs = [{**refs[0], "text": changed[0]["text"]}]
    changed_key, changed_request, _ = draft.prepare(state, task, changed, changed_refs)
    assert key == changed_key  # A replay must encounter the ledger request-hash conflict.
    assert canonical(request.model_dump(by_alias=True)) != canonical(
        changed_request.model_dump(by_alias=True)
    )


async def test_text_only_proposal_omits_optional_extra_but_never_proves_completion():
    state, task, claims, refs, response = fixture()
    before = copy.deepcopy((state, claims, refs))
    gateway = native(gateway_for(response))
    curated, audit = await draft.curate_draft(state, task, claims, refs, gateway)
    assert curated[0]["text"] == response["claims"]["0"]
    assert {k: v for k, v in curated[0].items() if k != "text"} == {
        k: v for k, v in claims[0].items() if k != "text"
    }
    assert (state, claims, refs) == before
    assert audit["status"] == "PROPOSED" and audit["trusted_as_evidence"] is False
    assert "decision_status" not in curated[0]
    assert len(gateway.calls) == 1 and gateway.calls[0][1] == "DECISION"
    assert gateway.native_criterion_freeze.await_count == 2


@pytest.mark.parametrize(
    "policy",
    [
        None,
        "memory-reliability/1",
        "memory-reliability/2",
        "memory-reliability/3",
        "memory-reliability/4",
        "memory-reliability/5",
    ],
)
async def test_prior_policies_do_not_gain_curation_calls_or_changed_proposals(policy):
    state, task, claims, refs, response = fixture()
    state["context_snapshot"]["memory_reliability_policy"] = policy
    gateway = gateway_for(response)
    result, audit = await draft.curate_draft(state, task, claims, refs, gateway)
    assert result == claims and audit["status"] == "SKIPPED" and not gateway.calls


@pytest.mark.parametrize(
    "field,value",
    [
        ("expected_claim", {}),
        ("investigation_id", "already-bound"),
        ("investigation_key", "bound"),
        ("last_call_id", "previous-check"),
    ],
)
async def test_checkpoint_frozen_criterion_never_has_its_text_curated(field, value):
    state, task, claims, refs, response = fixture()
    state["tasks"][0]["criteria"][0][field] = value
    gateway = gateway_for(response)
    original, audit = await draft.curate_draft(state, task, claims, refs, gateway)
    assert original == claims and audit["status"] == "SKIPPED" and not gateway.calls


@pytest.mark.parametrize(
    "mutation",
    [
        lambda v: v["claims"].update({"foreign": "fake"}),
        lambda v: v.update({"applicability": {}}),
        lambda v: v["claims"].update({"0": {"text": "not text", "kind": "factual"}}),
        lambda v: v["claims"].pop("0"),
        lambda v: v["still_required_gaps"].pop("0"),
    ],
)
def test_curator_cannot_change_index_membership_scope_kind_or_ids(mutation):
    _, _, claims, _, response = fixture()
    mutation(response)
    assert not Draft202012Validator(draft.output_schema(1)).is_valid(response)
    with pytest.raises(ValueError):
        draft.apply(response, claims)


async def test_requested_missing_fact_stays_explicitly_unresolved_and_is_not_dropped():
    state, task, claims, refs, response = fixture()
    response["claims"]["0"] = (
        "Retry keeps its key and body; the requested billing rule remains unverified."
    )
    response["still_required_gaps"]["0"] = ["The requested billing rule needs a current original."]
    result, audit = await draft.curate_draft(
        state, task, claims, refs, native(gateway_for(response))
    )
    assert "unverified" in result[0]["text"] and audit["still_required_gaps"]["0"]
    assert state["original_requirements"]["requirements"][0]["text"] == state["question"]
    assert "required" in draft.INSTRUCTION and "not an evidence verifier" in draft.INSTRUCTION


async def test_known_durable_format_failure_falls_back_once_with_original_proposal():
    state, task, claims, refs, response = fixture()
    failure = ModelCallError(
        "model", failure_kind="SCHEMA", retryable=False, error_class="result_json"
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


async def test_unknown_replay_uses_recorded_same_request_schema_failure_without_a_new_call():
    state, task, claims, refs, response = fixture()
    failure = WorkflowExecutionError("unknown", error_code="AGENT_MODEL_NOT_RETRYABLE")
    gateway = native(gateway_for(response, fail=failure))
    reader = AsyncMock(
        return_value={
            "failure_kind": "SCHEMA",
            "retryable": False,
            "error_class": "schema_validation",
            "validation_stage": "result_schema",
        }
    )
    result, audit = await draft.curate_draft(
        state, task, claims, refs, gateway, recorded_failure=reader
    )
    assert result == claims and audit["status"] == "FORMAT_FAILED" and len(gateway.calls) == 1
    assert reader.call_args.args[1].name == "ClaimDraftCuration"


@pytest.mark.parametrize(
    "failure",
    [
        ModelCallError("model", failure_kind="PROVIDER", retryable=False, error_class="http_auth"),
        ModelCallError(
            "model", failure_kind="PROVIDER", retryable=False, error_class="transport_error"
        ),
        ModelCallError(
            "model", failure_kind="SCHEMA", retryable=False, error_class="request_encoding"
        ),
        RunTimedOutError("deadline"),
    ],
)
async def test_identity_encoding_auth_network_and_lifecycle_do_not_become_format_fallback(failure):
    state, task, claims, refs, response = fixture()
    with pytest.raises(type(failure)):
        await draft.curate_draft(
            state, task, claims, refs, native(gateway_for(response, fail=failure))
        )


async def test_native_frozen_state_without_matching_settled_curation_never_calls_provider():
    state, task, claims, refs, response = fixture()
    gateway = native(gateway_for(response), native_rows(claims))
    original, audit = await draft.curate_draft(state, task, claims, refs, gateway)
    assert original == claims and audit["status"] == "SKIPPED" and not gateway.calls


async def test_native_frozen_resume_only_replays_exact_settled_curation_and_matching_hash():
    state, task, claims, refs, response = fixture()
    _, request, _ = draft.prepare(state, task, claims, refs)
    curated = draft.apply(response, claims)
    gateway = native(gateway_for(response), native_rows(curated), receipt(request, response))
    result, audit = await draft.curate_draft(state, task, claims, refs, gateway)
    assert result == curated and audit["status"] == "PROPOSED" and not gateway.calls
    bad = native_rows(curated)
    bad[0]["expected_hash"] = "0" * 64
    gateway.native_criterion_freeze.return_value = bad
    original, audit = await draft.curate_draft(state, task, claims, refs, gateway)
    assert original == claims and audit["status"] == "SKIPPED" and not gateway.calls


async def test_native_criterion_change_during_provider_call_is_rejected_before_apply():
    state, task, claims, refs, response = fixture()
    gateway = native(gateway_for(response))
    gateway.native_criterion_freeze.side_effect = [native_rows(), native_rows(claims)]
    with pytest.raises(WorkflowExecutionError) as raised:
        await draft.curate_draft(state, task, claims, refs, gateway)
    assert raised.value.error_code == "AGENT_DRAFT_STATE_CHANGED"


async def test_changed_source_or_checkpoint_during_provider_call_is_not_applied():
    state, task, claims, refs, response = fixture()
    gateway = native(
        gateway_for(
            response,
            mutate=lambda: state["tasks"][0]["criteria"][0].update(expected_claim=claims[0]),
        )
    )
    with pytest.raises(WorkflowExecutionError) as raised:
        await draft.curate_draft(state, task, claims, refs, gateway)
    assert raised.value.error_code == "AGENT_DRAFT_STATE_CHANGED"


async def test_no_native_guard_or_no_current_originals_skips_without_provider():
    state, task, claims, refs, response = fixture()
    gateway = gateway_for(response)
    _, audit = await draft.curate_draft(state, task, claims, refs, gateway)
    assert audit["status"] == "SKIPPED" and not gateway.calls
    state["evidence"][0]["run_id"] = "historical-run"
    _, audit = await draft.curate_draft(state, task, claims, refs, gateway)
    assert audit["reason"] == "no_current_originals" and not gateway.calls


async def test_frozen_resume_rejects_receipt_tampering_without_starting_a_provider():
    state, task, claims, refs, response = fixture()
    _, request, _ = draft.prepare(state, task, claims, refs)
    stored = receipt(request, response)
    stored.request_binding["response_sha256"] = "0" * 64
    gateway = native(gateway_for(response), native_rows(draft.apply(response, claims)), stored)
    with pytest.raises(WorkflowExecutionError) as raised:
        await draft.curate_draft(state, task, claims, refs, gateway)
    assert raised.value.error_code == "AGENT_DRAFT_INVALID" and not gateway.calls


async def test_changed_current_original_is_not_silently_applied_after_provider_returns():
    state, task, claims, refs, response = fixture()

    def change_original():
        text = "A different original arrived while the proposal was pending."
        state["evidence"][0]["snapshot"] = {
            "text": text,
            "sha256": hashlib.sha256(text.encode()).hexdigest(),
        }

    gateway = native(gateway_for(response, mutate=change_original))
    with pytest.raises(WorkflowExecutionError) as raised:
        await draft.curate_draft(state, task, claims, refs, gateway)
    assert raised.value.error_code == "AGENT_DRAFT_STATE_CHANGED"


def test_policy6_curation_provider_bytes_identity_and_prompt_remain_frozen():
    from deepresearch_workflow.agent_model import OpenAIAgentModel

    from .test_agent_json_transport import json_settings

    state, task, claims, refs, _ = fixture()
    assert state["context_snapshot"]["memory_reliability_policy"] == "memory-reliability/6"
    _, request, _ = draft.prepare(state, task, claims, refs)
    encoded = OpenAIAgentModel(json_settings(), None).prepare(request)
    assert hashlib.sha256(request.instruction.encode()).hexdigest() == (
        "3b84acfa98c82013e10cadbccc21cb1e175bddf77e4705707efc399b3fec14ed"
    )
    assert hashlib.sha256(encoded.wire).hexdigest() == (
        "5d0abfd1e73e379af48001492d37cd4b2e8bd94942804872a4c138101504149e"
    )
    assert hashlib.sha256(encoded.identity).hexdigest() == (
        "16420b1aed6e5d874790c22e129ba13451658588571674ea2a1a43f62ac2c107"
    )
    assert "draft_semantic_policy" not in request.request_binding


def test_policy7_adds_generic_causal_and_negative_audit_without_changing_sources_or_schema():
    state, task, claims, refs, _ = fixture()
    key6, request6, _ = draft.prepare(state, task, claims, refs)
    state["context_snapshot"]["memory_reliability_policy"] = draft.GROUNDED_POLICY
    key7, request7, _ = draft.prepare(state, task, claims, refs)
    assert key7 == key6
    assert request7.payload == request6.payload and request7.result_schema == request6.result_schema
    assert request7.max_output_tokens == request6.max_output_tokens == 1024
    assert request7.request_binding["draft_semantic_policy"] == draft.SEMANTIC_AUDIT
    assert request7.request_binding["draft_sha256"] == request6.request_binding["draft_sha256"]
    assert (
        request7.request_binding["originals_sha256"] == request6.request_binding["originals_sha256"]
    )
    assert "converse of a one-way implication" in request7.instruction
    assert "every alternative recovery, persistence or execution path" in request7.instruction
    assert "UNREQUESTED" in request7.instruction and "REQUESTED" in request7.instruction
    assert "private reasoning" in request7.instruction
    assert len(request7.instruction) <= 12000


@pytest.mark.parametrize(
    "unsupported",
    [
        "Failure of the original operation proves its deadline has already passed.",
        "An unknown result means every recovery path is impossible.",
    ],
)
async def test_policy7_optional_causal_or_impossibility_clause_can_be_removed_without_scope_change(
    unsupported,
):
    state, task, claims, refs, response = fixture()
    state["context_snapshot"]["memory_reliability_policy"] = draft.GROUNDED_POLICY
    claims[0]["text"] = "Preserve the same key and body. " + unsupported
    refs[0]["text"] = claims[0]["text"]
    response["removed_optional_parts"]["0"] = [unsupported]
    gateway = native(gateway_for(response))
    curated, audit = await draft.curate_draft(state, task, claims, refs, gateway)
    assert unsupported not in curated[0]["text"]
    assert audit["removed_optional_parts"]["0"] == [unsupported]
    assert curated[0]["applicability"] == claims[0]["applicability"]
    assert curated[0]["kind"] == claims[0]["kind"]
    assert len(gateway.calls) == 1


async def test_policy7_requested_unknown_retains_requested_point_and_explicit_gap():
    state, task, claims, refs, response = fixture()
    state["context_snapshot"]["memory_reliability_policy"] = draft.GROUNDED_POLICY
    question = "Does retrying with the same key guarantee that every recovery path succeeds?"
    state["question"] = question
    state["original_requirements"] = freeze_requirements(
        state["run_id"],
        question,
        [
            {
                "text": question,
                "kind": "factual",
                "applicability": claims[0]["applicability"],
                "question_spans": [{"start": 0, "end": len(question)}],
            }
        ],
    )
    identity = state["original_requirements"]["requirements"][0]["requirement_id"]
    state["requirement_bindings"][0]["requirement_id"] = identity
    refs[0]["requirement_id"] = identity
    refs[0]["text"] = "Every recovery path succeeds after using the same key."
    claims, _ = resolve_claims(state, task["task_id"], refs)
    response["claims"]["0"] = (
        "The current original establishes preserving the key and body; "
        "the read originals do not establish the requested guarantee over every recovery path."
    )
    response["still_required_gaps"]["0"] = [
        "A guarantee over every recovery path remains unverified."
    ]
    gateway = native(gateway_for(response))
    result, audit = await draft.curate_draft(state, task, claims, refs, gateway)
    assert "preserving the key and body" in result[0]["text"]
    assert "do not establish" in result[0]["text"] and audit["still_required_gaps"]["0"]
    assert audit["trusted_as_evidence"] is False
    assert len(gateway.calls) == 1
