"""Frozen initial partition guidance; never fills omitted user requirements for a model."""
import copy

POLICY = "project-initial-planning/1"
GUIDANCE = (
    "Assign EVERY original question segment, including introductory continuation/history "
    "phrases. A phrase that only identifies a previous investigation is a source/context "
    "constraint linked to relevant obligation_indices, not a new factual obligation. "
    "Use constraints {role:source,segment_ids,obligation_indices}. Do not ignore lead-ins. "
    "Any requested change, test, condition or independent question remains substantive; "
    "never classify new work as mere context. Use only issued segment IDs. Native full "
    "question coverage and B planning_alignment still decide completeness."
)


def apply(request, state, *, continuation):
    binding = state.get("context_snapshot", {}).get("code_workspace_binding", {})
    if (binding.get("initial_planning_policy") != POLICY or continuation
            or state.get("original_requirements") or state.get("tasks")):
        return request
    schema = copy.deepcopy(request.result_schema)
    schema["properties"]["constraints"]["description"] = GUIDANCE
    return request.model_copy(update={"result_schema": schema, "request_binding": {
        **request.request_binding, "project_initial_planning_policy": POLICY,
        "project_planning_phase": "initial_partition"}})
