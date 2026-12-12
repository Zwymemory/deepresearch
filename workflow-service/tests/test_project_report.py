"""Exact reference navigation preserves frozen requirements, scopes and factual checks."""
import copy

from deepresearch_workflow.project_report import POLICY, attach_report_references

from .test_project_reasoning import request


def fixture():
    state = {
        'context_snapshot': {'code_workspace_binding': {'report_references': POLICY}},
        'original_requirements': {'requirements': [{'requirement_id': 'r1'},
                                                  {'requirement_id': 'r2'}]},
        'requirement_bindings': [{'requirement_id': 'r1', 'criterion_id': 'c1'},
                                 {'requirement_id': 'r2', 'criterion_id': 'c2'}],
        'tasks': [{'task_id': 't1', 'status': 'running', 'criteria': [
            {'criterion_id': 'c1', 'status': 'pending', 'expected_claim': None},
            {'criterion_id': 'c2', 'status': 'uncovered', 'expected_claim': {'text': 'frozen'}}]}],
    }
    req = request().model_copy(update={'payload': {'original_requirements': copy.deepcopy(
        state['original_requirements']), 'project_navigation': {
            'execution_progress': {'phase': 'report_evidence_pending'}}}})
    return req, state


def test_index_uses_only_exact_actual_pairs_and_does_not_change_scope_claims_or_schema():
    req, state = fixture()
    before = copy.deepcopy(state)
    result = attach_report_references(req, state)
    index = result.payload['project_report_reference_index']
    assert index['complete'] and index['trusted_as_evidence'] is False
    assert index['references'] == [
        {'task_id': 't1', 'requirement_id': 'r1', 'criterion_id': 'c1',
         'status': 'pending', 'new_claim_allowed': True},
        {'task_id': 't1', 'requirement_id': 'r2', 'criterion_id': 'c2',
         'status': 'uncovered', 'new_claim_allowed': False}]
    assert result.result_schema == req.result_schema and result.instruction == req.instruction
    assert result.payload['original_requirements'] == req.payload['original_requirements']
    assert state == before and 'at most once' in index['instruction']


def test_partial_mapping_never_invents_an_id_and_old_code_phase_requests_remain_identical():
    req, state = fixture()
    state['requirement_bindings'][0]['requirement_id'] = 'foreign-requirement'
    index = attach_report_references(req, state).payload['project_report_reference_index']
    assert not index['complete'] and index['invalid_mapping_count'] == 1
    assert [row['requirement_id'] for row in index['references']] == ['r2']
    state['context_snapshot']['code_workspace_binding'].clear()
    assert attach_report_references(req, state) is req
    state['context_snapshot']['code_workspace_binding']['report_references'] = POLICY
    req.payload['project_navigation']['execution_progress']['phase'] = 'repair_pending'
    assert attach_report_references(req, state) is req


def test_optional_index_budget_never_removes_the_complete_original_requirements():
    req, state = fixture()
    requirements, bindings, criteria = [], [], []
    for n in range(32):
        rid, cid = 'r' + str(n).zfill(2) + 'x' * 120, 'c' + str(n).zfill(2) + 'y' * 120
        requirements.append({'requirement_id': rid})
        bindings.append({'requirement_id': rid, 'criterion_id': cid})
        criteria.append({'criterion_id': cid, 'status': 'pending'})
    state.update(
        original_requirements={'requirements': requirements}, requirement_bindings=bindings,
        tasks=[{'task_id': 'task-' + 'z' * 120, 'status': 'running', 'criteria': criteria}],
    )
    req.payload['original_requirements'] = copy.deepcopy(state['original_requirements'])
    result = attach_report_references(req, state)
    index = result.payload['project_report_reference_index']
    assert not index['complete'] and index['row_count'] == 32 and index['references'] == []
    assert 'optional_index_budget' in index['omission_reason']
    assert result.payload['original_requirements'] == state['original_requirements']
    assert len(result.payload['original_requirements']['requirements']) == 32
