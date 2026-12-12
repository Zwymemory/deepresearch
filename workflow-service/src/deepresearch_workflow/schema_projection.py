"""Remove unreachable root $defs from a model-facing JSON schema only."""
from copy import deepcopy


def reachable_schema(schema):
    """Continuation drops initial declarations but Pydantic keeps their $defs.

    Preserve every referenced definition and transitive dependency unchanged.
    Unknown URI/anchor references disable projection rather than guessing.
    This is frozen wire-policy4 only; native validation retains original schema.
    """
    definitions = schema.get('$defs')
    if not isinstance(definitions, dict):
        return schema
    visited, pending = set(), []
    unsupported = False

    def scan(value):
        nonlocal unsupported
        if isinstance(value, dict):
            if any(
                k in value
                for k in ("$id", "$anchor", "$dynamicAnchor", "$dynamicRef", "$recursiveRef")
            ):
                unsupported = True
            ref = value.get('$ref')
            if isinstance(ref, str):
                if not ref.startswith('#/$defs/'):
                    unsupported = True
                else:
                    name = ref[len('#/$defs/'):].split('/')[0].replace('~1', '/').replace('~0', '~')
                    pending.append(name)
            for child in value.values():
                scan(child)
        elif isinstance(value, list):
            for child in value:
                scan(child)

    scan({k: v for k, v in schema.items() if k != '$defs'})
    while pending:
        name = pending.pop()
        if name in visited:
            continue
        if name not in definitions:
            unsupported = True
            break
        visited.add(name)
        scan(definitions[name])
    if unsupported or len(visited) == len(definitions):
        return schema
    result = deepcopy(schema)
    result['$defs'] = {k: v for k, v in result['$defs'].items() if k in visited}
    return result
