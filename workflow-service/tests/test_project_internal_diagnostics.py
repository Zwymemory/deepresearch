"""Internal bug diagnostics identify trusted code locations without exposing prompts or errors."""
import json

import pytest

from deepresearch_workflow.agent_budget import AgentBudgetGateway, ResultValidationError
from deepresearch_workflow.agent_diagnostics import (
    internal_failure_diagnostic,
    safe_internal_diagnostic,
)
from deepresearch_workflow.agent_protocol import ModelResult
from deepresearch_workflow.project_action import decode

from .test_project_reasoning import request

USER_ROOT = '/' + 'Users' + '/'


def test_new_project_internal_failure_preserves_known_usage_and_safe_origin_but_no_exception_text():
    secret = 'private-token-and-user-prompt-canary'
    with pytest.raises(ValueError) as caught:
        decode({'action': 'project_operation', 'project_operation': {'operation': 'open'}}, {})
    error = caught.value
    error.args = (secret,)
    req = request().model_copy(update={'request_binding': {
        **request().request_binding, 'project_model_recovery': 'project-format-recovery/2'}})
    failure, usage = AgentBudgetGateway.classify_model_failure(
        'model:decision', 1, ResultValidationError(error, 'planning_decision'),
        ModelResult(value={}, input_tokens=41, output_tokens=17), 'AgentDecision',
        request=req, request_hash='a' * 64)
    assert failure.retryable is False and failure.failure_kind == 'INTERNAL'
    diagnostic = usage['model_failure']['internal_diagnostic']
    assert diagnostic['exception_type'] == 'ValueError'
    assert diagnostic['location']['file'] == 'project_action.py'
    assert diagnostic['location']['function'] == 'decode'
    assert 0 < diagnostic['location']['line'] < 1000000
    assert usage['input_tokens'] == 41 and usage['output_tokens'] == 17
    assert secret not in json.dumps(usage) and USER_ROOT not in json.dumps(usage)
    assert failure.internal_diagnostic == diagnostic
    old_req = req.model_copy(update={'request_binding': {
        **req.request_binding, 'project_model_recovery': 'project-format-recovery/1'}})
    _, old_usage = AgentBudgetGateway.classify_model_failure(
        'model:decision', 1, error, None, 'AgentDecision', request=old_req)
    assert 'internal_diagnostic' not in old_usage['model_failure']


def test_arbitrary_exception_names_and_poisoned_saved_diagnostics_do_not_become_log_content():
    error = type('private_customer_identity_canary', (Exception,), {})('PRIVATE_BODY')
    value = internal_failure_diagnostic(error)
    assert value == {'version': 'agent-internal-diagnostic/1', 'exception_type': 'OtherException'}
    assert safe_internal_diagnostic({**value, 'message': 'PRIVATE_BODY'}) is None
    assert safe_internal_diagnostic({**value, 'exception_type': ['PRIVATE_BODY']}) is None
    assert safe_internal_diagnostic({**value, 'location': {
        'file': USER_ROOT + 'private-home/secret.py', 'function': 'decode', 'line': 3}}) is None
    assert safe_internal_diagnostic({**value, 'location': {
        'file': 'project_action.py', 'function': 'decode\nPRIVATE_BODY', 'line': 3}}) is None


def test_diagnostic_bug_cannot_prevent_unknown_call_classification_or_known_usage(monkeypatch):
    from deepresearch_workflow import agent_diagnostics

    def broken(_):
        raise RuntimeError('PRIVATE_DIAGNOSTIC_BODY')

    monkeypatch.setattr(agent_diagnostics, 'internal_failure_diagnostic', broken)
    req = request().model_copy(update={'request_binding': {
        **request().request_binding, 'project_model_recovery': 'project-format-recovery/2'}})
    failure, usage = AgentBudgetGateway.classify_model_failure(
        'model:decision', 1, ValueError('PRIVATE_MODEL_BODY'),
        ModelResult(value={}, input_tokens=41, output_tokens=17), 'AgentDecision', request=req)
    assert failure.failure_kind == 'INTERNAL' and failure.retryable is False
    assert usage['input_tokens'] == 41 and usage['output_tokens'] == 17
    assert 'internal_diagnostic' not in usage['model_failure']
    assert 'PRIVATE' not in json.dumps(usage)
