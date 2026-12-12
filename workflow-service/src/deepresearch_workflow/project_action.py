"""Typed project operations adapt to the existing scoped/budgeted MCP path, never a shell."""
import copy
import json

import jsonschema

CONTRACT = 'project-operation/1'


class ProjectOperationEncodingError(ValueError):
    """A known serialized-argument bound, never an authority or factual rejection."""


def enabled(state):
    return state.get('context_snapshot', {}).get('code_workspace_binding', {}).get(
        'operation_contract') == CONTRACT


def operation_schema(*, paging=False, readonly=False):
    text = lambda n: {'type': 'string', 'minLength': 1, 'maxLength': n}  # noqa: E731
    path = text(240)
    position = {'type': 'integer', 'minimum': 1, 'maximum': 100000}
    job = {'type': 'string', 'pattern': '^job-[0-9a-f]{32}$'}
    variants = []
    fields = {
        'open': ({}, []), 'status': ({}, []), 'history': ({}, []),
        'list': ({'prefix': text(240), 'offset': {'type': 'integer', 'minimum': 0,
                                                'maximum': 1000}}, []),
        'search': ({'query': text(80), 'prefix': text(240)}, ['query']),
        'read': ({'path': path, 'start': position, 'end': position}, ['path']),
        'diff': ({'path': path}, ['path']),
        'patch': ({'path': path, 'expected_sha256': {'type': 'string',
                  'pattern': '^[0-9a-f]{64}$'}, 'before': text(350), 'after': text(350)},
                  ['path', 'expected_sha256', 'before', 'after']),
        'start_test': ({'test_profile': text(64)}, ['test_profile']),
        'poll_test': ({'job_id': job}, ['job_id']),
        'cancel_test': ({'job_id': job}, ['job_id']),
        'read_log': ({'job_id': job, 'start': position, 'end': position}, ['job_id']),
    }
    for name, (properties, required) in fields.items():
        if readonly and name == 'patch':
            continue
        if name == 'search' and paging:
            properties = {**properties, 'offset': {'type': 'integer', 'minimum': 0,
                                                 'maximum': 1000}}
        variants.append({'type': 'object', 'properties': {
            'operation': {'const': name}, **properties},
            'required': ['operation', *required], 'additionalProperties': False})
    return {'oneOf': variants}


INPUTS_POLICY = 'project-operation-inputs/1'
EXCLUSIVE_INPUTS_POLICY = 'project-operation-inputs/2'
INPUTS_POLICIES = (INPUTS_POLICY, EXCLUSIVE_INPUTS_POLICY)


def expose(schema, payload, *, paging=False, readonly=False, encoding_notice=False,
           utf16_notice=False, inputs_policy=None):
    """Advertise only for a newly frozen project binding; legacy schemas are untouched."""
    schema, payload = copy.deepcopy(schema), dict(payload)
    schema['properties']['action']['enum'].append('project_operation')
    schema['properties']['project_operation'] = {
        'anyOf': [operation_schema(paging=paging, readonly=readonly), {'type': 'null'}],
        'default': None,
        'description': 'For action=project_operation provide this object. Do not supply '
                       'profile, workspace, shell commands or arbitrary execution arguments.'}
    if inputs_policy in INPUTS_POLICIES:
        action_inputs = {
            'if': {'properties': {'action': {'const': 'project_operation'}},
                   'required': ['action']},
            'then': {'required': ['project_operation'],
                     'properties': {'project_operation': {'type': 'object'}}},
        }
        if inputs_policy == EXCLUSIVE_INPUTS_POLICY:
            action_inputs['then']['properties'].update({
                'tool': {'enum': [None, 'run_verification']}, 'query': {'type': 'null'},
            })
            action_inputs['else'] = {'properties': {'project_operation': {'type': 'null'}}}
        schema.setdefault('allOf', []).append(action_inputs)
    payload['project_operation_contract'] = {
        'version': CONTRACT, 'required_action_inputs': {'project_operation': ['project_operation']},
        'instruction': 'Use action=project_operation with a typed project_operation object '
                       'for code operations. For original evidence use action=read_source '
                       'and source_id; check_claims and publication keep their original contracts.'}
    if encoding_notice:
        payload['project_operation_contract']['serialized_query_limit'] = {
            'max_characters': 1000, 'json_escaping_included': True,
            'instruction': 'Use small unique before/after replacements. Both fields may fit '
                           'their individual schema bounds yet exceed the complete encoded '
                           'query limit. Split a larger change across subsequent actions; '
                           'never increase limits, broaden scope or modify protected tests.'}
        if utf16_notice:
            payload['project_operation_contract']['serialized_query_limit'].update(
                unit='utf16_code_units',
                unicode_requirement='Valid Unicode only. Supplementary characters count '
                                    'as two UTF-16 units at the Java MCP boundary.')
    return schema, payload


def decode(value, state):
    if not isinstance(value, dict):
        return value
    if 'project_operation' not in value and value.get('action') != 'project_operation':
        return value
    if not enabled(state) or 'run_verification' not in state.get('requested_scopes', []):
        raise ValueError('PROJECT_OPERATION_CONTRACT_NOT_AUTHORIZED')
    operation = value.get('project_operation')
    if value.get('action') != 'project_operation':
        if operation is not None:
            raise ValueError('PROJECT_OPERATION_ACTION_MISMATCH')
        return {k: v for k, v in value.items() if k != 'project_operation'}
    if value.get('tool') not in {None, 'run_verification'} or value.get('query') is not None:
        raise ValueError('PROJECT_OPERATION_MIXED_ARGUMENTS')
    binding = state['context_snapshot']['code_workspace_binding']
    paging = binding.get('search_paging_policy') == 'project-search-paging/1'
    jsonschema.Draft202012Validator(operation_schema(
        paging=paging, readonly=binding.get('permission_mode') == 'inspect')).validate(operation)
    spec = {'profile': 'project-workspace/1', 'workspace': binding['workspace_id'], **operation}
    query = json.dumps(spec, ensure_ascii=False, separators=(',', ':'), sort_keys=(
        binding.get('query_encoding') == 'project-query-canonical/1'))
    policy = binding.get('model_recovery')
    length = len(query)
    if policy == 'project-format-recovery/3':
        try:
            length = len(query.encode('utf-16-le')) // 2
        except UnicodeEncodeError:
            raise ProjectOperationEncodingError('PROJECT_OPERATION_UNICODE_INVALID') from None
    if length > 1000:
        if policy in {'project-format-recovery/2', 'project-format-recovery/3'}:
            raise ProjectOperationEncodingError(
                'PROJECT_OPERATION_PATCH_TOO_LARGE_USE_SMALLER_REPLACEMENT')
        raise ValueError('PROJECT_OPERATION_PATCH_TOO_LARGE_USE_SMALLER_REPLACEMENT')
    return {**{k: v for k, v in value.items() if k != 'project_operation'},
            'action': 'search', 'tool': 'run_verification', 'query': query}


def restore_legacy_query_order(wire, reconstructed, stored):
    """Recover only JSON member order lost by old canonical declaration storage.

    Reconstructed values have already passed the current frozen workspace/schema
    checks. No code, workspace, argument or scalar can be changed by this repair.
    """
    if any(type(value) is not dict for value in [wire, reconstructed, stored]):
        return wire
    if (wire.get('action') != 'project_operation'
            or type(wire.get('project_operation')) is not dict
            or any(value.get('action') != 'search' or value.get('tool') != 'run_verification'
                   for value in [reconstructed, stored])
            or reconstructed.get('query') == stored.get('query')):
        return wire
    from .agent_json import decode_json
    try:
        values = []
        for value in [reconstructed, stored]:
            query = value['query']
            if type(query) is not str or len(query) > 1000:
                return wire
            decoded = decode_json(query.encode(), 4096)
            if type(decoded) is not dict:
                return wire
            values.append(decoded)
        if values[0] != values[1] or set(wire['project_operation']) != (
                set(values[1]) - {'profile', 'workspace'}):
            return wire
    except Exception:
        return wire
    original = wire['project_operation']
    return {**wire, 'project_operation': {key: original[key] for key in values[1]
                                         if key in original}}
