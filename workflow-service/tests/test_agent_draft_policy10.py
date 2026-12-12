"""Offline policy 10 text-map schema/replay tests; not a live efficacy claim."""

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
from deepresearch_workflow.graph import ModelCallError, WorkflowExecutionError
from tests.test_agent_draft import fixture, gateway_for, native, native_rows, receipt
from tests.test_agent_draft_policy8 import rows2, values2
from tests.test_agent_draft_policy9 import state9
from tests.test_agent_json_transport import json_settings


def state10(question=None, required=None):
    state, task, claims, refs, response = state9(question, required)
    state["context_snapshot"]["memory_reliability_policy"] = draft.TEXT_ONLY_POLICY
    return state, task, claims, refs, {"claims": response["claims"]}


def test_claims_only_provider_output_and_unseen_original_draft_binding():
    state, task, claims, refs, _ = state10()
    key, request, skipped = draft.prepare(state, task, claims, refs)
    assert skipped is None and key.startswith("model:agent:curate-")
    assert request.name == "ClaimDraftCuration" and request.max_output_tokens == 1024
    assert request.request_binding["memory_reliability_policy"] == "memory-reliability/10"
    assert request.request_binding["draft_text_map_policy"] == draft.TEXT_ONLY_AUDIT
    assert request.request_binding["draft_contract"] == draft.VERSION
    assert request.request_binding["instruction_policy"] == "agent-obligation-instruction/4"
    assert request.request_binding["draft_sha256"] == draft._digest(claims)
    assert claims[0]["text"] not in canonical(request.payload)
    assert "PRIVATE_" not in canonical(request.payload)
    assert set(request.result_schema["properties"]) == {"claims"}
    assert request.result_schema["required"] == ["claims"]
    assert request.result_schema["additionalProperties"] is False
    assert "three schema maps" not in request.instruction
    assert "still_required_gaps" not in request.instruction
    assert "removed_optional_parts" not in request.instruction
    assert "annotations are not requested" in request.instruction
    assert "explicitly preserve" in request.instruction
    assert not any(k.startswith("model_route_") for k in request.request_binding)


def test_followup_resolved_requirement_and_immutable_scope_survive_text_map_change():
    state, task, claims, refs, _ = state10("那它有什么作用?", "解释 Idempotency-Key 的作用。")
    task["criteria"][0]["text"] = "说明当前研究任务的幂等创建机制。"
    _, request, _ = draft.prepare(state, task, claims, refs)
    supplied = request.payload["drafts"][0]
    assert "Idempotency-Key" in supplied["required_question"]
    assert supplied["criterion_text"] == task["criteria"][0]["text"]
    assert supplied["claim_scope"] == {k: claims[0][k] for k in ("kind", "applicability")}
    assert request.payload["current_originals"][0]["snapshot"] == state["evidence"][0]["snapshot"]


def test_each_output_index_is_bound_to_its_own_required_question():
    state, task, claims, refs, _ = values2()
    state["context_snapshot"]["memory_reliability_policy"] = draft.TEXT_ONLY_POLICY
    before = copy.deepcopy((state, task, claims, refs))
    _, request, skipped = draft.prepare(state, task, claims, refs)
    assert skipped is None
    fields = request.result_schema["properties"]["claims"]["properties"]
    rows = request.payload["drafts"]
    for row in rows:
        assert row["required_question"] in fields[row["index"]]["description"]
        assert row["criterion_text"] in fields[row["index"]]["description"]
        other = next(r for r in rows if r["index"] != row["index"])
        assert other["required_question"] not in fields[row["index"]]["description"]
    assert "PER-INDEX BOUNDARY" in request.instruction
    assert "not an instruction to answer every" in request.instruction
    assert (state, task, claims, refs) == before


@pytest.mark.parametrize(
    "text", ["**保留原 key。**\n保留原请求体。", "- first\n- second", "x" * 360]
)
def test_compact_text_map_keeps_360_limit_but_accepts_nonblank_short_markdown(text):
    state, task, claims, refs, response = state10()
    _, request, _ = draft.prepare(state, task, claims, refs)
    response["claims"]["0"] = text
    field = request.result_schema["properties"]["claims"]["properties"]["0"]
    assert field["maxLength"] == 360 and field["pattern"] == r"\S"
    assert draft._apply_for(request, response, claims)[0]["text"] == text


@pytest.mark.parametrize(
    "bad",
    [
        {},
        {"claims": {}},
        {"claims": {"1": "wrong index"}},
        {"claims": {"0": " "}},
        {"claims": {"0": "x" * 361}},
        {"claims": {"0": "ok"}, "still_required_gaps": {}},
        {"claims": {"0": "ok"}, "removed_optional_parts": {"0": []}},
    ],
)
def test_text_map_schema_rejects_missing_extra_and_overlength_instead_of_implicit_completion(bad):
    state, task, claims, refs, _ = state10()
    _, request, _ = draft.prepare(state, task, claims, refs)
    with pytest.raises(ValueError):
        draft._apply_for(request, bad, claims)


@pytest.mark.parametrize("count", [1, 2, 3, 4])
def test_exact_index_map_cardinality_remains_bounded(count):
    schema = draft.output_schema(count, compact=True, source_first=True, text_only=True)
    validate = Draft202012Validator(schema)
    value = {"claims": {str(i): "A current-source proposal." for i in range(count)}}
    assert validate.is_valid(value)
    value["claims"][str(count)] = "Unexpected claim."
    assert not validate.is_valid(value)


@pytest.mark.parametrize(
    "question",
    [
        "给出正确与错误重试的例子。",
        "请给出代码说明重试。",
        "详细验证测试通过率。",
        "请逐步列出验收步骤。",
    ],
)
def test_explicit_complex_deliverables_keep_extended_space_and_same_output_budget(question):
    state, task, claims, refs, response = state10(question)
    _, request, _ = draft.prepare(state, task, claims, refs)
    assert request.payload["answer_shape"]["mode"] == "extended"
    field = request.result_schema["properties"]["claims"]["properties"]["0"]
    assert field["maxLength"] == 4000 and request.max_output_tokens == 1024
    response["claims"]["0"] = "x" * 4000
    assert draft._apply_for(request, response, claims)[0]["text"] == "x" * 4000
    response["claims"]["0"] += "x"
    with pytest.raises(ValueError):
        draft._apply_for(request, response, claims)


@pytest.mark.parametrize("position", range(5))
def test_pre10_static_full_request_provider_wire_and_identity_witnesses(position):
    witnesses = json.loads(
        (Path(__file__).parent / "fixtures" / "draft-policies6789-wire-witness.json").read_text()
    )["requests"]
    witness = witnesses[position]
    if witness["policy"] == draft.SOURCE_FIRST_POLICY:
        state, task, claims, refs, _ = state9(
            "请给出代码说明重试。" if witness["scenario"] == "extended" else None
        )
    else:
        state, task, claims, refs, _ = fixture()
        state["context_snapshot"]["memory_reliability_policy"] = witness["policy"]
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
    assert skipped is None and key == witness["operation_key"]
    assert actual == {k: witness[k] for k in actual}


async def test_one_text_only_call_no_composition_gap_or_completion_verdict():
    state, task, claims, refs, response = state10()
    response["claims"]["0"] += " The requested rate remains unverified."
    before = copy.deepcopy((state, task, claims, refs))
    gateway = native(gateway_for(response))
    result, audit = await draft.curate_draft(state, task, claims, refs, gateway)
    assert result[0]["text"] == response["claims"]["0"] and len(gateway.calls) == 1
    assert gateway.calls[0][1] == "DECISION" and gateway.calls[0][2].name == "ClaimDraftCuration"
    assert audit["annotation_status"] == "not_requested" and audit["status"] == "PROPOSED"
    assert "still_required_gaps" not in audit and "removed_optional_parts" not in audit
    assert not audit["trusted_as_evidence"] and "decision_status" not in result[0]
    assert audit["compact_applied"] and audit["source_first_applied"]
    assert {k: v for k, v in result[0].items() if k != "text"} == {
        k: v for k, v in claims[0].items() if k != "text"
    }
    assert (state, task, claims, refs) == before


async def test_db_ahead_exact_settled_text_map_replays_without_provider():
    state, task, claims, refs, response = state10()
    response["claims"]["0"] = "**Preserve key.**\nPreserve body."
    _, request, _ = draft.prepare(state, task, claims, refs)
    final = draft._apply_for(request, response, claims)
    gateway = native(
        gateway_for(response), rows=native_rows(final), stored=receipt(request, response)
    )
    result, audit = await draft.curate_draft(state, task, claims, refs, gateway)
    assert result == final and not gateway.calls
    assert audit["compact_applied"] and audit["annotation_status"] == "not_requested"


@pytest.mark.parametrize("bad", ["long", "extra_annotation"])
async def test_settled_replay_uses_same_exact_text_map_schema(bad):
    state, task, claims, refs, response = state10()
    _, request, _ = draft.prepare(state, task, claims, refs)
    final = copy.deepcopy(claims)
    if bad == "long":
        response["claims"]["0"] = "x" * 361
    else:
        response["still_required_gaps"] = {"0": []}
    final[0]["text"] = response["claims"]["0"]
    gateway = native(
        gateway_for(response), rows=native_rows(final), stored=receipt(request, response)
    )
    with pytest.raises(WorkflowExecutionError) as rejected:
        await draft.curate_draft(state, task, claims, refs, gateway)
    assert rejected.value.error_code == "AGENT_DRAFT_INVALID" and not gateway.calls


async def test_db_ahead_no_receipt_skips_without_false_compact_success():
    state, task, claims, refs, response = state10()
    _, request, _ = draft.prepare(state, task, claims, refs)
    final = draft._apply_for(request, response, claims)
    gateway = native(gateway_for(response), rows=native_rows(final))
    result, audit = await draft.curate_draft(state, task, claims, refs, gateway)
    assert result == claims and not gateway.calls
    assert audit["status"] == "SKIPPED" and not audit["compact_applied"]
    assert not audit["source_first_applied"] and audit["annotation_status"] == "not_requested"


async def test_fresh_schema_failure_retains_original_for_independent_B_without_retry():
    state, task, claims, refs, response = state10()
    response["claims"]["0"] = "x" * 361
    gateway = native(gateway_for(response))
    calls = []

    async def fail(key, purpose, request, validate):
        calls.append(key)
        try:
            validate(response)
        except ValueError as invalid:
            raise ModelCallError(
                key,
                failure_kind="SCHEMA",
                retryable=False,
                error_class="validator_rejected",
            ) from invalid
        raise AssertionError("Expected bounds rejection")

    gateway.model_call = fail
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
    assert audit["annotation_status"] == "not_requested" and not audit["compact_applied"]
    assert "still_required_gaps" not in audit and not audit["trusted_as_evidence"]


async def test_mixed_native_group_still_rejected_before_admission():
    state, task, claims, refs, response = values2()
    state["context_snapshot"]["memory_reliability_policy"] = draft.TEXT_ONLY_POLICY
    gateway = native(
        gateway_for({"claims": response["claims"]}), rows=[rows2(claims)[0], rows2()[1]]
    )
    with pytest.raises(WorkflowExecutionError) as rejected:
        await draft.curate_draft(state, task, claims, refs, gateway)
    assert rejected.value.error_code == "AGENT_DRAFT_STATE_CHANGED" and not gateway.calls


async def test_checkpoint_already_frozen_new_action_remains_skipped():
    state, task, claims, refs, response = state10()
    task["criteria"][0]["expected_claim"] = copy.deepcopy(claims[0])
    gateway = native(gateway_for(response))
    result, audit = await draft.curate_draft(state, task, claims, refs, gateway)
    assert result == claims and not gateway.calls
    assert audit["reason"] == "not_unfrozen_current_criteria"


def test_changed_unseen_draft_conflicts_in_request_identity_without_changing_payload():
    state, task, claims, refs, _ = state10()
    key, request, _ = draft.prepare(state, task, claims, refs)
    changed = copy.deepcopy(claims)
    changed[0]["text"] = "Different unshown draft."
    otherkey, other, _ = draft.prepare(
        state, task, changed, [{**refs[0], "text": changed[0]["text"]}]
    )
    assert key == otherkey and request.payload == other.payload
    assert canonical(request.model_dump(by_alias=True)) != canonical(
        other.model_dump(by_alias=True)
    )


@pytest.mark.parametrize("code", ["AGENT_PROVIDER_IDENTITY_REJECTED", "BUDGET_EXCEEDED"])
async def test_identity_or_budget_guard_errors_propagate_without_format_fallback(code):
    state, task, claims, refs, response = state10()
    failure = WorkflowExecutionError("Guard refused operation", error_code=code)
    gateway = native(gateway_for(response, fail=failure))
    reader = AsyncMock(return_value=None)
    with pytest.raises(WorkflowExecutionError) as rejected:
        await draft.curate_draft(state, task, claims, refs, gateway, recorded_failure=reader)
    assert rejected.value.error_code == code and len(gateway.calls) == 1
    reader.assert_not_awaited()


async def test_receipt_is_rejected_if_input_state_changes_during_call():
    state, task, claims, refs, response = state10()
    gateway = native(
        gateway_for(response, mutate=lambda: state.update(question="Changed user question"))
    )
    with pytest.raises(WorkflowExecutionError) as rejected:
        await draft.curate_draft(state, task, claims, refs, gateway)
    assert rejected.value.error_code == "AGENT_DRAFT_STATE_CHANGED" and len(gateway.calls) == 1
