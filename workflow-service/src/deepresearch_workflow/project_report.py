"""A compact index of actual frozen Claim bindings; never a factual verdict or remapping."""
import json

POLICY = 'project-report-references/1'


def attach_report_references(request, state):
    binding = state.get('context_snapshot', {}).get('code_workspace_binding') or {}
    nav = request.payload.get('project_navigation') or {}
    phases = {'report_evidence_pending'}
    if binding.get('planning_policy') in {
            'project-execution-planning/3', 'project-execution-planning/4'}:
        phases.add('inspection_evidence_pending')
    if (binding.get('report_references') != POLICY or not state.get('original_requirements')
            or nav.get('execution_progress', {}).get('phase') not in phases):
        return request
    manifest_ids = {r['requirement_id'] for r in state['original_requirements']['requirements']}
    associations = {}
    for row in state.get('requirement_bindings', []):
        associations.setdefault(row['criterion_id'], set()).add(row['requirement_id'])
    rows, invalid = [], 0
    for task in state.get('tasks', []):
        for criterion in task.get('criteria', []):
            matches = associations.get(criterion['criterion_id'], set())
            if len(matches) != 1 or not matches <= manifest_ids:
                invalid += 1
                continue
            frozen = (criterion.get('expected_claim') is not None
                      or criterion.get('expected_hash') is not None
                      or bool(criterion.get('investigation_id'))
                      or bool(criterion.get('investigation_key'))
                      or criterion.get('status') == 'resolved')
            rows.append({'task_id': task['task_id'], 'requirement_id': next(iter(matches)),
                         'criterion_id': criterion['criterion_id'],
                         'status': criterion.get('status'),
                         'new_claim_allowed': not frozen and task.get('status') != 'cancelled'})
    # This helper adds no authority. The complete original manifest and native
    # resolver remain mandatory even if the optional index would exceed its budget.
    compact = len(json.dumps(rows, ensure_ascii=False, separators=(',', ':')).encode()) <= 8192
    index = {'version': POLICY, 'trusted_as_evidence': False,
             'complete': compact and not invalid, 'invalid_mapping_count': invalid,
             'row_count': len(rows), 'references': rows if compact else [],
             'instruction': 'For check_claims choose ONE task_id and 1-4 distinct rows from '
             'that task. Use each requirement_id and criterion_id at most once per check. '
             'Never invent or substitute identifiers. When one frozen requirement asks '
             'for both before/after results, make one Claim covering that whole original '
             'requirement rather than two Claims reusing its identifiers. These rows '
             'are navigation only, not evidence. For already frozen claims use only '
             'the existing exact whole-group retry protocol; do not write new claims '
             'or change the original scope. All original goals and factual checks remain.'}
    if not compact:
        index['omission_reason'] = 'optional_index_budget; use the complete original context'
    return request.model_copy(update={
        'payload': {**request.payload, 'project_report_reference_index': index},
        'request_binding': {**request.request_binding, 'project_report_reference_policy': POLICY},
    })
