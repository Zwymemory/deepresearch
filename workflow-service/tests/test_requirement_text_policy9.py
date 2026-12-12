"""Synthetic /9 literal-question projection, immutable replay and old wire witnesses."""

# ruff: noqa: RUF001 -- Exact Chinese question punctuation is the fixture under test.

import copy
import hashlib
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from deepresearch_workflow.agent_decision_instruction import POLICY_VERSION
from deepresearch_workflow.agent_model import OpenAIAgentModel
from deepresearch_workflow.agent_obligations import obligation_drafts
from deepresearch_workflow.agent_protocol import ModelRequest
from deepresearch_workflow.agent_question_segments import declaration_drafts, question_segments
from deepresearch_workflow.agent_requirement_text import (
    TEXT_POLICY,
    binding_for,
    literal_drafts,
    native_policy_matches,
)
from deepresearch_workflow.agent_requirements import RequirementError, canonical
from deepresearch_workflow.domain import ToolExecutionResult
from deepresearch_workflow.graph import WorkflowExecutionError
from deepresearch_workflow.project_summary import byte_size
from tests.test_agent_json_transport import json_settings
from tests.test_decision_contract import context
from tests.test_decision_format_repair_runtime import Replies
from tests.test_obligation_alignment import initial_wire
from tests.test_runtime_policy8 import previous_policy_request

BINDING = {"memory_reliability_policy": "memory-reliability/9",
           "instruction_policy": POLICY_VERSION, "requirement_text_policy": TEXT_POLICY}


def specimen(question, selections, *, constraints=None, same_scope=False):
    units = question_segments(question)["segments"]
    unknown = {"status": "unknown", "value": None, "reason": "Not established"}
    obligations = [{"text": "Planner expansion " + str(i), "kind": "factual",
        "segment_ids": [units[j]["segment_id"] for j in refs],
        "applicability": {"subject": "same" if same_scope else "scope-" + str(i),
            "version": unknown, "valid_at": unknown, "conditions": []}}
        for i, refs in enumerate(selections)]
    roles = [{"role": role, "segment_ids": [units[j]["segment_id"] for j in refs],
              "obligation_indices": indices} for role, refs, indices in (constraints or [])]
    wire = {"obligations": obligations, "constraints": roles}
    drafts = obligation_drafts(question, obligations, roles)
    return wire, drafts


def test_literal_text_uses_raw_obligation_refs_never_shared_source_or_footer_constraints():
    question = "根据知识库；比较两种机制😀；回复末尾DONE。"
    wire, drafts = specimen(question, [[1]], constraints=[
        ("source", [0], [0]), ("output", [2], [0])])
    before = copy.deepcopy((wire, drafts))
    result = literal_drafts(question, drafts, BINDING, wire=wire)
    assert result[0]["text"] == "比较两种机制😀；"
    assert "DONE" not in result[0]["text"]
    assert result[0]["question_spans"] == drafts[0]["question_spans"] == [
        {"start": 0, "end": len(question)}]
    assert result[0]["applicability"] == drafts[0]["applicability"]
    assert "回复末尾DONE。" in result[0]["applicability"]["conditions"]
    assert (wire, drafts) == before


def test_explicit_failure_testing_and_noncontiguous_unicode_obligations_are_retained():
    question = "说明失败条件😀；引用官方来源；给出验证方法。"
    wire, drafts = specimen(question, [[0, 2]], constraints=[("source", [1], [0])])
    result = literal_drafts(question, drafts, BINDING, wire=wire)
    assert result[0]["text"] == "说明失败条件😀；给出验证方法。"
    assert result[0]["question_spans"] == drafts[0]["question_spans"]
    assert result[0]["kind"] == drafts[0]["kind"]


def test_any_long_obligation_falls_back_whole_group_without_question_truncation():
    question = "故" * 401 + "；短问题。"
    wire, drafts = specimen(question, [[0], [1]])
    result = literal_drafts(question, drafts, BINDING, wire=wire)
    assert result == drafts
    assert drafts[0]["question_spans"][0]["end"] > 400
    assert result[1]["text"] == "Planner expansion 1"


@pytest.mark.parametrize("reversed_conditions", [False, True])
def test_canonical_collision_after_scope_normalization_falls_back_whole_group(reversed_conditions):
    question = "一个用户问题。"
    wire, drafts = specimen(question, [[0], [0]], same_scope=True)
    if reversed_conditions:
        drafts[0]["applicability"]["conditions"] = ["b", "a"]
        drafts[1]["applicability"]["conditions"] = ["a", "b"]
    assert literal_drafts(question, drafts, BINDING, wire=wire) == drafts


@pytest.mark.parametrize("change", [
    {"requirement_text_policy": "foreign/9"}, {"requirement_text_policy": None},
    {"memory_reliability_policy": "memory-reliability/8"},
    {"instruction_policy": "agent-obligation-instruction/3"},
])
def test_marker_requires_exact_memory_instruction_and_text_contract(change):
    question = "原始问题。"
    wire, drafts = specimen(question, [[0]])
    with pytest.raises(RequirementError):
        literal_drafts(question, drafts, {**BINDING, **change}, wire=wire)
    assert not native_policy_matches({"memory_reliability_policy": "memory-reliability/9"},
                                     {**BINDING, **change})


@pytest.mark.parametrize("native", [None, "memory-reliability/8", "foreign/9"])
def test_native_snapshot_must_match_only_when_text_marker_is_present(native):
    assert not native_policy_matches({"memory_reliability_policy": native}, BINDING)
    assert native_policy_matches({"memory_reliability_policy": "memory-reliability/9"},
                                 {"memory_reliability_policy": "memory-reliability/8"})


@pytest.mark.parametrize("policy", [f"memory-reliability/{i}" for i in range(1, 9)])
def test_unmarked_old_declarations_remain_exact_even_with_new_default(policy):
    question = "原始问题。"
    wire, drafts = specimen(question, [[0]])
    assert literal_drafts(question, drafts, {"memory_reliability_policy": policy}, wire=wire
                          ) == drafts


@pytest.mark.parametrize("change", [None, [], ["foreign"], ["duplicate", "duplicate"]])
def test_missing_foreign_or_duplicate_raw_refs_fail_closed(change):
    question = "原始问题。"
    wire, drafts = specimen(question, [[0]])
    wire["obligations"][0]["segment_ids"] = change
    with pytest.raises(RequirementError):
        literal_drafts(question, drafts, BINDING, wire=wire)


async def test_decide_act_and_receipt_replay_share_projection_without_changing_raw_wire():
    runtime, ledger, _, initial, _ = await context(POLICY_VERSION)
    ledger.rows.clear()
    initial["context_snapshot"].update(memory_reliability_policy="memory-reliability/9",
        project_summary_policy={"projection_encoding": "shared-context-values/1"})
    initial["grant_id"] = "controlled-grant"
    raw = initial_wire()
    raw.update(action="search", tool="web_search", query="Requested original")
    for row in raw["obligations"]:
        row["text"] = "Expanded planner topics including unrequested failure analysis"
    before = copy.deepcopy(initial)
    runtime.model = Replies(raw)
    selected = await runtime.decide(initial)
    receipt = ledger.rows["model:agent:decision-1"]["result"]
    assert selected["decision"] == raw
    assert json.loads(receipt["request_binding"]["planner_declaration"]) == raw
    assert receipt["request_binding"]["wire_response_sha256"] == hashlib.sha256(
        canonical(raw).encode()).hexdigest()
    assert receipt["request_binding"]["response_sha256"] == hashlib.sha256(
        canonical(receipt["value"]).encode()).hexdigest()
    assert declaration_drafts(initial["question"], receipt) == receipt["value"]["requirements"]
    assert all("unrequested failure" not in r["text"] for r in receipt["value"]["requirements"])
    await runtime.decide(copy.deepcopy(before))
    assert len(runtime.model.calls) == 1
    async def search(request):
        return ToolExecutionResult(call_id=request.call_id)

    runtime.tools = type("Tools", (), {"execute": AsyncMock(side_effect=search)})()
    selected_state = {**initial, **selected}
    update = await runtime.act(selected_state)
    assert {r["text"] for r in update["original_requirements"]["requirements"]} == {
        r["text"] for r in receipt["value"]["requirements"]}
    assert {c["text"] for t in update["tasks"] for c in t["criteria"]} == {
        r["text"] for r in receipt["value"]["requirements"]}
    changed = copy.deepcopy(receipt)
    changed["request_binding"]["memory_reliability_policy"] = "memory-reliability/8"
    with pytest.raises(RequirementError):
        declaration_drafts(initial["question"], changed)
    changed_state = copy.deepcopy(before)
    changed_state["context_snapshot"]["memory_reliability_policy"] = "memory-reliability/8"
    with pytest.raises((AssertionError, WorkflowExecutionError)):
        await runtime.decide(changed_state)
    assert len(runtime.model.calls) == 1


def test_text_policy_request_binding_is_pre_freeze_memory9_instruction4_only():
    value = {"instruction_policy": POLICY_VERSION,
             "context_snapshot": {"memory_reliability_policy": "memory-reliability/9"}}
    assert binding_for(value) == BINDING
    assert binding_for({**value, "original_requirements": {"frozen": True}}) == {}
    assert binding_for({**value, "instruction_policy": "foreign"}) == {}
    assert binding_for({**value, "context_snapshot": {
        "memory_reliability_policy": "memory-reliability/8"}}) == {}


@pytest.mark.parametrize("policy", [f"memory-reliability/{i}" for i in range(1, 9)])
@pytest.mark.parametrize("initial", [True, False])
async def test_static_pre_upgrade1to8_provider_wire_and_identity_are_unchanged(policy, initial):
    witness = json.loads((Path(__file__).parent / "fixtures" /
                         "runtime-reliability1to8-wire-witness.json").read_text())
    expected = witness["requests"][policy + (":initial" if initial else ":continuation")]
    request = await previous_policy_request(policy, initial)
    prepared = OpenAIAgentModel(json_settings(), None).prepare(request)
    assert hashlib.sha256(prepared.identity).hexdigest() == expected["request_sha256"]
    assert hashlib.sha256(prepared.wire).hexdigest() == expected["wire_sha256"]
    assert len(prepared.wire) == expected["wire_bytes"]


@pytest.mark.parametrize("initial", [True, False])
@pytest.mark.parametrize("policy", ["memory-reliability/9", "memory-reliability/10"])
async def test_v9_inherits_bounds_and_binds_the_text_policy_only_before_freezing(initial, policy):
    request = await previous_policy_request(policy, initial)
    ModelRequest.model_validate(request.model_dump(by_alias=True))
    assert len(request.instruction) <= 12000 and byte_size(request.payload) <= 64000
    assert request.max_output_tokens == 2048
    assert request.result_schema["properties"]["claims"]["maxItems"] == 4
    assert request.request_binding["memory_reliability_policy"] == policy
    assert (request.request_binding.get("requirement_text_policy") == TEXT_POLICY) == initial
    if initial:
        assert request.payload["current_work_summary"]["goal_minimality"]["schema_version"] == (
            "requested-goals-only/2")
    else:
        assert "goal_minimality" not in request.payload["current_work_summary"]
