"""Engineering reasoning is explicitly frozen, budgeted and never retained as memory text."""
import copy
import hashlib
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from pydantic import ValidationError

from deepresearch_workflow.agent_budget import AgentBudgetGateway, SqlAgentLedger
from deepresearch_workflow.agent_model import OpenAIAgentModel
from deepresearch_workflow.agent_protocol import AgentRunBudget, ModelRequest
from deepresearch_workflow.graph import RunBudgetExceededError, WorkflowExecutionError

from .test_agent_identity import Ledger
from .test_agent_json_transport import envelope, json_settings

CANARY = 'PRIVATE_REASONING_MUST_NEVER_ENTER_MEMORY_OR_RECEIPTS'


def request(policy='project-reasoning-high/1'):
    adaptive = ({'project_reasoning_effort': 'low'}
                if policy == 'project-reasoning-adaptive/1' else {})
    return ModelRequest(name='AgentDecision', instruction='Return JSON.', payload={},
        schema={'type': 'object'}, max_output_tokens=8192, request_binding={
            'instruction_policy': 'agent-obligation-instruction/4',
            'memory_reliability_policy': 'memory-reliability/10',
            'context_encoding': 'shared-context-values/1',
            'project_operation_contract': 'project-operation/1',
            'project_reasoning_policy': policy, **adaptive})


def initial_adaptive_request():
    value = request('project-reasoning-adaptive/1')
    return value.model_copy(update={'request_binding': {**value.request_binding,
        'planner_contract': 'agent-planning-obligations/3',
        'project_initial_planning_policy': 'project-initial-planning/1',
        'project_planning_phase': 'initial_partition',
        'project_model_recovery': 'project-format-recovery/3'}})


@pytest.mark.parametrize('phase,error,stage', [
    ('initial_partition', 'schema_validation', 'result_schema'),
    ('initial_partition', 'result_json', None),
    ('continuation', 'output_truncated', None),
])
def test_other_repairs_keep_exact_provider_wire_and_identity_under_new_policy(phase, error, stage):
    from deepresearch_workflow.agent_decision_repair import NO_THINKING_POLICY, build_repair

    original = initial_adaptive_request()
    original.request_binding['project_planning_phase'] = phase
    failure = {'failure_kind': 'SCHEMA', 'error_class': error, 'validation_stage': stage,
               'retryable': False}
    key = 'model:agent:decision-1'
    _, old = build_repair(original, failure, key)
    _, fresh = build_repair(original, failure, key, decision_repair_policy=NO_THINKING_POLICY)
    adapter = OpenAIAgentModel(json_settings(), None)
    before, after = adapter.prepare(old), adapter.prepare(fresh)
    assert before == after
    assert json.loads(after.wire)['thinking'] == {'type': 'enabled'}


@pytest.mark.parametrize(
    "changed",
    [
        "missing_repair",
        "wrong_digest",
        "foreign_key",
        "wrong_phase",
        "different_failure",
        "missing_native_role",
        "wrong_policy",
        "check",
    ],
)
async def test_forged_truncation_repair_marker_fails_before_admission(changed):
    from deepresearch_workflow.agent_decision_repair import NO_THINKING_POLICY, build_repair

    key = 'model:agent:decision-1'
    failure = {'failure_kind': 'SCHEMA', 'error_class': 'output_truncated', 'retryable': False}
    _, repaired = build_repair(initial_adaptive_request(), failure, key,
                              decision_repair_policy=NO_THINKING_POLICY)
    with pytest.raises(ValueError):
        build_repair(repaired, failure, key, decision_repair_policy=NO_THINKING_POLICY)
    forged = repaired.model_copy(deep=True)
    binding = forged.request_binding
    if changed == 'missing_repair':
        binding.pop('decision_format_repair')
    elif changed == 'wrong_digest':
        binding['repair_failure_sha256'] = '0' * 64
    elif changed == 'foreign_key':
        binding['repair_of'] = 'model:agent:check-0'
    elif changed == 'wrong_phase':
        binding['project_planning_phase'] = 'continuation'
    elif changed == 'different_failure':
        forged.payload['decision_format_repair']['failure'] = {'error_class': 'result_json'}
    elif changed == 'missing_native_role':
        binding.pop('memory_reliability_policy')
    elif changed == 'wrong_policy':
        binding['project_decision_repair_policy'] = 'foreign/1'
    else:
        forged = ModelRequest(
            name="EvidenceCheck",
            instruction="Return JSON.",
            payload=forged.payload,
            schema={"type": "object"},
            request_binding={"project_decision_repair_policy": NO_THINKING_POLICY},
        )

    ledger = Ledger()
    provider = AsyncMock(side_effect=AssertionError('Unauthorized request sent'))
    gateway = AgentBudgetGateway(
        run_id="unit",
        claim_token="unit",
        ledger=ledger,
        budget=AgentRunBudget(runtime="agent", projectEngineering=True),
        model=OpenAIAgentModel(json_settings(), SimpleNamespace(request=provider)),
        guard=AsyncMock(),
    )
    with pytest.raises(WorkflowExecutionError) as caught:
        await gateway.model_call(
            key + "-repair-1", "CHECK" if changed == "check" else "DECISION", forged
        )
    assert caught.value.error_code == 'MODEL_SCHEMA_INVALID'
    assert ledger.reservations == 0 and not provider.await_count


def test_only_a_frozen_engineering_decision_gets_the_larger_output_and_explicit_effort():
    value = request()
    adapter = OpenAIAgentModel(json_settings(), None)
    prepared = adapter.prepare(value)
    body = json.loads(prepared.wire)
    assert body['thinking'] == {'type': 'enabled'} and body['reasoning_effort'] == 'high'
    assert body['max_tokens'] == 8192 and prepared.timeout_seconds == 90.0
    assert 'tools' not in body  # No private reasoning needs replay across function-call messages.
    # Witness from the frozen pre-low adapter, including the original identity bytes.
    assert (
        hashlib.sha256(prepared.wire).hexdigest()
        == "34f8b61ffd23e7ce36e3843a079e52cdc88998e155c60b2efddf1f0fc88d9c9d"
    )
    assert (
        hashlib.sha256(prepared.identity).hexdigest()
        == "f8c662810dae90652644e4dd7a2aba00505ae13837e7c85368f6a23c9fde105e"
    )
    for field in ['project_operation_contract', 'project_reasoning_policy']:
        raw = value.model_dump(by_alias=True)
        raw['request_binding'].pop(field)
        with pytest.raises(ValidationError):
            ModelRequest.model_validate(raw)
    raw = value.model_dump(by_alias=True)
    raw.update(name='EvidenceCheck')
    with pytest.raises(ValidationError):
        ModelRequest.model_validate(raw)
    legacy = ModelRequest(name='AgentDecision', instruction='Return JSON.', payload={},
                          schema={'type': 'object'})
    body = json.loads(adapter.prepare(legacy).wire)
    assert body['thinking'] == {'type': 'disabled'} and 'reasoning_effort' not in body


@pytest.mark.parametrize('engineering', [True, False])
@pytest.mark.parametrize('policy', ['project-reasoning-high/1', 'project-reasoning-low/1',
                                  'project-reasoning-adaptive/1'])
async def test_reasoning_usage_is_counted_once_and_content_is_not_saved(engineering, policy):
    calls, ledger = [], Ledger()
    def transport(sent):
        calls.append(sent)
        result = envelope('{}', usage={'prompt_tokens': 41, 'completion_tokens': 130,
                                      'completion_tokens_details': {'reasoning_tokens': 120}})
        result['choices'][0]['message']['reasoning_content'] = CANARY
        return httpx.Response(200, json=result)
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        gateway = AgentBudgetGateway(run_id='unit', claim_token='unit',
            budget=AgentRunBudget(runtime='agent', projectEngineering=engineering), ledger=ledger,
            model=OpenAIAgentModel(json_settings(), client), guard=AsyncMock())
        if not engineering:
            with pytest.raises(WorkflowExecutionError):
                await gateway.model_call('decision', 'DECISION', request(policy))
            assert not calls and ledger.reservations == 0
        else:
            result = await gateway.model_call('decision', 'DECISION', request(policy))
            assert result.output_tokens == 130 and result.input_tokens == 41
            assert len(calls) == 1 and ledger.reservations == 1
            assert CANARY not in json.dumps(result.model_dump())
            assert CANARY not in json.dumps(ledger.receipts)


@pytest.mark.parametrize('phase', ['continuation', 'initial_partition', 'format_repair'])
def test_new_frozen_low_policy_changes_effort_without_changing_limits_or_inputs(phase):
    from deepresearch_workflow.agent_decision_repair import build_repair

    value = request('project-reasoning-low/1')
    if phase == 'initial_partition':
        value = value.model_copy(
            update={
                "request_binding": {
                    **value.request_binding,
                    "project_initial_planning_policy": "project-initial-planning/1",
                    "project_planning_phase": phase,
                }
            }
        )
    elif phase == 'format_repair':
        _, value = build_repair(value, {
            'failure_kind': 'SCHEMA', 'error_class': 'result_json', 'retryable': False,
        }, 'model:agent:decision-2')
    before = copy.deepcopy(value)
    adapter = OpenAIAgentModel(json_settings(), None)
    prepared = adapter.prepare(value)
    body = json.loads(prepared.wire)
    assert body['thinking'] == {'type': 'enabled'} and body['reasoning_effort'] == 'low'
    assert body['max_tokens'] == 8192 and prepared.timeout_seconds == 90.0
    assert json.loads(body['messages'][1]['content']) == value.payload
    assert value == before
    old = value.model_copy(update={'request_binding': {
        **value.request_binding, 'project_reasoning_policy': 'project-reasoning-high/1'}})
    assert adapter.prepare(old).identity != prepared.identity
    expected = 'low' if phase == 'initial_partition' else 'high'
    assert json.loads(adapter.prepare(old).wire)['reasoning_effort'] == expected


@pytest.mark.parametrize('field,value', [
    ('project_reasoning_policy', 'project-reasoning-low/99'),
    ('project_operation_contract', None),
    ('instruction_policy', 'agent-obligation-instruction/3'),
    ('memory_reliability_policy', 'memory-reliability/9'),
    ('context_encoding', None),
])
async def test_low_policy_still_requires_all_authorizations_before_reservation(field, value):
    raw = request('project-reasoning-low/1').model_dump(by_alias=True)
    binding = raw['request_binding']
    if value is None:
        binding.pop(field)
    else:
        binding[field] = value
    with pytest.raises(ValidationError):
        ModelRequest.model_validate(raw)
    # model_copy bypasses the DTO; the gateway must still reject before admission.
    forged = request('project-reasoning-low/1').model_copy(update={'request_binding': binding})
    ledger, calls = Ledger(), []
    async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda sent: calls.append(sent) or httpx.Response(500))) as client:
        gateway = AgentBudgetGateway(run_id='unit', claim_token='unit',
            budget=AgentRunBudget(runtime='agent', projectEngineering=True), ledger=ledger,
            model=OpenAIAgentModel(json_settings(), client), guard=AsyncMock())
        with pytest.raises(WorkflowExecutionError):
            await gateway.model_call('decision', 'DECISION', forged)
    assert ledger.reservations == 0 and not calls


def test_low_policy_cannot_be_selected_by_payload_or_another_model_role():
    value = ModelRequest(name='AgentDecision', instruction='Return JSON.',
        payload={'project_reasoning_policy': 'project-reasoning-low/1'}, schema={'type': 'object'})
    body = json.loads(OpenAIAgentModel(json_settings(), None).prepare(value).wire)
    assert body['thinking'] == {'type': 'disabled'} and 'reasoning_effort' not in body
    raw = request('project-reasoning-low/1').model_dump(by_alias=True)
    raw['name'] = 'EvidenceCheck'
    with pytest.raises(ValidationError):
        ModelRequest.model_validate(raw)


@pytest.mark.parametrize('updates', [
    {'model_name': 'deepseek-v4-flash'}, {'openai_base_url': 'https://api.deepseek.com/v1'},
    {'agent_result_transport': 'function_call'},
])
def test_new_low_native_decision_never_changes_route_identity_requirements(updates):
    from deepresearch_workflow.agent_model import AgentModelFailure
    settings = json_settings()
    for key, value in updates.items():
        setattr(settings, key, value)
    with pytest.raises(AgentModelFailure):
        OpenAIAgentModel(settings, None).prepare(request('project-reasoning-low/1'))


@pytest.mark.parametrize('policy,effort', [
    ('project-reasoning-low/1', None),
    ('project-reasoning-adaptive/1', 'low'), ('project-reasoning-adaptive/1', 'high')])
async def test_reasoning_full_8192_reservation_rejects_real_6385_remaining_boundary(policy, effort):
    # Execute real SqlAgentLedger admission arithmetic with fixed read-only row fixtures.
    budget = AgentRunBudget(runtime='agent', projectEngineering=True, maxOutputTokens=65536)

    def cursor(row):
        return SimpleNamespace(fetchone=AsyncMock(return_value=row))

    conn = SimpleNamespace(execute=AsyncMock(side_effect=[cursor({'active': True}), cursor(None)]))
    @asynccontextmanager
    async def connection(): yield conn
    conn.transaction = connection
    repo = SimpleNamespace(pool=SimpleNamespace(connection=connection),
        _lock_active_budget_run=AsyncMock(return_value=budget))
    ledger = SqlAgentLedger(repo)
    ledger._totals = AsyncMock(return_value={
        'model_calls': 25, 'tool_calls': 29, 'decision_steps': 25,
        'input_charged': 1, 'output_charged': 59151})
    # Isolate the output boundary from the default non-engineering call-count caps.
    budget = budget.model_copy(update={'max_model_calls': 64, 'max_tool_calls': 48,
                                     'max_decision_steps': 56})
    repo._lock_active_budget_run.return_value = budget
    calls = []
    async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda sent: calls.append(sent) or httpx.Response(500))) as client:
        gateway = AgentBudgetGateway(run_id='unit', claim_token='unit', budget=budget,
            ledger=ledger, model=OpenAIAgentModel(json_settings(), client), guard=AsyncMock())
        value = request(policy)
        if effort is not None:
            value = value.model_copy(update={'request_binding': {
                **value.request_binding, 'project_reasoning_effort': effort}})
        with pytest.raises(RunBudgetExceededError):
            await gateway.model_call('decision', 'DECISION', value)
    assert not calls and conn.execute.await_count == 2  # No INSERT or paid transport.


@pytest.mark.parametrize('policy', ['project-reasoning-high/1', 'project-reasoning-low/1'])
async def test_runtime_uses_persisted_policy_for_budgeted_continuation_without_migration(policy):
    from deepresearch_workflow.agent_decision_instruction import POLICY_VERSION

    from .test_decision_contract import context, continuation_wire
    from .test_decision_format_repair_runtime import Replies

    runtime, _, _, _, state = await context(POLICY_VERSION)
    state['decision_steps'] += 1
    state["context_snapshot"].update(
        memory_reliability_policy="memory-reliability/10",
        project_summary_policy={"enabled": False, "projection_encoding": "shared-context-values/1"},
        code_workspace_binding={
            "workspace_id": "owned",
            "operation_contract": "project-operation/1",
            "permission_mode": "inspect",
            "reasoning_policy": policy,
        },
    )
    state['requested_scopes'].append('run_verification')
    runtime.budget = AgentRunBudget(runtime='agent', projectEngineering=True)
    runtime.model = Replies(continuation_wire(state))
    before = copy.deepcopy(state['context_snapshot'])
    await runtime.decide(state)
    sent = runtime.model.calls[0]
    assert sent.max_output_tokens == 8192
    assert sent.request_binding['project_reasoning_policy'] == policy
    assert state['context_snapshot'] == before
    body = json.loads(OpenAIAgentModel(json_settings(), None).prepare(sent).wire)
    assert body['reasoning_effort'] == ('high' if policy.endswith('high/1') else 'low')


def test_project_wire_encoding_is_lossless_and_native_oversize_is_rejected_before_transport():
    from deepresearch_workflow.agent_model import AgentModelFailure
    adapter = OpenAIAgentModel(json_settings(), None)
    original = request().model_copy(update={'payload': {'rows': [
        {'field': '真实来源', 'value': i, 'limits': ['keep original facts', 'keep gaps']}
        for i in range(250)]}})
    compact = original.model_copy(update={'request_binding': {
        **original.request_binding, 'project_wire_policy': 'project-wire-budget/1'}})
    old, new = adapter.prepare(original), adapter.prepare(compact)
    assert len(new.wire) < len(old.wire)
    assert json.loads(json.loads(old.wire)['messages'][1]['content']) == original.payload
    assert json.loads(json.loads(new.wire)['messages'][1]['content']) == original.payload
    too_large = compact.model_copy(update={'payload': {'large': 'X' * 131072}})
    with pytest.raises(AgentModelFailure) as failure:
        adapter.prepare(too_large)
    assert failure.value.error_class == 'request_oversized'


async def test_oversize_request_never_reserves_a_paid_call_or_reaches_the_provider():
    from deepresearch_workflow.graph import ModelCallError
    calls, ledger = [], Ledger()
    async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda sent: calls.append(sent) or httpx.Response(500))) as client:
        gateway = AgentBudgetGateway(run_id='unit', claim_token='unit',
            budget=AgentRunBudget(runtime='agent',projectEngineering=True), ledger=ledger,
            model=OpenAIAgentModel(json_settings(),client), guard=AsyncMock())
        value = request().model_copy(update={'payload': {'large': 'X' * 131072}})
        with pytest.raises(ModelCallError) as failure:
            await gateway.model_call('decision','DECISION',value)
        assert failure.value.error_class == 'request_oversized'
        assert calls == [] and ledger.reservations == 0


def test_experimental_code_authoring_is_scoped_to_a_new_native_project_decision():
    from deepresearch_workflow.verification_instruction import EXPERIMENTAL_CODE_PREAMBLE
    adapter=OpenAIAgentModel(json_settings(),None)
    legacy=request()
    enhanced=legacy.model_copy(update={'request_binding':{**legacy.request_binding,
        'project_implementation_policy':'project-experimental-code/1'}})
    body=json.loads(adapter.prepare(enhanced).wire)
    assert body['messages'][0]['content'].startswith(EXPERIMENTAL_CODE_PREAMBLE)
    assert 'never claim success before' in body['messages'][0]['content']
    assert 'SAME protected project tests' in body['messages'][0]['content']
    assert EXPERIMENTAL_CODE_PREAMBLE not in json.loads(adapter.prepare(legacy).wire)[
        'messages'][0]['content']
    unrelated=enhanced.model_copy(update={'request_binding':{key:value for key,value in
        enhanced.request_binding.items() if key!='project_operation_contract'}})
    assert EXPERIMENTAL_CODE_PREAMBLE not in json.loads(adapter.prepare(unrelated).wire)[
        'messages'][0]['content']
