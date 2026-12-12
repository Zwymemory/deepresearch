"""Zero-network auto registration: native records, stable fences, no model choice."""

import copy
import hashlib
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from langgraph.checkpoint.memory import MemorySaver

from deepresearch_workflow import project_auto_evidence as auto
from deepresearch_workflow.agent_budget import SqlAgentLedger, canonical
from deepresearch_workflow.agent_decision_instruction import POLICY_VERSION
from deepresearch_workflow.agent_protocol import AgentDecision
from deepresearch_workflow.checkpoint_codec import checkpoint_serializer
from deepresearch_workflow.domain import ToolEvidence, ToolExecutionResult
from deepresearch_workflow.evidence_client import HttpEvidenceBackend
from deepresearch_workflow.graph import StaleClaimError, WorkflowExecutionError
from deepresearch_workflow.project_navigation import repeated_code_original

from .test_agent_first_planning import PlanningLedger
from .test_decision_contract import context, continuation_wire

PARENT = "tool-" + "1" * 32
ARTIFACT = "verify-00000000-0000-0000-0000-000000000001"
SOURCE = "verification:" + ARTIFACT


def receipt(**changes):
    return {
        "schema_version": "verification-receipt/1",
        "profile": "project-workspace/1",
        "workspace": "owned-project",
        "operation": "read",
        "artifact_id": ARTIFACT,
        "state": "OBSERVED",
        "test_executed": False,
        "workspace_revision": "a" * 64,
        "file_sha256": "b" * 64,
        "base_snapshot_sha256": "c" * 64,
        "path": "src/main/Logic.java",
        "start": 45,
        "end": 47,
        "total_lines": 73,
        "requested_end": 73,
        "content": "45: code😀\n46: original\n47: condition",
        "next_start": 48,
        **changes,
    }


def query(value=None, **changes):
    value = value or receipt()
    return canonical(
        {
            "profile": "project-workspace/1",
            "workspace": value["workspace"],
            "operation": "read",
            "path": value["path"],
            "start": value["start"],
            "end": value["requested_end"],
            **changes,
        }
    )


def candidate(value=None, parent=PARENT):
    value = value or receipt()
    source = "verification:" + value["artifact_id"]
    return {
        "source_id": source,
        "source_uri": source,
        "content": canonical(value),
        "parent_call_id": parent,
        "origin": {"tool": "run_verification", "receipt_call_id": parent, "source_id": source},
    }


def bind(s):
    s["context_snapshot"] = {
        "memory_reliability_policy": "memory-reliability/10",
        "project_summary_policy": {
            "enabled": False,
            "projection_encoding": "shared-context-values/1",
        },
        "agent_scope": {"tenant_id": "tenant", "owner_id": "owner", "project_id": "project"},
        "code_workspace_binding": {
            "auto_evidence_policy": auto.POLICY,
            "schema_version": "code-workspace-binding/1",
            "operation_contract": "project-operation/1",
            "permission_mode": "inspect",
            "workspace_id": "owned-project",
            "registration_sha256": "d" * 64,
        },
    }
    s["requested_scopes"] = ["run_verification", "read_source", "check_claims"]
    s["instruction_policy"] = POLICY_VERSION
    s["grant_id"] = "server-grant"
    return s


def queued_state():
    task = {"task_id": "native-goal", "status": "running", "evidence_ids": []}
    s = bind({"run_id": "wf-auto", "tasks": [task], "candidates": [], "evidence": []})
    decision = AgentDecision(
        action="search",
        tool="run_verification",
        query=query(),
        task_id=task["task_id"],
        reason="Read returned file",
    )
    s["candidates"] = auto.queue(
        s, task, PARENT, decision, {"call_id": PARENT, "error_code": None}, [candidate()]
    )
    return s, auto.pending(s), task


def mcp(candidate_row):
    return {
        "success": True,
        "tool": "run_verification",
        "evidence": [
            {
                "evidenceId": candidate_row["source_id"],
                "uriOrChunkKey": candidate_row["source_id"],
                "excerpt": candidate_row["content"],
            }
        ],
    }


def native_record(s, value, task):
    row = next(row for row in s["candidates"] if row["source_id"] == value["source_id"])
    v = json.loads(row["content"])
    return {
        "record_type": "Evidence",
        "schema_version": "0.1.0",
        "evidence_id": "evidence-00000000-0000-0000-0000-000000000001",
        "receipt_id": "read-native",
        **s["context_snapshot"]["agent_scope"],
        "run_id": s["run_id"],
        "task_id": task["task_id"],
        "source": {
            "source_id": value["source_id"],
            "kind": "controlled_test",
            "locator": {"kind": "test_result", "artifact_id": v["artifact_id"]},
        },
        "snapshot": {
            "kind": "test_observation",
            "text": row["content"],
            "sha256": value["receipt_sha256"],
            "encoding": "utf-8",
            "offset_unit": "unicode_codepoint",
        },
        "availability": "available",
        "freshness": "fresh",
        "validity": "unassessed",
    }


class NativeLedger(PlanningLedger):
    """Mirror native commitRead settling the reserved A TOOL with pure records."""

    async def settle(self, *args, unknown=False):
        row = self.rows[args[2]]
        if row["status"] == "SETTLED":
            assert canonical(row["result"]) == canonical(args[4])
            assert row.get("usage", {}) == args[5] and not unknown
            return
        await super().settle(*args, unknown=unknown)


async def runtime_fixture():
    runtime, ledger, model, _, s = await context(POLICY_VERSION)
    ledger.__class__ = NativeLedger
    runtime.budget = runtime.budget.model_copy(update={"project_engineering": True})
    bind(s)
    runtime.tools = SimpleNamespace(
        execute=AsyncMock(
            side_effect=lambda request: ToolExecutionResult(
                call_id=request.call_id,
                evidence=[
                    ToolEvidence(source_id=SOURCE, source_uri=SOURCE, content=canonical(receipt()))
                ],
            )
        )
    )
    ledger.verified_project_read_parent = AsyncMock(return_value=mcp(candidate()))
    return runtime, ledger, model, s


async def search_once(runtime, s, *, requested_query=None):
    decision = AgentDecision(
        action="search",
        tool="run_verification",
        query=requested_query or query(),
        task_id=s["tasks"][0]["task_id"],
        reason="Read file",
    )
    s = {
        **s,
        "decision_steps": s["decision_steps"] + 1,
        "action_sequence": s.get("action_sequence", s["decision_steps"]) + 1,
    }
    s["decision"] = runtime.internal_decision(decision, runtime.planner_version(s), state=s)
    update = await runtime.act(s)
    return {**s, **update}


def test_first_read_is_only_checkpointed_metadata_and_never_new_evidence():
    s, value, task = queued_state()
    assert value["task_id"] == task["task_id"] and value["parent_call_id"] == PARENT
    assert value["child_call_id"] != PARENT and not s["evidence"]
    assert (
        value["status"] == "PENDING"
        and value["receipt_sha256"] == hashlib.sha256(candidate()["content"].encode()).hexdigest()
    )
    before = copy.deepcopy(s)
    assert auto.pending(s) == value and s == before
    serializer = checkpoint_serializer()
    assert serializer.loads_typed(serializer.dumps_typed(s)) == s
    assert auto.child_payload(value) == auto.child_payload(auto.pending(copy.deepcopy(s)))


@pytest.mark.parametrize(
    "change",
    [
        "no_flag",
        "policy",
        "no_binding",
        "schema",
        "operation",
        "registration",
        "workspace",
        "permission",
        "scope",
        "memory",
        "instruction",
    ],
)
def test_client_optin_alone_does_not_create_a_trusted_project_binding(change):
    s, _, task = queued_state()
    s["candidates"] = []
    b = s["context_snapshot"]["code_workspace_binding"]
    if change == "no_flag":
        b.pop("auto_evidence_policy")
    if change == "policy":
        b["auto_evidence_policy"] = auto.POLICY + "-foreign"
    if change == "no_binding":
        s["context_snapshot"].pop("code_workspace_binding")
    if change == "schema":
        b["schema_version"] = "foreign"
    if change == "operation":
        b["operation_contract"] = "foreign"
    if change == "registration":
        b["registration_sha256"] = "bad"
    if change == "workspace":
        b["workspace_id"] = "foreign"
    if change == "permission":
        b["permission_mode"] = "write-anywhere"
    if change == "scope":
        s["requested_scopes"].remove("read_source")
    if change == "memory":
        s["context_snapshot"]["memory_reliability_policy"] = "memory-reliability/9"
    if change == "instruction":
        s["instruction_policy"] = "agent-obligation-instruction/3"
    decision = AgentDecision(action="search", tool="run_verification", query=query(), reason="Read")
    rows = auto.queue(s, task, PARENT, decision, {"call_id": PARENT}, [candidate()])
    assert all(auto.FIELD not in row for row in rows)


@pytest.mark.parametrize(
    "operation", ["open", "search", "poll_test", "start_test", "patch", "list", "history", "diff"]
)
def test_only_current_file_read_is_eligible_not_other_operations_or_history(operation):
    s, _, task = queued_state()
    s["candidates"] = [candidate()]
    value = receipt(operation=operation)
    decision = AgentDecision(
        action="search", tool="run_verification", query=query(value), reason="Read"
    )
    rows = auto.queue(s, task, PARENT, decision, {"call_id": PARENT}, [candidate(value)])
    assert all(auto.FIELD not in row for row in rows)
    assert auto.pending(s) is None  # An old same-shaped candidate is never backfilled.


@pytest.mark.parametrize(
    "change",
    [
        "parent",
        "origin",
        "source",
        "uri",
        "artifact",
        "revision",
        "file_hash",
        "base_hash",
        "numbering",
        "content",
        "window",
        "path",
        "state",
        "executed",
        "duplicate_json",
        "failed_result",
        "wrong_call",
        "foreign_tool",
        "ambiguous",
    ],
)
def test_malformed_or_unowned_receipt_cannot_auto_register(change):
    s, _, task = queued_state()
    s["candidates"] = []
    c, v = candidate(), receipt()
    result = {"call_id": PARENT}
    tool = "run_verification"
    if change == "parent":
        c["parent_call_id"] = "tool-" + "9" * 32
    if change == "origin":
        c["origin"]["receipt_call_id"] = "tool-" + "9" * 32
    if change == "source":
        c["source_id"] = "foreign"
    if change == "uri":
        c["source_uri"] = "https://example.com/"
    if change == "artifact":
        v["artifact_id"] = "self-declared"
    if change == "revision":
        v["workspace_revision"] = "x" * 64
    if change == "file_hash":
        v["file_sha256"] = "bad"
    if change == "base_hash":
        v["base_snapshot_sha256"] = "bad"
    if change == "numbering":
        v["content"] = "46: code\n47: original\n48: condition"
    if change == "content":
        v["content"] = "x" * 3001
    if change == "window":
        v["start"] = True
    if change == "path":
        v["path"] = "src/../secret"
    if change == "state":
        v["state"] = "FAILED"
    if change == "executed":
        v["test_executed"] = True
    if change == "failed_result":
        result["error_code"] = "SOURCE_FAILED"
    if change == "wrong_call":
        result["call_id"] = "tool-" + "9" * 32
    if change == "foreign_tool":
        tool = "web_search"
    c["content"] = canonical(v)
    if change == "duplicate_json":
        c["content"] = '{"operation":"read",' + c["content"][1:]
    decision = AgentDecision(action="search", tool=tool, query=query(), reason="Read")
    rows = auto.queue(
        s, task, PARENT, decision, result, [c, candidate()] if change == "ambiguous" else [c]
    )
    assert all(auto.FIELD not in row for row in rows)


async def test_search_checkpoint_precedes_mechanical_child_and_only_native_records_are_merged():
    runtime, ledger, model, s = await runtime_fixture()
    s = await search_once(runtime, s)
    value = auto.pending(s)
    assert value and not s["evidence"]
    assert value["child_call_id"] not in ledger.rows
    assert not ledger.verified_project_read_parent.await_count
    assert runtime.tools.execute.call_args.args[0].task.task_id == value["parent_call_id"]
    # Resume from the actual strict checkpoint format, without another model choice.
    serializer = checkpoint_serializer()
    s = serializer.loads_typed(serializer.dumps_typed(s))
    calls = len(model.calls)
    selected = await runtime.decide(s)
    assert len(model.calls) == calls and "decision_steps" not in selected
    assert selected["decision"]["task_id"] == value["task_id"]
    s.update(selected)
    row = native_record(s, value, s["tasks"][0])

    async def native(state, task, call_id, source_id):
        assert auto.read_parent(state, task, call_id, source_id) == value["parent_call_id"]
        assert task["task_id"] != value["parent_call_id"]
        # Native commitRead settles before returning exactly the same pure value.
        result = {"records": [copy.deepcopy(row)]}
        ledger.rows[call_id].update(status="SETTLED", result=result, usage={})
        return result

    runtime.evidence.read = AsyncMock(side_effect=native)
    before = copy.deepcopy(s)
    update = await runtime.act(s)
    assert s == before
    assert update["evidence"] == [row] and update["tasks"][0]["evidence_ids"] == [
        row["evidence_id"]
    ]
    assert ledger.rows[value["child_call_id"]]["result"] == {"records": [row]}
    assert ledger.verified_project_read_parent.await_count == 2
    assert not update["no_progress"] and not auto.pending({**s, **update})
    assert update["candidates"][0][auto.FIELD]["status"] == "COMPLETED"
    assert await runtime.act({**s, **update}) == {}
    assert runtime.evidence.read.await_count == 1 and runtime.tools.execute.await_count == 1


@pytest.mark.parametrize(
    "phase", ["missing_helper", "before", "after", "parent_hash", "parent_uri"]
)
async def test_live_authority_is_required_before_first_or_replayed_child_and_before_merge(phase):
    runtime, ledger, _, s = await runtime_fixture()
    s = await search_once(runtime, s)
    value = auto.pending(s)
    s.update(await runtime.decide(s))
    row = native_record(s, value, s["tasks"][0])
    runtime.evidence.read = AsyncMock(return_value={"records": [row]})
    denied = WorkflowExecutionError("Denied", error_code=auto.DENIED)
    if phase == "missing_helper":
        del ledger.verified_project_read_parent
    if phase == "before":
        ledger.verified_project_read_parent.side_effect = denied
    if phase == "after":
        ledger.verified_project_read_parent.side_effect = [mcp(s["candidates"][0]), denied]
    if phase in {"parent_hash", "parent_uri"}:
        envelope = mcp(s["candidates"][0])
        envelope["evidence"][0]["excerpt" if phase == "parent_hash" else "uriOrChunkKey"] = (
            "foreign"
        )
        ledger.verified_project_read_parent.return_value = envelope
    update = await runtime.act(s)
    assert update["observations"][-1]["errorCode"] == auto.DENIED and not update["evidence"]
    assert update["candidates"][0][auto.FIELD]["status"] == "FAILED"
    assert runtime.evidence.read.await_count == (1 if phase == "after" else 0)
    assert (value["child_call_id"] in ledger.rows) == (phase == "after")


@pytest.mark.parametrize(
    "change",
    [
        "run",
        "task",
        "project",
        "owner",
        "tenant",
        "source",
        "kind",
        "artifact",
        "text",
        "sha",
        "snapshot_kind",
        "validity",
        "availability",
        "empty",
    ],
)
async def test_native_records_keep_scope_hash_source_and_complete_original(change):
    runtime, ledger, _, s = await runtime_fixture()
    s = await search_once(runtime, s)
    value = auto.pending(s)
    s.update(await runtime.decide(s))
    row = native_record(s, value, s["tasks"][0])
    if change in {"run", "task", "project", "owner", "tenant"}:
        row[change + "_id"] = "foreign"
    if change == "source":
        row["source"]["source_id"] = "foreign"
    if change == "kind":
        row["source"]["kind"] = "web"
    if change == "artifact":
        row["source"]["locator"]["artifact_id"] = "foreign"
    if change == "text":
        row["snapshot"]["text"] += " forged"
    if change == "sha":
        row["snapshot"]["sha256"] = "0" * 64
    if change == "snapshot_kind":
        row["snapshot"]["kind"] = "snippet"
    if change == "validity":
        row["validity"] = "supported"
    if change == "availability":
        row["availability"] = "unavailable"
    result = {"records": [] if change == "empty" else [row]}
    runtime.evidence.read = AsyncMock(return_value=result)
    update = await runtime.act(s)
    assert not update["evidence"] and update["observations"][-1]["errorCode"] == auto.INVALID
    assert (
        ledger.rows[value["child_call_id"]]["result"] == result
    )  # Original native audit unmodified.


async def test_settled_native_child_recovers_after_checkpoint_loss_with_new_lease_and_no_new_call():
    runtime, ledger, model, s = await runtime_fixture()
    s = await search_once(runtime, s)
    value = auto.pending(s)
    s.update(await runtime.decide(s))
    checkpoint = copy.deepcopy(s)
    row = native_record(s, value, s["tasks"][0])

    async def committed_then_lease_lost(state, task, call_id, source_id):
        ledger.rows[call_id].update(status="SETTLED", result={"records": [row]}, usage={})
        raise StaleClaimError("Lease moved after native commit")

    runtime.evidence.read = AsyncMock(side_effect=committed_then_lease_lost)
    with pytest.raises(StaleClaimError):
        await runtime.act(s)
    runtime.claim_token = "new-live-claim"
    count = len(model.calls)
    update = await runtime.act(checkpoint)
    assert update["evidence"] == [row] and len(model.calls) == count
    assert runtime.evidence.read.await_count == 1 and runtime.tools.execute.await_count == 1
    assert set(k for k in ledger.rows if k.startswith("tool-")) == {
        value["parent_call_id"],
        value["child_call_id"],
    }
    assert ledger.verified_project_read_parent.call_args.args[1] == "new-live-claim"


async def test_failed_child_and_duplicate_receipt_never_get_a_new_native_identity():
    runtime, ledger, model, s = await runtime_fixture()
    s = await search_once(runtime, s)
    value = auto.pending(s)
    s.update(await runtime.decide(s))
    runtime.evidence.read = AsyncMock(return_value={"errorCode": "READ_RESULT_UNKNOWN"})
    s.update(await runtime.act(s))
    assert auto.for_source(s, SOURCE)["status"] == "FAILED"
    s = await search_once(runtime, s, requested_query=query(end=47))
    assert auto.for_source(s, SOURCE)["child_call_id"] == value["child_call_id"]
    assert auto.pending(s) is None and repeated_code_original(s) is None
    d = AgentDecision(
        action="read_source",
        source_id=SOURCE,
        task_id=s["tasks"][0]["task_id"],
        reason="Cannot bypass the failed fence",
    )
    s["decision"] = runtime.internal_decision(d, runtime.planner_version(s), state=s)
    s["action_sequence"] += 1
    count = len(ledger.rows)
    update = await runtime.act(s)
    assert update["observations"][-1]["errorCode"] == "READ_RESULT_UNKNOWN"
    assert runtime.evidence.read.await_count == 1 and len(ledger.rows) == count
    assert len(model.calls) == 2


async def test_http_parent_field_is_only_from_validated_pending_descriptor_legacy_body_unchanged():
    s, value, task = queued_state()
    s["claim_token"] = "live-claim"
    s["decision"] = {"action": "read_source", "source_id": SOURCE, "task_id": task["task_id"]}
    bodies = []

    def transport(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"record_type": "Evidence"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        backend = HttpEvidenceBackend(
            client=client,
            java_base_url="http://offline",
            service_tokens=SimpleNamespace(authorization_header=lambda: "Bearer offline"),
        )
        await backend.read(s, task, value["child_call_id"], SOURCE)
        assert bodies[-1]["parent_receipt_id"] == PARENT
        with pytest.raises(WorkflowExecutionError):
            await backend.read(s, task, "tool-" + "9" * 32, SOURCE)
        with pytest.raises(WorkflowExecutionError):
            await backend.read(s, {**task, "task_id": "other"}, value["child_call_id"], SOURCE)
        old = copy.deepcopy(s)
        old["context_snapshot"]["code_workspace_binding"].pop("auto_evidence_policy")
        old["decision"].update(parent_receipt_id="model-supplied", source_section="section")
        await backend.read(old, task, PARENT, SOURCE)
        assert bodies[-1] == {
            "identifiers": backend.identifiers(old, task, PARENT),
            "source_id": SOURCE,
            "section": "section",
        }
        assert len(bodies) == 2


def test_reissued_cached_read_keeps_whole_original_and_original_parent_child_status():
    s, value, task = queued_state()
    before = copy.deepcopy(s)
    new_parent = "tool-" + "2" * 32
    decision = AgentDecision(
        action="search",
        tool="run_verification",
        query=query(start=46, end=47),
        reason="Read a contained requested range",
    )
    rows = auto.queue(
        s, task, new_parent, decision, {"call_id": new_parent}, [candidate(parent=new_parent)]
    )
    assert rows == before["candidates"] and s == before
    assert auto.pending({**s, "candidates": rows}) == value
    wrong_run = copy.deepcopy(s)
    wrong_run["run_id"] = "foreign"
    with pytest.raises(WorkflowExecutionError):
        auto.pending(wrong_run)
    tampered = copy.deepcopy(s)
    tampered["candidates"][0]["content"] += " "
    with pytest.raises(WorkflowExecutionError):
        auto.pending(tampered)


async def test_real_graph_checkpoint_interrupts_before_child_and_resumes_without_a_model_choice():
    runtime, ledger, model, s = await runtime_fixture()
    # context() has already reserved decision-2 as its compatibility witness.
    s["decision_steps"] += 1
    model.following = {
        **continuation_wire(s),
        "action": "search",
        "gaps": [],
        "tool": "run_verification",
        "query": query(),
        "task_id": s["tasks"][0]["task_id"],
    }
    saver = MemorySaver(serde=checkpoint_serializer())
    graph = runtime.compile(checkpointer=saver, interrupt_after=["act"])
    config = {"configurable": {"thread_id": "checkpoint-before-auto-child"}}
    first = await graph.ainvoke(s, config)
    value = auto.pending(first)
    assert value and not first["evidence"] and value["child_call_id"] not in ledger.rows
    saved = await graph.aget_state(config)
    assert saved.next == ("compress",) and auto.pending(saved.values) == value
    calls = len(model.calls)
    row = native_record(first, value, first["tasks"][0])
    runtime.evidence.read = AsyncMock(return_value={"records": [row]})
    second = await graph.ainvoke(None, config)
    assert second["evidence"] == [row] and len(model.calls) == calls
    assert runtime.tools.execute.await_count == runtime.evidence.read.await_count == 1
    assert auto.for_source(second, SOURCE)["status"] == "COMPLETED"


@pytest.mark.parametrize("revocation", [None, "before_replay", "after_replay"])
async def test_real_graph_settled_child_recovery_reauthorizes_under_new_lease(revocation):
    runtime, ledger, model, s = await runtime_fixture()
    s["decision_steps"] += 1
    model.following = {
        **continuation_wire(s),
        "action": "search",
        "gaps": [],
        "tool": "run_verification",
        "query": query(),
        "task_id": s["tasks"][0]["task_id"],
    }
    saver = MemorySaver(serde=checkpoint_serializer())
    graph = runtime.compile(checkpointer=saver, interrupt_after=["act"])
    config = {"configurable": {"thread_id": "settled-child-recovery-" + str(revocation)}}
    first = await graph.ainvoke(s, config)
    value = auto.pending(first)
    row = native_record(first, value, first["tasks"][0])
    model_calls = len(model.calls)

    async def committed_then_lease_lost(state, task, call_id, source_id):
        assert auto.read_parent(state, task, call_id, source_id) == value["parent_call_id"]
        ledger.rows[call_id].update(status="SETTLED", result={"records": [row]}, usage={})
        raise StaleClaimError("Lease moved after native commit, before graph checkpoint")

    runtime.evidence.read = AsyncMock(side_effect=committed_then_lease_lost)
    with pytest.raises(StaleClaimError):
        await graph.ainvoke(None, config)
    saved = await graph.aget_state(config)
    assert saved.next == ("act",) and auto.pending(saved.values) == value
    assert not saved.values["evidence"] and len(model.calls) == model_calls
    settled = copy.deepcopy(ledger.rows[value["child_call_id"]])

    # Compile a new runtime over the actual persisted graph state and live ledger.
    recovered = copy.copy(runtime)
    recovered.claim_token = "new-live-claim"
    ledger.verified_project_read_parent.reset_mock()
    denied = WorkflowExecutionError("Grant revoked", error_code=auto.DENIED)
    if revocation == "before_replay":
        ledger.verified_project_read_parent.side_effect = denied
    elif revocation == "after_replay":
        ledger.verified_project_read_parent.side_effect = [mcp(first["candidates"][0]), denied]
    resumed = recovered.compile(checkpointer=saver, interrupt_after=["act"])
    second = await resumed.ainvoke(None, config)
    descriptor = auto.for_source(second, SOURCE)
    if revocation:
        assert not second["evidence"] and descriptor["status"] == "FAILED"
        assert second["observations"][-1]["errorCode"] == auto.DENIED
        assert not second["tasks"][0]["evidence_ids"]
    else:
        assert second["evidence"] == [row] and descriptor["status"] == "COMPLETED"
        assert second["tasks"][0]["evidence_ids"] == [row["evidence_id"]]
    assert ledger.verified_project_read_parent.await_count == (
        1 if revocation == "before_replay" else 2
    )
    assert all(
        call.args[1] == recovered.claim_token
        for call in ledger.verified_project_read_parent.await_args_list
    )
    assert ledger.rows[value["child_call_id"]] == settled
    assert runtime.evidence.read.await_count == runtime.tools.execute.await_count == 1
    assert len(model.calls) == model_calls
    assert set(key for key in ledger.rows if key.startswith("tool-")) == {
        value["parent_call_id"], value["child_call_id"]
    }


async def test_real_graph_unknown_child_checkpoint_preserves_fence_without_new_native_call():
    runtime, ledger, model, s = await runtime_fixture()
    s["decision_steps"] += 1
    model.following = {
        **continuation_wire(s),
        "action": "search",
        "gaps": [],
        "tool": "run_verification",
        "query": query(),
        "task_id": s["tasks"][0]["task_id"],
    }
    saver = MemorySaver(serde=checkpoint_serializer())
    graph = runtime.compile(checkpointer=saver, interrupt_after=["act"])
    config = {"configurable": {"thread_id": "unknown-child-recovery"}}
    first = await graph.ainvoke(s, config)
    value = auto.pending(first)
    model_calls = len(model.calls)
    runtime.evidence.read = AsyncMock(side_effect=RuntimeError("Native result unknown"))

    # Execute the actual SQL ledger's UNKNOWN TOOL reservation path over a
    # read-only connection fixture; no generic fixture retry policy can mask it.
    original_reserve = ledger.reserve
    sql_reads = []

    @asynccontextmanager
    async def transaction():
        yield

    @asynccontextmanager
    async def connection():
        async def execute(statement, parameters):
            sql_reads.append(statement)
            if "FROM agent_workflow_run" in statement:
                assert parameters == (s["run_id"],)
                result = {"active": True}
            elif "FROM agent_research_operation" in statement:
                assert parameters == (s["run_id"], value["child_call_id"])
                child = ledger.rows[value["child_call_id"]]
                result = {
                    "status": child["status"],
                    "request_hash": child["digest"],
                    "kind": "TOOL",
                    "purpose": "TOOL",
                    "attempt": 1,
                }
            else:
                raise AssertionError("UNKNOWN recovery must not write or reserve another attempt")
            return SimpleNamespace(fetchone=AsyncMock(return_value=result))

        yield SimpleNamespace(transaction=transaction, execute=execute)

    sql_lock = AsyncMock(return_value=runtime.budget)
    sql_ledger = SqlAgentLedger(
        SimpleNamespace(
            pool=SimpleNamespace(connection=connection), _lock_active_budget_run=sql_lock
        )
    )

    async def reject_unknown_tool(*args):
        row = ledger.rows.get(args[2])
        if row and row["status"] == "UNKNOWN" and args[3] == "TOOL":
            return await sql_ledger.reserve(*args)
        return await original_reserve(*args)

    ledger.reserve = reject_unknown_tool
    with pytest.raises(WorkflowExecutionError) as failed:
        await graph.ainvoke(None, config)
    assert failed.value.error_code == "AGENT_OPERATION_UNKNOWN"
    saved = await graph.aget_state(config)
    assert saved.next == ("act",) and auto.pending(saved.values) == value
    unknown = copy.deepcopy(ledger.rows[value["child_call_id"]])
    assert unknown["status"] == "UNKNOWN" and not saved.values["evidence"]

    # Repeated process/claim recovery cannot turn an ambiguous external call
    # into another native call or a second file operation under a fresh key.
    for attempt in range(2):
        recovered = copy.copy(runtime)
        recovered.claim_token = "new-live-claim-" + str(attempt)
        resumed = recovered.compile(checkpointer=saver, interrupt_after=["act"])
        with pytest.raises(WorkflowExecutionError) as retried:
            await resumed.ainvoke(None, config)
        assert retried.value.error_code == "AGENT_OPERATION_UNKNOWN"
        again = await resumed.aget_state(config)
        assert again.next == ("act",) and auto.pending(again.values) == value
        assert not again.values["evidence"] and not again.values["tasks"][0]["evidence_ids"]
        assert ledger.rows[value["child_call_id"]] == unknown
        assert ledger.verified_project_read_parent.call_args.args[1] == recovered.claim_token
        assert sql_lock.call_args.args[2] == recovered.claim_token
    assert sql_lock.await_count == 2 and len(sql_reads) == 4
    assert runtime.evidence.read.await_count == runtime.tools.execute.await_count == 1
    assert len(model.calls) == model_calls
    assert set(key for key in ledger.rows if key.startswith("tool-")) == {
        value["parent_call_id"], value["child_call_id"]
    }


async def test_settled_child_replay_still_denies_live_revocation_without_touching_cached_records():
    runtime, ledger, _, s = await runtime_fixture()
    s = await search_once(runtime, s)
    value = auto.pending(s)
    s.update(await runtime.decide(s))
    row = native_record(s, value, s["tasks"][0])
    payload = auto.child_payload(value)
    ledger.rows[value["child_call_id"]] = {
        "status": "SETTLED",
        "digest": hashlib.sha256(canonical(payload).encode()).hexdigest(),
        "result": {"records": [row]},
        "usage": {},
    }
    before = copy.deepcopy(ledger.rows[value["child_call_id"]])
    ledger.verified_project_read_parent.side_effect = WorkflowExecutionError(
        "Grant revoked", error_code=auto.DENIED
    )
    runtime.evidence.read = AsyncMock(
        side_effect=AssertionError("Cached child cannot bypass grant")
    )
    update = await runtime.act(s)
    assert not update["evidence"] and update["observations"][-1]["errorCode"] == auto.DENIED
    assert ledger.rows[value["child_call_id"]] == before and not runtime.evidence.read.await_count


async def test_unknown_native_child_reuses_one_key_and_native_failure_fence_without_file_reread():
    runtime, ledger, _, s = await runtime_fixture()
    s = await search_once(runtime, s)
    value = auto.pending(s)
    s.update(await runtime.decide(s))
    checkpoint = copy.deepcopy(s)
    calls = []

    async def uncertain_native(state, task, call_id, source_id):
        calls.append(call_id)
        if len(calls) == 1:
            raise RuntimeError("Transport result unknown after native EXECUTING")
        return {"errorCode": "READ_RESULT_UNKNOWN"}

    original_reserve = ledger.reserve

    async def native_retry_fence(*args):
        # Extra fault-injection case: explicitly admit a same-key native retry
        # to exercise B's READ_RESULT_UNKNOWN response. Production A's UNKNOWN
        # TOOL refusal is covered by the real-graph checkpoint test above.
        row = ledger.rows.get(args[2])
        if row and row["status"] == "UNKNOWN" and args[3] == "TOOL":
            assert row["digest"] == args[5]
            row["status"] = "RESERVED"
            return {"replay": None, "attempt": 2}
        return await original_reserve(*args)

    ledger.reserve = native_retry_fence
    runtime.evidence.read = AsyncMock(side_effect=uncertain_native)
    with pytest.raises(WorkflowExecutionError) as failure:
        await runtime.act(s)
    assert failure.value.error_code == "AGENT_OPERATION_UNKNOWN"
    assert ledger.rows[value["child_call_id"]]["status"] == "UNKNOWN"
    update = await runtime.act(checkpoint)
    assert calls == [value["child_call_id"], value["child_call_id"]]
    assert runtime.tools.execute.await_count == 1  # No project operation/file read repeated.
    assert (
        not update["evidence"] and update["observations"][-1]["errorCode"] == "READ_RESULT_UNKNOWN"
    )
    assert auto.for_source({**s, **update}, SOURCE)["status"] == "FAILED"


async def test_completed_cached_read_preserves_source_focus_and_does_not_invent_progress():
    runtime, _ledger, _, s = await runtime_fixture()
    s = await search_once(runtime, s)
    value = auto.pending(s)
    s.update(await runtime.decide(s))
    row = native_record(s, value, s["tasks"][0])
    runtime.evidence.read = AsyncMock(return_value={"records": [row]})
    s.update(await runtime.act(s))
    before = copy.deepcopy(s["evidence"])
    s = await search_once(runtime, s, requested_query=query(start=46, end=47))
    assert not auto.pending(s) and s["no_progress"] == 1
    assert s["evidence"] == before and runtime.evidence.read.await_count == 1
    assert json.loads(s["observations"][-1]["query"])["start"] == 46
    assert s["observations"][-1]["verification"] == receipt()
    assert auto.for_source(s, SOURCE)["parent_call_id"] == value["parent_call_id"]
    assert auto.for_source(s, SOURCE)["child_call_id"] == value["child_call_id"]
    payload = runtime.planning_context(s)
    assert all(auto.FIELD not in row for row in payload.get("candidates", []))


async def test_ordinary_budget_does_not_activate_new_auto_execution_or_backfill_a_candidate():
    runtime, ledger, _, s = await runtime_fixture()
    runtime.budget = runtime.budget.model_copy(update={"project_engineering": False})
    s = await search_once(runtime, s)
    assert all(auto.FIELD not in row for row in s["candidates"])
    assert not auto.pending(s) and not ledger.verified_project_read_parent.await_count
    assert repeated_code_original({**s, "no_progress": 2}) is None
