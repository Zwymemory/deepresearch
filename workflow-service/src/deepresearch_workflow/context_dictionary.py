"""Lossless model-only sharing. No truncation, semantic rewriting or new authority."""

from collections import Counter
from copy import deepcopy

from .agent_budget import canonical

ENCODING = "shared-context-values/1"
FIELD_ENCODING_POLICY = "project-bounded-working-set/1"
FIELD_ENCODING = "shared-context-fields/1"
FIELD_GUIDANCE = (
    "\nShared object fields (project-bounded-working-set/1): an object exactly "
    'of the form {"shared_fields":["fN",value0,value1,...]} reconstructs an '
    "object by pairing shared_context_fields.fN keys with the values in order. "
    "Resolve these recursively together with shared_ref. shared_literal still "
    "escapes a literal object. This is lossless field-name sharing, never a change "
    "to scopes, statuses, versions, counterevidence or original text."
)


def attach_field_guidance(request):
    """New encoding rules belong to the schema contract, not bounded instructions.

    Appending after model_copy must not bypass the instruction's DTO length cap.
    Preserve existing schema guidance (including initial planning) verbatim.
    """
    if (
        request.request_binding.get("project_working_set_policy") != FIELD_ENCODING_POLICY
        or request.payload.get("context_field_encoding") != FIELD_ENCODING
        or not request.payload.get("shared_context_fields")
    ):
        return request
    schema = deepcopy(request.result_schema)
    schema["description"] = schema.get("description", "") + FIELD_GUIDANCE
    return request.model_copy(update={"result_schema": schema})


def pack(payload, *, compact=False, reference_policy=None):
    from .context_references import POLICY as REFERENCE_POLICY

    if reference_policy not in (None, REFERENCE_POLICY):
        raise ValueError("invalid context reference policy")
    counts = Counter()
    field_sharing = (
        payload.get("projection_notes", {}).get("bounded_working_set", {}).get("policy")
        == FIELD_ENCODING_POLICY
    )

    def count(value):
        counts[canonical(value)] += 1
        if isinstance(value, dict):
            for child in value.values():
                count(child)
        elif isinstance(value, list):
            for child in value:
                count(child)

    count(payload)
    keys = [
        key
        for key, n in sorted(counts.items())
        if n > 1 and (n - 1) * len(key.encode()) > n * 24 + 16
    ]
    refs = {key: "v" + str(i) for i, key in enumerate(keys)}
    dictionary = {}

    def encode(value, literal=False):
        key = canonical(value)
        if not literal and key in refs:
            ref = refs[key]
            if ref not in dictionary:
                dictionary[ref] = encode(value, literal=True)
            return {"shared_ref": ref}
        if isinstance(value, dict):
            result = {k: encode(v) for k, v in sorted(value.items())}
            if set(value) in ({"shared_ref"}, {"shared_literal"}) or (
                field_sharing and set(value) == {"shared_fields"}
            ):
                return {"shared_literal": result}
            return result
        if isinstance(value, list):
            return [encode(v) for v in value]
        return deepcopy(value)

    # Root fields remain directly available for memory/request bindings.
    result = {k: encode(v, literal=True) for k, v in sorted(payload.items())}
    if field_sharing or reference_policy == REFERENCE_POLICY:
        # Permission gates read section discriminators before invoking a model.
        # Repetition must not hide schema_version (or another scalar binding)
        # behind either a value reference or a shared object-field shape.
        for key, value in payload.items():
            if (
                isinstance(value, dict)
                and isinstance(result.get(key), dict)
                and set(value) not in ({"shared_ref"}, {"shared_literal"}, {"shared_fields"})
            ):
                for field, child in value.items():
                    if not isinstance(child, (dict, list)):
                        result[key][field] = deepcopy(child)
    result["context_encoding"] = ENCODING
    result["shared_context_values"] = dictionary
    if compact:
        _inline_single_use(result, dictionary)
    if field_sharing:
        result = _share_field_shapes(result)
    if unpack(result) != payload:
        raise ValueError("context dictionary is not reversible")
    if reference_policy == REFERENCE_POLICY:
        from .context_references import shorten
        result = shorten(result)
    return result


def _share_field_shapes(payload):
    """Losslessly share repeated object field names under the new frozen policy.

    Repeated key lists are encoding overhead, not useful working memory. Root
    fields and the existing value dictionary remain directly addressable. Literal
    marker-shaped user objects are escaped by pack before this pass.
    """
    counts = Counter()

    def count(value):
        if isinstance(value, dict):
            if set(value) == {"shared_ref"}:
                return
            if set(value) == {"shared_literal"}:
                for child in value["shared_literal"].values():
                    count(child)
                return
            counts[tuple(sorted(value))] += 1
            for child in value.values():
                count(child)
        elif isinstance(value, list):
            for child in value:
                count(child)

    for key, value in payload.items():
        if key == "shared_context_values":
            for child in value.values():
                count(child)
        elif isinstance(value, dict) and set(value) not in ({"shared_ref"}, {"shared_literal"}):
            # Internal permission/binding gates inspect root sections directly.
            # Their keys must remain visible, including conversation schema_version.
            for child in value.values():
                count(child)
        elif key != "context_encoding":
            count(value)
    shapes = [
        keys
        for keys, uses in sorted(counts.items())
        if len(keys) > 1
        and uses > 1
        and (uses - 1) * len(canonical(list(keys)).encode()) > uses * 30 + 16
    ]
    if not shapes:
        return payload
    refs = {keys: "f" + str(i) for i, keys in enumerate(shapes)}

    def encode(value):
        if isinstance(value, dict):
            if set(value) == {"shared_ref"}:
                return deepcopy(value)
            if set(value) == {"shared_literal"}:
                return {
                    "shared_literal": {
                        key: encode(child) for key, child in value["shared_literal"].items()
                    }
                }
            keys = tuple(sorted(value))
            if keys in refs:
                return {"shared_fields": [refs[keys], *(encode(value[key]) for key in keys)]}
            return {key: encode(child) for key, child in value.items()}
        if isinstance(value, list):
            return [encode(child) for child in value]
        return deepcopy(value)

    result = {
        key: (
            {ref: encode(child) for ref, child in value.items()}
            if isinstance(value, dict) and set(value) not in ({"shared_ref"}, {"shared_literal"})
            else encode(value)
        )
        for key, value in payload.items()
    }
    result["shared_context_fields"] = {ref: list(keys) for keys, ref in refs.items()}
    result["context_field_encoding"] = FIELD_ENCODING
    return result if len(canonical(result).encode()) < len(canonical(payload).encode()) else payload


def _inline_single_use(result, dictionary):
    """Count encoded edges, not original copies hidden behind a shared parent.

    A child repeated in the original may occur only once in the encoded graph.
    Referencing that child adds overhead; inline it without changing any value.
    """
    while True:
        uses = Counter()

        def count(value, uses=uses):
            if isinstance(value, dict):
                if set(value) == {"shared_ref"}:
                    uses[value["shared_ref"]] += 1
                elif set(value) == {"shared_literal"}:
                    for child in value["shared_literal"].values():
                        count(child)
                else:
                    for child in value.values():
                        count(child)
            elif isinstance(value, list):
                for child in value:
                    count(child)

        for key, value in result.items():
            if key != "shared_context_values":
                count(value)
        for value in dictionary.values():
            count(value)
        removable = {key for key in dictionary if uses[key] <= 1}
        if not removable:
            return

        def inline(value, removable=removable):
            if isinstance(value, dict):
                if set(value) == {"shared_ref"} and value["shared_ref"] in removable:
                    return inline(dictionary[value["shared_ref"]])
                if set(value) == {"shared_literal"}:
                    return {
                        "shared_literal": {
                            key: inline(child) for key, child in value["shared_literal"].items()
                        }
                    }
                return {key: inline(child) for key, child in value.items()}
            if isinstance(value, list):
                return [inline(child) for child in value]
            return value

        for key, value in list(result.items()):
            if key != "shared_context_values":
                result[key] = inline(value)
        retained = {key: inline(value) for key, value in dictionary.items() if key not in removable}
        dictionary.clear()
        dictionary.update(retained)


def unpack(payload):
    from .context_references import METADATA, STAGING, decode
    if STAGING in payload:
        raise ValueError("context staging must finish before decoding")
    if METADATA in payload:
        return decode(payload)
    dictionary = payload["shared_context_values"]
    field_encoding = payload.get("context_field_encoding") == FIELD_ENCODING
    fields = payload.get("shared_context_fields", {}) if field_encoding else {}
    if not isinstance(fields, dict):
        raise ValueError("invalid shared field dictionary")

    def decode(value, active=()):
        if isinstance(value, dict):
            if set(value) == {"shared_ref"}:
                ref = value["shared_ref"]
                if ref in active or ref not in dictionary:
                    raise ValueError("invalid context dictionary reference")
                return decode(dictionary[ref], (*active, ref))
            if set(value) == {"shared_literal"}:
                return {k: decode(v, active) for k, v in value["shared_literal"].items()}
            if field_encoding and set(value) == {"shared_fields"}:
                values = value["shared_fields"]
                if (
                    not isinstance(values, list)
                    or not values
                    or not isinstance(values[0], str)
                    or values[0] not in fields
                    or not isinstance(fields[values[0]], list)
                    or not all(isinstance(key, str) for key in fields[values[0]])
                    or len(set(fields[values[0]])) != len(fields[values[0]])
                    or len(values) != len(fields[values[0]]) + 1
                ):
                    raise ValueError("invalid shared field reference")
                return {
                    key: decode(child, active)
                    for key, child in zip(fields[values[0]], values[1:], strict=True)
                }
            return {k: decode(v, active) for k, v in value.items()}
        if isinstance(value, list):
            return [decode(v, active) for v in value]
        return deepcopy(value)

    excluded = {"context_encoding", "shared_context_values"}
    if field_encoding:
        excluded.update({"context_field_encoding", "shared_context_fields"})
    return {k: decode(v) for k, v in payload.items() if k not in excluded}


def share_appended_strings(payload, *, compact_identifiers=False):
    """Share repeated long strings added after the original lossless projection.

    Existing references stay inert and retain their exact IDs. New entries hold
    strings only, so extending a dictionary cannot introduce a dependency cycle.
    No task, source, quote, result, history or selected memory is removed.
    """
    from .context_references import METADATA, STAGING, expand, finish_staging, shorten
    if STAGING in payload:
        return share_appended_strings(
            finish_staging(payload), compact_identifiers=compact_identifiers
        )
    if METADATA in payload:
        return shorten(
            share_appended_strings(expand(payload), compact_identifiers=compact_identifiers)
        )
    if payload.get("context_encoding") != ENCODING:
        return payload
    dictionary = payload.get("shared_context_values")
    if not isinstance(dictionary, dict):
        raise ValueError("invalid context dictionary")
    counts = Counter()

    def count(value):
        if isinstance(value, str):
            if len(value.encode()) >= (24 if compact_identifiers else 80):
                counts[value] += 1
        elif isinstance(value, dict):
            if set(value) != {"shared_ref"}:
                for key, child in value.items():
                    if key != "shared_context_fields":
                        count(child)
        elif isinstance(value, list):
            for child in value:
                count(child)

    count(payload)
    strings = [
        s
        for s, n in sorted(counts.items())
        if n > 1
        and (n - 1) * len(canonical(s).encode())
        > n * (24 if compact_identifiers else 32) + (16 if compact_identifiers else 32)
    ]
    if not strings:
        return payload
    used = set(dictionary)
    refs = {}
    ordinal = 0
    for text in strings:
        while "v" + str(ordinal) in used:
            ordinal += 1
        refs[text] = "v" + str(ordinal)
        used.add(refs[text])

    def encode(value):
        if isinstance(value, str) and value in refs:
            return {"shared_ref": refs[value]}
        if isinstance(value, dict):
            if set(value) == {"shared_ref"}:
                return deepcopy(value)
            return {
                k: (deepcopy(v) if k == "shared_context_fields" else encode(v))
                for k, v in value.items()
            }
        if isinstance(value, list):
            return [encode(v) for v in value]
        return deepcopy(value)

    result = encode(payload)
    result["shared_context_values"].update({ref: text for text, ref in refs.items()})
    if unpack(result) != unpack(payload):
        raise ValueError("extended context dictionary is not reversible")
    return result if len(canonical(result).encode()) < len(canonical(payload).encode()) else payload


def repack_appended_values(payload):
    """Rebuild sharing after navigation, only for frozen project wire policy 4.

    Appended structures can duplicate complete objects already in the dictionary.
    Unpack first so literal markers remain literals and dictionary entries cannot
    be mistaken for user data. The existing decoder rejects cycles/dangling IDs.
    This changes model presentation only; no source/checkpoint is rewritten.
    """
    from .context_references import STAGING, finish_staging
    if STAGING in payload:
        return finish_staging(payload)
    if payload.get("context_encoding") != ENCODING:
        return payload
    original = unpack(payload)
    from .context_references import METADATA
    revised = pack(original, compact=True, reference_policy=payload.get(METADATA))
    if unpack(revised) != original:
        raise ValueError("repacked context dictionary is not reversible")
    return (
        revised if len(canonical(revised).encode()) < len(canonical(payload).encode()) else payload
    )
