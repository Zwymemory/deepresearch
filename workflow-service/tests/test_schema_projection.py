import copy

import pytest
from jsonschema import Draft202012Validator

from deepresearch_workflow.agent_obligations import ObligationContinuation
from deepresearch_workflow.schema_projection import reachable_schema


def test_actual_continuation_removes_only_unreachable_initial_declaration_definitions():
    original = ObligationContinuation.wire_schema()
    before = copy.deepcopy(original)
    revised = reachable_schema(original)
    assert original == before
    assert len(revised['$defs']) < len(original['$defs'])
    assert revised['properties'] == original['properties']
    for name, value in revised['$defs'].items():
        assert value == original['$defs'][name]
    Draft202012Validator.check_schema(revised)


def test_transitive_recursive_definitions_and_escaped_names_are_retained():
    original = {'type': 'object', 'properties': {'item': {'$ref': '#/$defs/a~1b'}}, '$defs': {
        'a/b': {'anyOf': [{'type': 'null'}, {'$ref': '#/$defs/nested'}]},
        'nested': {'type': 'object', 'properties': {'next': {'$ref': '#/$defs/a~1b'}},
                   'required': ['next']},
        'orphan': {'type': 'integer'},
    }}
    revised = reachable_schema(original)
    assert set(revised['$defs']) == {'a/b', 'nested'}
    for value in [{}, {'item': None}, {'item': {'next': None}}, {'item': 4}, {'item': {}}]:
        assert Draft202012Validator(original).is_valid(value) == Draft202012Validator(
            revised
        ).is_valid(value)


@pytest.mark.parametrize('extra', [
    {'$ref': 'https://example.test/schema'}, {'$ref': '#/properties/item'},
    {'$ref': '#/$defs/missing'}, {'$dynamicRef': '#node'}, {'$anchor': 'node'},
])
def test_unknown_references_are_not_guessed(extra):
    original = {'properties': {'item': extra}, '$defs': {'orphan': {'type': 'string'}}}
    assert reachable_schema(original) is original


def test_no_definition_projection_does_not_rewrite_other_data():
    original = {'type': 'object'}
    assert reachable_schema(original) is original
