"""Versioned byte/token admission, exact transport identity, unchanged task budgets."""
import copy
import hashlib
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from deepresearch_workflow import project_context_capacity as capacity
from deepresearch_workflow.agent_budget import AgentBudgetGateway, SqlAgentLedger
from deepresearch_workflow.agent_decision_repair import build_repair, repair_context_fits
from deepresearch_workflow.agent_identity import ENDPOINT, direct_identity_binding
from deepresearch_workflow.agent_model import AgentModelFailure, OpenAIAgentModel
from deepresearch_workflow.agent_protocol import AgentRunBudget, ModelRequest
from deepresearch_workflow.graph import (
    ModelCallError,
    RunBudgetExceededError,
    WorkflowExecutionError,
)
from deepresearch_workflow.project_summary import ProjectSummaryCoordinator, policy_for

from .test_agent_json_transport import envelope, json_settings
from .test_project_reasoning import request as reasoning_request
from .test_project_summary import Store


def bound_state():
    return {"context_snapshot": {"code_workspace_binding": {
        **capacity.STATE_REQUIREMENTS, "context_capacity_policy": capacity.POLICY},
        "project_summary_policy": {"enabled": True, "budget_bytes": capacity.SHARED_BYTES}}}


def request(text=""):
    value = reasoning_request("project-reasoning-adaptive/1")
    value = value.model_copy(update={"payload": {"source": text}, "request_binding": {
        **value.request_binding, "project_wire_policy": "project-wire-budget/4",
        "project_model_recovery": "project-format-recovery/3"}})
    return capacity.attach(value, bound_state())


def test_new_summary_bound_requires_exact_server_policy_and_preserves_old_limits():
    state = bound_state()
    before = copy.deepcopy(state)
    assert policy_for(state)["budget_bytes"] == 131072 and state == before
    for flag in (None, "unknown-policy"):
        old = copy.deepcopy(state)
        if flag is None:
            old["context_snapshot"]["code_workspace_binding"].pop("context_capacity_policy")
        else:
            old["context_snapshot"]["code_workspace_binding"]["context_capacity_policy"] = flag
        with pytest.raises(WorkflowExecutionError):
            policy_for(old)
        old["context_snapshot"]["project_summary_policy"]["budget_bytes"] = 81920
        assert policy_for(old)["budget_bytes"] == 81920
        original = reasoning_request()
        assert capacity.attach(original, old) is original


def test_new_summary_is_still_bounded_at_131072_bytes():
    state = bound_state()
    state["context_snapshot"]["project_summary_policy"]["budget_bytes"] = 131073
    with pytest.raises(WorkflowExecutionError) as failed:
        policy_for(state)
    assert failed.value.error_code == "PROJECT_SUMMARY_INVALID"


@pytest.mark.parametrize("field", capacity.STATE_REQUIREMENTS)
def test_frozen_new_policy_with_incompatible_state_fails_closed(field):
    state = bound_state()
    state["context_snapshot"]["code_workspace_binding"][field] = "wrong"
    with pytest.raises(WorkflowExecutionError) as failed:
        policy_for(state)
    assert failed.value.error_code == "CONTEXT_CAPACITY_POLICY_INVALID"


@pytest.mark.parametrize("field", capacity.REQUEST_REQUIREMENTS)
def test_dto_and_model_copy_cannot_use_a_bare_or_incomplete_capacity_flag(field):
    raw = request().model_dump(by_alias=True)
    raw["request_binding"].pop(field)
    with pytest.raises(ValidationError):
        ModelRequest.model_validate(raw)
    forged = request().model_copy(update={"request_binding": raw["request_binding"]})
    with pytest.raises(AgentModelFailure) as failed:
        OpenAIAgentModel(json_settings(), None).prepare(forged)
    assert failed.value.error_class == "request_encoding"


@pytest.mark.parametrize("name", ["EvidenceCheck", "ProjectContextSummary", "ClaimDraftCuration"])
def test_new_capacity_is_never_another_model_role(name):
    raw = request().model_dump(by_alias=True)
    raw["name"] = name
    with pytest.raises(ValidationError):
        ModelRequest.model_validate(raw)


def test_native_new_wire_exact_boundary_and_identity_decoder_share_the_same_limit():
    adapter = OpenAIAgentModel(json_settings(), None)
    overhead = len(adapter.prepare(request()).wire)
    value = request("x" * (capacity.WIRE_BYTES-overhead))
    before = value.model_dump(by_alias=True)
    prepared = adapter.prepare(value)
    assert len(prepared.wire) == 196608 and value.model_dump(by_alias=True) == before
    binding = direct_identity_binding(value, prepared, envelope("{}"), response_endpoint=ENDPOINT)
    assert binding["provider_wire_sha256"] == hashlib.sha256(prepared.wire).hexdigest()
    assert binding["provider_request_sha256"] == hashlib.sha256(prepared.identity).hexdigest()
    with pytest.raises(AgentModelFailure) as failed:
        adapter.prepare(request("x" * (capacity.WIRE_BYTES-overhead+1)))
    assert failed.value.error_class == "request_oversized"
    legacy = value.model_copy(
        update={
            "request_binding": {
                key: item
                for key, item in value.request_binding.items()
                if key != "project_context_capacity_policy"
            }
        }
    )
    with pytest.raises(AgentModelFailure) as failed:
        adapter.prepare(legacy)
    assert failed.value.error_class == "request_oversized"


def test_payload_flag_grants_nothing_and_unknown_request_flag_is_invalid():
    legacy = reasoning_request().model_copy(update={"payload": {
        "project_context_capacity_policy": capacity.POLICY, "source": "x" * 140000}})
    with pytest.raises(AgentModelFailure):
        OpenAIAgentModel(json_settings(), None).prepare(legacy)
    raw = request().model_dump(by_alias=True)
    raw["request_binding"]["project_context_capacity_policy"] = "unknown"
    with pytest.raises(ValidationError):
        ModelRequest.model_validate(raw)


@pytest.mark.parametrize(
    "updates",
    [
        {"model_name": "deepseek-v4-flash"},
        {"openai_base_url": "https://api.deepseek.com/v1"},
        {"agent_result_transport": "function_call"},
    ],
)
def test_new_capacity_never_weakens_the_official_native_route(updates):
    settings = json_settings()
    for key, value in updates.items():
        setattr(settings, key, value)
    with pytest.raises(AgentModelFailure):
        OpenAIAgentModel(settings, None).prepare(request("x" * 145000))


@pytest.mark.parametrize("name,contract", [
    ("EvidenceCheck", {"factual_coverage_encoding": "claim-factual-coverage-map/1"}),
    ("ProjectContextSummary", {"summary_contract": "project-context-summary/1"}),
])
def test_native_check_and_summary_keep_the_131072_wire_cap(name, contract):
    value = ModelRequest(
        name=name,
        instruction="fixture",
        payload={"source": "x" * 140000},
        schema={"type": "object"},
        request_binding={
            **contract,
            "memory_reliability_policy": "memory-reliability/10",
            "instruction_policy": "agent-obligation-instruction/4",
        },
    )
    with pytest.raises(AgentModelFailure) as failed:
        OpenAIAgentModel(json_settings(), None).prepare(value)
    assert failed.value.error_class == "request_oversized"


def test_repair_keeps_original_inputs_output_cap_and_new_bounded_context():
    value = request("x" * 145000)
    before = value.model_dump(by_alias=True)
    key, revised = build_repair(
        value,
        {"failure_kind": "SCHEMA", "retryable": False, "error_class": "result_json"},
        "model:agent:decision-1",
    )
    assert (
        key.endswith("-repair-1") and revised.max_output_tokens == value.max_output_tokens == 8192
    )
    assert (
        revised.payload["source"] == value.payload["source"]
        and value.model_dump(by_alias=True) == before
    )
    assert repair_context_fits(value, revised, {"enabled": True, "budget_bytes": 131072})
    assert len(OpenAIAgentModel(json_settings(), None).prepare(revised).wire) < 196608
    legacy = value.model_copy(
        update={
            "request_binding": {
                k: v
                for k, v in value.request_binding.items()
                if k != "project_context_capacity_policy"
            }
        }
    )
    assert not repair_context_fits(legacy, revised, {"enabled": True, "budget_bytes": 81920})


@pytest.mark.parametrize("delta,admitted", [(0, True), (1, False)])
def test_conservative_provider_context_uses_decimal_million_and_output_reserve(delta, admitted):
    value = request()
    assert capacity.PROVIDER_CONTEXT_TOKENS == 1000000
    assert (
        capacity.provider_context_admitted(value, 1000000 - value.max_output_tokens + delta)
        is admitted
    )
    assert not capacity.provider_context_admitted(value, True)


class BeforeReservation(Exception):
    pass


@pytest.mark.parametrize(
    "purpose,engineering", [("SUMMARY", True), ("CHECK", True), ("DECISION", False)]
)
async def test_gateway_rejects_forged_purpose_or_nonengineering_budget_before_reserving(
    purpose, engineering
):
    ledger = SimpleNamespace(reserve=AsyncMock())
    gateway = AgentBudgetGateway(run_id="unit", claim_token="unit", ledger=ledger,
        budget=AgentRunBudget(runtime="agent", projectEngineering=engineering),
        model=OpenAIAgentModel(json_settings(), None), guard=AsyncMock())
    with pytest.raises(ModelCallError):
        await gateway.model_call("decision", purpose, request())
    assert ledger.reserve.await_count == 0


async def test_gateway_reserves_full_wire_plus_1024_and_8192_without_changing_run_budget():
    value = request("x" * 145000)
    ledger = SimpleNamespace(reserve=AsyncMock(side_effect=BeforeReservation()))
    budget = AgentRunBudget(
        runtime="agent",
        projectEngineering=True,
        maxTokens=2400000,
        maxInputTokens=2000000,
        maxOutputTokens=65536,
        maxModelCalls=64,
        maxToolCalls=48,
        maxDecisionSteps=56,
    )
    before = budget.model_dump()
    adapter = OpenAIAgentModel(json_settings(), None)
    gateway = AgentBudgetGateway(run_id="unit", claim_token="unit", ledger=ledger, budget=budget,
        model=adapter, guard=AsyncMock())
    with pytest.raises(BeforeReservation):
        await gateway.model_call("decision", "DECISION", value)
    args = ledger.reserve.await_args.args
    assert args[6] == len(adapter.prepare(value).wire)+1024 and args[7] == 8192
    assert budget.model_dump() == before


async def test_provider_context_and_memory_revocation_both_precede_reservation(monkeypatch):
    value = request("x" * 145000)
    ledger = SimpleNamespace(reserve=AsyncMock())
    adapter = OpenAIAgentModel(json_settings(), None)
    gateway = AgentBudgetGateway(
        run_id="unit",
        claim_token="unit",
        ledger=ledger,
        budget=AgentRunBudget(runtime="agent", projectEngineering=True),
        model=adapter,
        guard=AsyncMock(),
    )
    maximum = len(adapter.prepare(value).wire)+1024+8192
    monkeypatch.setattr(capacity, "PROVIDER_CONTEXT_TOKENS", maximum-1)
    with pytest.raises(ModelCallError) as failure:
        await gateway.model_call("decision", "DECISION", value)
    assert failure.value.error_class == "request_oversized" and ledger.reserve.await_count == 0
    monkeypatch.setattr(capacity, "PROVIDER_CONTEXT_TOKENS", 1000000)
    value = value.model_copy(update={"payload": {**value.payload,
        "conversation_context": {"schema_version": "conversation-referents/2"}}})
    gateway.validate_memory = AsyncMock(
        side_effect=WorkflowExecutionError("revoked", error_code="RESEARCH_MEMORY_REVOKED")
    )
    with pytest.raises(WorkflowExecutionError) as failure:
        await gateway.model_call("decision", "DECISION", value)
    assert failure.value.error_code == "RESEARCH_MEMORY_REVOKED"
    assert gateway.validate_memory.await_count == 1 and ledger.reserve.await_count == 0


@pytest.mark.parametrize("exhausted", [None, "input", "output"])
async def test_real_sql_ledger_arithmetic_keeps_the_actual_token_budgets(exhausted):
    budget = AgentRunBudget(
        runtime="agent",
        projectEngineering=True,
        maxTokens=2400000,
        maxInputTokens=2000000,
        maxOutputTokens=65536,
        maxModelCalls=64,
        maxToolCalls=48,
        maxDecisionSteps=56,
    )
    adapter = OpenAIAgentModel(json_settings(), None)
    input_reserved = len(adapter.prepare(request("x" * 145000)).wire)+1024

    def cursor(row):
        return SimpleNamespace(fetchone=AsyncMock(return_value=row))

    conn = SimpleNamespace(
        execute=AsyncMock(side_effect=[cursor({"active": True}), cursor(None), cursor(None)])
    )

    @asynccontextmanager
    async def connection():
        yield conn
    conn.transaction = connection
    ledger = SqlAgentLedger(SimpleNamespace(pool=SimpleNamespace(connection=connection),
        _lock_active_budget_run=AsyncMock(return_value=budget)))
    totals = {"model_calls": 30, "tool_calls": 28, "decision_steps": 28,
        "input_charged": 753306, "output_charged": 54811}
    if exhausted == "input":
        totals["input_charged"] = 2000000-input_reserved+1
    elif exhausted == "output":
        totals["output_charged"] = 65536-8192+1
    ledger._totals = AsyncMock(return_value=totals)
    if exhausted:
        with pytest.raises(RunBudgetExceededError):
            await ledger.reserve(
                "unit",
                "unit",
                "decision",
                "MODEL",
                "DECISION",
                "hash",
                input_reserved,
                8192,
                budget,
            )
        assert conn.execute.await_count == 2
    else:
        result = await ledger.reserve(
            "unit", "unit", "decision", "MODEL", "DECISION", "hash", input_reserved, 8192, budget
        )
        assert result == {"replay": None, "attempt": 1} and conn.execute.await_count == 3


async def test_runtime_emits_capacity_only_from_frozen_state_and_validates_final_dto():
    from .test_decision_contract import context
    graph, _, _, _, state = await context("agent-obligation-instruction/4")
    binding = {
        **bound_state()["context_snapshot"]["code_workspace_binding"],
        "workspace_id": "owned",
        "permission_mode": "inspect",
        "reasoning_policy": "project-reasoning-adaptive/1",
    }
    state["context_snapshot"].update(
        memory_reliability_policy="memory-reliability/10",
        code_workspace_binding=binding,
        project_summary_policy={
            "enabled": True,
            "projection_encoding": "shared-context-values/1",
            "trigger_bytes": 1000,
            "budget_bytes": 131072,
        },
    )
    state["requested_scopes"].append("run_verification")
    graph.budget = AgentRunBudget(runtime="agent", projectEngineering=True)
    graph.progress_memory = SimpleNamespace(validate=AsyncMock())
    state.update(
        await ProjectSummaryCoordinator(Store()).prepare(
            state,
            graph.planning_context(state),
            SimpleNamespace(guard=AsyncMock(), validate_memory=AsyncMock(), claim_token="unit"),
        )
    )
    before = copy.deepcopy(state)
    sent = {}
    async def intercept(key, purpose, value, *args, **kwargs):
        sent["request"] = value
        raise BeforeReservation()
    graph.gateway = lambda _: SimpleNamespace(model_call=intercept)
    with pytest.raises(BeforeReservation):
        await graph.decide(state)
    value = sent["request"]
    ModelRequest.model_validate(value.model_dump(by_alias=True))
    assert value.request_binding["project_context_capacity_policy"] == capacity.POLICY
    assert value.max_output_tokens == 8192 and state == before
    assert len(OpenAIAgentModel(json_settings(), None).prepare(value).wire) <= 196608
