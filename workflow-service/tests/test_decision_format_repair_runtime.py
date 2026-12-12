"""Controlled /6 planning format recovery, never a live-success measurement."""

import copy
import hashlib
import json
from unittest.mock import AsyncMock

import httpx
import pytest

from deepresearch_workflow.agent_budget import canonical
from deepresearch_workflow.agent_decision_instruction import POLICY_VERSION
from deepresearch_workflow.agent_model import AgentModelFailure
from deepresearch_workflow.agent_protocol import ModelResult
from deepresearch_workflow.graph import ModelCallError, WorkflowExecutionError

from .test_decision_contract import context, continuation_wire
from .test_investigation_retry_reference import Backend, frozen_retry


class ClassifiedLedger:
    """Delegate real gateway accounting to the existing receipt-fence substitute."""

    def __init__(self, ledger):
        self.ledger = ledger
        self.kinds = {}

    def __getattr__(self, key):
        return getattr(self.ledger, key)

    async def reserve(self, run, claim, key, kind, purpose, *args):
        self.kinds[key] = kind, purpose
        return await self.ledger.reserve(run, claim, key, kind, purpose, *args)

    async def recorded_schema_failure(self, run, claim, key, purpose):
        row = self.ledger.rows.get(key)
        if (not row or row["status"] != "UNKNOWN"
                or self.kinds.get(key) != ("MODEL", purpose)):
            return None
        return {"request_hash": row["digest"],
                "failure": row.get("usage", {}).get("model_failure")}


class Replies:
    def __init__(self, *values):
        self.values, self.calls = list(values), []

    async def invoke(self, request):
        self.calls.append(request)
        value = self.values.pop(0)
        if isinstance(value, Exception):
            raise value
        return ModelResult(value=copy.deepcopy(value), input_tokens=41, output_tokens=17)


async def setup(policy="memory-reliability/6"):
    runtime, ledger, _, _, value = await context(POLICY_VERSION)
    runtime.ledger = ClassifiedLedger(ledger)
    value["context_snapshot"].update(memory_reliability_policy=policy,
        project_summary_policy={"projection_encoding": "shared-context-values/1"})
    value["decision_steps"] += 1  # context() already settled this next decision once.
    good = continuation_wire(value)
    bad = {**good, "action": "check_claims", "task_id": value["tasks"][0]["task_id"],
           "gaps": [], "claims": [{"text": "Received oversized array",
               "criterion_id": value["tasks"][0]["criteria"][0]["criterion_id"],
               "requirement_id": value["requirement_bindings"][0]["requirement_id"]}] * 5}
    return runtime, ledger, value, bad, good


async def test_initial_partition_truncation_repairs_with_same_schema_and_replays_across_lease():
    from langgraph.checkpoint.memory import MemorySaver

    from deepresearch_workflow.agent_decision_repair import NO_THINKING_POLICY
    from deepresearch_workflow.agent_model import OpenAIAgentModel
    from deepresearch_workflow.agent_obligations import CONTINUATION_VERSION, PLANNER_VERSION
    from deepresearch_workflow.checkpoint_codec import checkpoint_serializer
    from deepresearch_workflow.graph import StaleClaimError

    from .test_agent_first_planning import PlanningLedger, graph
    from .test_agent_first_planning import state as initial_state
    from .test_agent_json_transport import envelope, json_settings
    from .test_obligation_alignment import initial_wire

    ledger = PlanningLedger()
    runtime = graph(None, ClassifiedLedger(ledger), legacy_fixture=False)
    runtime.budget = runtime.budget.model_copy(update={"project_engineering": True})
    state = initial_state()
    state.update(planner_contract=PLANNER_VERSION, continuation_contract=CONTINUATION_VERSION,
                 instruction_policy=POLICY_VERSION, action_sequence=0)
    state["requested_scopes"].append("run_verification")
    state["context_snapshot"].update(
        memory_reliability_policy="memory-reliability/10",
        project_summary_policy={"projection_encoding": "shared-context-values/1", "enabled": False},
        code_workspace_binding={
            "workspace_id": "owned",
            "operation_contract": "project-operation/1",
            "operation_schema_policy": "project-operation-inputs/2",
            "permission_mode": "inspect",
            "reasoning_policy": "project-reasoning-adaptive/1",
            "wire_policy": "project-wire-budget/4",
            "initial_planning_policy": "project-initial-planning/1",
            "model_recovery": "project-format-recovery/3",
            "decision_repair_policy": NO_THINKING_POLICY,
        },
    )
    good = {
        **initial_wire(),
        "action": "project_operation",
        "project_operation": {"operation": "open"},
    }
    sent, reservations = [], []
    original_key = "model:agent:decision-1"
    repair_key = original_key + "-repair-1"

    def provider(request):
        sent.append((request.content, request.extensions["timeout"]["read"]))
        response = envelope(canonical(good), usage={"prompt_tokens": 41, "completion_tokens": 7})
        if len(sent) == 1:
            response["choices"][0]["finish_reason"] = "length"
            response["usage"]["completion_tokens"] = 8192
        return httpx.Response(200, json=response)

    reserve, settle = ledger.reserve, ledger.settle

    async def record_reserve(run, claim, key, kind, purpose, digest, input_cap, output_cap, budget):
        if key not in ledger.rows:
            reservations.append((key, kind, purpose, digest, input_cap, output_cap))
        return await reserve(run, claim, key, kind, purpose, digest, input_cap, output_cap, budget)

    async def lose_lease(*args, **kwargs):
        await settle(*args, **kwargs)
        if args[2] == repair_key:
            raise StaleClaimError("after repair settlement, before decision checkpoint")

    ledger.reserve, ledger.settle = record_reserve, lose_lease
    saver = MemorySaver(serde=checkpoint_serializer())
    config = {"configurable": {"thread_id": state["run_id"]}}
    async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
        runtime.model = OpenAIAgentModel(json_settings(), client)
        await runtime.compile(checkpointer=saver, interrupt_after=["compress"]).ainvoke(
            state, config
        )
        compiled = runtime.compile(checkpointer=saver, interrupt_after=["decide"])
        with pytest.raises(StaleClaimError):
            await compiled.ainvoke(None, config)
        assert (await compiled.aget_state(config)).next == ("decide",)
        original, repaired = (ledger.rows[key] for key in (original_key, repair_key))
        assert original["status"] == "UNKNOWN" and repaired["status"] == "SETTLED"
        assert original["usage"]["model_failure"]["error_class"] == "output_truncated"
        assert original["usage"]["model_failure"]["retryable"] is False
        assert (
            original["usage"]["output_tokens"] == 8192 and repaired["usage"]["output_tokens"] == 7
        )
        receipt_binding = repaired["result"]["request_binding"]
        assert receipt_binding["project_decision_repair_policy"] == NO_THINKING_POLICY
        assert receipt_binding["provider_request_sha256"] == repaired["digest"]
        assert receipt_binding["provider_wire_sha256"] == hashlib.sha256(sent[1][0]).hexdigest()
        before = copy.deepcopy(ledger.rows)
        runtime.claim_token = "new-truncation-repair-lease"
        await compiled.ainvoke(None, config)
        recovered = (await compiled.aget_state(config)).values

    assert recovered["decision"] == good and not recovered["evidence"]
    assert recovered["decision_receipt_key"] == repair_key
    assert ledger.rows == before and len(reservations) == len(sent) == 2
    for entry, (wire, timeout) in zip(reservations, sent, strict=True):
        assert entry[1:3] == ("MODEL", "DECISION")
        assert entry[4:] == (len(wire) + 1024, 8192) and timeout == 90.0
    first, repair = (json.loads(wire) for wire, _ in sent)
    assert first["thinking"] == {"type": "enabled"} and first["reasoning_effort"] == "low"
    assert repair["thinking"] == {"type": "disabled"} and "reasoning_effort" not in repair
    assert (
        first["messages"][0] == repair["messages"][0]
        and first["max_tokens"] == repair["max_tokens"]
    )
    old_payload, new_payload = (
        json.loads(body["messages"][1]["content"]) for body in (first, repair)
    )
    assert new_payload.pop("decision_format_repair")["failure"] == {
        "error_class": "output_truncated"
    }
    assert (
        old_payload == new_payload and "decision_repair_policy" not in old_payload["code_workspace"]
    )


@pytest.mark.parametrize("policy", ["memory-reliability/6", "memory-reliability/7"])
async def test_one_received_schema_repair_is_separately_accounted_and_replays_without_new_model(
    policy,
):
    runtime, ledger, value, bad, good = await setup(policy)
    model = runtime.model = Replies(bad, good)
    before = copy.deepcopy(value)
    existing = set(ledger.rows)
    result = await runtime.decide(value)
    keys = set(ledger.rows) - existing
    assert len(keys) == len(model.calls) == 2
    original_key = f"model:agent:decision-{value['decision_steps'] + 1}"
    repair_key, = keys - {original_key}
    assert ledger.rows[original_key]["status"] == "UNKNOWN"
    assert ledger.rows[repair_key]["status"] == "SETTLED"
    assert ledger.rows[original_key]["usage"]["output_tokens"] == 17
    assert ledger.rows[repair_key]["usage"]["output_tokens"] == 17
    assert model.calls[0].instruction == model.calls[1].instruction
    assert model.calls[0].result_schema == model.calls[1].result_schema
    assert model.calls[0].max_output_tokens == model.calls[1].max_output_tokens == 2048
    assert model.calls[0].result_schema["properties"]["claims"]["maxItems"] == 4
    assert model.calls[0].payload["original_requirements"] == (
        model.calls[1].payload["original_requirements"])
    assert model.calls[0].payload["evidence"] == model.calls[1].payload["evidence"]
    assert "decision_format_repair" in model.calls[1].payload
    assert result["decision"] == good
    replay = await runtime.decide(before)
    assert replay["decision"] == result["decision"] and len(model.calls) == 2
    assert set(ledger.rows) - existing == keys


async def test_second_format_failure_stops_with_both_unknown_receipts_no_third_attempt():
    runtime, ledger, value, bad, _ = await setup()
    runtime.model = Replies(bad, bad)
    old = set(ledger.rows)
    with pytest.raises(ModelCallError):
        await runtime.decide(value)
    keys = set(ledger.rows) - old
    assert len(keys) == len(runtime.model.calls) == 2
    assert all(ledger.rows[k]["status"] == "UNKNOWN" for k in keys)
    with pytest.raises(WorkflowExecutionError):
        await runtime.decide(copy.deepcopy(value))
    assert len(runtime.model.calls) == 2


@pytest.mark.parametrize("failure", [
    AgentModelFailure("transport_timeout", "TIMEOUT"),
    AgentModelFailure("transport_error", "PROVIDER"),
    AgentModelFailure("identity_validation", "SCHEMA"),
    AgentModelFailure("http_auth", "PROVIDER"),
])
async def test_uncertain_transport_identity_and_authorization_never_receive_format_repair(failure):
    runtime, ledger, value, _, good = await setup()
    runtime.model = Replies(failure, good)
    old = set(ledger.rows)
    with pytest.raises(ModelCallError):
        await runtime.decide(value)
    assert len(runtime.model.calls) == len(set(ledger.rows) - old) == 1


async def test_changed_frozen_requirements_are_semantic_rejection_not_a_format_retry():
    runtime, ledger, value, _, good = await setup()
    runtime.model = Replies({**good, "requirements_ref": "0" * 64}, good)
    old = set(ledger.rows)
    with pytest.raises(ModelCallError) as error:
        await runtime.decide(value)
    assert error.value.validation_stage == "planning_requirements"
    assert len(runtime.model.calls) == len(set(ledger.rows) - old) == 1


@pytest.mark.parametrize("policy", [f"memory-reliability/{i}" for i in range(1, 6)])
async def test_old_policies_keep_max_two_and_single_format_failure_without_repair(policy):
    runtime, ledger, value, bad, good = await setup(policy)
    runtime.model = Replies(bad, good)
    old = set(ledger.rows)
    with pytest.raises(ModelCallError):
        await runtime.decide(value)
    request, = runtime.model.calls
    assert request.max_output_tokens == 2048
    assert request.result_schema["properties"]["claims"]["maxItems"] == 2
    assert "decision_format_repair" not in canonical(request.payload)
    assert len(set(ledger.rows) - old) == 1


@pytest.mark.parametrize("policy", ["memory-reliability/6", "memory-reliability/7"])
async def test_whole_group_envelope_expands_exact_scope_and_retains_supported_siblings(policy):
    runtime, _, _, value, _, _ = await frozen_retry()
    previous = runtime.planning_context(value)
    value["context_snapshot"]["memory_reliability_policy"] = policy
    value["tasks"][0]["criteria"][0].update(status="resolved", gaps=[])
    before = copy.deepcopy(value)
    summary = runtime.planning_context(value)["current_work_summary"]
    row, = summary["retry_investigations"]
    assert row["retry_action"]["claims"] == row["retry_action"]["criterion_bindings"] == []
    parsed = runtime.planning_decision(row["retry_action"], value)
    assert len(parsed.claims) == len(value["packet"]["claim_specs"]) == 2
    assert {c.criterion_id for c in parsed.claims} == set(row["criterion_ids"])
    assert "including already-supported siblings" in summary["retry_group_policy"]
    assert value == before and value["tasks"][0]["status"] == "blocked"
    assert "retry_action" not in previous["current_work_summary"]["retry_investigations"][0]


async def test_failure_before_persisted_classification_cannot_authorize_repair():
    runtime, _, value, bad, good = await setup()
    runtime.model = Replies(bad, good)
    runtime.ledger.recorded_schema_failure = AsyncMock(return_value=None)
    with pytest.raises(ModelCallError):
        await runtime.decide(value)
    assert len(runtime.model.calls) == 1


async def test_v7_inherits_v6_request_bytes_and_replays_its_identical_decision_receipts():
    runtime, _, value, bad, good = await setup()
    runtime.model = Replies(bad, good)
    before = copy.deepcopy(value)
    selected = await runtime.decide(value)
    inherited = copy.deepcopy(before)
    inherited["context_snapshot"]["memory_reliability_policy"] = "memory-reliability/7"
    assert runtime.planning_context(inherited) == runtime.planning_context(before)
    assert (await runtime.decide(inherited))["decision"] == selected["decision"]
    assert len(runtime.model.calls) == 2  # identical original+repair request hashes replay


async def test_runtime_curates_only_unfrozen_text_keeps_raw_proposal_and_replays_same_check():
    runtime, ledger, value, _, _ = await setup()
    task = value["tasks"][0]
    by_criterion = {b["criterion_id"]: b["requirement_id"]
                    for b in value["requirement_bindings"]}
    proposed = [{"criterion_id": c["criterion_id"],
                 "requirement_id": by_criterion[c["criterion_id"]],
                 "text": "Requested fact " + str(i) + "; unsupported optional assertion"}
                for i, c in enumerate(task["criteria"])]
    value["decision"] = {**continuation_wire(value), "action": "check_claims", "gaps": [],
                         "task_id": task["task_id"], "claims": proposed}
    value["action_sequence"] += 1
    text = "Current originals establish the requested facts, not the optional assertions."
    value["evidence"] = [{"record_type": "Evidence", "run_id": value["run_id"],
        "evidence_id": "read-original", "availability": "available", "freshness": "fresh",
        "validity": "unassessed", "source": {"source_id": "current", "kind": "knowledge",
        "title": "Current original"}, "snapshot": {"text": text,
            "sha256": hashlib.sha256(text.encode()).hexdigest()}}]
    runtime.ledger.native_criterion_freeze = AsyncMock(return_value=[
        {"criterion_id": c["criterion_id"], "expected_claim": None, "expected_hash": None,
         "investigation": None} for c in task["criteria"]])
    runtime.ledger.settled_model_receipt = AsyncMock(return_value=None)
    runtime.evidence = Backend()
    runtime.model = Replies({"claims": {"0": "Requested fact 0", "1": "Requested fact 1"},
        "removed_optional_parts": {"0": ["unsupported optional assertion"],
                                   "1": ["unsupported optional assertion"]},
        "still_required_gaps": {"0": [], "1": []}})
    before = copy.deepcopy(value)
    selected = await runtime.act(value)
    claims = runtime.evidence.calls[-1][2]
    assert [c["text"] for c in claims] == ["Requested fact 0", "Requested fact 1"]
    scoped = runtime.evidence.calls[-1][0]
    assert [r["text"] for r in scoped["claim_references"]] == [c["text"] for c in claims]
    assert value["decision"] == before["decision"]  # original model proposal retained
    assert selected["observations"][-1]["draft_curation"]["trusted_as_evidence"] is False
    assert selected["tasks"][0]["status"] == "blocked"  # proposal is not verification
    assert runtime.model.calls[0].name == "ClaimDraftCuration"
    assert runtime.model.calls[0].max_output_tokens == 1024
    keys = set(ledger.rows)
    await runtime.act(copy.deepcopy(before))
    assert len(runtime.model.calls) == len(runtime.evidence.calls) == 1
    assert set(ledger.rows) == keys


async def test_initial_requirement_freeze_uses_successful_repair_receipt_not_failed_original():
    from deepresearch_workflow.agent_obligations import CONTINUATION_VERSION, PLANNER_VERSION
    from deepresearch_workflow.agent_question_segments import declaration_drafts
    from deepresearch_workflow.agent_requirements import freeze_requirements

    from .test_agent_first_planning import PlanningLedger, graph
    from .test_agent_first_planning import state as initial_state
    from .test_obligation_alignment import initial_wire

    ledger = PlanningLedger()
    model = Replies(AgentModelFailure('output_truncated', 'SCHEMA', input_tokens=11,
                                     output_tokens=17), initial_wire())
    runtime = graph(model, ClassifiedLedger(ledger), legacy_fixture=False)
    value = initial_state()
    value.update(planner_contract=PLANNER_VERSION, continuation_contract=CONTINUATION_VERSION,
                 instruction_policy=POLICY_VERSION, action_sequence=0)
    value['context_snapshot'].update(memory_reliability_policy='memory-reliability/6',
        project_summary_policy={'projection_encoding':'shared-context-values/1'})
    persisted = []
    async def save(*args):
        key = args[-1]
        receipt = ledger.rows[key]
        assert receipt['status'] == 'SETTLED'
        drafts = declaration_drafts(value['question'], receipt['result'])
        freeze_requirements(value['run_id'], value['question'], drafts, existing=args[2])
        persisted.append(key)
    runtime.ledger.save_requirements = save
    selected = await runtime.decide(value)
    assert selected['decision_receipt_key'] == 'model:agent:decision-1-repair-1'
    value.update(selected)
    await runtime.act(value)
    assert persisted == ['model:agent:decision-1-repair-1']
    assert ledger.rows['model:agent:decision-1']['status'] == 'UNKNOWN'


async def test_project_request_preflight_stop_preserves_existing_goals_and_checked_records():
    runtime, ledger, value, _, _ = await setup('memory-reliability/10')
    value['requested_scopes'].append('run_verification')
    value['context_snapshot']['code_workspace_binding']={
        'workspace_id':'owned','wire_policy':'project-wire-budget/1',
        'operation_contract':'project-operation/1'}
    gateway=runtime.gateway(value)
    gateway.model_call=AsyncMock(side_effect=ModelCallError(
        'model:oversize',attempt=0,failure_kind='SCHEMA',error_class='request_oversized',
        retryable=False))
    runtime.gateway=lambda _:gateway
    before=copy.deepcopy(value)
    existing=set(ledger.rows)
    result=await runtime.decide(value)
    assert result['decision']['action']=='stop_with_gaps'
    assert result['decision']['reason']=='REQUEST_CONTEXT_CAPACITY'
    assert set(ledger.rows)==existing and value==before
    assert '已核验结果' in result['decision']['gaps'][0]
    assert result.get('final_status')!='SUCCEEDED'
