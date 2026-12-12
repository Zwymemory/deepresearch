"""Whole-wire capacity accounting and reversible sharing after navigation is appended."""
import copy
import json

import pytest

from deepresearch_workflow.agent_model import OpenAIAgentModel
from deepresearch_workflow.context_dictionary import (
    pack,
    repack_appended_values,
    share_appended_strings,
    unpack,
)

from .test_agent_json_transport import json_settings
from .test_project_reasoning import request


def test_appended_code_and_history_share_exact_strings_without_dropping_any_original():
    text = '当前代码\nif (error != null) return unavailable();\n' * 100
    original = {'source': text, 'task': 'preserve', 'literal': {'shared_ref': 'literal value'}}
    payload = pack(original, compact=True)
    payload['project_navigation'] = {'actual_code': text, 'original': text, 'deployed': False}
    before = copy.deepcopy(payload)
    revised = share_appended_strings(payload)
    assert len(json.dumps(revised).encode()) < len(json.dumps(payload).encode())
    assert unpack(revised) == {**original, 'project_navigation': payload['project_navigation']}
    assert payload == before and unpack(revised)['literal'] == {'shared_ref': 'literal value'}
    assert share_appended_strings(revised) == revised


def test_existing_dictionary_dependencies_never_become_cycles_or_lose_reference_identity():
    text = 'exact original ' * 300
    payload = pack({'old': [text, text, {'shared_literal': {'nested': text}}]}, compact=True)
    prior_ids = set(payload['shared_context_values'])
    payload['new_navigation'] = {'text': text, 'same': text}
    before = unpack(payload)
    revised = share_appended_strings(payload)
    assert prior_ids <= revised['shared_context_values'].keys()
    assert unpack(revised) == before
    assert share_appended_strings({'no_shared_encoding': text}) == {'no_shared_encoding': text}


def test_new_schema_wire_compaction_preserves_exact_schema_instruction_and_provider_cap():
    adapter = OpenAIAgentModel(json_settings(), None)
    base = request().model_copy(update={'payload': {'source': '原始测试结果', 'counts': [13, 0, 0]},
        'result_schema': {'type': 'object', 'properties': {
            'field_' + str(i): {'type': 'string', 'description': 'exact rule ' + str(i)}
            for i in range(80)}}})
    old = base.model_copy(update={'request_binding': {**base.request_binding,
        'project_wire_policy': 'project-wire-budget/1'}})
    new = base.model_copy(update={'request_binding': {**base.request_binding,
        'project_wire_policy': 'project-wire-budget/2'}})
    before, after = adapter.prepare(old), adapter.prepare(new)
    assert len(after.wire) < len(before.wire)
    old_body, new_body = json.loads(before.wire), json.loads(after.wire)
    assert old_body['messages'][1] == new_body['messages'][1]
    separator = '\nResult JSON Schema:\n'
    old_instruction, old_schema = old_body['messages'][0]['content'].split(separator)
    new_instruction, new_schema = new_body['messages'][0]['content'].split(separator)
    assert old_instruction == new_instruction
    assert json.loads(old_schema) == json.loads(new_schema) == base.result_schema
    assert old_body['max_tokens'] == new_body['max_tokens'] == base.max_output_tokens


def test_repack_shares_appended_objects_preserving_corrections_counterevidence_and_literals():
    record = {'id': 'actual-source', 'conditions': ['only current project', 'old port corrected'],
              'counterevidence': ['not universally true'], 'quote': '完整原文😀' * 180,
              'literal': {'shared_ref': 'literal user string'},
              'nested_literal': {'shared_literal': {'shared_ref': 'another literal'}}}
    initial = {'evidence': [record, record], 'question': 'keep original obligations'}
    payload = pack(initial, compact=True)
    # Appended values are plain data. Encode their literal marker-shaped objects
    # first, as required by the shared wire format.
    payload['navigation'] = pack({'record': record}, compact=True)['record']
    before = copy.deepcopy(payload)
    original = unpack(payload)
    revised = repack_appended_values(payload)
    assert unpack(revised) == original
    assert original['navigation'] == record
    assert payload == before
    assert len(json.dumps(revised).encode()) < len(json.dumps(payload).encode())
    assert repack_appended_values(revised) == revised


@pytest.mark.parametrize('dictionary', [
    {'v0': {'shared_ref': 'v0'}},
    {'v0': {'shared_ref': 'missing'}},
])
def test_repack_rejects_invalid_references_instead_of_silently_repairing_them(dictionary):
    with pytest.raises(ValueError, match='invalid context dictionary reference'):
        repack_appended_values(
            {
                "context_encoding": "shared-context-values/1",
                "shared_context_values": dictionary,
                "source": {"shared_ref": "v0"},
            }
        )


def test_repack_unencoded_payload_remains_unchanged():
    payload = {'literal': {'shared_ref': 'ordinary data'}}
    assert repack_appended_values(payload) is payload


def test_policy4_keeps_provider_limit_schema_and_output_reservation():
    adapter = OpenAIAgentModel(json_settings(), None)
    base = request()
    before = adapter.prepare(base.model_copy(update={'request_binding': {
        **base.request_binding, 'project_wire_policy': 'project-wire-budget/3'}}))
    after = adapter.prepare(base.model_copy(update={'request_binding': {
        **base.request_binding, 'project_wire_policy': 'project-wire-budget/4'}}))
    assert before.wire == after.wire
