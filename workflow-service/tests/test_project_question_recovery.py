"""Initial missing-region correction is bounded, identity-bound and never factual approval."""
import copy

import pytest

from deepresearch_workflow.agent_decision_instruction import POLICY_VERSION
from deepresearch_workflow.agent_question_segments import question_segments
from deepresearch_workflow.graph import ModelCallError, WorkflowExecutionError
from deepresearch_workflow.project_question_recovery import POLICY, coverage_failure

from .test_agent_first_planning import PlanningLedger, graph
from .test_agent_first_planning import state as initial_state
from .test_decision_format_repair_runtime import ClassifiedLedger, Replies
from .test_obligation_alignment import initial_wire


def setup(*, enabled=True, twice=False):
    from deepresearch_workflow.agent_obligations import CONTINUATION_VERSION, PLANNER_VERSION
    ledger = PlanningLedger()
    good = initial_wire()
    bad = copy.deepcopy(good)
    bad['constraints'] = bad['constraints'][1:]  # Genuine leading source segment omitted.
    runtime = graph(Replies(bad, bad if twice else good), ClassifiedLedger(ledger),
                    legacy_fixture=False)
    value = initial_state()
    value.update(planner_contract=PLANNER_VERSION, continuation_contract=CONTINUATION_VERSION,
                 instruction_policy=POLICY_VERSION, action_sequence=0)
    value['context_snapshot'].update(memory_reliability_policy='memory-reliability/10',
        project_summary_policy={'projection_encoding': 'shared-context-values/1'})
    if enabled:
        value['context_snapshot']['code_workspace_binding'] = {'question_coverage_recovery': POLICY}
    return runtime, ledger, value


async def test_received_missing_initial_region_gets_one_new_receipt_and_replay_uses_both():
    runtime, ledger, value = setup()
    before = copy.deepcopy(value)
    selected = await runtime.decide(value)
    assert selected['decision_receipt_key'] == 'model:agent:decision-1-repair-1'
    first, second = runtime.model.calls
    assert first.payload == {
        k: v for k, v in second.payload.items() if k != 'decision_format_repair'}
    assert first.result_schema == second.result_schema and first.instruction == second.instruction
    assert first.max_output_tokens == second.max_output_tokens
    assert ledger.rows['model:agent:decision-1']['status'] == 'UNKNOWN'
    assert ledger.rows['model:agent:decision-1']['usage']['output_tokens'] == 17
    assert ledger.rows['model:agent:decision-1-repair-1']['status'] == 'SETTLED'
    assert not value.get('original_requirements')  # Proposal isn't independently approved truth.
    replay = await runtime.decide(before)
    assert replay['decision'] == selected['decision']
    assert replay['decision_receipt_key'] == selected['decision_receipt_key']
    assert len(runtime.model.calls) == len(ledger.rows) == 2
    assert replay['agent_usage']['modelCalls'] == 2


@pytest.mark.parametrize('enabled,twice,expected', [(False, False, 1), (True, True, 2)])
async def test_legacy_or_second_bad_declaration_cannot_start_another_correction(
    enabled, twice, expected,
):
    runtime, ledger, value = setup(enabled=enabled, twice=twice)
    with pytest.raises(ModelCallError):
        await runtime.decide(value)
    assert len(runtime.model.calls) == len(ledger.rows) == expected
    with pytest.raises(WorkflowExecutionError):
        await runtime.decide(copy.deepcopy(value))
    assert len(runtime.model.calls) == expected


def request_and_failure():
    from deepresearch_workflow.agent_protocol import ModelRequest
    question = 'Continue prior work. Check actual tests.'
    mapping = question_segments(question)
    request = ModelRequest(name='AgentDecision', instruction='fixed',
        payload={'original_question': question, 'question_segments': mapping}, schema={},
        request_binding={
            'project_question_recovery': POLICY, 'planning_phase': 'initial',
            'question_mapping_sha256': mapping['mapping_sha256'],
            'question_sha256': mapping['question_sha256']})
    span = mapping['segments'][0]
    failure = {'failure_kind': 'SCHEMA', 'retryable': False,
        'error_class': 'requirement_validation', 'validation_stage': 'planning_requirements',
        'domain_error_code': 'REQUIREMENT_QUESTION_REGION_UNASSIGNED',
        'question_segments': {'mapping_version': mapping['mapping_version'],
            'mapping_sha256': mapping['mapping_sha256'], 'missing_count': 1,
            'missing_ranges': [{'start': span['start'], 'end': span['end']}]}}
    return request, failure


@pytest.mark.parametrize('mutation', ['scope', 'claims', 'hash', 'arbitrary-range', 'continuation',
                                      'changed-question', 'no-policy', 'frozen'])
def test_other_domain_errors_foreign_diagnostics_and_frozen_scopes_are_never_repaired(mutation):
    request, failure = request_and_failure()
    assert coverage_failure(request, failure)
    if mutation in {'scope', 'claims'}:
        failure['domain_error_code'] = ('CRITERION_SCOPE_CHANGED' if mutation == 'scope'
                                        else 'REQUIREMENT_CLAIM_REFERENCE_INVALID')
    if mutation == 'hash':
        failure['question_segments']['mapping_sha256'] = '0' * 64
    if mutation == 'arbitrary-range':
        failure['question_segments']['missing_ranges'][0]['end'] -= 1
    if mutation == 'continuation':
        request.request_binding['planning_phase'] = 'continuation'
    if mutation == 'changed-question':
        request.payload['question_segments'] = question_segments('Changed question.')
    if mutation == 'no-policy':
        request.request_binding.pop('project_question_recovery')
    if mutation == 'frozen':
        request.payload['original_requirements'] = {'requirements': ['exact']}
    assert coverage_failure(request, failure) is None


def test_lossless_shared_input_allows_only_the_same_original_mapping():
    from deepresearch_workflow.context_dictionary import pack
    request, failure = request_and_failure()
    original = copy.deepcopy(request.payload)
    request = request.model_copy(update={'payload': pack(request.payload, compact=True)})
    assert coverage_failure(request, failure)
    assert (original['question_segments']['mapping_sha256']
            == failure['question_segments']['mapping_sha256'])
    request.payload['shared_context_values']['poison'] = {'shared_ref': 'poison'}
    request.payload['question_segments'] = {'shared_ref': 'poison'}
    assert coverage_failure(request, failure) is None
