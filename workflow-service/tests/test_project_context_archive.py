"""Frozen history references, revocation and replay; no provider or MCP execution."""
import copy
import hashlib
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from deepresearch_workflow import project_context_archive as archive
from deepresearch_workflow.agent_budget import canonical
from deepresearch_workflow.agent_decision_instruction import POLICY_VERSION
from deepresearch_workflow.agent_protocol import AgentDecision
from deepresearch_workflow.agent_runtime import AutonomousResearchGraph
from deepresearch_workflow.graph import WorkflowExecutionError
from deepresearch_workflow.project_working_memory import POLICY, project

from .test_decision_contract import context


def state():
    return {"run_id": "owned", "decision": {"action": "search"},
            "requested_scopes": ["run_verification"], "context_snapshot": {
                "personal_memory_enabled": True,
                "code_workspace_binding": {"memory_projection": POLICY,
                    "context_archive_policy": archive.POLICY},
                "conversation_context": {"reports": [{"run_id": "old-owned",
                    "question": "负责人是谁\uff1f", "answer": "沈宁😀" * 300,
                    "answer_sha256": "full-original-hash", "answer_truncated": True}]}}}


def test_quote_refs_keep_offsets_hashes_scope_counterevidence_and_never_edit_original():
    text = "原始证明😀" * 200
    digest = hashlib.sha256(text.encode()).hexdigest()
    value = {
        "record_type": "Claim",
        "text": "原始完整性错误返回500",
        "decision_status": "contested",
        "applicability": {"conditions": ["SQLState23505"]},
        "counterevidence_ids": ["other"],
        "evidence_links": [
            {
                "evidence_id": "e-owned",
                "quote": {"start": 8, "end": 8 + len(text), "text": text, "sha256": digest},
            }
        ],
    }
    original = copy.deepcopy(value)
    view = project(value)
    assert value == original and len(canonical(view)) < len(canonical(value))
    assert {k: v for k, v in view.items() if k != "evidence_links"} == {
        k: v for k, v in original.items() if k != "evidence_links"}
    quote = view["evidence_links"][0]["quote"]
    assert quote["start"] == 8 and quote["end"] == 8 + len(text)
    assert quote["text_sha256"] == digest and "text" not in quote
    value["evidence_links"][0]["quote"]["sha256"] = "bad"
    assert project(value) == value
    assert project(canonical(original)) == canonical(original)  # literal code/data untouched


def test_verified_response_reference_keeps_alignment_and_rejects_hash_mismatch():
    response = {"planning_alignment": {"status": "INCOMPLETE", "missing": ["goal2"]},
                "claims": [{"evidence_id": "owned", "quote": "literal"}]}
    value = {"protocol_version": "evidence-check/3", "response": response,
             "model_call_id": "check-owned", "request_sha256": "a" * 64,
             "response_sha256": hashlib.sha256(canonical(response).encode()).hexdigest()}
    original = copy.deepcopy(value)
    result = project(value)
    assert value == original and "response" not in result
    assert result["planning_alignment"] == response["planning_alignment"]
    value["response_sha256"] = "bad"
    assert "response" in project(value)


def test_preview_only_after_manifest_keeps_questions_corrections_and_global_preferences():
    frozen = state()
    payload = {
        "conversation_context": copy.deepcopy(frozen["context_snapshot"]["conversation_context"]),
        "prior_progress": {"correction": "改为10个月\uff0c仍是计划"},
        "personal_memory": {"footer": "ʕง•ᴥ•ʔง."},
        "projection_notes": {},
    }
    original = copy.deepcopy(payload)
    assert (
        archive.projection(payload, frozen)["conversation_context"]
        == original["conversation_context"]
    )
    frozen["original_requirements"] = {"manifest_sha256": "frozen"}
    view = archive.projection(payload, frozen)
    assert payload == original
    assert len(view["conversation_context"]["reports"][0]["answer"]) == 160
    assert view["conversation_context"]["reports"][0]["answer_sha256"] == "full-original-hash"
    assert view["prior_progress"] == payload["prior_progress"]
    assert view["personal_memory"] == payload["personal_memory"]
    frozen["context_snapshot"]["personal_memory_enabled"] = False
    assert archive.projection(payload, frozen) is payload


@pytest.mark.parametrize("raw", [
    '{"profile":"context-memory/1","source_id":"a","source_id":"b","start":0,"end":1}',
    '{"profile":"context-memory/1","profile":"context-memory/1"}',
])
def test_duplicate_query_keys_are_not_silently_accepted(raw):
    query = archive.query_for(SimpleNamespace(action="search", tool="run_verification", query=raw))
    assert query == {"profile": archive.PROFILE, "invalid": True}


async def test_gateway_replay_revalidates_revocation_and_never_executes_mcp_or_creates_evidence():
    runtime, _ledger, _, _, frozen = await context(POLICY_VERSION)
    frozen = {**frozen, **state(), "tasks": frozen["tasks"],
              "original_requirements": frozen["original_requirements"]}
    runtime.guard = AsyncMock()
    runtime.progress_memory = SimpleNamespace(validate=AsyncMock())
    runtime.tools = SimpleNamespace(
        execute=AsyncMock(side_effect=AssertionError("No MCP permitted"))
    )
    query = {
        "profile": archive.PROFILE,
        "source_id": "context-report:old-owned",
        "start": 0,
        "end": 300,
    }
    gateway = runtime.gateway(frozen)
    before = copy.deepcopy(frozen)
    first = await archive.read(runtime, frozen, "context-read1", query, gateway)
    second = await archive.read(runtime, frozen, "context-read1", query, gateway)
    assert first == second and first["trusted_as_evidence"] is False
    assert frozen == before and runtime.progress_memory.validate.await_count == 2
    assert runtime.tools.execute.await_count == 0
    runtime.progress_memory.validate.side_effect = WorkflowExecutionError(
        "revoked", error_code="RESEARCH_PROGRESS_REVOKED")
    with pytest.raises(WorkflowExecutionError, match="revoked"):
        await archive.read(runtime, frozen, "context-read1", query, gateway)
    runtime.tools.execute.assert_not_called()


@pytest.mark.parametrize("change", [
    {"source_id": "context-report:foreign"}, {"start": True}, {"start": -1},
    {"end": 1401}, {"end": 999999}, {"path": "/etc/passwd"}, {"end": 0},
])
async def test_closed_catalog_and_bounded_unicode_ranges(change):
    frozen = state()
    runtime = SimpleNamespace(guard=AsyncMock(), claim_token="owned",
                              progress_memory=SimpleNamespace(validate=AsyncMock()))
    gateway = SimpleNamespace(tool_call=AsyncMock(side_effect=AssertionError("No reservation")))
    query = {
        "profile": archive.PROFILE,
        "source_id": "context-report:old-owned",
        "start": 0,
        "end": 20,
        **change,
    }
    result = await archive.read(runtime, frozen, "key", query, gateway)
    assert result["errorCode"] in {"CONTEXT_ARCHIVE_QUERY_INVALID", "CONTEXT_ARCHIVE_RANGE_DENIED"}
    gateway.tool_call.assert_not_called()


def test_repeated_or_narrower_pages_are_not_progress_but_new_coverage_is():
    base = {"schema_version": archive.POLICY, "source_id": "owned", "text_sha256": "a" * 64,
            "start": 0, "end": 400}
    assert archive.coverage([base]) == archive.coverage([base, {**base, "start": 100, "end": 200}])
    assert archive.coverage([base]) != archive.coverage([base, {**base, "start": 400, "end": 600}])
    frozen = {**state(), "candidates": [], "evidence": [], "packet": {}}
    marker = AutonomousResearchGraph.progress_marker(frozen)
    assert (
        AutonomousResearchGraph.progress_marker({**frozen, "context_archive_reads": [base]})
        != marker
    )
    frozen["context_snapshot"] = {}
    assert AutonomousResearchGraph.progress_marker(
        frozen
    ) == AutonomousResearchGraph.progress_marker({**frozen, "context_archive_reads": [base]})


def test_code_preview_requires_owned_observed_page_and_exact_workspace():
    frozen = state()
    frozen["context_snapshot"]["code_workspace_binding"]["workspace_id"] = "owned-project"
    row = {"profile": "project-workspace/1", "workspace": "owned-project", "operation": "read",
           "artifact_id": "verify-owned", "path": "src/Actual.java", "content": "actual😀" * 400,
           "start": 1, "end": 20, "file_sha256": "a" * 64}
    frozen["candidates"] = [{"origin": {"tool": "run_verification"}, "content": json.dumps(row)}]
    nav = {
        "source_id": "verification:verify-owned",
        "content": row["content"],
        "start": 1,
        "end": 20,
    }
    original = copy.deepcopy(nav)
    view = archive.navigation_view(nav, frozen)
    assert nav == original and len(view["content"]) == 160 and view["content_preview_only"]
    assert view["start"] == 1 and view["end"] == 20
    assert view["context_archive_source_id"] in archive.catalog(frozen)
    assert archive.navigation_view({"source_id": None, "content": "literal"}, frozen) == {
        "source_id": None, "content": "literal"}
    frozen["context_snapshot"]["code_workspace_binding"]["workspace_id"] = "another-project"
    assert archive.navigation_view(nav, frozen) == nav


async def test_native_action_routes_context_read_to_gateway_without_mcp_evidence_or_test_claim():
    runtime, _ledger, _, _, frozen = await context(POLICY_VERSION)
    frozen["context_snapshot"] = state()["context_snapshot"]
    frozen["requested_scopes"] = ["run_verification", "check_claims", "read_source"]
    runtime.progress_memory = SimpleNamespace(validate=AsyncMock())
    runtime.tools = SimpleNamespace(execute=AsyncMock(side_effect=AssertionError("No MCP")))
    query = {
        "profile": archive.PROFILE,
        "source_id": "context-report:old-owned",
        "start": 0,
        "end": 300,
    }
    decision = AgentDecision(
        action="search",
        tool="run_verification",
        query=json.dumps(query),
        task_id=frozen["tasks"][0]["task_id"],
        reason="Read selected frozen history",
    )
    frozen["decision"] = runtime.internal_decision(
        decision, frozen["planner_contract"], state=frozen
    )
    frozen["action_sequence"] = 5
    before = copy.deepcopy(frozen)
    update = await runtime.act(frozen)
    assert update["context_archive_reads"][-1]["trusted_as_evidence"] is False
    assert update["observations"][-1]["action"] == "read_context"
    assert "candidates" not in update and "evidence" not in update
    assert frozen["evidence"] == before["evidence"] and frozen["packet"] == before["packet"]
    runtime.tools.execute.assert_not_called()
    event = runtime.events.emit.call_args_list[-1].args[0].safe_payload
    assert event["action"] == "read_context" and event["newEvidence"] is False
    assert event["newContext"] is True
    # Repeating the same frozen page on another action spends a tool reservation but
    # cannot clear the semantic no-progress guard or masquerade as new evidence.
    repeated = {**frozen, **update, "action_sequence": 6}
    second = await runtime.act(repeated)
    assert second["no_progress"] == 1
