"""Server progress selects effort; all closure, identity and admission gates remain."""
import copy
import json
from unittest.mock import AsyncMock

import httpx
import pytest
from pydantic import ValidationError

from deepresearch_workflow.agent_budget import AgentBudgetGateway
from deepresearch_workflow.agent_decision_instruction import POLICY_VERSION
from deepresearch_workflow.agent_decision_repair import build_repair
from deepresearch_workflow.agent_model import AgentModelFailure, OpenAIAgentModel
from deepresearch_workflow.agent_protocol import AgentRunBudget, ModelRequest
from deepresearch_workflow.agent_runtime import ADAPTIVE_REASONING_POLICY, STAGNATION_GUIDANCE
from deepresearch_workflow.graph import StaleClaimError, WorkflowExecutionError

from .test_agent_identity import Ledger
from .test_agent_json_transport import json_settings
from .test_decision_contract import context, continuation_wire
from .test_decision_format_repair_runtime import Replies
from .test_project_reasoning import request


async def adaptive_runtime(count):
    runtime, ledger, _, _, state = await context(POLICY_VERSION)
    state['decision_steps'] += 1
    state['no_progress'] = count
    state['context_snapshot'].update(memory_reliability_policy='memory-reliability/10',
        project_summary_policy={'enabled': False, 'projection_encoding': 'shared-context-values/1'},
        code_workspace_binding={'workspace_id': 'owned',
            'operation_contract': 'project-operation/1',
            'permission_mode': 'inspect', 'reasoning_policy': ADAPTIVE_REASONING_POLICY})
    state['requested_scopes'].append('run_verification')
    runtime.budget = AgentRunBudget(runtime='agent', projectEngineering=True)
    runtime.model = Replies(continuation_wire(state))
    return runtime, ledger, state


@pytest.mark.parametrize('count,effort', [(0, 'low'), (1, 'high')])
async def test_server_checkpoint_progress_selects_one_existing_decision(count, effort):
    runtime, ledger, state = await adaptive_runtime(count)
    # These data fields cannot choose effort or spoof the persisted progress counter.
    state['project_reasoning_effort'] = 'low' if effort == 'high' else 'high'
    state['context_snapshot']['code_workspace_binding']['project_reasoning_effort'] = state[
        'project_reasoning_effort']
    state['context_snapshot']['no_progress'] = 1 - count
    before, receipts = copy.deepcopy(state), set(ledger.rows)
    first = await runtime.decide(state)
    assert len(runtime.model.calls) == 1
    sent = runtime.model.calls[0]
    assert sent.request_binding['project_reasoning_policy'] == ADAPTIVE_REASONING_POLICY
    assert sent.request_binding['project_reasoning_effort'] == effort
    prepared = OpenAIAgentModel(json_settings(), None).prepare(sent)
    body = json.loads(prepared.wire)
    assert body['thinking'] == {'type': 'enabled'} and body['reasoning_effort'] == effort
    assert body['max_tokens'] == 8192 and prepared.timeout_seconds == 90.0
    assert (STAGNATION_GUIDANCE in body['messages'][0]['content']) == (count == 1)
    assert first['decision_steps'] == state['decision_steps'] + 1
    assert state == before and len(set(ledger.rows) - receipts) == 1
    # Replay the same checkpoint settles nothing new and makes no new model invocation.
    assert (await runtime.decide(copy.deepcopy(before)))['decision'] == first['decision']
    assert len(runtime.model.calls) == 1 and len(set(ledger.rows) - receipts) == 1


@pytest.mark.parametrize('count', [2, 3])
async def test_two_no_progress_actions_still_stop_without_a_recovery_round(count):
    runtime, ledger, state = await adaptive_runtime(count)
    before, rows = copy.deepcopy(state), set(ledger.rows)
    result = await runtime.decide(state)
    assert result['decision']['action'] == 'stop_with_gaps'
    assert result['decision']['reason'] == 'NO_NEW_EVIDENCE'
    assert not runtime.model.calls and set(ledger.rows) == rows and state == before
    assert 'decision_steps' not in result


async def test_missing_progress_is_low_and_revoked_grant_prevents_escalation():
    runtime, ledger, state = await adaptive_runtime(0)
    state.pop('no_progress')
    await runtime.decide(state)
    assert runtime.model.calls[0].request_binding['project_reasoning_effort'] == 'low'
    runtime, ledger, state = await adaptive_runtime(1)
    rows = set(ledger.rows)
    runtime.guard = AsyncMock(side_effect=StaleClaimError('revoked'))
    with pytest.raises(StaleClaimError):
        await runtime.decide(state)
    assert not runtime.model.calls and set(ledger.rows) == rows


@pytest.mark.parametrize('count', [True, 1.0])
async def test_only_an_integer_checkpoint_count_can_escalate(count):
    runtime, _, state = await adaptive_runtime(count)
    await runtime.decide(state)
    assert runtime.model.calls[0].request_binding['project_reasoning_effort'] == 'low'


@pytest.mark.parametrize('effort', ['low', 'high'])
def test_format_repair_inherits_frozen_effort_and_limits_without_rerouting(effort):
    value = request(ADAPTIVE_REASONING_POLICY)
    value = value.model_copy(update={'request_binding': {
        **value.request_binding, 'project_reasoning_effort': effort}})
    _, repaired = build_repair(value, {
        'failure_kind': 'SCHEMA', 'error_class': 'result_json', 'retryable': False,
    }, 'model:agent:decision-2')
    assert repaired.request_binding['project_reasoning_effort'] == effort
    assert repaired.instruction == value.instruction
    assert repaired.result_schema == value.result_schema
    body = json.loads(OpenAIAgentModel(json_settings(), None).prepare(repaired).wire)
    assert body['reasoning_effort'] == effort and body['max_tokens'] == 8192
    assert repaired.max_output_tokens == value.max_output_tokens


@pytest.mark.parametrize('field,value', [
    ('project_reasoning_effort', None), ('project_reasoning_effort', 'medium'),
    ('project_reasoning_policy', 'project-reasoning-adaptive/99'),
    ('project_operation_contract', None), ('context_encoding', None),
    ('memory_reliability_policy', 'memory-reliability/9'),
    ('instruction_policy', 'agent-obligation-instruction/3'),
])
async def test_invalid_adaptive_binding_is_rejected_before_reservation_or_transport(field, value):
    valid = request(ADAPTIVE_REASONING_POLICY)
    raw = valid.model_dump(by_alias=True)
    if value is None:
        raw['request_binding'].pop(field)
    else:
        raw['request_binding'][field] = value
    with pytest.raises(ValidationError):
        ModelRequest.model_validate(raw)
    forged = valid.model_copy(update={'request_binding': raw['request_binding']})
    ledger, calls = Ledger(), []
    async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda sent: calls.append(sent) or httpx.Response(500))) as client:
        gateway = AgentBudgetGateway(run_id='unit', claim_token='unit',
            budget=AgentRunBudget(runtime='agent', projectEngineering=True), ledger=ledger,
            model=OpenAIAgentModel(json_settings(), client), guard=AsyncMock())
        with pytest.raises(WorkflowExecutionError):
            await gateway.model_call('decision', 'DECISION', forged)
    assert not calls and ledger.reservations == 0


def test_direct_adapter_cannot_silently_downgrade_a_missing_effort_and_payload_is_inert():
    valid = request(ADAPTIVE_REASONING_POLICY)
    binding = {key: value for key, value in valid.request_binding.items()
               if key != 'project_reasoning_effort'}
    with pytest.raises(AgentModelFailure):
        OpenAIAgentModel(json_settings(), None).prepare(valid.model_copy(update={
            'request_binding': binding}))
    low = valid.model_copy(update={'payload': {
        'project_reasoning_effort': 'high', 'no_progress': 1}})
    assert json.loads(OpenAIAgentModel(json_settings(), None).prepare(low).wire)[
        'reasoning_effort'] == 'low'


@pytest.mark.parametrize('name', ['EvidenceCheck', 'ClaimDraftCuration'])
def test_other_model_roles_never_inherit_adaptive_decision_reasoning(name):
    raw = request(ADAPTIVE_REASONING_POLICY).model_dump(by_alias=True)
    raw.update(name=name, max_output_tokens=1024)
    with pytest.raises(ValidationError):
        ModelRequest.model_validate(raw)
    native = ModelRequest(name=name, instruction='Keep existing behavior.', payload={
        'reasoning_policy': ADAPTIVE_REASONING_POLICY, 'project_reasoning_effort': 'high'},
        schema={'type': 'object'}, request_binding={
            'instruction_policy': 'agent-obligation-instruction/4',
            'memory_reliability_policy': 'memory-reliability/10',
            **({'factual_coverage_encoding': 'claim-factual-coverage-map/1'}
               if name == 'EvidenceCheck' else {'draft_contract': 'claim-draft-curation/1'})})
    body = json.loads(OpenAIAgentModel(json_settings(), None).prepare(native).wire)
    assert body['thinking'] == {'type': 'disabled'} and 'reasoning_effort' not in body
