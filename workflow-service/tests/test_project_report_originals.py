"""Report navigation points to actual read test/code receipts, never infers test assertions."""
import copy

import pytest

from deepresearch_workflow.project_navigation import navigation

WORKSPACE = 'owned'
CODE = 'src/main/java/a/Controller.java'
TEST = 'src/test/java/a/RecoveryTest.java'


def fixture(*, failed=False, old=False):
    binding = {'workspace_id': WORKSPACE, 'permission_mode': 'inspect', 'editable_paths': [CODE],
               'test_profiles': [{'id': 'recovery', 'selector': 'a.RecoveryTest',
                                  'expected_tests': 1}],
               'planning_policy': ('project-execution-planning/2' if old
                                   else 'project-execution-planning/3')}
    if not old:
        binding['report_originals'] = 'project-report-originals/1'
    def receipt(operation, identity, **fields):
        return {'tool': 'run_verification', 'verification': {
            'profile': 'project-workspace/1', 'workspace': WORKSPACE,
            'operation': operation, 'artifact_id': identity,
            'base_snapshot_sha256': 'base', 'workspace_revision': 'base', **fields}}
    observations = [receipt('open', 'opened'),
        receipt('read', 'code-page', path=CODE, file_sha256='a'*64,
                start=1, end=1, total_lines=1, content='1: actual implementation'),
        receipt('read', 'test-page', path=TEST, file_sha256='b'*64,
                start=1, end=1, total_lines=1, content='1: verifyNoInteractions(model);'),
        receipt('read', 'other-page', path='src/test/java/other/RecoveryTest.java',
                file_sha256='c'*64, start=1, end=1, total_lines=1, content='1: unrelated package'),
        receipt('poll_test', 'baseline', job_id='job-'+'1'*32, state='COMPLETED',
                tests=1, failures=int(failed), errors=0, skipped=0, exit_code=int(failed),
                passed=not failed, tested_revision='base', applies_to_current_workspace=True,
                test_profile='recovery', test_contract_sha256='d'*64)]
    return binding, {'observations': observations, 'evidence': []}, receipt


@pytest.mark.parametrize('failed', [True, False])
def test_readonly_inspection_reports_either_actual_result_without_requesting_a_patch(failed):
    binding, state, _ = fixture(failed=failed)
    original = copy.deepcopy(state)
    nav = navigation(state, binding)
    assert nav['execution_progress']['phase'] == 'inspection_evidence_pending'
    assert 'Inspection needs no patch' in nav['execution_progress']['next_step']
    sources = {row['source_id'] for row in nav['missing_report_originals']}
    assert sources == {'verification:baseline', 'verification:code-page', 'verification:test-page'}
    assert 'verification:other-page' not in sources
    assert nav['report_originals']['pending_count'] == 3
    assert nav['test_runs'][0]['failures'] == int(failed)
    assert state == original


def test_old_readonly_navigation_keeps_its_original_phase_and_has_no_new_fields():
    binding, state, _ = fixture(old=True)
    nav = navigation(state, binding)
    assert nav['execution_progress']['phase'] == 'diagnosis_pending'
    assert 'report_originals' not in nav and nav['missing_report_originals'] == []
    assert 'test_profile' not in nav['test_runs'][0]


def test_originals_already_read_are_not_refetched_and_their_exact_evidence_ids_remain_visible():
    binding, state, _ = fixture()
    state['evidence'] = [{'evidence_id': 'actual-evidence', 'source': {
        'locator': {'artifact_id': 'test-page'}}}]
    nav = navigation(state, binding)
    assert 'verification:test-page' not in {r['source_id'] for r in nav['missing_report_originals']}
    selected = next(r for r in nav['report_originals']['sources']
                    if r['source_id']=='verification:test-page')
    assert selected['evidence_id'] == 'actual-evidence' and selected['role'] == 'test_source'


def test_repaired_report_uses_current_code_and_unchanged_protected_test_pages_only():
    binding, state, receipt = fixture(failed=True)
    binding['permission_mode'] = 'repair'
    state['observations'] += [
        receipt('patch', 'change', patch={'path': CODE, 'after_sha256': 'e'*64},
                workspace_revision='new'),
        receipt('read', 'new-code-page', path=CODE, file_sha256='e'*64,
                start=1, end=1, total_lines=1, content='1: corrected implementation',
                workspace_revision='new'),
        receipt('poll_test', 'revised', job_id='job-'+'2'*32, state='COMPLETED',
                tests=1, failures=0, errors=0, passed=True, exit_code=0,
                test_profile='recovery', tested_revision='new', workspace_revision='new',
                test_contract_sha256='d'*64)]
    nav = navigation(state, binding)
    assert nav['execution_progress']['phase'] == 'report_evidence_pending'
    sources = {r['source_id'] for r in nav['missing_report_originals']}
    assert 'verification:new-code-page' in sources and 'verification:code-page' not in sources
    assert 'verification:test-page' in sources
    assert {'verification:baseline','verification:revised','verification:change'} <= sources
