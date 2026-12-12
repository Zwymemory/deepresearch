"""Frozen, reversible short reference markers; no original value is shortened."""

from copy import deepcopy

POLICY = "project-context-references/1"
METADATA = "context_reference_encoding"
STAGING = "context_reference_staging"
GUIDANCE = (
    "\nContext references project-context-references/1: with context_reference_encoding "
    'set to this policy, exactly {"r":"vN"} resolves shared_context_values.vN recursively. '
    '{"shared_literal":object} escapes a literal object, including a user-authored '
    '{"r":...}. Other object shapes stay literal. Resolve references before using '
    "actual IDs; this changes encoding only, never original text, scope or evidence."
)


def policy_for_state(state):
    binding = state.get("context_snapshot", {}).get("code_workspace_binding", {}) or {}
    return POLICY if binding.get("context_reference_policy") == POLICY else None


def decode(payload):
    """Reject malformed/unused graph entries as well as reachable bad references."""
    if (
        payload.get(METADATA) != POLICY
        or payload.get("context_encoding") != "shared-context-values/1"
    ):
        raise ValueError("invalid context reference encoding")
    dictionary = payload.get("shared_context_values")
    if not isinstance(dictionary, dict) or not all(
        isinstance(key, str) and key for key in dictionary
    ):
        raise ValueError("invalid context reference dictionary")
    field_encoding = payload.get("context_field_encoding")
    if field_encoding not in (None, "shared-context-fields/1"):
        raise ValueError("invalid context field encoding")
    shapes = payload.get("shared_context_fields", {})
    if not isinstance(shapes, dict) or (shapes and field_encoding is None):
        raise ValueError("invalid shared field dictionary")
    for key, fields in shapes.items():
        if (not isinstance(key, str) or not isinstance(fields, list)
                or not all(isinstance(field, str) for field in fields)
                or len(fields) != len(set(fields))):
            raise ValueError("invalid shared field shape")

    def visit(value, active=()):
        if isinstance(value, dict):
            if set(value) == {"r"}:
                ref = value["r"]
                if not isinstance(ref, str) or ref not in dictionary or ref in active:
                    raise ValueError("invalid context dictionary reference")
                return visit(dictionary[ref], (*active, ref))
            if set(value) == {"shared_ref"}:
                raise ValueError("mixed context reference encoding")
            if set(value) == {"shared_literal"}:
                literal = value["shared_literal"]
                if not isinstance(literal, dict):
                    raise ValueError("invalid context literal")
                return {key: visit(child, active) for key, child in literal.items()}
            if field_encoding and set(value) == {"shared_fields"}:
                values = value["shared_fields"]
                if (not isinstance(values, list) or not values or not isinstance(values[0], str)
                        or values[0] not in shapes or len(values) != len(shapes[values[0]]) + 1):
                    raise ValueError("invalid shared field reference")
                return {
                    key: visit(child, active)
                    for key, child in zip(shapes[values[0]], values[1:], strict=True)
                }
            return {key: visit(child, active) for key, child in value.items()}
        if isinstance(value, list):
            return [visit(child, active) for child in value]
        return deepcopy(value)

    try:
        # An unused dangling/cyclic entry must not become valid merely because a
        # particular decision does not happen to dereference it yet.
        for key, value in dictionary.items():
            visit(value, (key,))
        excluded = {METADATA, "context_encoding", "shared_context_values"}
        if field_encoding:
            excluded.update({"context_field_encoding", "shared_context_fields"})
        return {key: visit(value) for key, value in payload.items() if key not in excluded}
    except RecursionError:
        raise ValueError("context reference graph exceeds decoder capacity") from None


def shorten(payload):
    from .context_dictionary import unpack

    if METADATA in payload:
        decode(payload)
        return payload
    if payload.get("context_encoding") != "shared-context-values/1":
        return payload
    original = unpack(payload)

    def visit(value):
        if isinstance(value, dict):
            if set(value) == {"shared_ref"}:
                return {"r": deepcopy(value["shared_ref"])}
            if set(value) == {"shared_literal"}:
                return {
                    "shared_literal": {
                        key: visit(child) for key, child in value["shared_literal"].items()
                    }
                }
            result = {key: visit(child) for key, child in value.items()}
            # r is reserved only in the new grammar. It remains an ordinary
            # user key, including within dictionary entries and nested literals.
            return {"shared_literal": result} if set(value) == {"r"} else result
        if isinstance(value, list):
            return [visit(child) for child in value]
        return deepcopy(value)

    result = {key: visit(value) for key, value in payload.items()}
    result[METADATA] = POLICY
    # Memory/request gates inspect root sections before a model decodes aliases.
    # Protect scalar discriminators even when field-name sharing is not enabled.
    for key, value in original.items():
        if isinstance(value, dict) and set(value) not in (
            {"r"},
            {"shared_ref"},
            {"shared_literal"},
            {"shared_fields"},
        ):
            section = result.get(key)
            if not isinstance(section, dict) or set(section) in (
                {"r"},
                {"shared_fields"},
                {"shared_literal"},
            ):
                raise ValueError("encoded root section is not directly readable")
            for field, child in value.items():
                if not isinstance(child, (dict, list)):
                    section[field] = deepcopy(child)
    if decode(result) != original:
        raise ValueError("short context references are not reversible")
    return result


def expand(payload):
    """Use the legacy grammar while runtime appends previously unencoded data."""
    if METADATA not in payload:
        return payload
    original = decode(payload)

    def visit(value):
        if isinstance(value, dict):
            if set(value) == {"r"}:
                return {"shared_ref": deepcopy(value["r"])}
            if set(value) == {"shared_literal"}:
                return {
                    "shared_literal": {
                        key: visit(child) for key, child in value["shared_literal"].items()
                    }
                }
            return {key: visit(child) for key, child in value.items()}
        if isinstance(value, list):
            return [visit(child) for child in value]
        return deepcopy(value)

    result = {key: visit(value) for key, value in payload.items() if key != METADATA}
    from .context_dictionary import unpack
    if unpack(result) != original:
        raise ValueError("expanded context references are not reversible")
    return result


def stage_for_append(payload, state):
    if METADATA not in payload:
        return payload
    if policy_for_state(state) != POLICY:
        raise ValueError("context reference policy was not frozen")
    original = decode(payload)
    if any(
        key in original
        for key in (
            METADATA,
            STAGING,
            "context_encoding",
            "shared_context_values",
            "context_field_encoding",
            "shared_context_fields",
        )
    ):
        raise ValueError("context staging metadata collides with original fields")
    # Runtime adds original objects, not encoded fragments. Keep that phase
    # unambiguously plaintext so *all* marker-shaped appended data stays literal.
    return {**original, "context_encoding": "shared-context-values/1",
            "shared_context_values": {}, STAGING: POLICY}


def finish_staging(payload):
    if STAGING not in payload:
        return payload
    if (
        payload.get(STAGING) != POLICY
        or payload.get("context_encoding") != "shared-context-values/1"
        or payload.get("shared_context_values") != {}
        or METADATA in payload
        or "context_field_encoding" in payload
        or "shared_context_fields" in payload
    ):
        raise ValueError("invalid plaintext context staging")
    from .context_dictionary import pack
    original = {key: deepcopy(value) for key, value in payload.items()
                if key not in (STAGING, "context_encoding", "shared_context_values")}
    return pack(original, compact=True)


def attach(request, state):
    """Final encoding and complete system guidance, after all runtime appends."""
    from .context_dictionary import FIELD_GUIDANCE

    if policy_for_state(state) != POLICY:
        if METADATA in request.payload or STAGING in request.payload:
            raise ValueError("context reference policy was not frozen")
        return request
    if METADATA in request.payload:
        decode(request.payload)
    if request.payload.get("context_encoding") != "shared-context-values/1":
        return request
    payload = shorten(finish_staging(request.payload))
    schema = deepcopy(request.result_schema)
    description = schema.get("description", "").replace(
        FIELD_GUIDANCE, FIELD_GUIDANCE.replace("shared_ref", "r")
    )
    schema["description"] = (
        description if description.endswith(GUIDANCE) else description + GUIDANCE
    )
    instruction = request.instruction.replace('{"shared_ref":"vN"}', '{"r":"vN"}').replace(
        "never shared_ref values", "never r marker values")
    return request.model_copy(update={
        "payload": payload, "result_schema": schema, "instruction": instruction,
        "request_binding": {**request.request_binding, "project_context_reference_policy": POLICY},
    })
