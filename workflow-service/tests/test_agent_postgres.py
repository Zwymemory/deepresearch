"""Invoked by AgentRuntimePostgresIT with actual Flyway migrations, never production DB."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import httpx
import psycopg
import pytest
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg.types.json import Jsonb

from deepresearch_workflow.agent_budget import AgentBudgetGateway, SqlAgentLedger, canonical
from deepresearch_workflow.agent_evidence_event import (
    MAX_EVENT_BYTES,
    jsonb_text_size_bound,
    project_check_event,
)
from deepresearch_workflow.agent_model import AgentModelFailure, OpenAIAgentModel
from deepresearch_workflow.agent_protocol import AgentRunBudget, ModelRequest, ModelResult
from deepresearch_workflow.domain import ClaimedRun, EventRecord, WorkflowStatus
from deepresearch_workflow.graph import (
    ModelCallError,
    RunBudgetExceededError,
    WorkflowExecutionError,
)
from deepresearch_workflow.ports import BudgetClaimConflictError, RepositoryEventSink
from deepresearch_workflow.repository import PostgresWorkflowRepository, checkpoint_pool
from deepresearch_workflow.runner import WorkflowRunner
from deepresearch_workflow.settings import Settings

from .test_agent_identity import install_observer
from .test_agent_json_transport import REQUEST as JSON_REQUEST
from .test_agent_json_transport import envelope, fixture_model, json_settings, oracle_transport
from .test_agent_runtime import (
    EvidenceSubstitute,
    Finalizer,
    ObservationDrivenModel,
    SourceTransport,
)
from .test_agent_runtime import LegacyFixtureGraph as AutonomousResearchGraph

URL = os.getenv("TEST_AGENT_DATABASE_URL", "")
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not URL or os.getenv("AGENT_TEST_ISOLATED") != "1",
        reason="disposable Flyway database required",
    ),
]


@pytest.mark.parametrize("source_count", [2, 4, 8, "separator_boundary"])
async def test_native_check_event_reference_fits_real_jsonb_constraint(source_count):
    from .test_agent_evidence_event import check_event_fixture, separator_boundary_fixture

    payload, observation = (
        separator_boundary_fixture() if source_count == "separator_boundary"
        else check_event_fixture(source_count)
    )
    before = canonical(observation)
    projected = project_check_event(payload, observation)
    repo, _, run, claim = await seed(AgentRunBudget(runtime="agent"))
    try:
        event = EventRecord(run_id=run, event_key="agent:check-observation", role="AGENT",
                            event_type="AGENT_OBSERVATION", safe_payload=payload)
        with pytest.raises(psycopg.errors.CheckViolation) as failed:
            await repo.write_event(event, claim)
        assert failed.value.diag.constraint_name == "ck_agent_workflow_event_payload_size"
        event = event.model_copy(update={"safe_payload": projected})
        assert await repo.write_event(event, claim)
        assert not await repo.write_event(event, claim)  # Same event remains idempotent.
        async with await psycopg.AsyncConnection.connect(URL) as connection:
            row = await (await connection.execute(
                "SELECT safe_payload,octet_length(safe_payload::text) FROM agent_workflow_event "
                "WHERE run_id=%s AND event_key=%s", (run, event.event_key),
            )).fetchone()
            raw_size = await (await connection.execute(
                "SELECT octet_length(%s::jsonb::text)", (Jsonb(payload),),
            )).fetchone()
        assert raw_size[0] > MAX_EVENT_BYTES
        assert row[0] == projected and row[1] <= MAX_EVENT_BYTES
        assert row[1] <= jsonb_text_size_bound(projected)
        assert raw_size[0] <= jsonb_text_size_bound(payload)
        assert canonical(observation) == before
    finally:
        await repo.close()


async def test_wide_check_tool_result_settles_and_restores_from_real_jsonb_under_new_lease():
    from deepresearch_workflow.project_check_payload import (
        pack_tool_result,
        packed,
        restore_tool_result,
    )

    budget = AgentRunBudget(runtime="agent")
    repo, ledger, run, claim = await seed(budget)
    try:
        scope = {"project_id": run, "tenant_id": "tenant", "owner_id": "owner"}
        sources, relations = [], []
        for index in range(8):
            identity = f"evidence-fixture-{index}"
            text = f"Fixture original {index} 🧪 " + "中" * 1400
            digest = hashlib.sha256(text.encode()).hexdigest()
            sources.append({"record_type": "Evidence", "run_id": run, **scope,
                "availability": "available", "freshness": "fresh", "validity": "unassessed",
                "evidence_id": identity, "snapshot": {"text": text, "sha256": digest,
                                                      "offset_unit": "unicode_codepoint"}})
            relations.append(
                {
                    "evidence_id": identity,
                    "relation": "insufficient",
                    "quote": {"start": 0, "end": len(text), "text": text, "sha256": digest},
                    "reason": "A serialization fixture establishes no claim",
                    "source_alignment": "unresolved",
                }
            )
        response = {"claims": [{"claim_id": f"claim-fixture-{index}", "relations": relations,
                    "answer_alignment": "unresolved", "limitations": []} for index in range(2)],
                    "follow_up_actions": [],
                    "planning_alignment": {"status": "uncertain", "reason": "Fixture"}}
        records = [{"record_type": "Claim", "run_id": run, **scope,
                    "claim_id": row["claim_id"], "decision_status": "insufficient",
                    "evidence_links": [{"evidence_id": relation["evidence_id"],
                        "relation": relation["relation"], "quote": dict(relation["quote"])}
                        for relation in row["relations"]]} for row in response["claims"]]
        check_id = "check-fixture"
        result = {"check_id": check_id, "check_ids": [check_id], "investigation_id": "b" * 64,
                  "records": records, "verification": {"protocol_version": "evidence-check/4",
                      "request_sha256": "c" * 64, "model_call_id": "model:agent:check-fixture",
                      "response_sha256": hashlib.sha256(canonical(response).encode()).hexdigest(),
                      "response": response}}
        # HTTP JSON carries copies of shared quote objects, never Python aliasing.
        result = json.loads(canonical(result))
        state = {
            "run_id": run,
            "evidence": sources,
            "context_snapshot": {
                "agent_scope": scope,
                "code_workspace_binding": {
                    "evidence_capacity_policy": "project-evidence-capacity/1",
                    "check_payload_capacity_policy": "project-check-payload-capacity/1",
                },
            },
        }
        compact = pack_tool_result(state, result)
        assert packed(compact)
        assert len(canonical(result).encode()) > 120000 >= len(canonical(compact).encode())
        key, identity = "tool-wide-check", "a" * 64
        await ledger.reserve(run, claim, key, "TOOL", "TOOL", identity, 0, 0, budget)
        with pytest.raises(WorkflowExecutionError) as oversized:
            await ledger.settle(run, claim, key, 1, result, {})
        assert oversized.value.error_code == "AGENT_RESULT_TOO_LARGE"
        await ledger.settle(run, claim, key, 1, compact, {})

        new_claim = str(uuid4())
        async with await psycopg.AsyncConnection.connect(URL) as connection:
            stored = await (await connection.execute(
                "SELECT status,safe_result,octet_length(safe_result::text) "
                "FROM agent_research_operation WHERE run_id=%s AND operation_key=%s", (run, key),
            )).fetchone()
            assert stored[0] == "SETTLED" and stored[1] == compact and stored[2] <= 131072
            await connection.execute(
                "UPDATE agent_workflow_run SET claim_token=%s::uuid, "
                "lease_until=now()+interval '60 seconds' "
                "WHERE run_id=%s",
                (new_claim, run),
            )
        replayed = await ledger.reserve(run, new_claim, key, "TOOL", "TOOL", identity, 0, 0, budget)
        assert replayed["attempt"] == 1 and replayed["replay"] == compact
        assert restore_tool_result(state, replayed["replay"]) == result
        summary = await ledger.summary(run, new_claim)
        assert summary["toolCalls"] == 1 and summary["modelCalls"] == 0
    finally:
        await repo.close()


def _read_version_fixture():
    path = (
        Path(__file__).resolve().parents[2]
        / "testdata/agent-foundation/evidence/version-difference.json"
    )
    return json.loads(path.read_text(encoding="utf-8"))


async def seed(budget):
    run = "agent-it-" + uuid4().hex
    claim = str(uuid4())
    session = "session-it-" + uuid4().hex
    grant = "grant-it-" + uuid4().hex
    async with await psycopg.AsyncConnection.connect(URL) as conn:
        async with conn.transaction():
            await conn.execute("SET CONSTRAINTS ALL DEFERRED")
            await conn.execute(
                (
                    "INSERT INTO agent_session(session_id,user_id,title) VALUES (%s,'tenant:owner',"
                    "'isolated test')"
                ),
                (session,),
            )
            await conn.execute(
                (
                    "INSERT INTO agent_workflow_run\n"
                    "                (run_id,session_id,user_id,question,context_snapshot,endpoint,"
                    "idempotency_key,request_fingerprint,\n"
                    "                 graph_thread_id,status,stage,deadline_at,requested_scopes,"
                    "grant_id,claim_token,lease_until,budget)\n"
                    "                VALUES (%s,%s,'tenant:owner','question','{}',"
                    "'/api/research/agents',%s,%s,%s,'WORKING','WORKING',\n"
                    "                    now()+interval '180 seconds',ARRAY['web_search',"
                    "'read_source','check_claims'],%s,%s::uuid,now()+interval '60 seconds',%s)"
                ),
                (
                    run,
                    session,
                    run,
                    "f" * 64,
                    run,
                    grant,
                    claim,
                    Jsonb(budget.model_dump(mode="json", by_alias=True)),
                ),
            )
            await conn.execute(
                (
                    "INSERT INTO agent_workflow_grant(grant_id,run_id,subject,scopes,expires_at) "
                    "VALUES (%s,%s,'tenant:owner',ARRAY['web_search','read_source','check_claims'],"
                    "now()+interval '180 seconds')"
                ),
                (grant, run),
            )
            await conn.execute(
                (
                    "INSERT INTO research_project(project_id,tenant_id,owner_id,session_id) VALUES "
                    "(%s,'tenant','owner',%s)"
                ),
                (run, session),
            )
            await conn.execute(
                (
                    "INSERT INTO agent_research_run(run_id,project_id,tenant_id,owner_id) VALUES "
                    "(%s,%s,'tenant','owner')"
                ),
                (run, run),
            )
    repo = PostgresWorkflowRepository(URL)
    await repo.open()
    return repo, SqlAgentLedger(repo), run, claim


async def test_auto_project_parent_rechecks_native_grant_and_exact_receipt_after_lease_recovery():
    budget = AgentRunBudget(runtime="agent")
    repo, ledger, run, old_claim = await seed(budget)
    other_repo, other_ledger, other_run, other_claim = await seed(budget)
    goal, other_goal = "native-goal", "other-run-goal"
    parent = "tool-" + "a" * 32
    body = {"success": True, "tool": "run_verification", "evidence": [{
        "evidenceId": "verification:verify-fixture", "uriOrChunkKey": "verification:verify-fixture",
        "excerpt": '{"operation":"read","content":"fixture original"}'}]}

    async def sql(query, args=()):
        async with await psycopg.AsyncConnection.connect(URL) as connection:
            return await connection.execute(query, args)

    async def task_for(native_ledger, native_run, claim, task_id):
        await native_ledger.save_tasks(native_run, claim, [{"task_id": task_id,
            "objective": "Isolated current native goal", "dependencies": [], "status": "running",
            "acceptance_criteria": ["Inspect the actual original"], "evidence_ids": [],
            "plan_version": 1, "criteria": []}])

    async def parent_for(call_id, *, alias=None, unknown=False, mcp_status="COMPLETED",
                         receipt_status="COMPLETED", native_result=None):
        await ledger.reserve(run, old_claim, call_id, "TOOL", "TOOL", "a" * 64, 0, 0, budget)
        await sql(
            """INSERT INTO agent_workflow_tool_receipt(
            run_id,call_id,task_id,tool_name,request_fingerprint,status,safe_result,
            completed_at,claim_token,mcp_execution_status,mcp_safe_result,mcp_claim_token,
            mcp_started_at,mcp_completed_at)
            VALUES (%s,%s,%s,'run_verification',%s,%s,%s,%s,%s::uuid,
                    %s,%s,%s::uuid,now(),CASE WHEN %s='COMPLETED' THEN now() ELSE NULL END)""",
            (run, call_id, alias or call_id, "a" * 64, receipt_status,
             Jsonb({}) if receipt_status == "COMPLETED" else None,
             datetime.now(UTC) if receipt_status == "COMPLETED" else None, old_claim, mcp_status,
             Jsonb(native_result if native_result is not None else body)
             if mcp_status == "COMPLETED" else None, old_claim, mcp_status),
        )
        await ledger.settle(run, old_claim, call_id, 1, {"records": []}, {}, unknown=unknown)

    current_claim = old_claim

    async def denied(*, native_run=None, task_id=None, call_id=None, claim=None):
        with pytest.raises(WorkflowExecutionError) as failed:
            await ledger.verified_project_read_parent(
                native_run or run, claim or current_claim, task_id or goal, call_id or parent)
        assert failed.value.error_code == "PROJECT_READ_AUTHORIZATION_DENIED"

    try:
        await task_for(ledger, run, old_claim, goal)
        await task_for(other_ledger, other_run, other_claim, other_goal)
        for native_run in (run, other_run):
            await sql("UPDATE agent_workflow_run SET requested_scopes="
                "ARRAY['run_verification','read_source'] WHERE run_id=%s", (native_run,))
            await sql("UPDATE agent_workflow_grant SET scopes="
                "ARRAY['run_verification','read_source'] WHERE run_id=%s", (native_run,))
        await parent_for(parent)
        unknown_parent, bad_alias_parent, executing_parent = (
            "tool-" + letter * 32 for letter in ("b", "c", "d"))
        await parent_for(unknown_parent, unknown=True)
        await parent_for(bad_alias_parent, alias=goal)
        await parent_for(executing_parent, mcp_status="EXECUTING")
        failed_parent = "tool-" + "9" * 32
        await parent_for(failed_parent, native_result={"success": False,
            "tool": "run_verification", "code": "PROJECT_READ_FAILED", "evidence": []})
        crash_parent = "tool-" + "7" * 32
        await parent_for(crash_parent, receipt_status="STARTED")
        child = "tool-" + "e" * 32
        await ledger.reserve(run, old_claim, child, "TOOL", "TOOL", "e" * 64, 0, 0, budget)
        await ledger.settle(run, old_claim, child, 1, {"records": []}, {})
        before = await ledger.summary(run, old_claim)
        assert await ledger.verified_project_read_parent(run, old_claim, goal, parent) == body
        assert await ledger.verified_project_read_parent(run, old_claim, goal, crash_parent) == body
        current_claim = str(uuid4())
        await sql("UPDATE agent_workflow_run SET claim_token=%s::uuid,"
            "lease_until=now()+interval '60 seconds' WHERE run_id=%s", (current_claim, run))
        # Immutable parent and task keep old claims; only the current run lease is authoritative.
        assert await ledger.verified_project_read_parent(run, current_claim, goal, parent) == body
        assert await ledger.verified_project_read_parent(
            run, current_claim, goal, crash_parent) == body
        await denied(claim=old_claim)
        await denied(task_id=other_goal)
        await denied(native_run=other_run, claim=other_claim, task_id=other_goal)
        for bad_parent in (unknown_parent, bad_alias_parent, executing_parent, failed_parent,
                           "tool-" + "f" * 32):
            await denied(call_id=bad_parent)
        await sql("UPDATE agent_workflow_grant SET revoked_at=now() WHERE run_id=%s", (run,))
        await denied()  # A SETTLED child is no exemption from current grant revocation.
        await denied(call_id=crash_parent)
        async with await psycopg.AsyncConnection.connect(URL) as connection:
            row = await (await connection.execute(
                "SELECT status,cancel_requested FROM agent_workflow_run WHERE run_id=%s", (run,)
            )).fetchone()
        assert row == ("WORKING", False)
        await sql("UPDATE agent_workflow_grant SET revoked_at=NULL,"
            "expires_at=now()-interval '1 second' WHERE run_id=%s", (run,))
        await denied()
        await sql("UPDATE agent_workflow_grant SET expires_at=now()+interval '180 seconds' "
            "WHERE run_id=%s", (run,))
        for table, column in (("agent_workflow_run", "requested_scopes"),
                              ("agent_workflow_grant", "scopes")):
            for kept_scope in ("run_verification", "read_source"):
                await sql(f"UPDATE {table} SET {column}=%s WHERE run_id=%s", ([kept_scope], run))
                await denied()
            await sql(f"UPDATE {table} SET {column}="
                "ARRAY['run_verification','read_source'] WHERE run_id=%s", (run,))
        # V8 makes this binding a deferred FK: prove the DB rejects the mismatch
        # inside a savepoint, then continue with the valid original grant intact.
        async with await psycopg.AsyncConnection.connect(URL) as connection:
            async with connection.transaction():
                with pytest.raises(psycopg.errors.ForeignKeyViolation) as mismatch:
                    async with connection.transaction():
                        await connection.execute(
                            "UPDATE agent_workflow_grant SET subject='different-owner' "
                            "WHERE run_id=%s", (run,))
                        await connection.execute(
                            "SET CONSTRAINTS fk_agent_workflow_canonical_grant IMMEDIATE")
                assert mismatch.value.diag.constraint_name == "fk_agent_workflow_canonical_grant"
                original = await (await connection.execute(
                    "SELECT subject FROM agent_workflow_grant WHERE run_id=%s", (run,)
                )).fetchone()
                assert original == ("tenant:owner",)
        assert await ledger.verified_project_read_parent(run, current_claim, goal, parent) == body
        await sql("UPDATE agent_research_task SET status='cancelled',claim_token=%s::uuid "
            "WHERE run_id=%s AND task_id=%s", (current_claim, run, goal))
        await denied()
        await sql("UPDATE agent_research_task SET status='running' "
            "WHERE run_id=%s AND task_id=%s", (run, goal))
        assert await ledger.verified_project_read_parent(run, current_claim, goal, parent) == body
        assert await ledger.summary(run, current_claim) == before  # No new reservation or tool.
    finally:
        await repo.close()
        await other_repo.close()


async def test_concurrent_process_ledgers_share_model_cap():
    budget = AgentRunBudget(runtime="agent", maxModelCalls=1)
    repo, ledger, run, claim = await seed(budget)
    second = PostgresWorkflowRepository(URL)
    await second.open()
    try:
        results = await asyncio.gather(
            ledger.reserve(
                run, claim, "model:first", "MODEL", "DECISION", "a" * 64, 100, 100, budget
            ),
            SqlAgentLedger(second).reserve(
                run, claim, "model:second", "MODEL", "CHECK", "b" * 64, 100, 100, budget
            ),
            return_exceptions=True,
        )
        assert sum(isinstance(r, dict) for r in results) == 1
        assert sum(isinstance(r, RunBudgetExceededError) for r in results) == 1
        assert (await ledger.summary(run, claim))["modelCalls"] == 1
    finally:
        await repo.close()
        await second.close()


async def test_h2_concurrent_collectors_leave_check_and_publication_seats():
    from deepresearch_workflow.project_completion_tools import Lane, Reserved

    budget = AgentRunBudget(runtime="agent", maxToolCalls=3)
    repo, ledger, run, claim = await seed(budget)
    second = PostgresWorkflowRepository(URL)
    await second.open()

    async def reserve(owner, key, lane=None, purpose="TOOL"):
        return await owner.reserve(run, claim, key, "TOOL", purpose, "a" * 64, 0, 0,
                                   budget, tool_lane=lane)

    try:
        results = await asyncio.gather(reserve(ledger, "h2-collect-a", Lane.COLLECT),
            reserve(SqlAgentLedger(second), "h2-collect-b", Lane.COLLECT), return_exceptions=True)
        assert sum(isinstance(result, dict) for result in results) == 1
        assert sum(isinstance(result, Reserved) for result in results) == 1
        assert (await ledger.summary(run, claim))["toolCalls"] == 1
        await reserve(ledger, "h2-first-check", Lane.CHECK)
        with pytest.raises(Reserved):
            await reserve(ledger, "h2-check-retry", Lane.CHECK)
        await reserve(ledger, "h2-publication", purpose="PUBLICATION")
        assert (await ledger.summary(run, claim))["toolCalls"] == 3
        with pytest.raises(RunBudgetExceededError):
            await reserve(ledger, "h2-over-hard-cap", Lane.CHECK)
    finally:
        await repo.close()
        await second.close()


async def test_h2_pair_admission_and_replay_fences_survive_full_seats_and_new_lease():
    from deepresearch_workflow.project_completion_tools import Lane, Reserved

    budget = AgentRunBudget(runtime="agent", maxToolCalls=4)
    repo, ledger, run, claim = await seed(budget)

    async def reserve(key, lane, lease=claim, purpose="TOOL"):
        return await ledger.reserve(run, lease, key, "TOOL", purpose, "a" * 64, 0, 0,
                                    budget, tool_lane=lane)

    try:
        parent = await reserve("h2-parent", Lane.FILE_READ)
        await ledger.settle(run, claim, "h2-parent", parent["attempt"], {"ok": True}, {})
        with pytest.raises(Reserved):
            await reserve("h2-new-pair-too-late", Lane.FILE_READ)
        await reserve("h2-register-in-flight", Lane.COLLECT)
        await reserve("h2-check", Lane.CHECK)
        await reserve("h2-publish", None, purpose="PUBLICATION")
        new_claim = str(uuid4())
        async with await psycopg.AsyncConnection.connect(URL) as conn:
            await conn.execute("UPDATE agent_workflow_run SET claim_token=%s::uuid WHERE run_id=%s",
                               (new_claim, run))
        with pytest.raises(BudgetClaimConflictError):
            await reserve("h2-parent", Lane.FILE_READ)
        assert (await reserve("h2-parent", Lane.FILE_READ, new_claim))["replay"] == {"ok": True}
        for _ in range(2):
            with pytest.raises(WorkflowExecutionError) as fenced:
                await reserve("h2-register-in-flight", Lane.COLLECT, new_claim)
            assert fenced.value.error_code == "AGENT_OPERATION_UNKNOWN"
        assert (await ledger.summary(run, new_claim))["toolCalls"] == 4
    finally:
        await repo.close()


async def test_ambiguous_attempts_keep_admission_and_known_result_replays_without_charge():
    budget = AgentRunBudget(runtime="agent")
    repo, ledger, run, claim = await seed(budget)
    try:
        first = await ledger.reserve(
            run, claim, "model:known", "MODEL", "CHECK", "a" * 64, 500, 100, budget
        )
        value = {
            "value": {"result": "bounded"},
            "input_tokens": 120,
            "output_tokens": 30,
            "cost_cny": None,
            "request_binding": {},
        }
        await ledger.settle(
            run,
            claim,
            "model:known",
            first["attempt"],
            value,
            {"input_tokens": 120, "output_tokens": 30, "cost_cny": None},
        )
        replay = await ledger.reserve(
            run, claim, "model:known", "MODEL", "CHECK", "a" * 64, 500, 100, budget
        )
        assert replay["replay"] == value and (await ledger.summary(run, claim))["modelCalls"] == 1
        with pytest.raises(WorkflowExecutionError):
            await ledger.reserve(
                run, claim, "model:known", "MODEL", "CHECK", "b" * 64, 500, 100, budget
            )
        unknown = await ledger.reserve(
            run, claim, "model:unknown", "MODEL", "DECISION", "c" * 64, 800, 200, budget
        )
        await ledger.settle(run, claim, "model:unknown", unknown["attempt"], {}, {}, unknown=True)
        usage = await ledger.summary(run, claim)
        assert usage["inputTokens"] is None and usage["estimatedCost"] is None
        assert usage["inputAdmissionTokens"] == 920 and usage["outputAdmissionTokens"] == 230
    finally:
        await repo.close()


async def test_token_admission_prevents_dispatch_and_cancel_invalidates_claim():
    budget = AgentRunBudget(runtime="agent", maxInputTokens=100, maxOutputTokens=100)
    repo, ledger, run, claim = await seed(budget)
    try:
        with pytest.raises(RunBudgetExceededError):
            await ledger.reserve(
                run, claim, "model:over", "MODEL", "DECISION", "a" * 64, 101, 50, budget
            )
        assert (await ledger.summary(run, claim))["modelCalls"] == 0
        async with await psycopg.AsyncConnection.connect(URL) as conn:
            await conn.execute(
                "UPDATE agent_workflow_run SET cancel_requested=true WHERE run_id=%s", (run,)
            )
        with pytest.raises(BudgetClaimConflictError):
            await ledger.reserve(
                run, claim, "model:cancelled", "MODEL", "DECISION", "a" * 64, 1, 1, budget
            )
    finally:
        await repo.close()


async def test_claim_recovery_never_repeats_ambiguous_tool():
    budget = AgentRunBudget(runtime="agent")
    repo, ledger, run, claim = await seed(budget)
    try:
        await ledger.reserve(run, claim, "tool-ambiguous", "TOOL", "TOOL", "a" * 64, 0, 0, budget)
        new_claim = str(uuid4())
        async with await psycopg.AsyncConnection.connect(URL) as conn:
            await conn.execute(
                "UPDATE agent_workflow_run SET claim_token=%s::uuid WHERE run_id=%s",
                (new_claim, run),
            )
        with pytest.raises(BudgetClaimConflictError):
            await ledger.reserve(run, claim, "tool-other", "TOOL", "TOOL", "b" * 64, 0, 0, budget)
        with pytest.raises(WorkflowExecutionError) as failure:
            await ledger.reserve(
                run, new_claim, "tool-ambiguous", "TOOL", "TOOL", "a" * 64, 0, 0, budget
            )
        assert failure.value.error_code == "AGENT_OPERATION_UNKNOWN"
        async with await psycopg.AsyncConnection.connect(URL) as conn:
            row = await (
                await conn.execute(
                    "SELECT status FROM agent_research_operation WHERE run_id=%s", (run,)
                )
            ).fetchone()
            assert row[0] == "UNKNOWN"
    finally:
        await repo.close()


async def test_database_trigger_rejects_direct_overallocation_and_role_cannot_rewrite_identity():
    budget = AgentRunBudget(runtime="agent", maxToolCalls=1)
    repo, ledger, run, claim = await seed(budget)
    try:
        await ledger.reserve(run, claim, "tool-first", "TOOL", "TOOL", "a" * 64, 0, 0, budget)
        async with await psycopg.AsyncConnection.connect(URL) as conn:
            with pytest.raises(psycopg.errors.RaiseException):
                await conn.execute(
                    """INSERT INTO agent_research_operation
                    (run_id,operation_key,attempt,kind,purpose,request_hash,status,input_reserved,output_reserved,claim_token)
                    VALUES (%s,'tool-bypass',1,'TOOL','TOOL',%s,'RESERVED',0,0,%s::uuid)""",
                    (run, "b" * 64, claim),
                )
        async with await psycopg.AsyncConnection.connect(URL) as conn:
            await conn.execute("SET ROLE deepresearch_workflow")
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                await conn.execute(
                    "UPDATE agent_research_run SET owner_id='foreign' WHERE run_id=%s", (run,)
                )
    finally:
        await repo.close()


async def test_explicit_rate_limit_retry_is_charged_and_known_replay_never_dispatches():
    budget = AgentRunBudget(runtime="agent")
    repo, ledger, run, claim = await seed(budget)

    class Model:
        calls = 0

        async def invoke(self, request):
            self.calls += 1
            if self.calls == 1:
                raise AgentModelFailure(
                    "http_rate_limit",
                    "RATE_LIMIT",
                    retryable=True,
                    status_code=429,
                    input_tokens=11,
                    output_tokens=3,
                )
            return ModelResult(value={"accepted": True}, input_tokens=100, output_tokens=10)

    async def guard():
        if not (await repo.assert_active_claim(run, claim))[0]:
            raise RuntimeError("inactive")

    model = Model()
    gateway = AgentBudgetGateway(
        run_id=run, claim_token=claim, budget=budget, ledger=ledger, model=model, guard=guard
    )
    request = ModelRequest(
        name="Check",
        instruction="fixture",
        payload={},
        schema={
            "type": "object",
            "properties": {"accepted": {"type": "boolean"}},
            "required": ["accepted"],
            "additionalProperties": False,
        },
    )
    try:
        result = await gateway.model_call("model:retry", "CHECK", request)
        assert (
            await gateway.model_call("model:retry", "CHECK", request)
        ) == result and model.calls == 2
        usage = await ledger.summary(run, claim)
        assert (
            usage["modelCalls"] == 2 and usage["inputTokens"] == 111 and usage["outputTokens"] == 13
        )
        async with await psycopg.AsyncConnection.connect(URL) as conn:
            statuses = await (
                await conn.execute(
                    "SELECT status,actual_usage,safe_result FROM agent_research_operation "
                    "WHERE run_id=%s ORDER BY attempt",
                    (run,),
                )
            ).fetchall()
            assert [row[0] for row in statuses] == ["UNKNOWN", "SETTLED"]
            assert statuses[0][1]["input_tokens"] == 11
            assert statuses[0][1]["model_failure"] == {
                "failure_kind": "RATE_LIMIT",
                "error_class": "http_rate_limit",
                "retryable": True,
                "status_code": 429,
            }
            assert statuses[0][2] is None
    finally:
        await repo.close()


async def test_invalid_model_result_is_unknown_with_known_usage_and_never_reissued():
    budget = AgentRunBudget(runtime="agent")
    repo, ledger, run, claim = await seed(budget)

    class Model:
        calls = 0

        async def invoke(self, _):
            self.calls += 1
            raise AgentModelFailure(
                "function_json",
                "SCHEMA",
                input_tokens=23,
                output_tokens=8,
            )

    async def guard():
        assert (await repo.assert_active_claim(run, claim))[0]

    model = Model()
    gateway = AgentBudgetGateway(
        run_id=run,
        claim_token=claim,
        budget=budget,
        ledger=ledger,
        model=model,
        guard=guard,
    )
    request = ModelRequest(
        name="Check",
        instruction="fixture",
        payload={},
        schema={"type": "object"},
    )
    try:
        with pytest.raises(ModelCallError) as rejected:
            await gateway.model_call("model:invalid", "CHECK", request)
        assert rejected.value.error_class == "function_json"
        assert rejected.value.retryable is False
        with pytest.raises(WorkflowExecutionError) as replay:
            await gateway.model_call("model:invalid", "CHECK", request)
        assert replay.value.error_code == "AGENT_MODEL_NOT_RETRYABLE"
        assert model.calls == 1
        usage = await ledger.summary(run, claim)
        assert usage["modelCalls"] == 1
        assert usage["inputTokens"] == 23 and usage["outputTokens"] == 8
        async with await psycopg.AsyncConnection.connect(URL) as conn:
            row = await (
                await conn.execute(
                    "SELECT status,safe_result,actual_usage FROM agent_research_operation "
                    "WHERE run_id=%s AND operation_key='model:invalid'",
                    (run,),
                )
            ).fetchone()
        assert row[0] == "UNKNOWN" and row[1] is None
        assert row[2]["model_failure"] == {
            "failure_kind": "SCHEMA",
            "error_class": "function_json",
            "retryable": False,
        }
    finally:
        await repo.close()


@pytest.mark.parametrize("internal", [False, True])
async def test_domain_failure_sql_accounting_and_recovery_are_fail_closed(internal):
    from deepresearch_workflow.agent_requirements import RequirementError

    budget = AgentRunBudget(runtime="agent")
    repo, ledger, run, claim = await seed(budget)

    class Model:
        calls = 0

        async def invoke(self, _):
            self.calls += 1
            return ModelResult(value={}, input_tokens=23, output_tokens=8)

    def reject(_):
        if internal:
            raise RuntimeError("PRIVATE-SOURCE-EXCEPTION")
        raise RequirementError("REQUIREMENTS_MISSING_OR_LIMIT")

    async def guard():
        assert (await repo.assert_active_claim(run, claim))[0]

    model = Model()
    gateway = AgentBudgetGateway(
        run_id=run, claim_token=claim, budget=budget, ledger=ledger, model=model, guard=guard,
    )
    request = ModelRequest(name="AgentDecision", instruction="offline", payload={},
                           schema={"type": "object"})
    try:
        with pytest.raises(ModelCallError) as rejected:
            await gateway.model_call("model:domain", "DECISION", request, reject)
        assert rejected.value.error_class == (
            "application_internal" if internal else "requirement_validation"
        )
        # A new gateway models process reconstruction; SQL denies reissue before invoke.
        recovered = AgentBudgetGateway(
            run_id=run, claim_token=claim, budget=budget, ledger=SqlAgentLedger(repo),
            model=model, guard=guard,
        )
        with pytest.raises(WorkflowExecutionError) as blocked:
            await recovered.model_call("model:domain", "DECISION", request, reject)
        assert blocked.value.error_code == "AGENT_MODEL_NOT_RETRYABLE" and model.calls == 1
        totals = await ledger.summary(run, claim)
        assert totals["modelCalls"] == 1 and totals["inputTokens"] == 23
        assert totals["outputTokens"] == 8
        async with await psycopg.AsyncConnection.connect(URL) as conn:
            rows = await (await conn.execute(
                "SELECT status,safe_result,actual_usage FROM agent_research_operation "
                "WHERE run_id=%s AND operation_key='model:domain'", (run,),
            )).fetchall()
        assert len(rows) == 1 and rows[0][0] == "UNKNOWN" and rows[0][1] is None
        metadata = rows[0][2]["model_failure"]
        assert metadata["validation_stage"] == "domain_validation"
        assert metadata.get("domain_error_code") == (
            None if internal else "REQUIREMENTS_MISSING_OR_LIMIT"
        )
        assert "PRIVATE" not in json.dumps(rows[0][2])
    finally:
        await repo.close()


async def test_observer_identity_rejection_persists_usage_once_and_cannot_replay(
    tmp_path, monkeypatch
):
    budget = AgentRunBudget(runtime="agent")
    repo, ledger, run, claim = await seed(budget)
    path = tmp_path / "identity.json"
    install_observer(path, monkeypatch)
    calls = []

    def transport(request):
        calls.append(request)
        return httpx.Response(
            200,
            json={
                "model": "deepseek-v4-pro",
                "choices": "PRIVATE-REJECTED-CONTENT",
                "usage": {
                    "prompt_tokens": 47,
                    "completion_tokens": 5,
                    "total_tokens": 52,
                    "prompt_cache_hit_tokens": 40,
                    "completion_tokens_details": {"reasoning_tokens": 4},
                },
            },
        )

    async def guard():
        assert (await repo.assert_active_claim(run, claim))[0]

    request = ModelRequest(
        name="Check", instruction="fixture", payload={}, schema={"type": "object"}
    )
    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
            model = OpenAIAgentModel(
                Settings(
                    openai_key="fixture-only",
                    model_name="deepseek-v4-flash",
                    openai_base_url="https://api.deepseek.com",
                ),
                client,
            )
            gateway = AgentBudgetGateway(
                run_id=run,
                claim_token=claim,
                budget=budget,
                ledger=ledger,
                model=model,
                guard=guard,
            )
            with pytest.raises(ModelCallError) as rejected:
                await gateway.model_call("model:identity", "CHECK", request)
            assert rejected.value.error_code == "MODEL_IDENTITY_INVALID"
            with pytest.raises(WorkflowExecutionError) as replay:
                await gateway.model_call("model:identity", "CHECK", request)
            assert replay.value.error_code == "AGENT_MODEL_NOT_RETRYABLE"
        assert len(calls) == 1
        usage = await ledger.summary(run, claim)
        assert usage["modelCalls"] == 1
        assert usage["inputTokens"] == 47 and usage["outputTokens"] == 5
        async with await psycopg.AsyncConnection.connect(URL) as conn:
            row = await (
                await conn.execute(
                    "SELECT status,safe_result,actual_usage FROM agent_research_operation "
                    "WHERE run_id=%s AND operation_key='model:identity'",
                    (run,),
                )
            ).fetchone()
        assert row[0] == "UNKNOWN" and row[1] is None
        assert row[2]["input_tokens"] == 47 and row[2]["output_tokens"] == 5
        failure = row[2]["model_failure"]
        assert failure["error_class"] == "identity_validation" and failure["retryable"] is False
        assert failure["status_code"] == 200
        assert failure["identity"]["reason"] == "response_model_mismatch"
        assert "PRIVATE" not in json.dumps(row[2])
    finally:
        await repo.close()


@pytest.mark.parametrize("wire_transport", [False, True])
async def test_real_role_postgres_checkpoint_recovery_reuses_authorized_calls(
    tmp_path, monkeypatch, wire_transport,
):
    budget = AgentRunBudget(runtime="agent")
    admin, _, run, claim = await seed(budget)
    await admin.close()
    async with await psycopg.AsyncConnection.connect(URL) as conn:
        await conn.execute(
            "UPDATE agent_workflow_run SET status='QUEUED',stage='QUEUED' WHERE run_id=%s", (run,)
        )
    role_url = psycopg.conninfo.make_conninfo(
        URL, user="deepresearch_workflow", password="workflow-integration-test-password"
    )
    repository = PostgresWorkflowRepository(role_url)
    await repository.open()
    connections = checkpoint_pool(role_url, "langgraph")
    await connections.open(wait=True)
    saver = AsyncPostgresSaver(connections)
    await saver.setup()
    fixture = await asyncio.to_thread(_read_version_fixture)
    async with await psycopg.AsyncConnection.connect(URL) as conn:
        await conn.execute(
            "UPDATE agent_workflow_run SET question=%s WHERE run_id=%s", (fixture["question"], run)
        )
    records = [r for r in fixture["records"] if r["record_type"] == "Evidence"]
    oracle = ObservationDrivenModel()
    calls = []
    client = None
    model = oracle
    if wire_transport:
        install_observer(tmp_path / "identity.json", monkeypatch, "deepseek-flash")
        client = httpx.AsyncClient(transport=oracle_transport(oracle, calls))
        model = fixture_model(client)
    tools = SourceTransport(records, repository)
    evidence = EvidenceSubstitute(records)
    finalizer = Finalizer()

    class CrashOnce:
        fired = False

        async def emit(self, event, token):
            if event.event_type == "AGENT_OBSERVATION" and not self.fired:
                self.fired = True
                operation.cancel()
                await asyncio.Event().wait()
            await RepositoryEventSink(repository).emit(event, token)

    events = CrashOnce()

    def factory(token, effective):
        return AutonomousResearchGraph(
            model=model,
            tools=tools,
            repository=repository,
            ledger=SqlAgentLedger(repository),
            evidence=evidence,
            events=events,
            budget=effective,
            claim_token=token,
        ).compile(checkpointer=saver)

    runner = WorkflowRunner(
        repository=repository,
        control_plane=finalizer,
        graph_factory=factory,
        settings=Settings(runner_enabled=False),
    )
    claimed = ClaimedRun(
        run_id=run,
        session_id="isolated",
        user_id="tenant:owner",
        question=fixture["question"],
        endpoint="/api/research/agents",
        graph_thread_id=run,
        requested_scopes=["web_search", "read_source", "check_claims"],
        grant_id="fixture",
        budget=budget,
        claim_token=claim,
        deadline_at=datetime.now(UTC) + timedelta(seconds=180),
        status="QUEUED",
        stage="QUEUED",
    )
    try:
        operation = asyncio.create_task(runner.run_claimed(claimed))
        with pytest.raises(asyncio.CancelledError):
            await operation
        assert not finalizer.requests and len(tools.calls) == 1
        await repository.close()
        await connections.close()
        recovered = str(uuid4())
        async with await psycopg.AsyncConnection.connect(URL) as conn:
            await conn.execute(
                (
                    "UPDATE agent_workflow_run SET claim_token=%s::uuid,lease_until=now()+interval "
                    "'60 seconds' WHERE run_id=%s"
                ),
                (recovered, run),
            )
        # Fresh pools and saver read the committed checkpoint, with no in-memory ledger.
        repository = PostgresWorkflowRepository(role_url)
        await repository.open()
        connections = checkpoint_pool(role_url, "langgraph")
        await connections.open(wait=True)
        saver = AsyncPostgresSaver(connections)
        runner = WorkflowRunner(
            repository=repository,
            control_plane=finalizer,
            graph_factory=factory,
            settings=Settings(runner_enabled=False),
        )
        await runner.run_claimed(
            claimed.model_copy(
                update={
                    "claim_token": recovered,
                    "status": WorkflowStatus.WORKING,
                    "stage": "WORKING",
                }
            )
        )
        assert (
            finalizer.requests[-1].status == "SUCCEEDED"
            and len(tools.calls) == 1
            and len(evidence.publications) == 1
        )
        assert finalizer.requests[-1].usage["modelCalls"] == 5
        if wire_transport:
            assert len(calls) == len(oracle.requests) == 5
            assert len(oracle.requests[1].payload["candidates"]) >= 2
    finally:
        if client is not None:
            await client.aclose()
        await repository.close()
        await connections.close()


async def test_json_sql_replay_is_bound_to_actual_wire_and_contract(tmp_path, monkeypatch):
    budget = AgentRunBudget(runtime="agent")
    repo, ledger, run, claim = await seed(budget)
    identity_path = tmp_path / "identity.json"
    install_observer(identity_path, monkeypatch, "deepseek-flash")
    calls = []

    async def guard():
        assert (await repo.assert_active_claim(run, claim))[0]

    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda req: calls.append(req) or httpx.Response(200, json=envelope())
        )) as client:
            settings = json_settings()
            model = OpenAIAgentModel(settings, client)
            gateway = AgentBudgetGateway(run_id=run, claim_token=claim, budget=budget,
                                         ledger=ledger, model=model, guard=guard)
            result = await gateway.model_call("model:wire", "DECISION", JSON_REQUEST)
            assert await gateway.model_call("model:wire", "DECISION", JSON_REQUEST) == result
            assert len(calls) == 1
            async with await psycopg.AsyncConnection.connect(URL) as conn:
                row = await (await conn.execute(
                    "SELECT status,input_reserved,request_hash,safe_result "
                    "FROM agent_research_operation WHERE run_id=%s", (run,),
                )).fetchone()
            assert row[0] == "SETTLED" and row[1] == len(calls[0].content) + 1024
            assert row[2] == hashlib.sha256(model.prepare(JSON_REQUEST).identity).hexdigest()
            assert row[3]["value"] == result.value
            changes = [
                JSON_REQUEST.model_copy(update={"instruction": "New trusted instruction"}),
                JSON_REQUEST.model_copy(update={"payload": {"candidates": []}}),
                JSON_REQUEST.model_copy(update={"result_schema": {"type": "object"}}),
                JSON_REQUEST.model_copy(update={"request_binding": {"run_scope": "other"}}),
            ]
            for changed in changes:
                with pytest.raises(WorkflowExecutionError) as error:
                    await gateway.model_call("model:wire", "DECISION", changed)
                assert error.value.error_code == "AGENT_REPLAY_MISMATCH"
            # Explicitly change transport: a previously settled decision must not be reused.
            settings.agent_result_transport = "function_call"
            with pytest.raises(WorkflowExecutionError) as error:
                await gateway.model_call("model:wire", "DECISION", JSON_REQUEST)
            assert error.value.error_code == "AGENT_REPLAY_MISMATCH"
            assert len(calls) == 1
        usage = await ledger.summary(run, claim)
        assert usage["modelCalls"] == 1 and usage["toolCalls"] == 0
        assert usage["inputTokens"] == 41 and usage["outputTokens"] == 7
        assert len(json.loads(identity_path.read_text())["receipts"]) == 1
    finally:
        await repo.close()


@pytest.mark.parametrize("content,measured", [
    ('{"action":"read_source"}', {"prompt_tokens": 41, "completion_tokens": 7}),
    ('{"action":"read_source","source_id":"primary-a","action":"finish"}',
     {"prompt_tokens": 41, "completion_tokens": 7}),
    ("", {"prompt_tokens": 0, "completion_tokens": -1}),
    ("[]", {}),
])
async def test_json_sql_invalid_results_preserve_partial_usage_and_no_tools(
    tmp_path, monkeypatch, content, measured,
):
    budget = AgentRunBudget(runtime="agent")
    repo, ledger, run, claim = await seed(budget)
    path = tmp_path / "identity.json"
    install_observer(path, monkeypatch, "deepseek-flash")
    calls = []

    async def guard():
        assert (await repo.assert_active_claim(run, claim))[0]

    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda req: calls.append(req) or httpx.Response(
                200, json=envelope(content, usage=measured),
            )
        )) as client:
            gateway = AgentBudgetGateway(run_id=run, claim_token=claim, budget=budget,
                                         ledger=ledger, model=fixture_model(client), guard=guard)
            with pytest.raises(ModelCallError):
                await gateway.model_call("model:invalid-json", "DECISION", JSON_REQUEST)
            with pytest.raises(WorkflowExecutionError) as replay:
                await gateway.model_call("model:invalid-json", "DECISION", JSON_REQUEST)
            assert replay.value.error_code == "AGENT_MODEL_NOT_RETRYABLE"
        assert len(calls) == 1
        async with await psycopg.AsyncConnection.connect(URL) as conn:
            rows = await (await conn.execute(
                "SELECT kind,status,safe_result,actual_usage FROM agent_research_operation "
                "WHERE run_id=%s", (run,),
            )).fetchall()
        assert len(rows) == 1 and rows[0][:3] == ("MODEL", "UNKNOWN", None)
        receipt = rows[0][3]
        assert receipt["model_failure"]["retryable"] is False
        assert receipt.get("input_tokens") == measured.get("prompt_tokens")
        assert receipt.get("output_tokens") == (measured.get("completion_tokens")
                                                if measured.get("completion_tokens", -1) >= 0
                                                else None)
        assert "source_id" not in json.dumps(receipt)
        assert (await ledger.summary(run, claim))["toolCalls"] == 0
        assert json.loads(path.read_text())["receipts"][0]["identity_matches"] is True
    finally:
        await repo.close()


async def test_json_sql_inflight_cancellation_leaves_reserved_not_reissued(tmp_path, monkeypatch):
    budget = AgentRunBudget(runtime="agent")
    repo, ledger, run, claim = await seed(budget)
    install_observer(tmp_path / "identity.json", monkeypatch, "deepseek-flash")
    entered = asyncio.Event()
    calls = []

    async def transport(wire):
        calls.append(wire)
        entered.set()
        await asyncio.Event().wait()

    async def guard():
        assert (await repo.assert_active_claim(run, claim))[0]

    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
            gateway = AgentBudgetGateway(run_id=run, claim_token=claim, budget=budget,
                                         ledger=ledger, model=fixture_model(client), guard=guard)
            operation = asyncio.create_task(
                gateway.model_call("model:cancel", "DECISION", JSON_REQUEST)
            )
            await asyncio.wait_for(entered.wait(), timeout=2)
            operation.cancel()
            with pytest.raises(asyncio.CancelledError):
                await operation
            with pytest.raises(WorkflowExecutionError) as error:
                await gateway.model_call("model:cancel", "DECISION", JSON_REQUEST)
            assert error.value.error_code == "AGENT_OPERATION_IN_PROGRESS"
        async with await psycopg.AsyncConnection.connect(URL) as conn:
            row = await (await conn.execute(
                "SELECT status,safe_result,actual_usage FROM agent_research_operation "
                "WHERE run_id=%s",
                (run,),
            )).fetchone()
        assert row[0] == "RESERVED" and row[1] is None
        assert len(calls) == 1 and (await ledger.summary(run, claim))["toolCalls"] == 0
    finally:
        await repo.close()


@pytest.mark.parametrize("charged,admitted", [(12288, True), (12289, False)])
async def test_fresh_check_4096_reservation_uses_unchanged_global_remaining_output(
    charged, admitted
):
    from deepresearch_workflow.agent_decision_instruction import POLICY_VERSION

    budget = AgentRunBudget(runtime="agent")
    assert (
        budget.max_decision_steps,
        budget.max_model_calls,
        budget.max_tool_calls,
        budget.deadline_seconds,
        budget.max_input_tokens,
        budget.max_output_tokens,
    ) == (8, 16, 16, 180, 64000, 16384)
    repo, ledger, run, claim = await seed(budget)
    await ledger.reserve(
        run, claim, "model:prior", "MODEL", "CHECK", "a" * 64, 100, charged, budget
    )
    await ledger.settle(
        run,
        claim,
        "model:prior",
        1,
        {"value": {}},
        {"input_tokens": 1, "output_tokens": charged},
    )

    class Model:
        calls = 0

        async def invoke(self, request):
            self.calls += 1
            async with await psycopg.AsyncConnection.connect(URL) as conn:
                row = await (
                    await conn.execute(
                        "SELECT output_reserved,status FROM agent_research_operation "
                        "WHERE run_id=%s AND operation_key='model:fresh-capacity'",
                        (run,),
                    )
                ).fetchone()
                assert row == (4096, "RESERVED")
            return ModelResult(
                value={"accepted": True}, input_tokens=30, output_tokens=1536
            )

    model = Model()
    gateway = AgentBudgetGateway(
        run_id=run,
        claim_token=claim,
        budget=budget,
        ledger=ledger,
        model=model,
        guard=lambda: repo.assert_active_claim(run, claim),
    )
    request = ModelRequest(
        name="EvidenceCheck",
        instruction="Controlled fresh allocation",
        payload={},
        schema={"type": "object"},
        max_output_tokens=4096,
        request_binding={"instruction_policy": POLICY_VERSION},
    )
    try:
        if admitted:
            result = await gateway.model_call("model:fresh-capacity", "CHECK", request)
            assert (
                await gateway.model_call("model:fresh-capacity", "CHECK", request)
                == result
            )
            assert model.calls == 1
            summary = await ledger.summary(run, claim)
            assert (
                summary["modelCalls"] == 2 and summary["outputTokens"] == charged + 1536
            )
        else:
            with pytest.raises(RunBudgetExceededError):
                await gateway.model_call("model:fresh-capacity", "CHECK", request)
            assert (
                model.calls == 0
                and (await ledger.summary(run, claim))["modelCalls"] == 1
            )
    finally:
        await repo.close()
