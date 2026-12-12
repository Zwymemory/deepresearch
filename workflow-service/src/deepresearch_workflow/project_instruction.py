"""Compact only a fixed server-owned teaching prelude; preserve every dynamic input."""
POLICY = 'project-instruction-budget/1'
ORIGINAL = (
    'TUTORIAL PLANNING RULE: when asked to explain concepts using an analogy, '
    'a minimal illustrative example and a practice question, make the concepts '
    'the obligations. Put the analogy/example/exercise segments ONLY in output '
    'constraints linked to those obligations. Do NOT create inference or '
    'recommendation obligations for these teaching aids. The concept claims '
    'must include the requested teaching content as explicitly labeled examples '
    'before they are checked; merely stating definitions omits requested output. '
    'Preserve separately requested runnable deliverables or empirical tests as '
    'substantive obligations. '
)
COMPACT = (
    'Teaching aids (analogy, illustrative example, practice exercise) are output constraints '
    'on concept obligations, never separate inference/recommendation obligations. Include '
    'all requested aids as labelled examples in checked concept claims; definitions alone '
    'are incomplete. Separately requested runnable deliverables or empirical tests remain '
    'substantive obligations. '
)


def apply_instruction_budget(request, state):
    binding = state.get('context_snapshot', {}).get('code_workspace_binding', {})
    if binding.get('instruction_projection') != POLICY:
        return request
    instruction = request.instruction
    if instruction.startswith(ORIGINAL):
        instruction = COMPACT + instruction[len(ORIGINAL):]
    return request.model_copy(update={
        'instruction': instruction,
        'request_binding': {**request.request_binding, 'project_instruction_projection': POLICY},
    })
