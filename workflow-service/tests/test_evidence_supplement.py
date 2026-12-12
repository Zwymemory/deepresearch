import copy
import hashlib
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from deepresearch_workflow import evidence_supplement as material
from deepresearch_workflow.agent_budget import canonical

from .test_investigation_retry_reference import frozen_retry


def test_shared_java_python_material_keys_are_byte_identical():
    root = Path(__file__).resolve().parents[2]
    rows = json.loads((root / 'src/test/resources/evidence-material-v1.json').read_text())
    for row in rows:
        assert material.material_key(row['evidence']) == row['expected_key'], row['name']


def original(identity='original', text='Exact first original', version=None):
    return {'evidence_id': identity, 'record_type': 'Evidence', 'run_id': 'run',
        'source': {'source_id': identity, 'kind': 'web', 'observed_at': 'first'},
        'snapshot': {'kind': 'web_text', 'text': text,
            'sha256': hashlib.sha256(text.encode()).hexdigest()},
        'applicability': {'version': version or {'status': 'unknown', 'value': None, 'reason': 'a'},
            'valid_at': {'status': 'unknown', 'value': None, 'reason': 'a'}}}


async def current_group():
    runtime, ledger, model, state, retry, _refs = await frozen_retry()
    state["context_snapshot"].update(
        memory_reliability_policy="memory-reliability/10",
        code_workspace_binding={
            "schema_version": "code-workspace-binding/1",
            "operation_contract": "project-operation/1",
            "evidence_supplement_policy": material.POLICY,
        },
    )
    state["evidence"] = [original()]
    task = state["tasks"][0]
    task["evidence_ids"] = ["original"]
    entry = next(iter(state['investigations'].values()))
    for packet in [state['packet'], entry['packet'], *entry['history']]:
        packet['required_evidence_ids'] = ['original']
        packet["follow_up_actions"] = [
            {"action": "search", "query": "specific gap", "reason": "Missing original"}
        ]
    return runtime, ledger, model, state, retry, entry, task


def test_content_version_fingerprint_ignores_envelope_ids_times_and_unknown_wording():
    first = original()
    duplicate = copy.deepcopy(first)
    duplicate.update(evidence_id='new-id', receipt_id='new-receipt')
    duplicate['source'].update(source_id='another-source', observed_at='later', title='new title')
    duplicate['applicability']['version']['reason'] = 'new unknown explanation'
    assert material.material_key(first) == material.material_key(duplicate)
    changed = original(text='Actually different original')
    assert material.material_key(first) != material.material_key(changed)
    v1 = original(version={'status': 'known', 'value': '1.0'})
    v2 = original(version={'status': 'known', 'value': '2.0'})
    assert material.material_key(v1) != material.material_key(v2)


def test_only_native_controlled_receipts_normalize_incidental_machine_envelopes():
    receipt = {'schema_version': 'verification-receipt/1', 'profile': 'project-workspace/1',
        'operation': 'read', 'workspace': 'owned', 'workspace_revision': 'a' * 64,
        'path': 'src/A.java', 'file_sha256': 'b' * 64, 'start': 1, 'end': 1,
        'total_lines': 1, 'complete_file': True, 'content': '1: exact',
        'artifact_id': 'one', 'completed_at': 'before', 'requested_end': 100}
    first = original(text=canonical(receipt))
    first['source'].update(kind='controlled_test', locator={'kind': 'test_result'})
    first['snapshot']['kind'] = 'test_observation'
    duplicate = copy.deepcopy(first)
    receipt.update(artifact_id='two', completed_at='after', requested_end=200)
    duplicate["snapshot"].update(
        text=canonical(receipt), sha256=hashlib.sha256(canonical(receipt).encode()).hexdigest()
    )
    assert material.material_key(first) == material.material_key(duplicate)
    first['source']['kind'] = duplicate['source']['kind'] = 'web'
    assert material.material_key(first) != material.material_key(duplicate)


async def test_group_check_input_and_explicit_task_selection_not_unrelated_run_evidence():
    _, _, _, state, _, entry, task = await current_group()
    assert material.blocked(state, task, entry, ['original'])
    state['evidence'].append(original('already-read-13-tests', 'Thirteen actual tests passed.'))
    assert material.blocked(state, task, entry, ['original'])
    assert material.blocked(state, task, entry)  # Task selection has not changed.
    assert not material.blocked(state, task, entry, ['already-read-13-tests'])
    duplicate = original('new-receipt', 'Exact first original')
    state['evidence'].append(duplicate)
    assert material.blocked(state, task, entry, ['new-receipt'])


async def test_runtime_rejects_before_check_reservation_without_mutating_frozen_state():
    runtime, ledger, _, state, retry, _entry, _ = await current_group()
    state['decision'] = {**retry, 'evidence_ids': ['original']}
    state["action_sequence"] += 1
    state["decision_steps"] += 1
    ledger.save_tasks = AsyncMock(wraps=ledger.save_tasks)
    ledger.save_requirements = AsyncMock(wraps=ledger.save_requirements)
    before, rows, calls = (
        copy.deepcopy(state),
        copy.deepcopy(ledger.rows),
        len(runtime.evidence.calls),
    )
    update = await runtime.act(state)
    assert update['observations'][-1]['errorCode'] == material.ERROR
    assert update['tasks'] == before['tasks']
    assert 'investigations' not in update and 'packet' not in update
    assert state == before and len(runtime.evidence.calls) == calls and ledger.rows == rows
    ledger.save_tasks.assert_not_awaited()
    ledger.save_requirements.assert_not_awaited()
    assert update['no_progress'] == before['no_progress'] + 1


async def test_new_already_read_material_admits_exact_group_and_retains_history(monkeypatch):
    runtime, _, _, state, retry, entry, _ = await current_group()
    extra = original('tests', 'New completed 13-test observation')
    state['evidence'].append(extra)
    state['decision'] = {**retry, 'evidence_ids': ['original', 'tests']}
    state["action_sequence"] += 1
    state["decision_steps"] += 1

    async def preserve(_state, _task, claims, *_args, **_kwargs):
        return claims, {'status': 'PRESERVED'}
    monkeypatch.setattr('deepresearch_workflow.agent_draft.curate_draft', preserve)
    before = copy.deepcopy(entry)
    update = await runtime.act(state)
    assert len(runtime.evidence.calls) == 2
    assert runtime.evidence.calls[-1][2] == before['claim_specs']
    saved = next(iter(update['investigations'].values()))
    assert saved['history'][0] == before['history'][0] and len(saved['history']) == 2
    assert update['packet']['dispute_round'] == 1


async def test_navigation_withholds_immediate_retry_until_effective_selection_adds_material():
    runtime, _, _, state, _, entry, task = await current_group()
    row = runtime.planning_context(state)['current_work_summary']['retry_investigations'][0]
    assert row['supplement_required'] and 'retry_action' not in row
    assert row['research_actions'] == entry['packet']['follow_up_actions']
    state['evidence'].append(original('new', 'New relevant original'))
    task['evidence_ids'].append('new')
    row = runtime.planning_context(state)['current_work_summary']['retry_investigations'][0]
    assert row['retry_action']['evidence_ids'] == ['original', 'new']


@pytest.mark.parametrize(
    "field,value", [("attempt_status", "failed"), ("unusable_check", {"unknown": True})]
)
async def test_failed_unknown_attempts_keep_old_fences_instead_of_gaining_a_retry(field, value):
    _, _, _, state, _, entry, task = await current_group()
    entry[field] = value
    assert not material.blocked(state, task, entry)  # Existing retry reference/fence still rejects.


async def test_old_policy_and_non_research_completed_packet_remain_unchanged():
    runtime, _, _, state, _, entry, task = await current_group()
    state['context_snapshot']['code_workspace_binding'].pop('evidence_supplement_policy')
    assert not material.blocked(state, task, entry)
    row = runtime.planning_context(state)['current_work_summary']['retry_investigations'][0]
    assert 'retry_action' in row and 'supplement_required' not in row
    state["context_snapshot"]["code_workspace_binding"]["evidence_supplement_policy"] = (
        material.POLICY
    )
    entry['packet']['follow_up_actions'] = []
    assert not material.blocked(state, task, entry)


async def test_ninth_duplicate_and_large_native_request_keep_durable_capacity_precedence():
    _, _, _, state, _, entry, task = await current_group()
    state["context_snapshot"]["code_workspace_binding"]["evidence_capacity_policy"] = (
        "project-evidence-capacity/1"
    )
    duplicates = [original("copy-" + str(i)) for i in range(8)]
    state["evidence"].extend(duplicates)
    assert not material.blocked(
        state, task, entry, ["original", *[e["evidence_id"] for e in duplicates]]
    )
    assert material.blocked(state, task, entry, ['original'])
    state['context_snapshot']['conversation_context'] = {'exact_original': '汉' * 22000}
    assert not material.blocked(state, task, entry, ['original'])
