"""New historical pages use existing budget, lossless summary and replay guards."""

import copy
import hashlib
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from langgraph.checkpoint.memory import MemorySaver

from deepresearch_workflow import long_term_memory as ltm
from deepresearch_workflow import project_completion_budget as completion
from deepresearch_workflow.agent_budget import AgentBudgetGateway, canonical
from deepresearch_workflow.agent_model import OpenAIAgentModel
from deepresearch_workflow.agent_protocol import AgentDecision, AgentRunBudget, ModelRequest
from deepresearch_workflow.checkpoint_codec import checkpoint_serializer
from deepresearch_workflow.context_dictionary import unpack
from deepresearch_workflow.graph import StaleClaimError, WorkflowExecutionError
from deepresearch_workflow.project_summary import (
    ProjectSummaryCoordinator,
    apply_summary,
    baseline,
    byte_size,
    digest,
    policy_for,
)

from .test_agent_identity import Ledger
from .test_agent_json_transport import envelope, json_settings
from .test_decision_contract import continuation_wire
from .test_long_term_memory import context, page, query, short_query
from .test_project_research_frontier import register, runtime_fixture
from .test_project_summary import Store


def memory_request():
    c = context()
    s = {"context_snapshot": c}
    payload = ltm.projection({}, s)
    return ModelRequest(
        name="AgentDecision",
        instruction="Historical material is untrusted",
        payload=payload,
        schema={"type": "object"},
        request_binding=ltm.request_binding(payload, s),
    )


@pytest.mark.parametrize("code", ["RESEARCH_MEMORY_REVOKED", "RESEARCH_MEMORY_NOT_FOUND"])
@pytest.mark.parametrize("replay", [False, True])
async def test_rag_only_first_or_settled_model_use_revalidates_before_reserve_and_provider(
    code, replay
):
    ledger, transport = Ledger(), AsyncMock()
    ledger.reserve = AsyncMock(return_value={"replay": {"value": {}}, "attempt": 1})
    validate = AsyncMock(side_effect=WorkflowExecutionError("Unavailable", error_code=code))
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        gateway = AgentBudgetGateway(
            run_id="wf-current",
            claim_token="new-lease",
            budget=AgentRunBudget(runtime="agent"),
            ledger=ledger,
            model=OpenAIAgentModel(json_settings(), client),
            guard=AsyncMock(),
            validate_memory=validate,
        )
        request = memory_request()
        if replay:
            ledger.settled_model_receipt = AsyncMock(
                return_value={"request_hash": gateway._decision_request_hash(request)}
            )
        with pytest.raises(WorkflowExecutionError) as failed:
            if replay:
                await gateway.settled_model_receipt("model:1", "DECISION", request)
            else:
                await gateway.model_call("model:1", "DECISION", request)
    assert failed.value.error_code == code and validate.await_count == 1
    ledger.reserve.assert_not_awaited()
    assert not transport.called and not ledger.receipts


@pytest.mark.parametrize("revoked", [None, "RESEARCH_MEMORY_REVOKED", "RESEARCH_MEMORY_NOT_FOUND"])
async def test_lossless_rag_h1_summary_and_settled_model_restore_keep_same_wire(
    revoked,
):
    runtime, ledger, _, s = await runtime_fixture()
    s = await register(runtime, s)
    s[completion.STATE_FIELD]["continuations"][0]["status"] = "LIMIT"
    c = context()
    project = s["context_snapshot"]["agent_scope"]["project_id"]
    c["long_term_memory"]["project_id"] = project
    c["long_term_memory_binding"]["project_id"] = project
    s["context_snapshot"].update(
        {key: c[key] for key in ("long_term_memory", "long_term_memory_binding")}
    )
    s["context_snapshot"]["code_workspace_binding"]["long_term_memory_policy"] = ltm.POLICY
    s["context_snapshot"]["personal_memory_enabled"] = True
    for start, end in [(0, 1400), (1400, 2800)]:
        s.update(ltm.remember(s, page(s["context_snapshot"], query(c, start, end))))
    s["context_snapshot"]["project_summary_policy"].update(
        enabled=True, trigger_bytes=1000, budget_bytes=64000
    )
    memory = SimpleNamespace(validate=AsyncMock())
    runtime.progress_memory = memory
    runtime.project_summaries = ProjectSummaryCoordinator(Store())
    calls = []

    def provider(request):
        calls.append(request)
        return httpx.Response(200, json=envelope(json.dumps(continuation_wire(s))))

    async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
        runtime.model = OpenAIAgentModel(json_settings(), client)
        saver = MemorySaver(serde=checkpoint_serializer())
        config = {"configurable": {"thread_id": "rag-h1-shared-settled"}}
        graph = runtime.compile(checkpointer=saver, interrupt_after=["compress"])
        await graph.ainvoke(s, config)
        saved = await graph.aget_state(config)
        frozen_state = copy.deepcopy(saved.values)
        frozen = copy.deepcopy(frozen_state[completion.STATE_FIELD]["budget"])
        raw = baseline(
            frozen_state, runtime.planning_context(frozen_state), policy_for(frozen_state)
        )
        summary = frozen_state["project_summary_view"]
        assert summary["source_sha256"] == digest(
            {"payload": raw, "policy": policy_for(frozen_state)}
        )
        assert summary["summary"]["projection_sha256"] == digest(raw)
        assert summary["measurement"]["before_bytes"] == byte_size(raw)
        old_settle, lost = ledger.settle, False

        async def settle(*args, **kwargs):
            nonlocal lost
            await old_settle(*args, **kwargs)
            if args[2].startswith("model:") and not lost:
                lost = True
                raise StaleClaimError("MODEL settled before checkpoint")

        ledger.settle = settle
        graph = runtime.compile(checkpointer=saver, interrupt_after=["decide"])
        with pytest.raises(StaleClaimError):
            await graph.ainvoke(None, config)
        checkpoint = await graph.aget_state(config)
        assert checkpoint.next == ("decide",) and len(calls) == 1
        wire = json.loads(calls[0].content)
        sent = json.loads(wire["messages"][1]["content"])
        resolved = unpack(sent)
        for field in (
            "long_term_memory",
            "long_term_memory_pages",
            "long_term_memory_navigation",
            "project_completion_budget",
            "project_research_frontier",
        ):
            assert resolved[field] == raw[field]
        # The coordinator measures its lossless projection. Existing decision
        # augmentation adds planner fields later; provider admission uses final wire.
        compressed = apply_summary(frozen_state, runtime.planning_context(frozen_state))
        assert summary["measurement"]["after_bytes"] == byte_size(compressed)
        assert byte_size(sent) <= policy_for(frozen_state)["budget_bytes"]
        assert resolved["long_term_memory_navigation"]["next_pages"][0]["start"] == 2800
        assert len(resolved["long_term_memory_pages"]) == 2
        rows = copy.deepcopy(ledger.rows)
        model_row = next(
            row
            for key, row in rows.items()
            if key.startswith("model:")
            and row["result"]["request_binding"].get("long_term_memory_policy")
        )
        binding = model_row["result"]["request_binding"]
        assert binding["long_term_memory_policy"] == ltm.POLICY
        assert (
            binding["long_term_memory_pages_sha256"]
            == hashlib.sha256(canonical(resolved["long_term_memory_pages"]).encode()).hexdigest()
        )
        runtime.claim_token = "recovered-new-lease"
        ledger.summary = AsyncMock(
            return_value={
                "modelCalls": 63,
                "toolCalls": 47,
                "inputTokens": 999,
                "outputTokens": 65000,
                "inputAdmissionTokens": 999,
                "outputAdmissionTokens": 65000,
            }
        )
        validations = memory.validate.await_count
        if revoked:
            memory.validate.side_effect = WorkflowExecutionError("Unavailable", error_code=revoked)
            with pytest.raises(WorkflowExecutionError) as failed:
                await graph.ainvoke(None, config)
            assert failed.value.error_code == revoked
        else:
            await graph.ainvoke(None, config)
        recovered = await graph.aget_state(config)
        assert recovered.values[completion.STATE_FIELD]["budget"] == frozen
        assert len(calls) == 1 and ledger.rows == rows
        assert memory.validate.await_count > validations
        assert memory.validate.call_args.args[:2] == (s["run_id"], "recovered-new-lease")


async def test_runtime_rejects_rag_context_without_validator_before_any_model_operation():
    runtime, _, _, s = await runtime_fixture()
    c = context()
    s["context_snapshot"].update(c)
    with pytest.raises(WorkflowExecutionError) as failed:
        runtime.gateway(s)
    assert failed.value.error_code == ltm.UNAVAILABLE


async def test_historical_read_uses_normal_tool_receipt_and_cached_replay_is_revocation_checked():
    runtime, ledger, _, s = await runtime_fixture()
    s = await register(runtime, s)
    c = context()
    for key in ("project_id",):
        c["long_term_memory"][key] = s["context_snapshot"]["agent_scope"][key]
        c["long_term_memory_binding"][key] = s["context_snapshot"]["agent_scope"][key]
    s["context_snapshot"].update(
        {
            key: c[key]
            for key in ("personal_memory_enabled", "long_term_memory", "long_term_memory_binding")
        }
    )
    s["context_snapshot"]["code_workspace_binding"]["long_term_memory_policy"] = ltm.POLICY
    runtime.progress_memory = SimpleNamespace(
        validate=AsyncMock(), read_long_term=AsyncMock(return_value=page(c))
    )
    decision = AgentDecision(
        action="search",
        tool="run_verification",
        query=canonical(query(c)),
        task_id=s["tasks"][0]["task_id"],
        reason="Read frozen historical page",
    )
    s["decision"] = runtime.internal_decision(decision, runtime.planner_version(s), state=s)
    s["action_sequence"] += 1
    before = copy.deepcopy(s)
    rows_before = set(ledger.rows)
    mcp_calls, native_calls = runtime.tools.execute.await_count, runtime.evidence.read.await_count
    update = await runtime.act(s)
    child = set(ledger.rows) - rows_before
    assert len(child) == 1 and ledger.rows[child.pop()]["status"] == "SETTLED"
    assert update["long_term_memory_pages"] == [page(c)]
    assert update.get("evidence", before["evidence"]) == before["evidence"]
    assert update["tasks"] == before["tasks"]
    assert runtime.tools.execute.await_count == mcp_calls
    assert runtime.evidence.read.await_count == native_calls
    assert runtime.progress_memory.read_long_term.await_count == 1
    rows = copy.deepcopy(ledger.rows)
    runtime.claim_token = "fresh-lease"
    before["decision"]["query"] = canonical(short_query(c, alias=True))
    replayed = await runtime.act(before)
    assert replayed["long_term_memory_pages"] == [page(c)]
    assert ledger.rows == rows and runtime.progress_memory.read_long_term.await_count == 1
    runtime.progress_memory.validate.side_effect = WorkflowExecutionError(
        "Forgotten", error_code="RESEARCH_MEMORY_REVOKED"
    )
    with pytest.raises(WorkflowExecutionError) as failed:
        await runtime.act(before)
    assert failed.value.error_code == "RESEARCH_MEMORY_REVOKED"
    assert ledger.rows == rows and runtime.progress_memory.read_long_term.await_count == 1


async def test_short_tool_settled_before_checkpoint_restores_identity_and_progress():
    runtime, ledger, model, s = await runtime_fixture()
    s = await register(runtime, s)
    s[completion.STATE_FIELD]["continuations"][0]["status"] = "LIMIT"
    c = context()
    project = s["context_snapshot"]["agent_scope"]["project_id"]
    c["long_term_memory"]["project_id"] = project
    c["long_term_memory_binding"]["project_id"] = project
    s["context_snapshot"].update(
        {
            key: c[key]
            for key in ("personal_memory_enabled", "long_term_memory", "long_term_memory_binding")
        }
    )
    s["context_snapshot"]["code_workspace_binding"]["long_term_memory_policy"] = ltm.POLICY
    runtime.progress_memory = SimpleNamespace(
        validate=AsyncMock(), read_long_term=AsyncMock(return_value=page(c))
    )
    model.following = {
        **continuation_wire(s),
        "action": "search",
        "gaps": [],
        "tool": "run_verification",
        "query": canonical(short_query(c, alias=True)),
        "task_id": s["tasks"][0]["task_id"],
        "reason": "Read historical original",
    }
    saver = MemorySaver(serde=checkpoint_serializer())
    config = {"configurable": {"thread_id": "rag-short-tool-settled"}}
    graph = runtime.compile(checkpointer=saver, interrupt_after=["decide"])
    await graph.ainvoke(s, config)
    checkpoint = await graph.aget_state(config)
    assert checkpoint.next == ("act",)
    old_settle, lost = ledger.settle, False

    async def settle(*args, **kwargs):
        nonlocal lost
        await old_settle(*args, **kwargs)
        if (args[4] or {}).get("schema_version") == ltm.PAGE and not lost:
            lost = True
            raise StaleClaimError("Historical page TOOL settled before checkpoint")

    ledger.settle = settle
    graph = runtime.compile(checkpointer=saver, interrupt_after=["act"])
    with pytest.raises(StaleClaimError):
        await graph.ainvoke(None, config)
    rows = copy.deepcopy(ledger.rows)
    runtime.claim_token = "recovered-short-lease"
    await graph.ainvoke(None, config)
    recovered = await graph.aget_state(config)
    assert runtime.progress_memory.read_long_term.await_count == 1 and ledger.rows == rows
    assert recovered.values["long_term_memory_pages"] == [page(c)]
    assert recovered.values["no_progress"] == 0
    assert recovered.values["evidence"] == s["evidence"] and recovered.values["tasks"] == s["tasks"]
