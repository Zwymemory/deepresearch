"""A legacy inert enum can resume; arbitrary objects and pickle remain denied."""
from dataclasses import dataclass

import pytest
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer

from deepresearch_workflow.agent_budget import canonical
from deepresearch_workflow.checkpoint_codec import checkpoint_serializer
from deepresearch_workflow.domain import ToolName


@dataclass
class UntrustedCheckpointObject:
    value: str


def test_legacy_tool_enum_and_new_plain_json_origin_restore_identical_wire():
    codec = checkpoint_serializer()
    legacy = {'origin': {'tool': ToolName.RUN_VERIFICATION}, 'tasks': [{'status': 'pending'}]}
    restored = codec.loads_typed(codec.dumps_typed(legacy))
    current = {'origin': {'tool': ToolName.RUN_VERIFICATION.value},
               'tasks': [{'status': 'pending'}]}
    assert canonical(restored) == canonical(current)
    decoded = codec.loads_typed(codec.dumps_typed(current))
    assert type(decoded['origin']['tool']) is str
    assert decoded == current


def test_unknown_constructor_and_pickle_are_not_authorized():
    codec = checkpoint_serializer()
    raw = JsonPlusSerializer(allowed_msgpack_modules=True).dumps_typed(
        UntrustedCheckpointObject('not executable'))
    # Blocked dataclasses become inert dictionaries; the constructor is not run.
    decoded = codec.loads_typed(raw)
    assert decoded == {'value': 'not executable'}
    assert not isinstance(decoded, UntrustedCheckpointObject)
    with pytest.raises(NotImplementedError, match='pickle'):
        codec.loads_typed(('pickle', b'not a trusted checkpoint format'))
