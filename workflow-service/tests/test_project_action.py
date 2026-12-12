"""Typed code operations keep server scope, budget path and frozen obligations."""
import copy
import json

import jsonschema
import pytest

from deepresearch_workflow.agent_decision_instruction import POLICY_VERSION
from deepresearch_workflow.project_action import (
    CONTRACT,
    EXCLUSIVE_INPUTS_POLICY,
    INPUTS_POLICY,
    decode,
    expose,
)

from .test_decision_contract import context, continuation_wire


def bound():
    return {'requested_scopes': ['run_verification'], 'context_snapshot': {
        'code_workspace_binding': {'workspace_id': 'owned', 'operation_contract': CONTRACT}}}


def typed(operation, **kwargs):
    return {'action': 'project_operation', 'project_operation': {'operation': operation, **kwargs}}


def test_typed_patch_adapts_only_to_the_authorized_workspace_and_existing_mcp_protocol():
    state = bound()
    value = typed('patch', path='src/main/Logic.java', expected_sha256='a' * 64,
                  before='old', after='new')
    before = copy.deepcopy(value)
    result = decode(value, state)
    assert value == before and result['action'] == 'search'
    assert result['tool'] == 'run_verification'
    spec = json.loads(result['query'])
    assert spec['profile'] == 'project-workspace/1' and spec['workspace'] == 'owned'
    assert spec['before'] == 'old' and spec['after'] == 'new'
    assert 'project_operation' not in result


@pytest.mark.parametrize('extra', [{'workspace': 'foreign'}, {'profile': 'shell'},
                                   {'command': 'whoami'}, {'root': '/Users'}])
def test_model_cannot_override_bound_identity_or_supply_an_execution_command(extra):
    with pytest.raises(jsonschema.ValidationError):
        decode({'action': 'project_operation', 'project_operation': {'operation': 'open', **extra}},
               bound())


def test_new_action_requires_its_frozen_contract_and_scope_and_never_mix_search_arguments():
    for state in [{}, {'context_snapshot': bound()['context_snapshot'], 'requested_scopes': []}]:
        with pytest.raises(ValueError, match='NOT_AUTHORIZED'):
            decode(typed('open'), state)
    with pytest.raises(ValueError, match='MIXED_ARGUMENTS'):
        decode({**typed('open'), 'query': 'something else'}, bound())
    with pytest.raises(ValueError, match='ACTION_MISMATCH'):
        decode({**typed('open'), 'action': 'read_source'}, bound())
    value = {'action': 'read_source', 'source_id': 'verification:original',
             'project_operation': None}
    assert decode(value, bound()) == {'action': 'read_source', 'source_id': 'verification:original'}
    legacy = {'action': 'search', 'tool': 'web_search', 'query': 'official API'}
    assert decode(legacy, {}) == legacy


def test_operation_schema_extension_does_not_mutate_legacy_schema_or_claim_support():
    schema = {'properties': {'action': {'enum': ['search', 'stop_with_gaps']}}}
    original = copy.deepcopy(schema)
    exposed, payload = expose(schema, {'question': 'Original obligation'})
    assert schema == original
    assert 'project_operation' in exposed['properties']['action']['enum']
    assert payload['question'] == 'Original obligation'
    assert 'claim' not in payload['project_operation_contract']


@pytest.mark.parametrize('continuation', [False, True])
@pytest.mark.parametrize('inputs_policy', [INPUTS_POLICY, EXCLUSIVE_INPUTS_POLICY])
def test_typed_operation_schema_requires_an_object_only_for_the_typed_action(
    continuation, inputs_policy,
):
    from deepresearch_workflow.agent_obligations import (
        CONTINUATION_VERSION,
        ObligationContinuation,
        ObligationDecision,
    )

    from .test_obligation_alignment import initial_wire

    value = initial_wire()
    schema = ObligationDecision.model_json_schema()
    if continuation:
        schema = ObligationContinuation.wire_schema()
        value.pop('obligations')
        value.pop('constraints')
        value.update(continuation_contract=CONTINUATION_VERSION, requirements_ref='a' * 64)
    state = bound()
    state['context_snapshot']['code_workspace_binding'].update(
        permission_mode='inspect', search_paging_policy='project-search-paging/1')
    old, _ = expose(schema, {}, paging=True, readonly=True)
    new, _ = expose(schema, {}, paging=True, readonly=True, inputs_policy=inputs_policy)
    jsonschema.Draft202012Validator.check_schema(new)
    old_validator = jsonschema.Draft202012Validator(old)
    new_validator = jsonschema.Draft202012Validator(new)
    # Both synthetically reproduce the shape class indicated by 03e's root composition error.
    for arguments in ({}, {'project_operation': None}):
        old_validator.validate({**value, **arguments})
        new_validator.validate({**value, **arguments})
        malformed = {**value, **arguments, 'action': 'project_operation'}
        old_validator.validate(malformed)
        with pytest.raises(jsonschema.ValidationError) as late:
            decode(malformed, state)
        assert late.value.validator == 'oneOf' and not late.value.absolute_path
        with pytest.raises(jsonschema.ValidationError) as early:
            new_validator.validate(malformed)
        assert early.value.validator in {'required', 'type'}

    for operation in (typed('open'), typed('read', path='src/main/Logic.java', start=1, end=9),
                      typed('search', query='constructor', offset=8)):
        candidate = {**value, **operation}
        new_validator.validate(candidate)
        assert json.loads(decode(candidate, state)['query'])['workspace'] == 'owned'
    for operation in (typed('open', workspace='foreign'), typed('open', profile='shell'),
                      typed('patch', path='src/main/Logic.java', expected_sha256='a' * 64,
                            before='old', after='new')):
        assert not new_validator.is_valid({**value, **operation})
    with pytest.raises(ValueError, match='MIXED_ARGUMENTS'):
        decode({**value, **typed('open'), 'query': 'legacy argument'}, state)
    with pytest.raises(ValueError, match='NOT_AUTHORIZED'):
        decode({**value, **typed('open')}, {**state, 'requested_scopes': []})


def test_exclusive_project_inputs_match_decoder_across_all_actions():
    from deepresearch_workflow.agent_obligations import ObligationContinuation

    base = ObligationContinuation.wire_schema()
    old, _ = expose(base, {}, inputs_policy=INPUTS_POLICY)
    new, _ = expose(base, {}, inputs_policy=EXCLUSIVE_INPUTS_POLICY)
    old_validator = jsonschema.Draft202012Validator(old)
    new_validator = jsonschema.Draft202012Validator(new)
    value = {
        'planner_contract': 'agent-planning-obligations/3',
        'claims_contract': 'agent-obligation-claims/1',
        'continuation_contract': 'agent-frozen-requirements/2',
        'requirements_ref': 'a' * 64, 'reason': 'Controlled argument shape',
    }
    for action in base['properties']['action']['enum']:
        ordinary = {**value, 'action': action}
        if action == 'search':
            ordinary.update(tool='web_search', query='legacy search query')
        mixed = {**ordinary, 'project_operation': {'operation': 'open'}}
        old_validator.validate(mixed)
        with pytest.raises(ValueError, match='ACTION_MISMATCH'):
            decode(mixed, bound())
        assert not new_validator.is_valid(mixed)
        new_validator.validate(ordinary)
        new_validator.validate({**ordinary, 'project_operation': None})
        assert decode({**ordinary, 'project_operation': None}, bound()) == ordinary

    selected = {**value, **typed('open')}
    for arguments in ({}, {'query': None}, {'tool': None},
                      {'tool': 'run_verification', 'query': None}):
        wire = {**selected, **arguments}
        new_validator.validate(wire)
        assert decode(wire, bound())['tool'] == 'run_verification'
    for arguments in ({'query': 'legacy search query'}, {'tool': 'web_search'},
                      {'tool': 'run_verification', 'query': 'legacy search query'}):
        mixed = {**selected, **arguments}
        old_validator.validate(mixed)
        assert not new_validator.is_valid(mixed)
        with pytest.raises(ValueError, match='MIXED_ARGUMENTS'):
            decode(mixed, bound())


@pytest.mark.parametrize('mix', ['action', 'tool', 'query'])
async def test_exclusive_project_inputs_use_one_counted_schema_repair_before_decode(mix):
    from deepresearch_workflow.agent_model import OpenAIAgentModel
    from deepresearch_workflow.graph import ModelCallError

    from .test_agent_first_planning import PlanningLedger
    from .test_agent_json_transport import json_settings
    from .test_decision_format_repair_runtime import ClassifiedLedger, Replies, setup

    runtime, ledger, state, _, base = await setup('memory-reliability/10')
    state['decision_steps'] = 4
    state['context_snapshot']['project_summary_policy']['enabled'] = False
    state['context_snapshot'].update(bound()['context_snapshot'])
    binding = state['context_snapshot']['code_workspace_binding']
    binding.update(
        operation_schema_policy=INPUTS_POLICY,
        model_recovery="project-format-recovery/3",
        permission_mode="inspect",
        wire_policy="project-wire-budget/4",
        reasoning_policy="project-reasoning-adaptive/1",
    )
    runtime.budget = runtime.budget.model_copy(update={'project_engineering': True})
    state['requested_scopes'].append('run_verification')
    operation = {**base, **typed('open')}
    if mix == 'action':
        good = {**base, 'action': 'read_source', 'source_id': 'verification:example'}
        bad = {**good, 'project_operation': operation['project_operation']}
    else:
        good = operation
        bad = {**good, **({'tool': 'web_search'} if mix == 'tool' else {'query': 'legacy query'})}

    key = 'model:agent:decision-5'
    runtime.model = Replies(bad, good)
    with pytest.raises(ModelCallError) as original:
        await runtime.decide(state)
    assert original.value.error_class == 'application_internal'
    assert original.value.validation_stage == 'planning_decision'
    assert len(runtime.model.calls) == 1
    assert ledger.rows[key]['status'] == 'UNKNOWN'

    # Separate new-run receipt fence. The /1 failure is never reclassified or replayed as /2.
    ledger = PlanningLedger()
    runtime.ledger = ClassifiedLedger(ledger)
    binding['operation_schema_policy'] = EXCLUSIVE_INPUTS_POLICY
    runtime.model = Replies(bad, good)
    selected = await runtime.decide(state)
    assert selected['decision'] == good
    repair_key = key + '-repair-1'
    assert set(ledger.rows) == {key, repair_key}
    assert ledger.rows[key]['status'] == 'UNKNOWN'
    assert ledger.rows[repair_key]['status'] == 'SETTLED'
    failure = ledger.rows[key]['usage']['model_failure']
    assert failure['validation_stage'] == 'result_schema' and failure['retryable'] is False
    assert (
        ledger.rows[key]["usage"]["output_tokens"]
        == ledger.rows[repair_key]["usage"]["output_tokens"]
        == 17
    )
    first, repair = runtime.model.calls
    assert first.result_schema == repair.result_schema
    assert first.max_output_tokens == repair.max_output_tokens == 8192
    assert first.request_binding['project_operation_schema_policy'] == EXCLUSIVE_INPUTS_POLICY
    assert repair.payload['decision_format_repair']['failure'] == {
        'error_class': 'schema_validation', 'validation_stage': 'result_schema'}
    system = json.loads(OpenAIAgentModel(json_settings(), None).prepare(first).wire)["messages"][0][
        "content"
    ]
    sent_schema = json.loads(system.split('\nResult JSON Schema:\n', 1)[1])
    validator = jsonschema.Draft202012Validator(sent_schema)
    assert not validator.is_valid(bad)
    validator.validate(good)
    runtime.claim_token = 'new-format-lease'
    assert (await runtime.decide(state))['decision'] == good
    assert len(runtime.model.calls) == 2 and not ledger.tasks and not state['evidence']
    runtime.evidence.publish.assert_not_awaited()


@pytest.mark.parametrize('arguments', [{}, {'project_operation': None}])
async def test_first_typed_operation_format_repair_replays_from_checkpoint_under_new_lease(
    arguments,
):
    from langgraph.checkpoint.memory import MemorySaver

    from deepresearch_workflow.agent_model import OpenAIAgentModel
    from deepresearch_workflow.agent_obligations import CONTINUATION_VERSION, PLANNER_VERSION
    from deepresearch_workflow.checkpoint_codec import checkpoint_serializer
    from deepresearch_workflow.graph import StaleClaimError

    from .test_agent_first_planning import PlanningLedger, graph
    from .test_agent_first_planning import state as initial_state
    from .test_agent_json_transport import json_settings
    from .test_decision_format_repair_runtime import ClassifiedLedger, Replies
    from .test_obligation_alignment import initial_wire

    bad = {**initial_wire(), **arguments, 'action': 'project_operation'}
    good = {**bad, **typed('open')}
    ledger = PlanningLedger()
    model = Replies(bad, good)
    runtime = graph(model, ClassifiedLedger(ledger), legacy_fixture=False)
    runtime.budget = runtime.budget.model_copy(update={'project_engineering': True})
    state = initial_state()
    state.update(planner_contract=PLANNER_VERSION, continuation_contract=CONTINUATION_VERSION,
                 instruction_policy=POLICY_VERSION, action_sequence=0)
    state['context_snapshot'].update(bound()['context_snapshot'],
        memory_reliability_policy='memory-reliability/10',
        project_summary_policy={'projection_encoding': 'shared-context-values/1', 'enabled': False})
    state['context_snapshot']['code_workspace_binding'].update(
        model_recovery='project-format-recovery/3', query_encoding='project-query-canonical/1',
        permission_mode='inspect', wire_policy='project-wire-budget/4',
        operation_schema_policy=INPUTS_POLICY, reasoning_policy='project-reasoning-adaptive/1')
    state['requested_scopes'].append('run_verification')

    saver = MemorySaver(serde=checkpoint_serializer())
    config = {'configurable': {'thread_id': state['run_id']}}
    await runtime.compile(checkpointer=saver, interrupt_after=['compress']).ainvoke(state, config)
    settle = ledger.settle

    async def lose_lease_after_repair(*args, **kwargs):
        await settle(*args, **kwargs)
        if args[2].endswith('-repair-1'):
            raise StaleClaimError('repair settled before decision checkpoint')

    ledger.settle = lose_lease_after_repair
    compiled = runtime.compile(checkpointer=saver, interrupt_after=['decide'])
    with pytest.raises(StaleClaimError):
        await compiled.ainvoke(None, config)
    assert (await compiled.aget_state(config)).next == ('decide',)
    original_key = 'model:agent:decision-1'
    repair_key = original_key + '-repair-1'
    assert set(ledger.rows) == {original_key, repair_key}
    original, repaired = ledger.rows[original_key], ledger.rows[repair_key]
    assert original['status'] == 'UNKNOWN' and repaired['status'] == 'SETTLED'
    assert original['usage']['model_failure']['validation_stage'] == 'result_schema'
    assert original['usage']['model_failure']['retryable'] is False
    assert original['usage']['output_tokens'] == repaired['usage']['output_tokens'] == 17
    first, repair = model.calls
    assert first.max_output_tokens == repair.max_output_tokens == 8192
    assert first.result_schema == repair.result_schema
    assert first.request_binding['project_operation_schema_policy'] == INPUTS_POLICY
    assert repair.payload['decision_format_repair']['failure'] == {
        'error_class': 'schema_validation', 'validation_stage': 'result_schema'}
    prepared = OpenAIAgentModel(json_settings(), None).prepare(first)
    system = json.loads(prepared.wire)['messages'][0]['content']
    sent_schema = json.loads(system.split('\nResult JSON Schema:\n', 1)[1])
    assert sent_schema['allOf'] == first.result_schema['allOf']
    assert not jsonschema.Draft202012Validator(sent_schema).is_valid(bad)

    before = copy.deepcopy(ledger.rows)
    runtime.claim_token = 'new-format-repair-lease'
    await compiled.ainvoke(None, config)
    recovered = (await compiled.aget_state(config)).values
    assert recovered['decision'] == good
    assert not recovered['evidence']
    assert len(model.calls) == 2 and ledger.rows == before


async def test_typed_continuation_preserves_exact_frozen_requirements_and_uses_normal_tool_action():
    runtime, _, _, _, state = await context(POLICY_VERSION)
    state['context_snapshot'].update(bound()['context_snapshot'])
    state['requested_scopes'].append('run_verification')
    manifest = copy.deepcopy(state['original_requirements'])
    raw = {**continuation_wire(state), **typed('read', path='src/main/Logic.java', start=1, end=60)}
    result = runtime.planning_decision(raw, state)
    assert result.action == 'search' and result.tool == 'run_verification'
    assert json.loads(result.query)['workspace'] == 'owned'
    assert state['original_requirements'] == manifest


async def test_first_typed_operation_reconstructs_from_actual_settlement_with_native_binding():
    from deepresearch_workflow.agent_obligations import CONTINUATION_VERSION, PLANNER_VERSION
    from deepresearch_workflow.agent_question_segments import declaration_drafts
    from deepresearch_workflow.agent_requirements import RequirementError

    from .test_agent_first_planning import PlanningLedger, graph
    from .test_agent_first_planning import state as initial_state
    from .test_obligation_alignment import SequenceModel, initial_wire

    wire = initial_wire()
    wire.pop('tool', None)
    wire.pop('query', None)
    wire.update(typed('open'))
    ledger = PlanningLedger()
    runtime = graph(SequenceModel(wire), ledger, legacy_fixture=False)
    state = initial_state()
    state.update(planner_contract=PLANNER_VERSION, continuation_contract=CONTINUATION_VERSION,
                 instruction_policy=POLICY_VERSION, action_sequence=0)
    state['context_snapshot'].update(bound()['context_snapshot'])
    state['requested_scopes'].append('run_verification')
    selected = await runtime.decide(state)
    receipt = ledger.rows['model:agent:decision-1']['result']
    raw = json.loads(receipt['request_binding']['planner_declaration'])
    assert raw['action'] == 'project_operation'
    reconstructed = declaration_drafts(state['question'], receipt,
                                       native_context=state['context_snapshot'])
    assert reconstructed == receipt['value']['requirements']
    for changed in [{}, {'code_workspace_binding': {
            'workspace_id': 'foreign', 'operation_contract': CONTRACT}}]:
        with pytest.raises(RequirementError):
            declaration_drafts(state['question'], receipt, native_context=changed)
    assert selected['decision']['action'] == 'project_operation'


def test_search_paging_requires_its_frozen_policy_and_preserves_exact_offset():
    value=typed('search',query='constructor',prefix='src/main/',offset=8)
    with pytest.raises(jsonschema.ValidationError):
        decode(value,bound())
    state=bound()
    state['context_snapshot']['code_workspace_binding']['search_paging_policy']='project-search-paging/1'
    assert json.loads(decode(value,state)['query'])['offset']==8
    with pytest.raises(jsonschema.ValidationError):
        decode(typed('search',query='constructor',offset=1001),state)


def test_inspection_mode_never_advertises_or_decodes_a_patch():
    from deepresearch_workflow.project_action import operation_schema
    schema=operation_schema(readonly=True)
    assert 'patch' not in [v['properties']['operation']['const']for v in schema['oneOf']]
    state=bound()
    state['context_snapshot']['code_workspace_binding']['permission_mode']='inspect'
    with pytest.raises(jsonschema.ValidationError):
        decode(typed('patch',path='src/main/Logic.java',expected_sha256='a'*64,
                     before='old',after='new'),state)


def test_legacy_query_replay_restores_only_member_order_never_an_argument_or_workspace():
    from deepresearch_workflow.project_action import restore_legacy_query_order
    state=bound()
    wire=typed('patch',path='src/main/Logic.java',expected_sha256='a'*64,before='old',after='new')
    stored=decode(wire,state)
    canonical_wire=json.loads(json.dumps(wire,sort_keys=True))
    rebuilt=decode(canonical_wire,state)
    assert rebuilt['query']!=stored['query']
    restored=restore_legacy_query_order(canonical_wire,rebuilt,stored)
    assert decode(restored,state)['query']==stored['query']
    for changed in [{'workspace':'foreign'},{'after':'different code'}]:
        wrong={**stored,'query':json.dumps({**json.loads(stored['query']),**changed})}
        assert restore_legacy_query_order(canonical_wire,rebuilt,wrong) is canonical_wire
    duplicate={**stored,'query':'{"workspace":"owned","workspace":"foreign"}'}
    assert restore_legacy_query_order(canonical_wire,rebuilt,duplicate) is canonical_wire


def test_new_query_encoding_is_deterministic_even_if_json_storage_reorders_members():
    state=bound()
    state['context_snapshot']['code_workspace_binding']['query_encoding']='project-query-canonical/1'
    wire=typed('patch',path='src/main/Logic.java',expected_sha256='a'*64,before='old',after='new')
    assert decode(wire,state)==decode(json.loads(json.dumps(wire,sort_keys=True)),state)


def oversized_patch():
    # Both fields satisfy the advertised schema; JSON escaping adds transport bytes.
    return typed('patch', path='src/main/' + 'x' * 220 + '.java',
                 expected_sha256='a' * 64, before='"\n' * 175, after='\\\n' * 175)


def test_serialized_operation_bound_is_a_fixed_format_error_only_for_new_frozen_projects():
    from deepresearch_workflow.project_action import ProjectOperationEncodingError, operation_schema
    value = oversized_patch()
    jsonschema.validate(value['project_operation'], operation_schema())
    state = bound()
    state['context_snapshot']['code_workspace_binding'].update(
        workspace_id='w' * 64, model_recovery='project-format-recovery/2')
    with pytest.raises(ProjectOperationEncodingError, match='TOO_LARGE_USE_SMALLER'):
        decode(value, state)
    state['context_snapshot']['code_workspace_binding']['model_recovery'] = (
        'project-format-recovery/1')
    with pytest.raises(ValueError) as old:
        decode(value, state)
    assert type(old.value) is ValueError


@pytest.mark.parametrize('second_also_oversized', [False, True])
@pytest.mark.parametrize('recovery_policy', ['project-format-recovery/2',
                                             'project-format-recovery/3'])
async def test_received_operation_encoding_error_gets_only_one_accounted_repair_and_replay(
    second_also_oversized, recovery_policy,
):
    from deepresearch_workflow.graph import ModelCallError

    from .test_decision_format_repair_runtime import Replies, setup
    runtime, ledger, state, _, good = await setup('memory-reliability/10')
    state['context_snapshot']['project_summary_policy']['enabled'] = False
    state['context_snapshot']['code_workspace_binding'] = {
        'workspace_id': 'w' * 64, 'operation_contract': CONTRACT,
        'model_recovery': recovery_policy,
        'query_encoding': 'project-query-canonical/1', 'permission_mode': 'repair',
    }
    state['requested_scopes'].append('run_verification')
    bad = {**good, **oversized_patch()}
    small = {**good, **typed('patch', path='src/main/Logic.java',
                           expected_sha256='a' * 64, before='old', after='new')}
    runtime.model = Replies(bad, bad if second_also_oversized else small)
    original_manifest = copy.deepcopy(state['original_requirements'])
    if second_also_oversized:
        with pytest.raises(ModelCallError) as failure:
            await runtime.decide(state)
        assert failure.value.error_class == 'project_operation_encoding'
    else:
        selected = await runtime.decide(state)
        normalized = runtime.planning_decision(selected['decision'], state)
        assert json.loads(normalized.query)['after'] == 'new'
        assert (await runtime.decide(state))['decision'] == selected['decision']
    assert len(runtime.model.calls) == 2
    assert runtime.model.calls[1].payload['decision_format_repair']['failure'] == {
        'error_class': 'project_operation_encoding', 'validation_stage': 'planning_decision'}
    assert '1000-character' in runtime.model.calls[1].payload['decision_format_repair']['notice']
    assert state['original_requirements'] == original_manifest
    unknown = [row for row in ledger.rows.values() if row['status'] == 'UNKNOWN']
    assert len(unknown) == (2 if second_also_oversized else 1)
    assert unknown[-1]['usage']['input_tokens'] == 41


def test_new_unicode_bound_matches_java_utf16_without_changing_old_project_queries():
    from deepresearch_workflow.project_action import ProjectOperationEncodingError
    state = bound()
    binding = state['context_snapshot']['code_workspace_binding']
    binding.update(workspace_id='w' * 64, model_recovery='project-format-recovery/2')
    value = typed('patch', path='src/main/' + 'x' * 220 + '.java',
                  expected_sha256='a' * 64, before='😀' * 200, after='😁' * 200)
    old = decode(value, state)['query']
    assert len(old) <= 1000 < len(old.encode('utf-16-le')) // 2
    binding['model_recovery'] = 'project-format-recovery/3'
    with pytest.raises(ProjectOperationEncodingError, match='TOO_LARGE_USE_SMALLER'):
        decode(value, state)
    bad_unicode = typed('patch', path='src/main/Logic.java', expected_sha256='a' * 64,
                        before='old', after='\ud800')
    with pytest.raises(ProjectOperationEncodingError, match='UNICODE_INVALID'):
        decode(bad_unicode, state)


def test_unicode_notice_is_new_version_only_and_never_changes_code_scope_schema():
    schema = {'properties': {'action': {'enum': ['search', 'stop_with_gaps']}}}
    old_schema, old = expose(schema, {}, encoding_notice=True)
    new_schema, new = expose(schema, {}, encoding_notice=True, utf16_notice=True)
    assert new_schema == old_schema
    assert 'unit' not in old['project_operation_contract']['serialized_query_limit']
    assert new['project_operation_contract']['serialized_query_limit']['unit'] == 'utf16_code_units'
