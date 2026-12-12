"""Server-frozen bounded engineering input; never changes task/output budgets.

The limits are application admission bounds, not a provider window claim. Only
the official native engineering decision and its identity-bound format repair
may use them; every historical request without this binding keeps its bytes.
"""
from __future__ import annotations

POLICY = "project-context-capacity/1"
SHARED_BYTES = 131072
WIRE_BYTES = 196608
PROVIDER_CONTEXT_TOKENS = 1000000
STATE_REQUIREMENTS = {
    "operation_contract": "project-operation/1",
    "memory_projection": "project-working-memory/2",
    "wire_policy": "project-wire-budget/4",
    "context_reference_policy": "project-context-references/1",
}
REQUEST_REQUIREMENTS = {
    "project_operation_contract": "project-operation/1",
    "project_memory_projection": "project-working-memory/2",
    "project_wire_policy": "project-wire-budget/4",
    "project_context_reference_policy": "project-context-references/1",
    "context_encoding": "shared-context-values/1",
    "instruction_policy": "agent-obligation-instruction/4",
    "memory_reliability_policy": "memory-reliability/10",
}


def enabled_state(state):
    binding = state.get("context_snapshot", {}).get("code_workspace_binding") or {}
    if binding.get("context_capacity_policy") != POLICY:
        return False
    if any(binding.get(key) != value for key, value in STATE_REQUIREMENTS.items()):
        from .graph import WorkflowExecutionError

        raise WorkflowExecutionError("Invalid frozen context capacity policy",
            error_code="CONTEXT_CAPACITY_POLICY_INVALID")
    return True


def enabled_request(request):
    binding = request.request_binding
    version = binding.get("project_context_capacity_policy")
    if version is None:
        return False
    if (version != POLICY or request.name != "AgentDecision"
        or any(binding.get(key) != value for key, value in REQUEST_REQUIREMENTS.items())):
        raise ValueError("Context capacity requires a server-bound engineering decision")
    return True


def attach(request, state):
    if not enabled_state(state):
        return request
    binding = state["context_snapshot"]["code_workspace_binding"]
    result = request.model_copy(update={"request_binding": {
        **request.request_binding, "project_context_capacity_policy": POLICY,
        "project_memory_projection": binding["memory_projection"],
        "project_context_reference_policy": binding["context_reference_policy"],
    }})
    enabled_request(result)
    return result


def wire_limit(request, legacy_limit):
    return WIRE_BYTES if enabled_request(request) else legacy_limit


def provider_context_admitted(request, input_reserved):
    if not enabled_request(request):
        return True
    return (type(input_reserved) is int and input_reserved >= 0
        and input_reserved + request.max_output_tokens <= PROVIDER_CONTEXT_TOKENS)
