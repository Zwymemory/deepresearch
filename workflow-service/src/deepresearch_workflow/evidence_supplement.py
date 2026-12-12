"""A completed investigation needs new original material before another paid check."""
import hashlib
import json

from .agent_budget import canonical
from .agent_completion import normalized_claim
from .agent_investigations import scope_key

POLICY = 'project-check-material-supplement/1'
ERROR = 'CHECK_SUPPLEMENT_NEEDS_NEW_ORIGINAL'
RESEARCH_ACTIONS = {'search', 'read_source', 'recheck_version', 'seek_counterevidence'}
READ_FIELDS = ('schema_version', 'profile', 'workspace', 'workspace_revision',
    'base_snapshot_sha256', 'operation', 'path', 'file_sha256', 'start', 'end',
    'total_lines', 'complete_file', 'content')
INCIDENTAL = {'artifact_id', 'job_id', 'completed_at', 'started_at', 'observed_at',
    'recorded_at', 'duration_ms', 'elapsed_ms'}


def enabled(state):
    binding = state.get('context_snapshot', {}).get('code_workspace_binding', {})
    return (state.get('instruction_policy') == 'agent-obligation-instruction/4'
        and state.get('context_snapshot', {}).get('memory_reliability_policy')
        == 'memory-reliability/10'
        and binding.get('schema_version') == 'code-workspace-binding/1'
        and binding.get('operation_contract') == 'project-operation/1'
        and binding.get('evidence_supplement_policy') == POLICY)


def material_key(evidence):
    """Ignore envelope identity/time, retaining content and established versions.

    Project machine receipts are decoded only on the native controlled-observation
    record shape. Plain web/knowledge JSON remains literal original text.
    """
    snapshot, source = evidence.get('snapshot', {}), evidence.get('source', {})
    text = snapshot.get('text')
    if (not isinstance(text, str)
            or hashlib.sha256(text.encode()).hexdigest() != snapshot.get('sha256')):
        return None
    content = snapshot['sha256']
    if (source.get('kind') == 'controlled_test' and snapshot.get('kind') == 'test_observation'
            and source.get('locator', {}).get('kind') == 'test_result'):
        try:
            def unique(pairs):
                result = {}
                for key, value in pairs:
                    if key in result:
                        raise ValueError('Duplicate receipt field')
                    result[key] = value
                return result
            def finite(_):
                raise ValueError('Non-finite receipt number')
            receipt = json.loads(text, object_pairs_hook=unique, parse_constant=finite)
        except (ValueError, TypeError):
            receipt = None
        if (isinstance(receipt, dict) and receipt.get('schema_version') == 'verification-receipt/1'
                and receipt.get('profile') == 'project-workspace/1'):
            if receipt.get('operation') == 'read' and isinstance(receipt.get('content'), str):
                content = {key: receipt.get(key) for key in READ_FIELDS}
            else:
                content = {key: value for key, value in receipt.items() if key not in INCIDENTAL}
    scope = evidence.get('applicability', {})
    tags = {key: {'status': scope.get(key, {}).get('status'),
                  'value': scope.get(key, {}).get('value')
                  if scope.get(key, {}).get('status') == 'known' else None}
            for key in ('version', 'valid_at')}
    return canonical({'kind': source.get('kind'), 'snapshot_kind': snapshot.get('kind'),
        'content': content, **tags})


def needs_research(packet):
    return (bool(packet.get('check_id')) and not packet.get('errorCode')
        and any(row.get('action') in RESEARCH_ACTIONS
                for row in packet.get('follow_up_actions', [])))


def selected_ids(state, task, explicit=None):
    return (explicit or task.get('evidence_ids')
        or sorted(row['evidence_id'] for row in state.get('evidence', [])))


def capacity_needs_native(state, packet, records, identities):
    """Never hide B's durable capacity rejection behind this local preflight.

    This is deliberately an upper bound, not a second native request builder.
    All previous links bound any retained prior quote; extra IDs/keys get ample
    fixed room. Large/uncertain inputs go to B, still before any CHECK model.
    """
    binding = state.get('context_snapshot', {}).get('code_workspace_binding', {})
    limit = 8 if binding.get('evidence_capacity_policy') == 'project-evidence-capacity/1' else 4
    if len(identities) > limit:
        return True
    manifest = state.get('original_requirements')
    if not isinstance(manifest, dict):
        return True
    try:
        def size(value):
            return len(canonical(value).encode())

        originals = [records[key] for key in sorted(identities)]
        prior_bound = sum(size(link) + 384 for record in packet.get('records', [])
            if record.get('record_type') == 'Claim' for link in record.get('evidence_links', []))
        context_bound = (size(manifest) + 2 * size(state.get('question', ''))
            + size(state.get('context_snapshot', {}).get('conversation_context'))
            + size(state.get('requirement_bindings', [])) + 4096)
        upper = (size(originals) + size(packet.get('claim_specs', [])) + prior_bound
            + context_bound + 4096)
        return upper > 65536
    except (KeyError, TypeError, ValueError):
        return True


def blocked(state, task, entry, explicit=None):
    if (not enabled(state) or not entry or entry.get('attempt_status') != 'accepted'
            or entry.get('unusable_check') or not needs_research(entry.get('packet', {}))):
        return False
    packet = entry['packet']
    if 'required_evidence_ids' not in packet:
        return False  # No reconstructed history: B still applies the authoritative fence.
    records = {row['evidence_id']: row for row in state.get('evidence', [])}
    previous = packet['required_evidence_ids']
    selected = selected_ids(state, task, explicit)
    if set([*previous, *selected]) - records.keys():
        return False  # Preserve the original missing/foreign-Evidence rejection.
    if capacity_needs_native(state, packet, records, set([*previous, *selected])):
        return False  # B persists count/byte overflow before applying material novelty.
    old_keys = {material_key(records[key]) for key in previous}
    current_keys = {material_key(records[key]) for key in selected}
    if None in old_keys or None in current_keys:
        return False  # Native snapshot/receipt validation remains authoritative.
    return not current_keys - old_keys


def existing_entry(state, task, claims):
    key = scope_key(claims)
    entry = state.get('investigations', {}).get(key)
    if (not entry or task['task_id'] not in entry.get('task_ids', [])
            or sorted(canonical(normalized_claim(c)) for c in claims)
            != sorted(canonical(normalized_claim(c)) for c in entry.get('claim_specs', []))):
        return None
    return entry


def rejection(entry):
    return {'action': 'check_claims', 'errorCode': ERROR,
        'investigation_id': entry['packet'].get('investigation_id'),
        'check_id': entry['packet'].get('check_id'), 'supplement_policy': POLICY,
        'correction': 'This completed check requests additional research. Read a relevant new '
            'original or an established new version before retrying the WHOLE frozen group. '
            'Previously read originals not yet used by this group may be selected. Search, '
            'read_source and guarded context recovery remain available within the same scope. '
            'Do not change frozen claim text, scope or criterion bindings. Repeating the same '
            'material cannot consume another supplement round; preserve all old counterevidence.'}
