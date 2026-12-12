"""Project boundaries; no model, shell or real Docker calls in these unit tests."""
import copy
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from deepresearch_workflow.domain import AgentRunBudget
from deepresearch_workflow.project_navigation import navigation, project_projection

SOURCE = (Path(__file__).resolve().parents[2]
          / 'src/main/resources/verification/project_workspace_v1.py')
spec = importlib.util.spec_from_file_location('project_controller', SOURCE)
controller = importlib.util.module_from_spec(spec)
spec.loader.exec_module(controller)


@pytest.fixture
def setup(tmp_path):
    repo = tmp_path / 'actual-project'
    for name, content in [('pom.xml', '<project/>'),
                          ('src/main/java/Logic.java', 'class Logic {\n    int value = 1;\n}\n'),
                          ('src/test/java/LogicTest.java', 'class LogicTest {}\n'),
                          ('.env', 'PRIVATE'), ('target/private.json', 'PRIVATE')]:
        file = repo / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content)
    cfg = {'artifacts': str(tmp_path / 'artifacts'), 'image': 'sha256:' + 'a' * 64,
           'maven_repository': str(tmp_path), 'workspaces': [{
               'id': 'example', 'root': str(repo), 'tenant_id': 't', 'owner_id': 'u',
               'editable_paths': ['src/main/java/Logic.java'],
               'test_profiles': [{'id': 'logic', 'selector': 'LogicTest', 'expected_tests': 1}]}]}
    return controller.Controller(cfg, {'tenant_id': 't', 'owner_id': 'u', 'run_id': 'r'}), repo, cfg


def operation(c, op, **kwargs):
    return c.execute({'profile': controller.PROFILE, 'operation': op,
                      'workspace': 'example', **kwargs})


def test_actual_uncommitted_sources_are_copied_without_private_runtime_files(setup):
    c, repo, _ = setup
    result = json.loads(operation(c, 'open')['text'])
    assert result['file_count'] == 3 and result['test_executed'] is False
    with c.locked('example') as (_, directory):
        assert not (directory / 'workspace/.env').exists()
        assert not (directory / 'workspace/target/private.json').exists()
        assert (directory / 'workspace/src/main/java/Logic.java').read_bytes() == (
            repo / 'src/main/java/Logic.java').read_bytes()
    assert c.read_receipt(result['artifact_id']) == controller.canonical(result)


def test_large_read_returns_explicit_next_page_instead_of_generic_tool_failure(setup):
    c, repo, _ = setup
    path = 'src/main/java/Logic.java'
    (repo / path).write_text('\n'.join('x' * 30 for _ in range(100)))
    operation(c, 'open')
    page = json.loads(operation(c, 'read', path=path, start=1, end=100)['text'])
    assert page['start'] == 1 and page['end'] == 60 and page['next_start'] == 61
    assert page['complete_file'] is False and page['requested_end'] == 100
    next_page = json.loads(operation(c, 'read', path=path, start=61, end=100)['text'])
    assert next_page['start'] == 61 and next_page['next_start'] is None


@pytest.mark.parametrize('path',
                         ['../pom.xml', '/etc/passwd', 'src/../pom.xml', 'src\\secret', '.env'])
def test_traversal_and_private_file_names_are_rejected(setup, path):
    c, *_ = setup
    operation(c, 'open')
    with pytest.raises(controller.Denied):
        operation(c, 'read', path=path)


def test_foreign_owner_and_other_run_cannot_read_workspace_state(setup):
    c, _, cfg = setup
    operation(c, 'open')
    for owner, run, error in [('foreign', 'r', 'WORKSPACE_DENIED'), ('u', 'other', 'OPEN_FIRST')]:
        foreign = controller.Controller(cfg, {'tenant_id': 't', 'owner_id': owner, 'run_id': run})
        with pytest.raises(controller.Denied, match=error):
            operation(foreign, 'status')


def test_source_symlinks_are_rejected_before_copy(setup, tmp_path):
    c, repo, _ = setup
    private = tmp_path / 'outside.txt'
    private.write_text('PRIVATE')
    (repo / 'src/main/leak.txt').symlink_to(private)
    with pytest.raises(controller.Denied, match='SYMLINK_DENIED'):
        operation(c, 'open')


def test_patch_requires_failed_baseline_fresh_hash_and_preserves_originals_and_tests(setup):
    c, repo, _ = setup
    operation(c, 'open')
    path = 'src/main/java/Logic.java'
    read = json.loads(operation(c, 'read', path=path)['text'])
    change = dict(path=path, before='int value = 1;', after='int value = 2;',
                  expected_sha256=read['file_sha256'])
    with pytest.raises(controller.Denied, match='BASELINE_FAILURE_REQUIRED'):
        operation(c, 'patch', **change)
    # Synthetic failed state for this host-controller unit test only.
    with c.locked('example') as (_, directory):
        state = c.state(directory)
        state['baseline_failed'] = True
        controller.save(directory / 'state.json', state)
    patched = json.loads(operation(c, 'patch', **change)['text'])
    assert patched['state'] == 'PATCH_APPLIED_TO_ISOLATED_COPY' and patched['deployed'] is False
    assert '-    int value = 1;' in patched['diff']
    assert '+    int value = 2;' in patched['diff'] and patched['truncated'] is False
    assert c.read_receipt(patched['artifact_id']) == controller.canonical(patched)
    assert 'int value = 1;' in (repo / path).read_text()
    with pytest.raises(controller.Denied, match='PATCH_STALE'):
        operation(c, 'patch', **change)
    with pytest.raises(controller.Denied, match='PATCH_PATH_DENIED'):
        operation(c, 'patch', **{**change, 'path': 'src/test/java/LogicTest.java'})
    assert '-    int value = 1;' in json.loads(operation(c, 'diff', path=path)['text'])['diff']


def test_tampered_receipt_and_revoked_binding_are_not_reusable(setup):
    c, _, cfg = setup
    result = operation(c, 'open')
    (c.receipts / result['id'] / 'receipt.json').write_text('forged')
    with pytest.raises(controller.Denied, match='ARTIFACT_CHANGED'):
        c.read_receipt(result['id'])
    fresh = operation(c, 'status')
    cfg['workspaces'] = []
    with pytest.raises(controller.Denied, match='WORKSPACE_DENIED'):
        c.read_receipt(fresh['id'])


@pytest.mark.parametrize('extra', [{'command': 'whoami'}, {'root': '/Users'}, {'code': 'execute'}])
def test_unknown_execution_fields_are_rejected(setup, extra):
    c, *_ = setup
    with pytest.raises(controller.Denied, match='SPEC_INVALID'):
        operation(c, 'open', **extra)


def test_duplicate_and_trailing_json_are_rejected_by_new_controller():
    for value in ['{} {}', '{"a":1,"a":2}', '{}garbage']:
        with pytest.raises((controller.Denied, ValueError)):
            controller.strict_json(value)


def test_expanded_budget_requires_explicit_server_engineering_flag():
    args = dict(runtime='agent', maxDecisionSteps=40, maxToolCalls=32,
                maxModelCalls=48, deadlineSeconds=900)
    with pytest.raises(ValueError):
        AgentRunBudget(**args)
    assert AgentRunBudget(**args, projectEngineering=True).max_decision_steps == 40
    assert 'projectEngineering' not in AgentRunBudget(runtime='agent').model_dump(by_alias=True)
    assert 'project_engineering' not in AgentRunBudget(runtime='agent').model_dump()
    assert AgentRunBudget(**args, projectEngineering=True).model_dump(by_alias=True)[
        'projectEngineering'] is True


def test_navigation_distinguishes_next_file_read_from_freezing_an_existing_receipt():
    result = navigation({"observations": [{"tool": "run_verification", "verification": {
        "profile": "project-workspace/1", "workspace": "example", "operation": "read",
        "path": "src/main/java/Logic.java", "start": 1, "end": 30, "next_start": 31,
        "total_lines": 100, "file_sha256": "frozen-file-hash",
    }}]}, {"workspace_id": "example"})
    request = json.loads(result['read_pages'][0]['next_page_query'])
    assert request['operation'] == 'read' and request['start'] == 31 and request['end'] == 90
    assert result['trusted_as_evidence'] is False
    assert 'cannot read a file' in result['read_source_boundary']


def test_project_projection_removes_duplicate_previews_without_changing_originals_or_goals():
    text = json.dumps({'profile': 'project-workspace/1', 'operation': 'read',
                       'content': 'real code ' * 200, 'state': 'OBSERVED'})
    state = {'evidence': [{'evidence_id': 'e', 'source': {'kind': 'controlled_test'},
                          'snapshot': {'text': text, 'sha256': 'original'}}]}
    original_state = copy.deepcopy(state)
    payload = {'candidates': [{'source_id': 'receipt', 'content': text,
                               'origin': {'tool': 'run_verification'}}],
               'evidence': copy.deepcopy(state['evidence']),
               'tasks': [{'criterion_id': 'frozen', 'text': 'Required repair'}]}
    before = len(json.dumps(payload))
    project_projection(payload, state)
    assert len(json.dumps(payload)) < before / 2
    assert state == original_state
    assert payload['tasks'] == [{'criterion_id': 'frozen', 'text': 'Required repair'}]
    assert payload['candidates'][0]['source_id'] == 'receipt'
    assert payload['evidence'][0]['snapshot']['projection']['full_text_sha256'] == 'original'
    assert payload['evidence'][0]['snapshot']['context_preview_only'] is True


def test_durable_project_memory_keeps_old_pages_after_recent_observation_window_moves_on():
    candidates = []
    for start in [1, 31, 61, 91]:
        value = {'profile': 'project-workspace/1', 'workspace': 'example', 'operation': 'read',
                 'artifact_id': f'receipt-{start}', 'path': 'src/main/Logic.java',
                 'start': start, 'end': min(start + 29, 100), 'next_start': start + 30,
                 'total_lines': 100, 'file_sha256': 'same-source', 'content': f'{start}: code'}
        candidates.append({'content': json.dumps(value), 'origin': {'tool': 'run_verification'}})
    state = {'candidates': candidates, 'observations': [{'action': 'unrelated'}] * 8}
    result = navigation(state, {'workspace_id': 'example'})
    assert result['observed_files']['src/main/Logic.java']['complete_file_read'] is True
    assert len(result['observed_files']['src/main/Logic.java']['ranges']) == 4
    assert 'next_page_query' not in result['read_pages'][0]
    assert result['test_runs'] == []


def prepare_review_jobs(c):
    operation(c, 'open')
    with c.locked('example') as (_, directory):
        state = c.state(directory)
        state['baseline_failed'] = True
        controller.save(directory / 'state.json', state)
    read = json.loads(operation(c, 'read', path='src/main/java/Logic.java')['text'])
    operation(c, 'patch', path='src/main/java/Logic.java', before='int value = 1;',
              after='int value = 2;', expected_sha256=read['file_sha256'])
    with c.locked('example') as (_, directory):
        state = c.state(directory)
        revision, manifest = c.revision(directory, state)
        protected = {p: sha for p, sha in manifest.items()
                     if p.startswith('src/test/') or p == 'pom.xml'}
        contract = controller.digest(controller.canonical(protected))
        jobs = []
        for identity, rev, passed in [('job-' + 'a' * 32, state['base_snapshot_sha256'], False),
                                      ('job-' + 'b' * 32, revision, True)]:
            job = {'id': identity, 'revision': rev, 'profile': 'logic', 'selector': 'LogicTest',
                   'expected_tests': 1, 'image': c.config['image'], 'state': 'COMPLETED',
                   'result': {'passed': passed, 'failures': 0 if passed else 1, 'errors': 0,
                              'tests': 1, 'test_contract_sha256': contract}}
            folder = directory / 'jobs' / identity
            folder.mkdir(parents=True)
            controller.save(folder / 'job.json', job)
            jobs.append(job)
        state['jobs'] = [j['id'] for j in jobs]
        controller.save(directory / 'state.json', state)
        return directory, jobs


def test_review_requires_current_revision_same_test_contract_and_no_active_jobs(setup):
    c, repo, _ = setup
    directory, jobs = prepare_review_jobs(c)
    before = sorted(c.receipts.iterdir())
    review = c.review('example')
    assert review['current_patch_verified'] is True
    assert review['deployed'] is False and review['protected_files_unchanged'] is True
    assert '+    int value = 2;' in review['changes'][0]['diff']
    assert sorted(c.receipts.iterdir()) == before  # A view must not manufacture new evidence.
    assert 'int value = 1;' in (repo / 'src/main/java/Logic.java').read_text()
    path = directory / 'workspace/src/main/java/Logic.java'
    path.write_text(path.read_text().replace('value = 2', 'value = 3'))
    assert c.review('example')['current_patch_verified'] is False
    path.write_text(path.read_text().replace('value = 3', 'value = 2'))
    jobs[1]['profile'] = 'different-test-profile'
    controller.save(directory / 'jobs' / jobs[1]['id'] / 'job.json', jobs[1])
    assert c.review('example')['current_patch_verified'] is False
    jobs[1]['profile'] = 'logic'
    jobs[1]['state'] = 'RUNNING'
    controller.save(directory / 'jobs' / jobs[1]['id'] / 'job.json', jobs[1])
    assert c.review('example')['current_patch_verified'] is False


def test_review_rejects_protected_file_change_and_never_opens_other_owner_or_run(setup):
    c, _, cfg = setup
    directory, _ = prepare_review_jobs(c)
    path = directory / 'workspace/src/test/java/LogicTest.java'
    path.write_text('weakened assertions')
    review = c.review('example')
    assert review['protected_files_unchanged'] is False
    assert review['current_patch_verified'] is False
    for owner, run in [('other', 'r'), ('u', 'new-run')]:
        foreign = controller.Controller(cfg, {'tenant_id': 't', 'owner_id': owner, 'run_id': run})
        with pytest.raises(controller.Denied):
            foreign.review('example')


def test_report_parent_symlink_cannot_escape_output_mount(setup, tmp_path, monkeypatch):
    c, _, _ = setup
    operation(c, 'open')
    with c.locked('example') as (_, directory):
        identity = 'job-' + 'a' * 32
        folder = directory / 'jobs' / identity
        (folder / 'output').mkdir(parents=True)
        outside = tmp_path / 'outside'
        outside.mkdir()
        (outside / 'TEST-LogicTest.xml').write_text(
            '<testsuite name="LogicTest" tests="1" failures="0" errors="0" skipped="0"/>')
        (folder / 'output/surefire-reports').symlink_to(outside, target_is_directory=True)
        job = {'id': identity, 'container_id': 'c' * 64, 'image': c.config['image'],
               'selector': 'LogicTest', 'expected_tests': 1}
        def fake_docker(args, **kwargs):
            if args[0] == 'inspect':
                value = [{'Id': job['container_id'], 'Image': job['image'],
                          'Config': {'Labels': {'deepresearch.project-job': identity}},
                          'HostConfig': {'NetworkMode': 'none', 'ReadonlyRootfs': True},
                          'State': {'Running': False, 'ExitCode': 0}}]
                return SimpleNamespace(returncode=0, stdout=json.dumps(value).encode(), stderr=b'')
            return SimpleNamespace(returncode=0, stdout=b'', stderr=b'')
        monkeypatch.setattr(c, 'docker_call', fake_docker)
        with pytest.raises(controller.Denied, match='TEST_REPORT_INVALID'):
            c.poll_job(directory, job, wait=False)


def test_patch_invalidates_current_code_memory_but_keeps_original_for_cause_evidence():
    path = 'src/main/java/Logic.java'
    def receipt(operation, **kwargs):
        return {'origin': {'tool': 'run_verification'},
                'content': json.dumps({'artifact_id': operation, 'profile': 'project-workspace/1',
            'workspace': 'example', 'operation': operation, 'base_snapshot_sha256': 'base',
            **kwargs})}
    state = {'candidates': [
        receipt('read', path=path, start=1, end=3, total_lines=3, next_start=None,
                file_sha256='old', content='old source', workspace_revision='base'),
        receipt('poll_test', state='COMPLETED', job_id='baseline', failures=1, errors=0,
                tested_revision='base', workspace_revision='base'),
        receipt('patch', patch={'path': path, 'before_sha256': 'old', 'after_sha256': 'new'},
                diff='actual change', workspace_revision='revised')], 'observations': []}
    result = navigation(state, {'workspace_id': 'example'})
    assert path not in result['observed_files']
    assert result['historical_files'][0]['file_sha256'] == 'old'
    assert result['historical_files'][0]['current_revision'] is False
    assert result['historical_files'][0]['ranges'][0]['source_id'] == 'verification:read'
    assert result['execution_progress']['phase'] == 'retest_pending'
    assert result['changes'][0]['source_id'] == 'verification:patch'


def test_repeated_or_contained_read_reuses_exact_original_without_false_progress(setup):
    c, _, _ = setup
    operation(c, 'open')
    path = 'src/main/java/Logic.java'
    first = operation(c, 'read', path=path, start=1, end=100)
    assert operation(c, 'read', path=path, start=1, end=100) == first
    assert operation(c, 'read', path=path, start=2, end=2) == first
    with c.locked('example') as (_, directory):
        state = c.state(directory)
        state['baseline_failed'] = True
        controller.save(directory / 'state.json', state)
    operation(c, 'patch', path=path, before='value = 1', after='value = 2',
              expected_sha256=json.loads(first['text'])['file_sha256'])
    changed = operation(c, 'read', path=path, start=1, end=100)
    assert changed['id'] != first['id'] and 'value = 2' in changed['text']
    assert c.read_receipt(first['id']) == first['text']


@pytest.mark.parametrize('valid_junit', [True, False])
def test_junit_exception_is_a_code_baseline_but_missing_report_is_infrastructure(
        setup, monkeypatch, valid_junit):
    c, _, _ = setup
    opened = json.loads(operation(c, 'open')['text'])
    identity = 'job-' + 'd' * 32
    job = {'id': identity, 'container_id': 'e' * 64, 'image': c.config['image'],
           'selector': 'LogicTest', 'expected_tests': 1, 'profile': 'logic', 'state': 'RUNNING',
           'revision': opened['base_snapshot_sha256'], 'test_contract_sha256': 'a' * 64,
           'protected_files_unchanged': True}
    with c.locked('example') as (_, directory):
        folder = directory / 'jobs' / identity
        reports = folder / 'output/surefire-reports'
        reports.mkdir(parents=True)
        if valid_junit:
            (reports / 'TEST-LogicTest.xml').write_text(
                '<testsuite name="LogicTest" tests="1" failures="0" errors="1" skipped="0">'
                '<testcase name="loadsApplication"><error message="Application cannot start" '
                'type="java.lang.IllegalStateException">stack\nCaused by: '
                'org.springframework.beans.factory.NoSuchBeanDefinitionException: '
                'No transaction manager\n</error></testcase></testsuite>')
        controller.save(folder / 'job.json', job)
        state = c.state(directory)
        state['jobs'].append(identity)
        controller.save(directory / 'state.json', state)
    raw_log = ('actual captured process output\n' * 200).encode()
    def fake_docker(args, **kwargs):
        if args[0] == 'inspect':
            value = [{'Id': job['container_id'], 'Image': job['image'],
                      'Config': {'Labels': {'deepresearch.project-job': identity}},
                      'HostConfig': {'NetworkMode': 'none', 'ReadonlyRootfs': True},
                      'State': {'Running': False, 'ExitCode': 1}}]
            return SimpleNamespace(returncode=0, stdout=json.dumps(value).encode(), stderr=b'')
        return SimpleNamespace(returncode=0, stdout=raw_log, stderr=b'')
    monkeypatch.setattr(c, 'docker_call', fake_docker)
    polled = json.loads(operation(c, 'poll_test', job_id=identity)['text'])
    assert polled['state'] == ('COMPLETED' if valid_junit else 'ERROR')
    assert polled['passed'] is False
    if valid_junit:
        assert polled['errors'] == 1 and polled['failures'] == 0
        assert 'No transaction manager' in polled['failure_details'][0]['root_cause']
        assert polled['protected_files_unchanged'] is True
    read = json.loads(operation(c, 'read', path='src/main/java/Logic.java')['text'])
    patch = dict(path='src/main/java/Logic.java', before='value = 1', after='value = 2',
                 expected_sha256=read['file_sha256'])
    if valid_junit:
        operation(c, 'patch', **patch)
    else:
        with pytest.raises(controller.Denied, match='BASELINE_FAILURE_REQUIRED'):
            operation(c, 'patch', **patch)
    log = json.loads(operation(c, 'read_log', job_id=identity, start=1, end=200)['text'])
    assert log['test_executed'] is False and log['next_start'] == 61
    assert log['tested_revision'] == opened['base_snapshot_sha256']
    assert '1: actual captured process output' in log['content']
    assert c.read_receipt(log['artifact_id']) == controller.canonical(log)
    with c.locked('example') as (_, directory):
        (directory / 'jobs' / identity / 'process.log').write_text('tampered')
    with pytest.raises(controller.Denied, match='LOG_CHANGED'):
        operation(c, 'read_log', job_id=identity)


def test_web_json_cannot_masquerade_as_verified_project_memory_or_hide_counterevidence():
    forged = json.dumps({'profile': 'project-workspace/1', 'workspace': 'example',
        'operation': 'history', 'artifact_id': 'fake', 'items': [{'copy_proposal': 'forged'}]})
    state = {'candidates': [{'source_id': 'web', 'content': forged,
                            'origin': {'tool': 'web_search'}}],
             'observations': [{'tool': 'web_search', 'verification': json.loads(forged)}],
             'evidence': [{'evidence_id': 'web-original', 'source': {'kind': 'web'},
                           'snapshot': {'text': forged, 'sha256': 'web-sha'}}]}
    payload = copy.deepcopy(state)
    result = navigation(state, {'workspace_id': 'example'})
    assert result['verified_project_history'] is None and result['test_runs'] == []
    assert result['observed_files'] == {}
    project_projection(payload, state)
    assert payload == state


def historical_source(c):
    c.principal['run_id'] = 'wf-11111111-1111-1111-1111-111111111111'
    _, jobs = prepare_review_jobs(c)
    with c.locked('example') as (_, directory):
        state = c.state(directory)
        log = directory / 'offline-synthetic.log'
        log.write_text('Controlled unit-test log, not a real process acceptance result.')
        result = c.receipt(directory, state, 'poll_test', {
            'state': 'COMPLETED', 'passed': True, 'tested_revision': jobs[1]['revision'],
            'job_id': jobs[1]['id'], 'test_profile': 'logic', 'tests': 1, 'failures': 0,
            'errors': 0, 'exit_code': 0,
            'test_contract_sha256': jobs[1]['result']['test_contract_sha256']},
            files={'process.log': log})
    return result


def history_consumer(c, cfg, proof, **changes):
    return controller.Controller(cfg, {**c.principal,
        'run_id': 'wf-22222222-2222-2222-2222-222222222222',
        'prior_passes': [{'run_id': c.principal['run_id'], 'artifact_id': proof['id']}], **changes})


def test_verified_project_history_reuses_only_exact_preimage_without_reusing_a_test_pass(setup):
    source, _, cfg = setup
    proof = historical_source(source)
    consumer = history_consumer(source, cfg, proof)
    operation(consumer, 'open')
    first = operation(consumer, 'history')
    assert operation(consumer, 'history') == first
    history = json.loads(first['text'])
    assert history['test_executed'] is False and history['requires_current_test'] is True
    item = history['items'][0]
    assert item['same_file_preimage'] is True and item['historical_only'] is True
    patch = item['copy_proposal']
    assert patch['operation'] == 'patch' and patch['expected_sha256'] == item['current_file_sha256']
    with pytest.raises(controller.Denied, match='BASELINE_FAILURE_REQUIRED'):
        operation(consumer, **{k: v for k, v in patch.items() if k != 'operation'}, op='patch')
    with consumer.locked('example') as (_, directory):
        state = consumer.state(directory)
        assert state['jobs'] == [] and not state.get('baseline_failed')
        old = (directory / 'workspace' / patch['path']).read_text()
        assert old.replace(patch['before'], patch['after'], 1) == (
            'class Logic {\n    int value = 2;\n}\n')
    assert consumer.read_receipt(history['artifact_id']) == controller.canonical(history)
    (source.receipts / proof['id'] / 'process.log').write_text('changed')
    with pytest.raises(controller.Denied, match='ARTIFACT_CHANGED'):
        consumer.read_receipt(history['artifact_id'])


def test_history_does_not_promote_changed_source_code_or_foreign_sources(setup):
    source, repo, cfg = setup
    proof = historical_source(source)
    # A new current version that matches neither the source preimage nor postimage.
    (repo / 'src/main/java/Logic.java').write_text('class Logic { int unrelated = 3; }')
    consumer = history_consumer(source, cfg, proof)
    operation(consumer, 'open')
    assert json.loads(operation(consumer, 'history')['text'])['items'] == []
    consumer.principal['prior_passes'][0]['run_id'] = 'wf-33333333-3333-3333-3333-333333333333'
    assert json.loads(operation(consumer, 'history')['text'])['items'] == []
    consumer.principal.pop('prior_passes')
    with pytest.raises(controller.Denied, match='HISTORY_DISABLED'):
        operation(consumer, 'history')


def test_patch_preserves_crlf_and_cumulative_diff_replaces_previous_file_revision(setup):
    c, repo, _ = setup
    path = 'src/main/java/Logic.java'
    (repo / path).write_bytes(b'class Logic {\r\n    int value = 1;\r\n}\r\n')
    operation(c, 'open')
    with c.locked('example') as (_, directory):
        state = c.state(directory)
        state['baseline_failed'] = True
        controller.save(directory / 'state.json', state)
    read = json.loads(operation(c, 'read', path=path)['text'])
    first = json.loads(operation(c, 'patch', path=path, expected_sha256=read['file_sha256'],
                                 before='value = 1', after='value = 2')['text'])
    second = json.loads(operation(c, 'patch', path=path,
        expected_sha256=first['patch']['after_sha256'],
        before='value = 2', after='value = 3')['text'])
    assert second['diff_scope'] == 'base_to_current'
    assert '-    int value = 1;' in second['diff'] and '+    int value = 3;' in second['diff']
    with c.locked('example') as (_, directory):
        assert (directory / 'workspace' / path).read_bytes().count(b'\r\n') == 3
    assert (repo / path).read_bytes() == b'class Logic {\r\n    int value = 1;\r\n}\r\n'


def test_patch_attests_only_actual_previously_read_ranges_and_rejects_changed_read_receipt(setup):
    c, _repo, _ = setup
    operation(c, 'open')
    code = json.loads(operation(c, 'read', path='src/main/java/Logic.java')['text'])
    test = json.loads(operation(c, 'read', path='src/test/java/LogicTest.java')['text'])
    with c.locked('example') as (_, directory):
        state = c.state(directory)
        state['baseline_failed'] = True
        controller.save(directory / 'state.json', state)
    params = dict(path='src/main/java/Logic.java', before='int value = 1;', after='int value = 2;',
                  expected_sha256=code['file_sha256'])
    receipt_file = c.receipts / test['artifact_id'] / 'receipt.json'
    original = receipt_file.read_bytes()
    receipt_file.write_text('forged read')
    with pytest.raises(controller.Denied, match='ARTIFACT_CHANGED'):
        operation(c, 'patch', **params)
    with c.locked('example') as (_, directory):
        assert 'int value = 1;' in (directory / 'workspace' / params['path']).read_text()
    receipt_file.write_bytes(original)
    patch = json.loads(operation(c, 'patch', **params)['text'])
    assert [row['artifact_id'] for row in patch['observed_reads']] == [
        code['artifact_id'], test['artifact_id']]
    assert patch['observed_reads'][0]['file_sha256'] == code['file_sha256']
    assert patch['observed_reads_truncated'] is False
    assert patch['test_executed'] is False and patch['deployed'] is False


def test_many_observed_reads_cannot_hide_an_applied_patch_behind_receipt_capacity(setup):
    c, repo, _ = setup
    path='src/main/java/Logic.java'
    lines = ['class Logic {', 'int value = 1;'] + [
        'String line' + str(i) + '="' + 'A' * 240 + '";' for i in range(100)] + ['}']
    (repo/path).write_text('\n'.join(lines))
    operation(c,'open')
    first=json.loads(operation(c,'read',path=path,start=1,end=3)['text'])
    for start in range(4,84,10):
        operation(c,'read',path=path,start=start,end=start+5)
    with c.locked('example') as (_,directory):
        state = c.state(directory)
        state['baseline_failed'] = True
        controller.save(directory / 'state.json', state)
    result = operation(c, 'patch', path=path, expected_sha256=first['file_sha256'],
                       before='int value = 1;', after='int value = 2;')
    assert len(result['text']) <= controller.MAX_RECEIPT
    patch=json.loads(result['text'])
    assert patch['state']=='PATCH_APPLIED_TO_ISOLATED_COPY'
    assert patch['observed_reads_truncated'] is True
    assert c.read_receipt(result['id']) == result['text']
    read = json.loads(operation(c, 'read', path=path, start=1, end=3)['text'])
    assert 'int value = 2;' in read['content']


def test_bounded_navigation_omits_only_duplicate_previews_and_preserves_actual_test_state():
    from deepresearch_workflow.project_navigation import bounded_navigation
    from deepresearch_workflow.project_summary import byte_size
    value = {'schema_version':'project-operation-navigation/1','trusted_as_evidence':False,
             'execution_progress':{'phase':'report_evidence_pending'},
             'test_runs':[{'job_id':'current','tests':8,'errors':0,'passed':True}],
             'latest_test':{'job_id':'current','state':'COMPLETED'},
             'missing_report_originals':[{'source_id':'actual-patch-original'}],
             'observed_files':{'actual.java':{'file_sha256':'frozen',
                 'ranges':[{'source_id':'actual-code-original','content':'真实代码'*9000}]}},
             'changes':[{'source_id':'actual-change-original','diff':'exact actual diff\n'*3000}]}
    before=copy.deepcopy(value)
    view=bounded_navigation(value)
    assert byte_size(view)<=16384 and value==before
    for key in ['test_runs','latest_test','execution_progress','missing_report_originals']:
        assert view[key]==value[key]
    assert view['preview_projection']['omitted_text_previews'] > 0
    assert view['trusted_as_evidence'] is False
    assert 'actual-code-original' in json.dumps(view)


def test_identical_code_search_reuses_immutable_receipt_until_the_actual_revision_changes(setup):
    c, _, _ = setup
    operation(c,'open')
    first=operation(c,'search',query='int value',prefix='src/main/java/Logic.java')
    assert operation(c,'search',query='int value',prefix='src/main/java/Logic.java')==first
    proof=json.loads(first['text'])
    assert proof['query']=='int value' and proof['matches'][0]['line']==2
    read=json.loads(operation(c,'read',path='src/main/java/Logic.java')['text'])
    with c.locked('example') as (_,directory):
        state=c.state(directory)
        state['baseline_failed']=True
        controller.save(directory/'state.json',state)
    operation(c,'patch',path='src/main/java/Logic.java',expected_sha256=read['file_sha256'],
              before='int value = 1;',after='int value = 2;')
    changed=operation(c,'search',query='int value',prefix='src/main/java/Logic.java')
    assert changed['id']!=first['id']
    assert 'int value = 2;' in json.loads(changed['text'])['matches'][0]['text']
    assert c.read_receipt(first['id'])==first['text']


def test_constructor_memory_retains_only_actually_observed_code_and_current_file_hash():
    from deepresearch_workflow.project_navigation import constructor_excerpts
    text='10: public Logic(Manager manager) {\n11: this.tx = new Tx(manager);\n12: }'
    files={'src/main/java/Logic.java':{'file_sha256':'actual-file-sha','ranges':[
        {'start':10,'end':12,'content':text,'source_id':'actual-observed-source'}]},
        'src/main/java/Other.java':{'file_sha256':'other','ranges':[
            {'start':1,'end':1,'content':'1: new Other();','source_id':'usage-only'}]}}
    before=copy.deepcopy(files)
    anchors=constructor_excerpts(files)
    assert len(anchors)==1 and anchors[0]['excerpt']==text
    assert anchors[0]['source_id']=='actual-observed-source'
    assert anchors[0]['file_sha256']=='actual-file-sha'
    assert files==before


def test_receipt_read_cannot_replace_an_explicit_foreign_owner_or_run_identity(setup):
    c, _, cfg = setup
    receipt=operation(c,'open')
    for principal in [{'tenant_id':'t','owner_id':'foreign','run_id':'r'},
                      {'tenant_id':'t','owner_id':'u','run_id':'other'}]:
        reader=controller.Controller(cfg,copy.deepcopy(principal))
        with pytest.raises(controller.Denied,match='ARTIFACT_OWNER_MISMATCH'):
            reader.read_receipt(receipt['id'])
        assert reader.principal==principal
    # The trusted server read-id entry intentionally resolves the stored owner;
    # public evidence authorization still runs before that internal entry.
    internal=controller.Controller(cfg,{})
    assert internal.read_receipt(receipt['id'])==receipt['text']
    assert internal.principal['owner_id']=='u'


def test_search_pages_prioritize_editable_files_without_hiding_protected_sources(setup):
    c,repo,_=setup
    (repo/'src/main/java/AAA.java').write_text('class AAA { /* marker */ }')
    (repo/'src/main/java/Logic.java').write_text('\n'.join('marker '+str(i) for i in range(10)))
    operation(c,'open')
    with pytest.raises(controller.Denied,match='PROJECT_RANGE_INVALID'):
        operation(c,'search',query='marker',offset=0)
    c.principal['search_paging_policy']='project-search-paging/1'
    first=json.loads(operation(c,'search',query='marker')['text'])
    assert len(first['matches'])==8 and first['next_offset']==8
    assert all(v['path']=='src/main/java/Logic.java' for v in first['matches'])
    second=json.loads(operation(c,'search',query='marker',offset=8)['text'])
    assert second['next_offset'] is None and len(second['matches'])==3
    assert second['matches'][-1]['path']=='src/main/java/AAA.java'
    assert len({(v['path'],v['line']) for v in first['matches']+second['matches']})==11


def test_concurrent_source_change_leaves_snapshot_retryable_without_partial_code(setup,monkeypatch):
    c,repo,_=setup
    source=repo/'src/main/java/Logic.java'
    read=Path.read_bytes
    changed=False
    def changing(path):
        nonlocal changed
        content=read(path)
        if path==source and not changed:
            changed=True
            path.write_bytes(content.replace(b'int value = 1;',b'int value = 9;'))
        return content
    monkeypatch.setattr(Path,'read_bytes',changing)
    with pytest.raises(controller.Denied,match='SOURCE_CHANGED_DURING_SNAPSHOT'):
        operation(c,'open')
    with c.locked('example') as (_,directory):
        assert not (directory/'state.json').exists()
        assert not (directory/'workspace').exists() and not (directory/'base').exists()
        assert not list(directory.glob('snapshot-stage-*'))
    opened=json.loads(operation(c,'open')['text'])
    assert opened['state']=='OBSERVED'
    actual=json.loads(operation(c,'read',path='src/main/java/Logic.java')['text'])
    assert 'int value = 9;' in actual['content']


def test_readonly_mode_denies_even_legacy_raw_patch_arguments_before_any_change(setup):
    c,repo,_=setup
    c.principal['permission_mode']='inspect'
    operation(c,'open')
    read=json.loads(operation(c,'read',path='src/main/java/Logic.java')['text'])
    with c.locked('example') as (_,directory):
        state=c.state(directory)
        state['baseline_failed']=True
        controller.save(directory/'state.json',state)
    with pytest.raises(controller.Denied,match='PROJECT_READ_ONLY'):
        operation(c,'patch',path='src/main/java/Logic.java',expected_sha256=read['file_sha256'],
                  before='int value = 1;',after='int value = 2;')
    assert 'int value = 1;' in (repo/'src/main/java/Logic.java').read_text()


def test_registered_default_readonly_blocks_raw_legacy_patch_and_explicit_repair_is_separate(setup):
    c, repo, cfg = setup
    cfg['workspaces'][0]['default_task_mode'] = 'inspect'
    path = 'src/main/java/Logic.java'
    operation(c, 'open')
    read = json.loads(operation(c, 'read', path=path)['text'])
    params = dict(path=path, expected_sha256=read['file_sha256'],
                  before='value = 1', after='value = 2')
    with pytest.raises(controller.Denied, match='PROJECT_READ_ONLY'):
        operation(c, 'patch', **params)
    with c.locked('example') as (_, directory):
        assert 'value = 1' in (directory/'workspace'/path).read_text()
    repair = controller.Controller(cfg, {'tenant_id': 't', 'owner_id': 'u',
                                        'run_id': 'explicit-repair', 'permission_mode': 'repair'})
    operation(repair, 'open')
    with repair.locked('example') as (_, directory):
        state = repair.state(directory)
        state['baseline_failed'] = True  # Local guard fixture; no real test acceptance claim.
        controller.save(directory/'state.json', state)
    result = json.loads(operation(repair, 'patch', **params)['text'])
    assert result['state'] == 'PATCH_APPLIED_TO_ISOLATED_COPY'
    assert 'value = 1' in (repo/path).read_text()
