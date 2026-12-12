"""Expose the existing native evidence bound before an agent freezes its first check."""
import copy

POLICY = "project-check-sources/1"
EXPANDED_POLICY = "project-check-sources/2"
GUIDANCE = (
    "For check_claims always provide explicit evidence_ids for THIS claim batch. Native B "
    "accepts at most FOUR originals per investigation, including its retained prior/contrary "
    "material. Do not default to every read original. Before the FIRST check, verify distinct "
    "criteria in separate small claim batches with their relevant originals when a combined "
    "batch would exceed four. Keep all relevant contrary evidence. Never drop contradictions, "
    "rewrite frozen scopes, reset an investigation or omit a requested criterion to fit. If a "
    "single frozen claim genuinely needs more than four required originals, report the native "
    "capacity gap honestly. Source selection grants no support; B still evaluates every claim."
)


def apply(request, state):
    from .evidence_check import PROJECT_PAYLOAD_BYTES, PROJECT_PAYLOAD_POLICY
    from .project_check_payload import enabled as payload_capacity_enabled

    binding = state.get("context_snapshot", {}).get("code_workspace_binding", {})
    policy = binding.get("evidence_selection_policy")
    if policy not in {POLICY, EXPANDED_POLICY}:
        return request
    expanded = (policy == EXPANDED_POLICY and binding.get('evidence_capacity_policy')
                == 'project-evidence-capacity/1')
    if policy == EXPANDED_POLICY and not expanded:
        raise ValueError('Expanded source selection requires frozen evidence capacity')
    guidance = (
        GUIDANCE if not expanded else GUIDANCE.replace("FOUR", "EIGHT").replace("four", "eight")
    )
    wide_payload = payload_capacity_enabled(state)
    if wide_payload:
        guidance += (
            ' Match each claim condition to the exact current source ranges that prove or '
            'qualify it, using page line ranges and Evidence IDs. Inspect applicable guards, '
            'return branches, exception precedence and counterexamples when they matter. '
            'Choose a page for its relevant lines and preserve all relevant originals. '
            'If the required ranges do not fit, keep the unresolved criterion visible.'
        )
    schema = copy.deepcopy(request.result_schema)
    schema["properties"]["evidence_ids"]["description"] = guidance
    return request.model_copy(update={"result_schema": schema, "payload": {
        **request.payload, "native_check_source_policy": {
            "version": policy, "max_originals_per_investigation": 8 if expanded else 4,
            "read_originals_in_current_run": len(state.get("evidence", [])),
            **({"native_payload_limit_bytes": PROJECT_PAYLOAD_BYTES} if wide_payload else {}),
            "instruction": guidance,
        }}, "request_binding": {**request.request_binding, "project_check_sources_policy": policy,
            **({"project_check_payload_capacity_policy": PROJECT_PAYLOAD_POLICY}
               if wide_payload else {})}})
