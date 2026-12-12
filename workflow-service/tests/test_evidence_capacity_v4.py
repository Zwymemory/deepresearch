"""Protocol boundary tests, synthetic original paragraphs; no live-model claim."""
import copy
import json
from types import SimpleNamespace

import httpx
import pytest

from deepresearch_workflow.agent_obligations import validate_check3_attestation
from deepresearch_workflow.agent_protocol import AgentDecision
from deepresearch_workflow.evidence_check import (
    EvidenceCheckError,
    canonical,
    checked_request,
    parse_verifier_response,
    response_schema,
    sha,
)
from deepresearch_workflow.evidence_client import HttpEvidenceBackend
from deepresearch_workflow.graph import WorkflowExecutionError
from deepresearch_workflow.project_check_sources import EXPANDED_POLICY, apply

from .test_obligation_alignment import check_fixture
from .test_project_reasoning import request as model_request


def packet(count):
    request, response = check_fixture()
    request['protocol_version'] = 'evidence-check/4'
    original, relation = request['evidence'][0], response['claims'][0]['relations'][0]
    request['evidence'], response['claims'][0]['relations'] = [], []
    for i in range(count):
        item = copy.deepcopy(original)
        item['evidence_id'] = 'original-' + str(i)
        if i == 4:
            item["snapshot"]["text"] = (
                "Production releases may be used under this explicit exception."
            )
            item['snapshot']['sha256'] = sha(item['snapshot']['text'])
        request['evidence'].append(item)
        proposed = {
            **relation,
            "evidence_id": item["evidence_id"],
            "quote": item["snapshot"]["text"],
            "relation": "refutes" if i == 4 else "supports",
        }
        response['claims'][0]['relations'].append(proposed)
    return request, response


@pytest.mark.parametrize('count', [0, 4, 5, 8])
def test_all_sources_are_required_including_fifth_contrary_original(count):
    request, response = packet(count)
    checked_request(request, sha(canonical(request)))
    parsed = parse_verifier_response(canonical(response), request, sha(canonical(request)))
    assert len(parsed.response['claims'][0]['relations']) == count
    if count >= 5:
        assert parsed.response['claims'][0]['relations'][4]['relation'] == 'refutes'
    assert (
        response_schema(request)["properties"]["claims"]["items"]["properties"]["relations"][
            "maxItems"
        ]
        == count
    )


def test_fifth_counterevidence_cannot_be_silently_omitted_and_ninth_exceeds_limit():
    request, response = packet(5)
    response['claims'][0]['relations'].pop()
    with pytest.raises(EvidenceCheckError, match='CHECK_EVIDENCE_BINDING_INVALID'):
        parse_verifier_response(canonical(response), request, sha(canonical(request)))
    request, _ = packet(9)
    with pytest.raises(EvidenceCheckError, match='CHECK_REQUEST_INVALID'):
        checked_request(request, sha(canonical(request)))


@pytest.mark.parametrize('version', [1, 2, 3])
def test_old_protocol_cannot_acquire_eight_source_capacity(version):
    request, _ = packet(5)
    request['protocol_version'] = 'evidence-check/' + str(version)
    if version < 3:
        request.pop('original_context')
    if version == 1:
        request.pop('investigation_id')
        request.pop('prior_relations')
    with pytest.raises(EvidenceCheckError, match='CHECK_REQUEST_INVALID'):
        checked_request(request, sha(canonical(request)))


def test_new_guidance_matches_frozen_server_capacity_and_keeps_all_originals():
    value = model_request().model_copy(update={'result_schema': AgentDecision.model_json_schema(),
        'payload': {'evidence': [{'evidence_id': str(i)} for i in range(8)]}})
    state = {
        "evidence": value.payload["evidence"],
        "context_snapshot": {
            "code_workspace_binding": {
                "evidence_selection_policy": EXPANDED_POLICY,
                "evidence_capacity_policy": "project-evidence-capacity/1",
            }
        },
    }
    result = apply(value, state)
    assert result.payload['native_check_source_policy']['max_originals_per_investigation'] == 8
    assert result.payload['evidence'] == value.payload['evidence']
    state['context_snapshot']['code_workspace_binding'].pop('evidence_capacity_policy')
    with pytest.raises(ValueError, match='requires frozen'):
        apply(value, state)


@pytest.mark.parametrize('change', ['missing', 'duplicate', 'foreign'])
def test_every_eighth_source_relation_is_bound_exactly_once(change):
    request, response = packet(8)
    relations = response['claims'][0]['relations']
    if change == 'missing':
        relations.pop(4)
    elif change == 'duplicate':
        relations[4] = copy.deepcopy(relations[0])
    else:
        relations[4]['evidence_id'] = 'foreign-original'
    with pytest.raises(EvidenceCheckError, match='CHECK_EVIDENCE_BINDING_INVALID'):
        parse_verifier_response(canonical(response), request, sha(canonical(request)))


def test_four_claims_can_retain_all_32_prior_source_relations_but_no_more_claims():
    request, _ = packet(8)
    claim = request['claims'][0]
    request['claims'] = [{**claim, 'claim_id': 'claim-' + str(i)} for i in range(4)]
    context = request['original_context']
    context['obligations'] = [{'requirement_id': 'requirement-' + str(i)} for i in range(4)]
    context['claim_bindings'] = [
        {'requirement_id': 'requirement-' + str(i), 'criterion_id': 'criterion-' + str(i),
         'claim_index': i} for i in range(4)]
    request['dispute_round'], request['parent_check_id'] = 1, 'prior-check'
    request['prior_relations'] = [
        {'claim_id': c['claim_id'], 'evidence_id': e['evidence_id'],
         'relation': 'refutes' if e['evidence_id'] == 'original-4' else 'supports',
         'quote': {'start': 0, 'end': len(e['snapshot']['text']),
                   'text': e['snapshot']['text'], 'sha256': e['snapshot']['sha256']},
         'decision_id': 'decision-' + c['claim_id'], 'assessment_ref': 'assessment-prior'}
        for c in request['claims'] for e in request['evidence']]
    checked_request(request, sha(canonical(request)))
    assert len(request['prior_relations']) == 32
    extra = copy.deepcopy(request)
    extra['prior_relations'].append(copy.deepcopy(extra['prior_relations'][0]))
    with pytest.raises(EvidenceCheckError, match='CHECK_REQUEST_INVALID'):
        checked_request(extra, sha(canonical(extra)))
    request['claims'].append({**claim, 'claim_id': 'claim-4'})
    with pytest.raises(EvidenceCheckError, match='CHECK_REQUEST_INVALID'):
        checked_request(request, sha(canonical(request)))


def test_expanded_capacity_keeps_the_exact_65536_byte_request_and_response_bounds():
    request, response = packet(8)
    snapshot = request['evidence'][0]['snapshot']
    snapshot['text'] += 'x' * (65536 - len(canonical(request).encode('utf-8')))
    snapshot['sha256'] = sha(snapshot['text'])
    encoded = canonical(request)
    assert len(encoded.encode('utf-8')) == 65536
    checked_request(request, sha(encoded))
    snapshot['text'] += 'x'
    snapshot['sha256'] = sha(snapshot['text'])
    with pytest.raises(EvidenceCheckError, match='CHECK_TOO_LARGE'):
        canonical(request)
    request, _ = packet(8)
    encoded_response = canonical(response)
    raw = encoded_response + ' ' * (65536 - len(encoded_response.encode('utf-8')))
    parse_verifier_response(raw, request, sha(canonical(request)))
    with pytest.raises(EvidenceCheckError, match='CHECK_TOO_LARGE'):
        parse_verifier_response(raw + ' ', request, sha(canonical(request)))


@pytest.mark.parametrize('round_number', [-1, 3])
def test_expanded_protocol_keeps_dispute_rounds_bounded(round_number):
    request, _ = packet(8)
    request['dispute_round'] = round_number
    with pytest.raises(EvidenceCheckError, match='CHECK_REQUEST_INVALID'):
        checked_request(request, sha(canonical(request)))


@pytest.mark.parametrize('policy', [None, 'project-evidence-capacity/unknown'])
async def test_server_expansion_without_matching_frozen_client_flag_never_calls_a_model(policy):
    request, _ = packet(8)
    seen = []

    def transport(call):
        assert call.url.path.endswith('/prepare')
        seen.append(json.loads(call.content))
        return httpx.Response(200, json={'requires_model': True, 'check_id': request['check_id'],
            'request': request, 'request_sha256': sha(canonical(request))})

    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        backend = HttpEvidenceBackend(client=client, java_base_url='http://server.test',
            service_tokens=SimpleNamespace(authorization_header=lambda: 'Bearer test-only'))
        state = {'run_id': 'run', 'claim_token': 'test-only', 'context_snapshot': {
            'agent_scope': {'project_id': 'project'},
            'code_workspace_binding': {'evidence_capacity_policy': policy}},
            'evidence': request['evidence']}
        with pytest.raises(WorkflowExecutionError) as error:
            await backend.check(state, {'task_id': 'task'}, 'call', request['claims'], None)
    assert error.value.error_code == 'EVIDENCE_PROTOCOL_INVALID'
    assert len(seen) == 1 and len(seen[0]['evidence_ids']) == 8


def test_native_attestation_requires_the_exact_prepared_protocol_version():
    request, response = packet(8)
    request_hash, response_hash = sha(canonical(request)), sha(canonical(response))
    result = {
        "records": [
            {
                "record_type": "DecisionRecord",
                "claim_id": request["claims"][0]["claim_id"],
                "decision_status": "contested",
                "adopted_evidence_ids": [],
            }
        ],
        "verification": {
            "protocol_version": "evidence-check/4",
            "model_call_id": "model:check",
            "request_sha256": request_hash,
            "response_sha256": response_hash,
            "response": response,
        },
    }
    args = {'context': request['original_context'], 'request_hash': request_hash,
            'response_hash': response_hash}
    assert validate_check3_attestation(request, result, {'value': response}, **args)
    result['verification']['protocol_version'] = 'evidence-check/3'
    with pytest.raises(ValueError, match='NATIVE_CHECK_ALIGNMENT_ATTESTATION_INVALID'):
        validate_check3_attestation(request, result, {'value': response}, **args)
