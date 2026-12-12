"""New auto-read authority uses the native MCP receipt and live grant, never a cache permit."""
import copy
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from deepresearch_workflow.agent_budget import SqlAgentLedger
from deepresearch_workflow.graph import WorkflowExecutionError
from deepresearch_workflow.ports import BudgetClaimConflictError

RUN = "fixture-run"
CLAIM = "new-current-lease"
GOAL = "native-goal"
PARENT = "tool-" + "a" * 32


def mcp():
    return {"success": True, "tool": "run_verification", "evidence": [{
        "evidenceId": "verification:verify-fixture", "uriOrChunkKey": "verification:verify-fixture",
        "excerpt": '{"operation":"read","content":"line 1: fixture"}',
        "title": "Current project read"}], "metadata": {"untouched": ["version", "range"]}}


class Connection:
    def __init__(self, row):
        self.row = row
        self.in_transaction = False
        self.queries = []

    @asynccontextmanager
    async def transaction(self):
        self.in_transaction = True
        try:
            yield
        finally:
            self.in_transaction = False

    async def execute(self, sql, args):
        assert self.in_transaction
        self.queries.append((sql, args))
        return SimpleNamespace(fetchone=AsyncMock(return_value=self.row))


def ledger(row):
    connection = Connection(row)

    class Pool:
        @asynccontextmanager
        async def connection(self):
            yield connection

    async def lock(conn, run_id, claim_token):
        assert conn is connection and conn.in_transaction
        assert not connection.queries

    repository = SimpleNamespace(pool=Pool(), _lock_active_budget_run=AsyncMock(side_effect=lock))
    result = SqlAgentLedger(repository)
    result.reserve = AsyncMock()
    result.settle = AsyncMock()
    return result, repository, connection


async def read(value, **changes):
    args = {"run_id": RUN, "claim_token": CLAIM, "task_id": GOAL, "parent_call_id": PARENT}
    return await value.verified_project_read_parent(**(args | changes))


async def test_current_lease_locked_transaction_returns_deep_copy_of_native_envelope():
    body = mcp()
    before = copy.deepcopy(body)
    value, repo, conn = ledger({"mcp_safe_result": body})
    result = await read(value)
    assert result == body and result is not body
    result["evidence"][0]["excerpt"] = "caller-local"
    result["metadata"]["untouched"].append("caller-local")
    assert body == before
    repo._lock_active_budget_run.assert_awaited_once_with(conn, RUN, CLAIM)
    assert len(conn.queries) == 1 and conn.queries[0][1] == (GOAL, PARENT, RUN)
    assert conn.in_transaction is False
    value.reserve.assert_not_awaited()
    value.settle.assert_not_awaited()


async def test_exact_parent_alias_and_live_goal_are_distinct_and_old_claim_is_not_compared():
    value, _, conn = ledger({"mcp_safe_result": mcp()})
    await read(value)
    sql, _ = conn.queries[0]
    assert "task.task_id=%s" in sql
    assert "receipt.call_id=%s" in sql and "receipt.task_id=receipt.call_id" in sql
    assert "receipt.task_id=task.task_id" not in sql
    assert "receipt.status" not in sql  # Native completion survives an uncompleted wrapper cache.
    assert "receipt.claim_token" not in sql and "operation.claim_token" not in sql
    assert "latest.attempt" in sql and "operation.attempt=" in sql
    assert "latest.run_id=run.run_id" in sql


async def test_live_grant_predicates_are_additional_to_existing_lease_lock():
    value, _, conn = ledger({"mcp_safe_result": mcp()})
    await read(value)
    sql, _ = conn.queries[0]
    sql = " ".join(sql.split())
    for predicate in (
        "grant_row.subject=run.user_id", "grant_row.revoked_at IS NULL",
        "grant_row.expires_at>clock_timestamp()",
        "run.requested_scopes @> ARRAY['run_verification','read_source']::text[]",
        "grant_row.scopes @> ARRAY['run_verification','read_source']::text[]",
        "task.status<>'cancelled'", "receipt.tool_name='run_verification'",
        "receipt.mcp_execution_status='COMPLETED'", "operation.status='SETTLED'",
        "operation.kind='TOOL'", "operation.purpose='TOOL'",
        "run.deadline_at>clock_timestamp()",
    ):
        assert predicate in sql


@pytest.mark.parametrize("body", [
    None, [], "{}", "invalid-json", 7, {},
    {"success": False, "tool": "run_verification", "evidence": [{}]},
    {"success": 1, "tool": "run_verification", "evidence": [{}]},
    {"success": True, "tool": "web_search", "evidence": [{}]},
    {"success": True, "tool": "run_verification"},
    {"success": True, "tool": "run_verification", "evidence": []},
    {"success": True, "tool": "run_verification", "evidence": ["untyped"]},
])
async def test_missing_or_malformed_native_json_denies_without_reserving(body):
    value, _, _ = ledger({"mcp_safe_result": body})
    with pytest.raises(WorkflowExecutionError) as failed:
        await read(value)
    assert failed.value.error_code == "PROJECT_READ_AUTHORIZATION_DENIED"
    value.reserve.assert_not_awaited()
    value.settle.assert_not_awaited()


async def test_absent_authorized_row_denies_even_if_run_lease_lock_is_successful():
    value, repo, conn = ledger(None)
    with pytest.raises(WorkflowExecutionError) as failed:
        await read(value)
    assert failed.value.error_code == "PROJECT_READ_AUTHORIZATION_DENIED"
    repo._lock_active_budget_run.assert_awaited_once_with(conn, RUN, CLAIM)
    value.reserve.assert_not_awaited()


async def test_stale_lease_maps_to_stable_new_error_without_query_or_tool_attempt():
    value, repo, conn = ledger({"mcp_safe_result": mcp()})
    repo._lock_active_budget_run.side_effect = BudgetClaimConflictError("stale")
    with pytest.raises(WorkflowExecutionError) as failed:
        await read(value, claim_token="old-lease")
    assert failed.value.error_code == "PROJECT_READ_AUTHORIZATION_DENIED"
    assert conn.queries == [] and conn.in_transaction is False
    value.reserve.assert_not_awaited()


@pytest.mark.parametrize("changes", [
    {"run_id": None}, {"run_id": "x" * 65}, {"claim_token": ""},
    {"task_id": True}, {"task_id": "x" * 65}, {"parent_call_id": []},
    {"parent_call_id": "x" * 161},
])
async def test_invalid_identity_inputs_are_stable_denials_with_no_sql(changes):
    value, repo, conn = ledger({"mcp_safe_result": mcp()})
    with pytest.raises(WorkflowExecutionError) as failed:
        await read(value, **changes)
    assert failed.value.error_code == "PROJECT_READ_AUTHORIZATION_DENIED"
    repo._lock_active_budget_run.assert_not_awaited()
    assert not conn.queries


async def test_read_is_checked_again_not_cached_after_a_previously_authorized_result():
    value, repo, conn = ledger({"mcp_safe_result": mcp()})
    assert (await read(value))["success"] is True
    conn.row = None
    repo._lock_active_budget_run.side_effect = None
    with pytest.raises(WorkflowExecutionError) as failed:
        await read(value)
    assert failed.value.error_code == "PROJECT_READ_AUTHORIZATION_DENIED"
    assert repo._lock_active_budget_run.await_count == 2
    assert len(conn.queries) == 2
    value.reserve.assert_not_awaited()
