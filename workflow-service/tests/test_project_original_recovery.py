"""Duplicate code reads recover one owned original without inventing a patch or evidence."""
import copy
import json
from unittest.mock import AsyncMock

import pytest

from deepresearch_workflow.agent_decision_instruction import POLICY_VERSION
from deepresearch_workflow.project_navigation import repeated_code_original

from .test_decision_contract import context


def repeated_state():
    artifact = 'verify-00000000-0000-0000-0000-000000000001'
    value = {'profile': 'project-workspace/1', 'workspace': 'example', 'operation': 'read',
             'artifact_id': artifact, 'path': 'src/main/Logic.java', 'content': 'actual code'}
    source = 'verification:' + artifact
    return {'context_snapshot': {'code_workspace_binding': {'workspace_id': 'example'}},
            'no_progress': 1, 'evidence': [],
            'candidates': [{'source_id': source, 'content': json.dumps(value)}],
            'observations': [{'action': 'search', 'tool': 'run_verification',
                              'verification': value}]}, source


def test_only_an_owned_project_code_receipt_is_recovered_once():
    state, source = repeated_state()
    before = copy.deepcopy(state)
    assert repeated_code_original(state) == source and state == before
    state['evidence'] = [{'source': {'source_id': source}, 'availability': 'available',
                          'freshness': 'fresh', 'validity': 'unassessed'}]
    assert repeated_code_original(state) is None


@pytest.mark.parametrize('mutation', ['unbound', 'foreign', 'not_duplicate', 'web',
                                      'not_read', 'unknown_candidate', 'changed_candidate'])
def test_recovery_does_not_expand_source_authority(mutation):
    state, _ = repeated_state()
    if mutation == 'unbound':
        state['context_snapshot'] = {}
    elif mutation == 'foreign':
        state['context_snapshot']['code_workspace_binding']['workspace_id'] = 'foreign'
    elif mutation == 'not_duplicate':
        state['no_progress'] = 0
    elif mutation == 'web':
        state['observations'][0]['tool'] = 'web_search'
    elif mutation == 'not_read':
        state['observations'][0]['verification']['operation'] = 'patch'
    elif mutation == 'unknown_candidate':
        state['candidates'] = []
    else:
        state['candidates'][0]['content'] = '{}'
    assert repeated_code_original(state) is None


async def test_runtime_recovers_before_no_progress_stop_without_an_unbudgeted_model_call():
    runtime, ledger, model, _, state = await context(POLICY_VERSION)
    repeated, source = repeated_state()
    state.update(repeated)
    state['no_progress'] = 2
    before_models = len(model.calls)
    selected = await runtime.decide(state)
    assert selected['decision']['action'] == 'read_source'
    assert selected['decision']['source_id'] == source
    assert len(model.calls) == before_models
    original = {'evidence_id': 'actual-original', 'record_type': 'Evidence',
                'source': {'source_id': source}, 'snapshot': {'text': 'actual code', 'sha256': 's'},
                'availability': 'available', 'freshness': 'fresh', 'validity': 'unassessed'}
    runtime.evidence.read = AsyncMock(return_value={'records': [original]})
    count = len(ledger.rows)
    state.update(selected)
    state.update(await runtime.act(state))
    assert len(ledger.rows) == count + 1
    assert runtime.evidence.read.await_count == 1 and state['no_progress'] == 0
    assert repeated_code_original(state) is None
    replay = await runtime.act(state)
    assert replay == {} and runtime.evidence.read.await_count == 1
