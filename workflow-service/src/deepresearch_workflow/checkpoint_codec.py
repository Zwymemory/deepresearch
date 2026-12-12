"""Strict checkpoint codec with one historical, inert enum compatibility entry."""
from langgraph.checkpoint.serde._msgpack import SAFE_MSGPACK_TYPES
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer


def checkpoint_serializer():
    # Older candidate origins stored a ToolName StrEnum rather than its JSON string.
    # Do not allow the domain module, arbitrary constructors, or pickle fallback.
    return JsonPlusSerializer(
        pickle_fallback=False,
        allowed_msgpack_modules=[*SAFE_MSGPACK_TYPES,
                                 ('deepresearch_workflow.domain', 'ToolName')],
    )
