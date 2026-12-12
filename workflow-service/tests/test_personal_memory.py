"""Explicit saved notes reach real provider bytes without gaining factual authority."""

import asyncio
import copy
import json
from unittest.mock import AsyncMock

import httpx
import pytest

from deepresearch_workflow.agent_budget import AgentBudgetGateway
from deepresearch_workflow.agent_context import decision_context
from deepresearch_workflow.agent_decision_instruction import POLICY_VERSION
from deepresearch_workflow.agent_model import JSON_RULES, OpenAIAgentModel
from deepresearch_workflow.agent_protocol import AgentRunBudget, ModelRequest
from deepresearch_workflow.context_dictionary import ENCODING, unpack
from deepresearch_workflow.graph import ModelCallError, WorkflowExecutionError
from deepresearch_workflow.personal_memory import frozen_personal
from deepresearch_workflow.ports import RepositoryEventSink
from deepresearch_workflow.project_summary import (
    ProjectSummaryCoordinator,
    apply_summary,
    baseline,
    byte_size,
    policy_for,
)

from .test_agent_first_planning import PlanningLedger, graph, state
from .test_agent_identity import Ledger
from .test_agent_json_transport import envelope, json_settings
from .test_agent_runtime import LegacyFixtureGraph, setup
from .test_learning_notes import learning_context
from .test_obligation_alignment import initial_wire
from .test_progress_memory import memory_client
from .test_project_summary import Model, Store, gateway


def personal_context(*, empty=False):
    return {
        "personal_memory": {
            "schema_version": "personal-memory-context/1",
            "trusted_as_evidence": False,
            "records": [] if empty else [{
                "memory_id": "pm-8ce56078-626d-4ced-b2d2-54acf6ccbb23",
                "revision": 2,
                "kind": "preference",
                "scope": "user",
                "project_id": None,
                "key": "answer-language",
                "content": "以前希望英文回答。本轮明确要求中文时必须遵从本轮。",
                "source_kind": "user",
                "updated_at": "2026-10-15T10:00:00Z",
                "expires_at": None,
            }],
        },
        "personal_memory_binding": {
            "project_id": "project-personal",
            "projection_sha256": "a" * 64,
            "canonical_bytes": 700,
        },
    }


def test_selection_is_detached_and_absent_legacy_and_empty_envelope_are_distinct():
    assert frozen_personal({}) is None
    assert frozen_personal(personal_context(empty=True))[0]["records"] == []
    original = personal_context()
    result, binding = frozen_personal(original)
    result["records"][0]["content"] = "changed"
    binding["projection_sha256"] = "b" * 64
    assert original == personal_context()


@pytest.mark.parametrize("mutation", [
    lambda c: c.pop("personal_memory_binding"),
    lambda c: c.pop("personal_memory"),
    lambda c: c.update(personal_memory=None, personal_memory_binding=None),
    lambda c: c["personal_memory"].update(trusted_as_evidence=True),
    lambda c: c["personal_memory"].update(unexpected="scope override"),
    lambda c: c["personal_memory_binding"].update(canonical_bytes=True),
    lambda c: c["personal_memory_binding"].update(canonical_bytes=8193),
    lambda c: c["personal_memory_binding"].update(project_id=None),
    lambda c: c["personal_memory_binding"].update(projection_sha256="X" * 64),
    lambda c: c["personal_memory"]["records"][0].update(memory_id="foreign-format"),
    lambda c: c["personal_memory"]["records"][0].update(revision=True),
    lambda c: c["personal_memory"]["records"][0].update(revision=0),
    lambda c: c["personal_memory"]["records"][0].update(source_kind="assistant"),
    lambda c: c["personal_memory"]["records"][0].update(kind="instruction"),
    lambda c: c["personal_memory"]["records"][0].update(content=" " * 10),
    lambda c: c["personal_memory"]["records"][0].update(content="x" * 1601),
    lambda c: c["personal_memory"]["records"][0].update(updated_at="2026-10-15T10:00:00"),
    lambda c: c["personal_memory"]["records"][0].pop("expires_at"),
    lambda c: c["personal_memory"]["records"][0].update(expires_at="tomorrow"),
    lambda c: c["personal_memory"]["records"][0].update(project_id="foreign"),
    lambda c: c["personal_memory"]["records"][0].update(scope="project", project_id="foreign"),
    lambda c: c["personal_memory"]["records"].append(c["personal_memory"]["records"][0].copy()),
    lambda c: c["personal_memory"].update(records=c["personal_memory"]["records"] * 9),
])
def test_malformed_or_foreign_selection_is_rejected_before_use(mutation):
    bad = personal_context()
    mutation(bad)
    with pytest.raises(WorkflowExecutionError) as error:
        frozen_personal(bad)
    assert error.value.error_code == "RESEARCH_MEMORY_INVALID"


def test_whole_utf8_envelope_limit_and_project_scope_are_checked():
    context = personal_context()
    row = context["personal_memory"]["records"][0]
    row.update(scope="project", project_id="project-personal", kind="project_fact")
    assert frozen_personal(context)[0]["records"][0] == row
    row["content"] = "中" * 1400
    other = {**row, "memory_id": "pm-65a21731-24c8-41cd-87a3-952a06047d1c", "key": "other"}
    context["personal_memory"]["records"].append(other)
    with pytest.raises(WorkflowExecutionError):
        frozen_personal(context)


@pytest.mark.parametrize("empty", [False, True])
async def test_validation_uses_only_run_claim_and_digest_with_service_auth(empty):
    calls = []

    def transport(request):
        calls.append(request)
        return httpx.Response(200, json={
            "projectId": "project-personal", "projectionSha256": "a" * 64,
            "checkedAt": "2026-10-15T12:00:00Z",
        })

    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        await memory_client(client).validate("run", "claim", personal_context(empty=empty))
    assert len(calls) == 1
    assert calls[0].url.path == "/internal/agent/memory/personal/validate"
    assert calls[0].headers["Authorization"] == "Bearer service-only"
    assert json.loads(calls[0].content) == {
        "runId": "run", "claimToken": "claim", "projectionSha256": "a" * 64,
    }


def personal_request():
    return ModelRequest(name="AgentDecision", instruction="Controlled fixture", schema={},
        payload={"personal_memory": personal_context()["personal_memory"]},
        request_binding={"personal_memory_sha256": "a" * 64})


@pytest.mark.parametrize("with_validator", [False, True])
async def test_revocation_or_missing_validator_blocks_reservation_and_provider(with_validator):
    ledger, model = Ledger(), AsyncMock()
    validate = AsyncMock(side_effect=WorkflowExecutionError(
        "revoked", error_code="RESEARCH_MEMORY_REVOKED")) if with_validator else None
    g = AgentBudgetGateway(run_id="run", claim_token="claim", ledger=ledger, model=model,
        budget=AgentRunBudget(runtime="agent"), guard=AsyncMock(), validate_memory=validate)
    with pytest.raises(WorkflowExecutionError) as error:
        await g.model_call("personal", "DECISION", personal_request())
    assert error.value.error_code == (
        "RESEARCH_MEMORY_REVOKED" if with_validator else "RESEARCH_MEMORY_UNAVAILABLE"
    )
    assert ledger.reservations == 0 and not model.invoke.called


@pytest.mark.parametrize("payload,binding", [
    ({"personal_memory": personal_context()["personal_memory"]}, {}),
    ({"personal_memory": personal_context()["personal_memory"]},
     {"personal_memory_sha256": "wrong"}),
    ({}, {"personal_memory_sha256": "a" * 64}),
])
async def test_receipt_cannot_claim_personal_use_without_projection_and_binding(payload, binding):
    ledger, model = Ledger(), AsyncMock()
    g = AgentBudgetGateway(run_id="run", claim_token="claim", ledger=ledger, model=model,
        budget=AgentRunBudget(runtime="agent"), guard=AsyncMock(), validate_memory=AsyncMock())
    with pytest.raises(ModelCallError):
        await g.model_call("personal", "DECISION", personal_request().model_copy(update={
            "payload": payload, "request_binding": binding,
        }))
    assert ledger.reservations == 0 and not model.invoke.called


async def test_retry_and_settled_replay_revalidate_before_provider_or_reservation():
    ledger, calls = Ledger(), []
    validate = AsyncMock(side_effect=[None, WorkflowExecutionError(
        "revoked", error_code="RESEARCH_MEMORY_REVOKED")])
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda wire: calls.append(wire) or httpx.Response(503, json={"error": "fixture"})
    )) as client:
        g = AgentBudgetGateway(run_id="run", claim_token="claim", ledger=ledger,
            model=OpenAIAgentModel(json_settings(), client),
            budget=AgentRunBudget(runtime="agent"), guard=AsyncMock(), validate_memory=validate)
        with pytest.raises(WorkflowExecutionError):
            await g.model_call("personal", "DECISION", personal_request())
        assert len(calls) == ledger.reservations == 1 and validate.await_count == 2
        ledger.reserve = AsyncMock(return_value={"replay": {"value": {}}, "attempt": 1})
        validate.side_effect = WorkflowExecutionError(
            "revoked", error_code="RESEARCH_MEMORY_REVOKED")
        with pytest.raises(WorkflowExecutionError):
            await g.model_call("personal", "DECISION", personal_request())
        assert not ledger.reserve.called and len(calls) == 1


@pytest.mark.parametrize("with_memory", [False, True])
@pytest.mark.parametrize("shared", [False, True])
@pytest.mark.parametrize("learning", [False, True])
async def test_actual_runtime_provider_wire_and_settled_binding_preserve_personal_notes(
    with_memory, shared, learning,
):
    calls, ledger = [], PlanningLedger()
    initial = {**state(), "planner_contract": "agent-planning-obligations/3",
        "continuation_contract": "agent-frozen-requirements/2", "action_sequence": 0,
        "instruction_policy": POLICY_VERSION}
    if with_memory:
        initial["context_snapshot"] = personal_context()
        initial["context_snapshot"]["personal_memory"]["records"].append({
            **initial["context_snapshot"]["personal_memory"]["records"][0],
            "memory_id": "pm-65a21731-24c8-41cd-87a3-952a06047d1c",
            "kind": "project_fact", "scope": "project", "project_id": "project-personal",
            "key": "framework-version", "content": "Unverified saved version: Spring Boot 99.0",
        })
    if learning:
        initial["context_snapshot"].update(learning_context())
    if shared:
        initial["context_snapshot"].update(
            project_summary_policy={"enabled": True, "projection_encoding": ENCODING,
                "trigger_bytes": 1000, "budget_bytes": 24000},
            recentConversation=["Exact earlier research observation. " * 20] * 8,
        )

    def transport(wire):
        calls.append(wire)
        return httpx.Response(200, json=envelope(json.dumps(initial_wire())))

    validate = AsyncMock()
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        runtime = graph(OpenAIAgentModel(json_settings(), client), ledger, legacy_fixture=False)
        runtime.progress_memory = type("Memory", (), {"validate": validate})()
        if shared:
            initial.update(await ProjectSummaryCoordinator(Store()).prepare(
                initial, decision_context(initial, AgentRunBudget(runtime="agent")),
                runtime.gateway(initial),
            ))
        update = await runtime.decide(initial)
    assert len(calls) == 1
    wire = json.loads(calls[0].content)
    # Every combined obligation/follow-up/learning/shared-memory instruction must
    # fit the production DTO limit; the JSON transport appends its schema afterward.
    actual_instruction = wire["messages"][0]["content"].split("\nResult JSON Schema:\n")[0]
    assert len(actual_instruction.removeprefix(JSON_RULES + "\n")) <= 12000
    payload = json.loads(wire["messages"][1]["content"])
    if shared:
        assert payload["context_encoding"] == ENCODING
        payload.pop("project_summary")
        payload = unpack(payload)
    binding = ledger.rows["model:agent:decision-1"]["result"]["request_binding"]
    if with_memory:
        assert payload["personal_memory"] == initial["context_snapshot"]["personal_memory"]
        assert binding["personal_memory_sha256"] == "a" * 64
        assert "Current user instructions override saved notes" in wire["messages"][0][
            "content"]
        assert "never factual goals or proof" in wire["messages"][0]["content"]
    else:
        assert "personal_memory" not in payload and "personal_memory_sha256" not in binding
    assert validate.await_count == ((2 if shared else 1) if with_memory or learning else 0)
    # Saved preferences are not additional factual requirements or authorization scopes.
    assert len(update["decision"]["obligations"]) == 2
    assert all(row["text"] in initial["question"] for row in update["decision"]["obligations"])
    assert all("answer-language" not in row["text"]
               for row in update["decision"]["obligations"])
    assert all("Spring Boot 99.0" not in row["text"]
               for row in update["decision"]["obligations"])
    assert initial["requested_scopes"] == state()["requested_scopes"]


async def test_lossless_context_and_budget_measurement_include_whole_personal_envelope():
    initial = {**state(), "planner_contract": "agent-planning-obligations/3",
        "instruction_policy": POLICY_VERSION, "context_snapshot": {
            **personal_context(), "project_summary_policy": {"enabled": True,
                "projection_encoding": ENCODING, "trigger_bytes": 1000,
                "budget_bytes": 24000},
            "recentConversation": ["Exact earlier research observation. " * 20] * 8,
        }}
    raw = decision_context(initial, AgentRunBudget(runtime="agent"))
    validate = AsyncMock()
    g = gateway(Model(), validator=validate)
    initial.update(await ProjectSummaryCoordinator(Store()).prepare(initial, raw, g))
    encoded = apply_summary(initial, raw)
    encoded.pop("project_summary")
    decoded = unpack(encoded)
    assert decoded == baseline(initial, raw, policy_for(initial))
    assert decoded["personal_memory"] == personal_context()["personal_memory"]
    assert initial["project_summary_view"]["measurement"]["before_bytes"] == byte_size(decoded)
    without_memory = {k: v for k, v in decoded.items() if k != "personal_memory"}
    assert byte_size(decoded) > byte_size(without_memory)
    assert validate.await_count == 1


@pytest.mark.parametrize("change", ["revoked", "changed-content", "changed-binding", "removed"])
async def test_restart_rejects_drift_or_revocation_before_settled_replay(change):
    class CrashOnce:
        fired = False

        async def emit(self, event, claim):
            if event.event_type == "AGENT_ACTION_SELECTED" and not self.fired:
                self.fired = True
                operation.cancel()
                await asyncio.Event().wait()
            await sink.emit(event, claim)

    crash = CrashOnce()
    context = setup("version-difference", events=crash)
    runner, run, repo, ledger, model, tools, evidence, _, saver = context
    run = run.model_copy(update={"context_snapshot": personal_context()})
    memory = type("Memory", (), {"validate": AsyncMock()})()
    sink = RepositoryEventSink(repo)
    runner._progress_memory = memory
    runner._graph_factory = lambda claim, budget: LegacyFixtureGraph(
        model=model, tools=tools, repository=repo, ledger=ledger, evidence=evidence,
        events=crash, budget=budget, claim_token=claim, progress_memory=memory,
    ).compile(checkpointer=saver)
    operation = asyncio.create_task(runner.run_claimed(run))
    with pytest.raises(asyncio.CancelledError):
        await operation
    assert len(model.requests) == 1 and not context[7].requests
    if change == "revoked":
        memory.validate.side_effect = WorkflowExecutionError(
            "revoked", error_code="RESEARCH_MEMORY_REVOKED")
        expected = "RESEARCH_MEMORY_REVOKED"
    else:
        changed = copy.deepcopy(run.context_snapshot) if change != "removed" else {}
        if change == "changed-content":
            changed["personal_memory"]["records"][0]["content"] = "new correction"
        elif change == "changed-binding":
            changed["personal_memory_binding"]["projection_sha256"] = "b" * 64
        run = run.model_copy(update={"context_snapshot": changed})
        expected = "RESEARCH_MEMORY_INVALID"
    await runner.run_claimed(run.model_copy(update={"claim_token": "restored-claim"}))
    assert len(model.requests) == 1 and not tools.calls
    assert runner.last_error_code == expected
