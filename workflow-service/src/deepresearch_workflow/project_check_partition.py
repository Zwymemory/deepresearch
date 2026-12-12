"""Distinguish the complete frozen plan from this check's intentionally bounded batch."""
POLICY = 'project-check-partition/1'
NOTICE = (
    '\nBATCH IS NOT THE PLAN: assess planning_alignment from ALL '
    'original_context.obligations and constraints against the ENTIRE current question. '
    'This CHECK intentionally binds only the listed batch indexes. Obligations outside '
    'this batch remain in the plan; their absence from current claims is NOT an omitted '
    'question. A missing or misclassified obligation/condition in the full plan still '
    'requires incomplete/uncertain. Judge each current claim and source independently. '
    'Neither this navigation nor a complete plan proves evidence support or task completion.'
)


def partition_notice(request, original, state):
    binding = state.get('context_snapshot', {}).get('code_workspace_binding', {})
    if (binding.get('verifier_partition_policy') != POLICY
            or original.get('protocol_version') not in {'evidence-check/3', 'evidence-check/4'}):
        return request
    context = original['original_context']
    obligations = context['obligations']
    indexes = {row['requirement_id']: i for i, row in enumerate(obligations)}
    current = sorted(indexes[row['requirement_id']] for row in context['claim_bindings'])
    notice = {'policy': POLICY, 'trusted_as_evidence': False,
              'full_plan_obligation_count': len(obligations),
              'current_batch_obligation_indexes': current,
              'outside_this_batch_obligation_indexes': [i for i in range(len(obligations))
                                                        if i not in current]}
    return request.model_copy(update={
        'instruction': request.instruction + NOTICE,
        'payload': {**request.payload, 'project_check_partition': notice},
        'request_binding': {**request.request_binding, 'project_check_partition': POLICY},
    })
