"""Explicit exact-reference retry; controlled semantics, real runtime/receipt validation."""

import copy
import hashlib
import json
from unittest.mock import AsyncMock

import pytest

from deepresearch_workflow.agent_budget import canonical
from deepresearch_workflow.agent_completion import server_identity
from deepresearch_workflow.agent_decision_instruction import POLICY_VERSION
from deepresearch_workflow.agent_requirements import RequirementError
from deepresearch_workflow.graph import ModelCallError, WorkflowExecutionError
from deepresearch_workflow.project_summary import ProjectSummaryCoordinator, byte_size

from .test_decision_contract import context, continuation_wire
from .test_learning_notes import learning_context
from .test_personal_memory import personal_context
from .test_project_summary import Store


class Backend:
    def __init__(self):
        self.calls = []

    async def check(self, state, task, key, claims, gateway):
        self.calls.append(copy.deepcopy((state, task, claims)))
        previous = state.get("packet", {})
        return {"investigation_id": server_identity(claims), "check_id": "check-" + key,
                "check_ids": [*previous.get("check_ids", []), "check-" + key],
                "claim_specs": copy.deepcopy(claims), "dispute_round": len(self.calls) - 1,
                "records": [{"record_type": "Claim", **c, "decision_status": "insufficient"}
                            for c in claims], "gaps": ["Controlled source gap remains"]}


async def frozen_retry():
    runtime, ledger, model, _, value = await context(POLICY_VERSION)
    value["context_snapshot"]["memory_reliability_policy"] = "memory-reliability/5"
    task = value["tasks"][0]
    bindings = {b["criterion_id"]: b["requirement_id"]
                for b in value["requirement_bindings"]}
    references = [{"text": "Exact immutable claim 🧪 " + str(i),
                   "criterion_id": c["criterion_id"], "requirement_id": bindings[c["criterion_id"]]}
                  for i, c in enumerate(task["criteria"])]
    value["decision"] = {**continuation_wire(value), "action": "check_claims", "gaps": [],
                         "task_id": task["task_id"], "claims": references}
    value["decision_steps"] += 1
    value["action_sequence"] += 1
    runtime.evidence = Backend()
    value.update(await runtime.act(value))
    assert value["investigations"] and value["tasks"][0]["status"] == "blocked"
    raw = {**continuation_wire(value), "action": "check_claims", "gaps": [],
           "task_id": task["task_id"], "claims": [], "criterion_bindings": [],
           "investigation_id": value["packet"]["investigation_id"]}
    return runtime, ledger, model, value, raw, references


async def test_exact_reference_keeps_raw_wire_receipt_and_replays_without_model_or_scope_change():
    runtime, ledger, model, value, raw, references = await frozen_retry()
    before = copy.deepcopy(value)
    model.following = raw
    nav = runtime.planning_context(value)["current_work_summary"]["retry_investigations"]
    assert nav == [{"task_id": raw["task_id"], "investigation_id": raw["investigation_id"],
                    "criterion_ids": [r["criterion_id"] for r in
                                      runtime.retry_references(value, raw)]}]
    selected = await runtime.decide(value)
    assert selected["decision"]["claims"] == []
    key = "model:agent:decision-" + str(selected["decision_steps"])
    receipt = ledger.rows[key]["result"]
    assert json.loads(receipt["request_binding"]["planner_declaration"]) == raw
    assert receipt["request_binding"]["wire_response_sha256"] == hashlib.sha256(
        canonical(raw).encode()).hexdigest()
    assert {c["text"] for c in receipt["value"]["claims"]} == {r["text"] for r in references}
    calls = len(model.calls)
    replay = await runtime.decide(copy.deepcopy(before))
    assert replay["decision"] == selected["decision"] and len(model.calls) == calls
    value.update(selected)
    old_specs = copy.deepcopy(value["packet"]["claim_specs"])
    value.update(await runtime.act(value))
    assert runtime.evidence.calls[-1][2] == old_specs
    assert value["packet"]["dispute_round"] == 1
    assert value["tasks"][0]["status"] == "blocked"  # A reference does not establish support.
    assert len(runtime.evidence.calls) == 2
    # Checkpointed action replay neither rechecks nor creates a new charge.
    assert await runtime.act(value) == {}
    assert len(runtime.evidence.calls) == 2


@pytest.mark.parametrize("mutation", [
    lambda s, r: r.pop("task_id"),
    lambda s, r: r.update(task_id="foreign-task"),
    lambda s, r: r.update(investigation_id="missing"),
    lambda s, r: r.update(criterion_bindings=[{"criterion_id": "foreign", "claim_index": 0}]),
    lambda s, r: s.update(investigations={}),
    lambda s, r: s["tasks"][0].update(status="cancelled"),
    lambda s, r: s["tasks"][0]["criteria"][0]["expected_claim"].update(text="Changed frozen text"),
    lambda s, r: s["requirement_bindings"][0].update(requirement_id="foreign-requirement"),
    lambda s, r: s.update(run_id="different-run"),
])
async def test_missing_foreign_or_tampered_reference_is_rejected_before_any_check(mutation):
    runtime, _, _, value, raw, _ = await frozen_retry()
    mutation(value, raw)
    with pytest.raises((RequirementError, ValueError)):
        runtime.planning_decision(raw, value)
    assert len(runtime.evidence.calls) == 1


@pytest.mark.parametrize("field,value", [
    ("attempt_status", "failed"), ("unusable_check", {"non_retryable_check": True}),
    ("task_ids", ["task-other"]), ("task_ids", ["task-other", "task-main"]),
])
async def test_failed_unknown_or_shared_task_group_never_gains_reference_retry(field, value):
    runtime, _, _, state, raw, _ = await frozen_retry()
    entry = next(iter(state["investigations"].values()))
    entry[field] = value
    with pytest.raises(RequirementError):
        runtime.planning_decision(raw, state)


async def test_ambiguous_group_and_packet_scope_tampering_are_rejected():
    runtime, _, _, state, raw, _ = await frozen_retry()
    entry = next(iter(state["investigations"].values()))
    state["investigations"]["duplicate-key"] = copy.deepcopy(entry)
    with pytest.raises(RequirementError):
        runtime.planning_decision(raw, state)
    state["investigations"].pop("duplicate-key")
    entry["packet"]["claim_specs"][0]["text"] = "Changed packet"
    with pytest.raises(RequirementError):
        runtime.planning_decision(raw, state)


async def test_completed_group_is_not_an_active_retry_reference():
    runtime, _, _, state, raw, _ = await frozen_retry()
    for criterion in state["tasks"][0]["criteria"]:
        criterion.update(status="resolved", gaps=[])
    with pytest.raises(RequirementError):
        runtime.planning_decision(raw, state)


@pytest.mark.parametrize("policy", [None, "memory-reliability/1", "memory-reliability/2",
                                   "memory-reliability/3", "memory-reliability/4"])
async def test_old_policies_keep_empty_claim_rejection_and_nonempty_claims_are_never_rewritten(
    policy,
):
    runtime, _, _, value, raw, references = await frozen_retry()
    value["context_snapshot"]["memory_reliability_policy"] = policy
    with pytest.raises(ValueError):
        runtime.planning_decision(raw, value)
    changed = {**raw, "claims": [{**references[0], "text": "An explicit changed proposal"}]}
    parsed = runtime.planning_decision(changed, value)
    assert parsed.claims[0].text == "An explicit changed proposal"


async def test_changed_context_after_settlement_cannot_replay_expanded_claims():
    runtime, _, model, value, raw, _ = await frozen_retry()
    model.following = raw
    await runtime.decide(value)
    changed = copy.deepcopy(value)
    changed["tasks"][0]["criteria"][0]["expected_claim"]["text"] += " tampered"
    with pytest.raises((WorkflowExecutionError, ModelCallError, AssertionError)):
        await runtime.decide(changed)


async def test_combined_memory_shared_continuation_reference_fits_real_dto_and_input_limits():
    runtime, _, model, value, raw, _ = await frozen_retry()
    value["context_snapshot"].update(personal_context())
    value["context_snapshot"].update(learning_context())
    value["context_snapshot"].update(project_summary_policy={"enabled": True,
        "projection_encoding": "shared-context-values/1", "trigger_bytes": 1000,
        "budget_bytes": 24000}, recentConversation=["Earlier exact observation. " * 30] * 8)
    runtime.progress_memory = type("Memory", (), {"validate": AsyncMock()})()
    runtime.project_summaries = ProjectSummaryCoordinator(Store())
    model.following = raw
    value.update(await runtime.compress(value))
    update = await runtime.decide(value)
    request = model.calls[-1]
    assert len(request.instruction) <= 12000 and byte_size(request.payload) <= 24000
    assert request.payload["context_encoding"] == "shared-context-values/1"
    assert request.payload["current_work_summary"]["retry_investigations"]
    assert update["decision"]["claims"] == []
    assert "Current user instructions override saved notes" in request.instruction
