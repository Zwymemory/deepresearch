"""Budgeted deterministic polling: one job, unique calls, no repeated provider decisions."""
import copy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from deepresearch_workflow.agent_decision_instruction import POLICY_VERSION
from deepresearch_workflow.domain import ToolEvidence, ToolExecutionResult
from deepresearch_workflow.project_test_wait import POLICY, next_poll

from .test_decision_contract import context


def waiting():
    value = {
        "profile": "project-workspace/1",
        "workspace": "owned-project",
        "operation": "start_test",
        "state": "RUNNING",
        "job_id": "job-" + "a" * 32,
        "artifact_id": "verify-00000000-0000-0000-0000-000000000001",
    }
    return {
        "context_snapshot": {
            "code_workspace_binding": {
                "workspace_id": "owned-project",
                "operation_contract": "project-operation/1",
                "test_polling_policy": POLICY,
                "query_encoding": "project-query-canonical/1",
            }
        },
        "requested_scopes": ["run_verification"],
        "candidates": [
            {"source_id": "verification:" + value["artifact_id"], "content": json.dumps(value)}
        ],
        "observations": [{"action": "search", "tool": "run_verification", "verification": value}],
    }


@pytest.mark.parametrize(
    "change",
    [
        "old",
        "foreign_workspace",
        "scope",
        "completed",
        "error",
        "read",
        "bad_job",
        "bad_artifact",
        "foreign_candidate",
        "altered_candidate",
        "last_action",
        "operation_contract",
    ],
)
def test_wait_never_creates_a_job_or_expands_tool_source_authority(change):
    state = waiting()
    value = state["observations"][0]["verification"]
    if change == "old":
        state["context_snapshot"]["code_workspace_binding"].pop("test_polling_policy")
    elif change == "foreign_workspace":
        state["context_snapshot"]["code_workspace_binding"]["workspace_id"] = "foreign"
    elif change == "scope":
        state["requested_scopes"] = []
    elif change == "completed":
        value["state"] = "COMPLETED"
    elif change == "error":
        state["observations"][0]["errorCode"] = "PROJECT_TEST_UNKNOWN"
    elif change == "read":
        value["operation"] = "read"
    elif change == "bad_job":
        value["job_id"] = "../escape"
    elif change == "bad_artifact":
        value["artifact_id"] = "not-issued"
    elif change == "foreign_candidate":
        state["candidates"] = []
    elif change == "altered_candidate":
        state["candidates"][0]["content"] = "{}"
    elif change == "last_action":
        state["observations"][0]["action"] = "read_source"
    else:
        state["context_snapshot"]["code_workspace_binding"]["operation_contract"] = "unknown"
    assert next_poll(state) is None


async def test_runtime_waits_on_same_actual_receipt_job_and_each_poll_is_budgeted_not_cache_loop():
    runtime, ledger, model, _, state = await context(POLICY_VERSION)
    state.update(waiting())
    state["grant_id"] = "grant"
    state["no_progress"] = 2
    before_models = len(model.calls)
    initial_step = state["decision_steps"]
    issued = []
    async def execute(request):
        query = json.loads(request.task.query)
        assert query["operation"] == "poll_test" and query["job_id"] == "job-" + "a" * 32
        assert query["workspace"] == "owned-project"
        issued.append(request.call_id)
        value = {
            "profile": "project-workspace/1",
            "workspace": "owned-project",
            "operation": "poll_test",
            "state": "COMPLETED" if len(issued) == 3 else "RUNNING",
            "job_id": query["job_id"],
            "artifact_id": f"verify-00000000-0000-0000-0000-{len(issued) + 1:012d}",
        }
        return ToolExecutionResult(call_id=request.call_id, evidence=[ToolEvidence(
            source_id="verification:" + value["artifact_id"], content=json.dumps(value))])
    runtime.tools = SimpleNamespace(execute=AsyncMock(side_effect=execute))
    before_evidence = copy.deepcopy(state["evidence"])
    reservations = len(ledger.rows)
    for _ in range(3):
        selected = await runtime.decide(state)
        assert selected["decision"]["action"] == "search"
        state.update(selected)
        update = await runtime.act(state)
        state.update(update)
        assert await runtime.act(state) == {}  # checkpointed action cannot run twice
    assert len(model.calls) == before_models
    assert len(set(issued)) == len(issued) == 3
    assert len(ledger.rows) == reservations + 3
    assert state["decision_steps"] == initial_step + 3
    assert next_poll(state) is None
    assert (
        state["evidence"] == before_evidence
    )  # A completed test lead is not fabricated B evidence.
    assert runtime.tools.execute.await_count == 3
    events = [entry.args[0].safe_payload for entry in runtime.events.emit.call_args_list]
    assert sum(row.get("mechanicalTestWait", False) for row in events) == 3


async def test_wait_does_not_bypass_total_decision_bound_or_legacy_behavior():
    runtime, _, model, _, state = await context(POLICY_VERSION)
    state.update(waiting())
    state["decision_steps"] = runtime.budget.max_decision_steps
    before = len(model.calls)
    update = await runtime.decide(state)
    assert update["decision"]["reason"] == "DECISION_LIMIT" and len(model.calls) == before
