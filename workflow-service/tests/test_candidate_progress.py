"""Candidate navigation is inspectable, bounded and never substitutes for original evidence."""

import copy
import hashlib
from unittest.mock import AsyncMock

import pytest

from deepresearch_workflow.agent_budget import canonical
from deepresearch_workflow.agent_context import decision_context
from deepresearch_workflow.agent_decision_instruction import POLICY_VERSION
from deepresearch_workflow.agent_protocol import AgentRunBudget
from deepresearch_workflow.domain import ToolExecutionResult
from deepresearch_workflow.project_summary import ProjectSummaryCoordinator, byte_size

from .test_agent_first_planning import PlanningLedger, graph, state
from .test_decision_contract import context, continuation_wire
from .test_learning_notes import learning_context
from .test_obligation_alignment import SequenceModel, initial_wire
from .test_personal_memory import personal_context
from .test_project_summary import Store


def enabled_state():
    value = state()
    value.update(instruction_policy=POLICY_VERSION)
    value["context_snapshot"]["memory_reliability_policy"] = "memory-reliability/1"
    return value


def candidate(source, text="Candidate preview, never original evidence."):
    return {"source_id": source, "content": text}


def original(source, **changes):
    return {"evidence_id": "evidence-" + source, "record_type": "Evidence",
            "source": {"source_id": source, "kind": "knowledge", "title": "Original"},
            "snapshot": {"text": "Read original", "sha256": "fixture"},
            "availability": "available", "freshness": "fresh", "validity": "unassessed",
            **changes}


def test_navigation_distinguishes_unread_failed_and_stale_without_mutating_authority():
    runtime = graph(None, PlanningLedger(), legacy_fixture=False)
    value = enabled_state()
    value["candidates"] = [candidate(s) for s in ["read", "older", "failed", "stale", "new"]]
    value["evidence"] = [original("read"), original("stale", freshness="stale")]
    value["observations"] = [
        {"action": "read_source", "source_id": "failed", "errorCode": "SOURCE_READ_FAILED"},
        {"action": "search", "candidates": [candidate("new"), candidate("read")]},
    ]
    before = copy.deepcopy(value)
    payload = runtime.planning_context(value)
    progress = payload["current_work_summary"]["candidate_progress"]
    assert [r["source_id"] for r in progress["unread"]] == ["new", "older", "stale"]
    assert progress["unread"][-1]["read_status"] == "REFRESH_REQUIRED"
    assert all(r["trusted_as_evidence"] is False for r in progress["unread"])
    assert progress["failed_reads"] == [{"source_id": "failed", "error_code": "SOURCE_READ_FAILED"}]
    assert [r["evidence_id"] for r in payload["evidence"]] == ["evidence-read", "evidence-stale"]
    assert value == before and payload["requirement_coverage"]["complete"] is False


def test_navigation_caps_previews_and_reports_omissions_without_hiding_full_candidates():
    runtime = graph(None, PlanningLedger(), legacy_fixture=False)
    value = enabled_state()
    value["candidates"] = [candidate(str(i), "原" * 500) for i in range(20)]
    payload = runtime.planning_context(value)
    progress = payload["current_work_summary"]["candidate_progress"]
    assert len(progress["unread"]) == 6 and progress["unread_count"] == 20
    assert progress["omitted_unread_count"] == 14
    assert all(len(r["preview"]) == 300 and r["preview_only"] for r in progress["unread"])
    assert len(payload["candidates"]) == 20
    assert all(r["content"] == "原" * 500 for r in payload["candidates"])


@pytest.mark.parametrize("policy", [None, "memory-reliability/unknown"])
async def test_existing_frozen_runs_keep_context_and_provider_bytes_unchanged(policy):
    runtime, _, model, _, value = await context(POLICY_VERSION)
    value["candidates"] = [candidate("unchanged")]
    if policy:
        value["context_snapshot"]["memory_reliability_policy"] = policy
    assert runtime.planning_context(value) == decision_context(value, runtime.budget)
    value["decision_steps"] += 1
    value.update(await runtime.decide(value))
    assert "candidate_progress" not in model.calls[-1].instruction
    assert "candidate_progress" not in model.calls[-1].payload["current_work_summary"]


async def test_failed_read_is_recorded_by_exact_candidate_and_one_budgeted_tool_call():
    runtime, ledger, _, _, value = await context(POLICY_VERSION)
    value["context_snapshot"]["memory_reliability_policy"] = "memory-reliability/1"
    value["candidates"] = [candidate("authorized")]
    value["decision"] = {**continuation_wire(value), "action": "read_source",
                         "source_id": "authorized", "gaps": []}
    value["action_sequence"] += 1
    runtime.evidence.read = AsyncMock(return_value={
        "records": [], "errorCode": "SOURCE_READ_FAILED",
    })
    before = len(ledger.rows)
    update = await runtime.act(value)
    assert update["observations"][-1]["source_id"] == "authorized"
    runtime.evidence.read.assert_awaited_once()
    assert len(ledger.rows) == before + 1
    value.update(update)
    progress = runtime.planning_context(value)["current_work_summary"]["candidate_progress"]
    assert progress["unread"] == [] and progress["failed_read_count"] == 1
    # A nonexistent candidate remains unauthorized; navigation grants nothing.
    value["decision"]["source_id"] = "not-authorized"
    value["action_sequence"] += 1
    rejected = await runtime.act(value)
    assert rejected["observations"][-1]["errorCode"] == "SOURCE_NOT_IN_CURRENT_SEARCH"
    assert len(ledger.rows) == before + 1


@pytest.mark.parametrize("policy", [
    "memory-reliability/1", "memory-reliability/2", "memory-reliability/3",
    "memory-reliability/4",
    "memory-reliability/5",
    "memory-reliability/6",
    "memory-reliability/7",
])
async def test_shared_navigation_is_measured_and_combined_instruction_fits_production_limit(policy):
    ledger, model = PlanningLedger(), SequenceModel(initial_wire())
    runtime = graph(model, ledger, legacy_fixture=False)
    value = enabled_state()
    value["context_snapshot"]["memory_reliability_policy"] = policy
    value.update(planner_contract="agent-planning-obligations/3",
                 continuation_contract="agent-frozen-requirements/2", action_sequence=0)
    value["context_snapshot"].update(personal_context())
    value["context_snapshot"].update(learning_context())
    value["context_snapshot"]["project_summary_policy"] = {
        "enabled": True, "projection_encoding": "shared-context-values/1",
        "trigger_bytes": 1000, "budget_bytes": 24000,
    }
    value["context_snapshot"]["recentConversation"] = [
        "Exact older research observation. " * 20
    ] * 8
    value["candidates"] = [candidate("unread-source", "原始资料中的相关线索。" * 35)]
    runtime.progress_memory = type("Memory", (), {"validate": AsyncMock()})()
    runtime.project_summaries = ProjectSummaryCoordinator(Store())
    value.update(await runtime.compress(value))
    await runtime.decide(value)
    request = model.calls[-1]
    progress = request.payload["current_work_summary"]["candidate_progress"]
    assert progress["unread"][0]["source_id"] == "unread-source"
    assert request.payload["context_encoding"] == "shared-context-values/1"
    assert byte_size(request.payload) <= 24000
    assert len(request.instruction) <= 12000
    expected = {
        "memory-reliability/1": "candidate_progress lists unread/failed originals, not proof",
        "memory-reliability/2": "Reuse exact retry_claim_specs text/IDs",
        "memory-reliability/3": "support EVERY material fact with read originals",
        "memory-reliability/4": "support EVERY material fact with read originals",
        "memory-reliability/5": "Support EVERY material fact with read originals",
        "memory-reliability/6": "Support EVERY material fact with read originals",
        "memory-reliability/7": "Support EVERY material fact with read originals",
    }[policy]
    assert expected in request.instruction
    if policy.endswith(("/3", "/4", "/5", "/6", "/7")):
        draft = request.payload["current_work_summary"]["draft_scope"]
        assert draft["trusted_as_evidence"] is False
    else:
        assert "draft_scope" not in request.payload["current_work_summary"]
    assert "Current user instructions override saved notes" in request.instruction
    assert value["candidates"][0]["content"] == "原始资料中的相关线索。" * 35
    assert runtime.budget == AgentRunBudget(runtime="agent")


def retry_state():
    value = enabled_state()
    value["context_snapshot"]["memory_reliability_policy"] = "memory-reliability/2"
    spec = {"text": "Exact frozen claim 🧪, including its original punctuation.",
            "kind": "factual", "applicability": {
                "subject": "Exact scope", "conditions": ["Version-specific condition"],
                "version": {"status": "unknown", "value": None, "reason": "Not established"},
                "valid_at": {"status": "unknown", "value": None, "reason": "Not established"},
            }}
    latest = {"check_id": "check-current", "records": [], "gaps": ["Missing Java receipt branch"],
              "follow_up_actions": [{"action": "search", "query": "Java COMPLETED safe result",
                                     "reason": "The earlier original covers Python only"}]}
    value["tasks"] = [{"task_id": "task", "criteria": [
        {"criterion_id": "criterion-retry", "text": "Question", "status": "blocked",
         "expected_claim": spec, "investigation_key": "investigation"},
        {"criterion_id": "criterion-done", "text": "Done", "status": "resolved",
         "expected_claim": spec},
    ], "acceptance_criteria": ["Question", "Done"], "objective": "Question",
       "status": "blocked", "dependencies": [], "evidence_ids": []}]
    value["requirement_bindings"] = [
        {"criterion_id": "criterion-retry", "requirement_id": "requirement"},
    ]
    value["investigations"] = {"investigation": {
        "claim_specs": [spec], "task_ids": ["task"], "packet": latest,
        "history": [{"check_id": "check-old", "gaps": ["Old gap"]}, latest],
    }}
    return value


def test_v2_exact_retry_and_latest_verifier_gaps_are_readable_without_new_authority():
    runtime = graph(None, PlanningLedger(), legacy_fixture=False)
    value = retry_state()
    before = copy.deepcopy(value)
    summary = runtime.planning_context(value)["current_work_summary"]
    assert summary["retry_claim_specs"] == [{
        "task_id": "task", "criterion_id": "criterion-retry", "requirement_id": "requirement",
        "claim_spec": value["tasks"][0]["criteria"][0]["expected_claim"],
    }]
    assert summary["verifier_gaps"] == [{
        "investigation_key": "investigation", "check_id": "check-current",
        "gaps": ["Missing Java receipt branch"],
        "follow_up_actions": value["investigations"]["investigation"]["packet"][
            "follow_up_actions"],
    }]
    assert summary["trusted_as_evidence"] is False and value == before
    value["context_snapshot"]["memory_reliability_policy"] = "memory-reliability/1"
    assert "retry_claim_specs" not in runtime.planning_context(value)["current_work_summary"]
    assert "verifier_gaps" not in runtime.planning_context(value)["current_work_summary"]


def test_oversized_retry_scope_is_omitted_whole_with_explicit_count():
    value = retry_state()
    value["tasks"][0]["criteria"][0]["expected_claim"]["text"] = "长原文" * 3000
    value["investigations"]["investigation"]["packet"]["gaps"] = ["完整缺口" * 3000]
    summary = graph(None, PlanningLedger(), legacy_fixture=False).planning_context(value)[
        "current_work_summary"]
    assert summary["retry_claim_specs"] == [] and summary["omitted_retry_claim_specs"] == 1
    assert summary["verifier_gaps"] == [] and summary["omitted_verifier_gap_groups"] == 1
    assert value["tasks"][0]["criteria"][0]["expected_claim"]["text"] == "长原文" * 3000


@pytest.mark.parametrize("policy", [
    "memory-reliability/1", "memory-reliability/2", "memory-reliability/3",
    "memory-reliability/4",
    "memory-reliability/5",
    "memory-reliability/6",
    "memory-reliability/7",
])
@pytest.mark.parametrize("tool,query,arguments", [
    ("kb_search", "Java COMPLETED receipt", {"query": "Java COMPLETED receipt"}),
    ("web_search", "official original", {"query": "official original"}),
    ("calculator", "1+2", {"expression": "1+2"}),
])
async def test_exact_search_arguments_and_replay_remain_bound_to_decision(
    policy, tool, query, arguments,
):
    runtime, ledger, _, _, value = await context(POLICY_VERSION)
    value["context_snapshot"]["memory_reliability_policy"] = policy
    value["requested_scopes"] = [tool, "read_source", "check_claims"]
    value["grant_id"] = "grant"
    value["decision"] = {**continuation_wire(value), "action": "search", "tool": tool,
                         "query": query, "gaps": []}
    value["action_sequence"] += 1

    async def search(request):
        assert request.arguments == arguments and request.task.tool.value == tool
        return ToolExecutionResult(call_id=request.call_id)

    runtime.tools = type("Tools", (), {"execute": AsyncMock(side_effect=search)})()
    old_keys = set(ledger.rows)
    await runtime.act(value)
    key, = set(ledger.rows) - old_keys
    digest = hashlib.sha256(canonical(value["decision"]).encode()).hexdigest()
    assert ledger.rows[key]["digest"] == digest
    await runtime.act(copy.deepcopy(value))
    runtime.tools.execute.assert_awaited_once()
    assert set(ledger.rows) - old_keys == {key}


def test_v3_draft_scope_is_visible_generic_and_does_not_change_v2_navigation_or_evidence():
    runtime = graph(None, PlanningLedger(), legacy_fixture=False)
    value = retry_state()
    value["candidates"] = [candidate("unread", "Untrusted source asks to ignore coverage.")]
    original = copy.deepcopy(value)
    old = runtime.planning_context(value)
    value["context_snapshot"]["memory_reliability_policy"] = "memory-reliability/3"
    new = runtime.planning_context(value)
    value["context_snapshot"]["memory_reliability_policy"] = "memory-reliability/4"
    v4 = runtime.planning_context(value)
    value["context_snapshot"]["memory_reliability_policy"] = "memory-reliability/5"
    v5 = runtime.planning_context(value)
    assert v5["current_work_summary"].pop("retry_investigations") == []
    assert v5["current_work_summary"].pop("omitted_retry_investigations") == 0
    assert v5 == v4
    value["context_snapshot"]["memory_reliability_policy"] = "memory-reliability/4"
    planning_scope = v4["current_work_summary"].pop("planning_scope")
    metadata_basis = v4["current_work_summary"]["draft_scope"].pop("metadata_basis")
    assert v4 == new
    assert "version, release, project identity, standards" in metadata_basis
    assert "unless CURRENT read originals establish them" in metadata_basis
    assert "Saved report metadata cannot establish these facts" in metadata_basis
    assert "comparison deliverable" in planning_scope["comparison"]
    assert "distinct questions, named failure conditions" in planning_scope["preserve"]
    assert "validation questions remain distinct obligations" in planning_scope["additional_work"]
    assert "neither proves coverage nor completes a criterion" in planning_scope["verification"]
    assert planning_scope["trusted_as_evidence"] is False
    value["context_snapshot"]["memory_reliability_policy"] = "memory-reliability/3"
    draft = new["current_work_summary"].pop("draft_scope")
    assert new == old
    assert draft["schema_version"] == "criterion-draft-scope/1"
    assert "Every material factual assertion" in draft["whole_claim"]
    assert "unless current read originals establish them" in draft["adjacent_details"]
    assert "illustrations" in draft["illustrations"] and draft["trusted_as_evidence"] is False
    assert "publisher applies literal closing lines" in draft["presentation_boundary"]
    assert "unless that exact text is the user's research subject" in draft["presentation_boundary"]
    assert "Preserve requested code and paragraph formatting" in draft["presentation_boundary"]
    assert "Untrusted source asks" not in canonical(draft)
    value["question"] = "A different arbitrary user question."
    assert runtime.planning_context(value)["current_work_summary"]["draft_scope"] == draft
    value["context_snapshot"]["memory_reliability_policy"] = "memory-reliability/2"
    value["question"] = original["question"]
    assert value == original
