"""A composed continuation must fit the existing instruction bound without dropping memory."""
import copy

import pytest
from pydantic import ValidationError

from deepresearch_workflow.agent_protocol import ModelRequest
from deepresearch_workflow.project_instruction import (
    COMPACT,
    ORIGINAL,
    POLICY,
    apply_instruction_budget,
)


def test_new_policy_fits_composed_prompt_without_truncating_any_dynamic_content_or_limits():
    tail = ('Planner contract ' + 'Remaining immutable scope, IDs and evidence. ' * 270)[:11500]
    legacy = ModelRequest(name='AgentDecision', instruction='valid', payload={
        'prior_progress': {'original_question': '记住更正，不把旧事实当新证据。'},  # noqa: RUF001
        'personal_memory': {'format': 'ʕง•ᴥ•ʔง.'},
        'exact_test_result': {'tests': 13, 'failures': 0}}, schema={'type': 'object'})
    request = legacy.model_copy(update={'instruction': ORIGINAL + tail})
    # The combined original genuinely fails the DTO boundary before any provider call.
    assert len(request.instruction) > 12000
    with pytest.raises(ValidationError):
        ModelRequest.model_validate(request.model_dump(by_alias=True))
    state = {'context_snapshot': {'code_workspace_binding': {'instruction_projection': POLICY}}}
    before = copy.deepcopy(request)
    revised = apply_instruction_budget(request, state)
    assert revised.instruction == COMPACT + tail
    assert ModelRequest.model_validate(revised.model_dump(by_alias=True))
    assert revised.payload == before.payload and revised.result_schema == before.result_schema
    assert revised.max_output_tokens == before.max_output_tokens and request == before
    assert revised.request_binding['project_instruction_projection'] == POLICY
    # The old policy stays byte-for-byte compatible, including its existing bound.
    assert apply_instruction_budget(request, {'context_snapshot': {}}) is request


def test_unrecognized_or_noninitial_instruction_is_never_sliced_at_a_guessed_marker():
    request = ModelRequest(name='AgentDecision', instruction='TUTORIAL PLANNING RULE: changed '
                           'Planner contract ORIGINAL_TAIL', payload={}, schema={'type': 'object'})
    state = {'context_snapshot': {'code_workspace_binding': {'instruction_projection': POLICY}}}
    assert apply_instruction_budget(request, state).instruction == request.instruction
