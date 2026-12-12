"""Planner-only history view: preserve facts/scopes, omit obsolete native binding IDs.

Full selected snapshots and their authenticated hashes remain in the checkpoint;
only NEW project runs opt in. Old task/check IDs must never bind a new task.
"""
import copy
import hashlib
import json

POLICY = 'project-history-view/1'


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(',', ':')).encode()).hexdigest()


def history_view(envelope, source_envelope_sha256):
    if (not isinstance(envelope, dict)
            or envelope.get('schema_version') != 'research-progress-context/1'
            or envelope.get('trusted_as_evidence') is not False):
        return envelope
    view = copy.deepcopy(envelope)
    view['schema_version'] = 'research-progress-model-view/1'
    view['source_envelope_sha256'] = source_envelope_sha256
    for record in view.get('records', []):
        snapshot = record.pop('snapshot')
        record['source_snapshot_sha256'] = record.pop('snapshot_sha256')
        count = 0
        for field in ('completed_work', 'historical_completed_work', 'unresolved_questions'):
            for goal in snapshot.get(field, []):
                if not isinstance(goal, dict):
                    continue
                for key in ('task_id', 'taskId'):
                    if key in goal:
                        goal.pop(key)
                        count += 1
                for criterion in goal.get('criteria', []):
                    if not isinstance(criterion, dict):
                        continue
                    for key in ('criterion_id', 'criterionId', 'checkIds', 'claimIds'):
                        if key in criterion:
                            criterion.pop(key)
                            count += 1
        record.update(snapshot_view=snapshot, view_sha256=digest(snapshot),
                      omitted_native_binding_fields=count)
    view['projection'] = {
        'policy': POLICY, 'trusted_as_evidence': False,
        'boundary': 'Only obsolete historical task/criterion/check binding IDs are omitted. '
        'All goals, criteria text, conditions, corrections, disputes, statuses and source '
        'references remain. Full source snapshots are archived under source_snapshot_sha256. '
        'History is not current proof; bind claims only to current native requirements.'}
    return view


def project_history_view(payload, state):
    binding = state.get('context_snapshot', {}).get('code_workspace_binding', {})
    if binding.get('history_projection') != POLICY or 'prior_progress' not in payload:
        return payload
    source_hash = state['context_snapshot']['prior_progress_binding']['projection_sha256']
    return {**payload, 'prior_progress': history_view(payload['prior_progress'], source_hash)}
