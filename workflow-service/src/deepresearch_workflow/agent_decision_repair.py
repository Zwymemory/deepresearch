"""A separate, once-accounted syntax/schema repair for a frozen planner request."""

from __future__ import annotations

import hashlib
import json
import re

from .agent_protocol import ModelRequest

VERSION = "agent-decision-format-repair/1"
DECISION_REPAIR_POLICY_FIELD = "decision_repair_policy"
NO_THINKING_POLICY = "project-decision-repair-no-thinking/1"
_POLICY_BINDING = "project_decision_repair_policy"
_TRUNCATED = {"error_class": "output_truncated"}
_DECISION_KEY = re.compile(r"model:agent:decision-[1-9][0-9]*")
READABLE_NAMES = frozenset({"AgentDecision", "ClaimDraftCuration"})
PROJECT_RECOVERY_POLICIES = frozenset({
    "project-format-recovery/1", "project-format-recovery/2", "project-format-recovery/3"})
PROJECT_ENCODING_POLICIES = frozenset({"project-format-recovery/2", "project-format-recovery/3"})
_WIRE_ERRORS = frozenset(
    {"result_json", "result_shape", "function_json", "function_shape", "output_truncated"}
)


def repair_context_fits(request, repaired, policy):
    """A separately admitted project navigation envelope is not the summary body.

    The original full request already passed provider byte limits. Its one repair
    may add only a bounded notice; model.prepare still checks the full wire again.
    """
    from .agent_budget import canonical
    size = lambda value: len(canonical(value).encode())  # noqa: E731
    if request.request_binding.get('project_model_recovery') in PROJECT_RECOVERY_POLICIES:
        from .project_context_capacity import wire_limit

        return size(repaired.payload) <= min(
            wire_limit(request, 131072), size(request.payload) + 1024
        )
    return not policy['enabled'] or size(repaired.payload) <= policy['budget_bytes']


def repairable_failure(value, *, allow_empty=False, allow_project_encoding=False):
    """Classify fixed persisted metadata, never semantic/domain or transport failures."""
    if (
        type(value) is not dict
        or value.get("failure_kind") != "SCHEMA"
        or value.get("retryable") is not False
    ):
        return None
    error, stage = value.get("error_class"), value.get("validation_stage")
    if (allow_project_encoding and error == 'project_operation_encoding'
            and stage == 'planning_decision'):
        return {'error_class': error, 'validation_stage': stage}
    diagnostic = value.get('json_diagnostic') or {}
    if (allow_empty and error == 'result_content' and stage is None
            and type(diagnostic) is dict
            and diagnostic.get('version') == 'agent-json-diagnostic/1'
            and diagnostic.get('category') == 'empty_content'
            and diagnostic.get('stage') == 'result_content'
            and diagnostic.get('finish_reason') == 'stop'):
        return {'error_class': error, 'json_diagnostic': {
            'version': 'agent-json-diagnostic/1', 'category': 'empty_content',
            'stage': 'result_content', 'finish_reason': 'stop'}}
    if error == "schema_validation" and stage == "result_schema":
        return {"error_class": error, "validation_stage": stage}
    if type(error) is str and error in _WIRE_ERRORS and stage is None:
        return {"error_class": error}
    return None


def _initial_adaptive_partition(request):
    binding = request.request_binding
    return (
        request.name == "AgentDecision"
        and request.max_output_tokens == 8192
        and binding.get("planner_contract") == "agent-planning-obligations/3"
        and binding.get("project_initial_planning_policy") == "project-initial-planning/1"
        and binding.get("project_planning_phase") == "initial_partition"
        and binding.get("project_reasoning_policy") == "project-reasoning-adaptive/1"
        and binding.get("project_model_recovery") in PROJECT_RECOVERY_POLICIES
    )


def no_thinking_repair(request):
    """Validate the explicit repair-only transport marker before serialization."""
    binding = request.request_binding
    if _POLICY_BINDING not in binding:
        return False
    notice = request.payload.get("decision_format_repair")
    key = binding.get("repair_of")
    if not (
        binding[_POLICY_BINDING] == NO_THINKING_POLICY
        and _initial_adaptive_partition(request)
        and binding.get("decision_format_repair") == VERSION
        and type(key) is str
        and _DECISION_KEY.fullmatch(key)
        and type(notice) is dict
        and notice.get("version") == VERSION
        and notice.get("failure") == _TRUNCATED
        and binding.get("repair_failure_sha256")
        == hashlib.sha256(json.dumps(_TRUNCATED, separators=(",", ":")).encode()).hexdigest()
    ):
        raise ValueError("Invalid initial partition truncation repair binding")
    return True


def build_repair(request, failure, key, *, decision_repair_policy=None):
    """Keep frozen inputs/schema/output cap; place the bounded notice in payload only."""
    policy = request.request_binding.get('project_model_recovery')
    classification = repairable_failure(
        failure, allow_empty=policy in PROJECT_RECOVERY_POLICIES,
        allow_project_encoding=policy in PROJECT_ENCODING_POLICIES)
    if classification is None:
        from .project_question_recovery import coverage_failure
        classification = coverage_failure(request, failure)
    if (
        classification is None
        or request.name != "AgentDecision"
        or _POLICY_BINDING in request.request_binding
        or "decision_format_repair" in request.request_binding
        or "decision_format_repair" in request.payload
        or type(key) is not str
        or not key
        or len(key) > 151
        or key.endswith("-repair-1")
    ):
        raise ValueError("Decision failure does not authorize a first format repair")
    encoded = json.dumps(classification, sort_keys=True, separators=(",", ":"))
    transport = {}
    if (decision_repair_policy == NO_THINKING_POLICY and classification == _TRUNCATED
            and _initial_adaptive_partition(request) and _DECISION_KEY.fullmatch(key)):
        transport[_POLICY_BINDING] = NO_THINKING_POLICY
    repaired = request.model_copy(deep=True, update={
        "payload": {
            **request.payload,
            "decision_format_repair": {
                "version": VERSION,
                "failure": classification,
                "notice": (
                    "Server completeness correction: the initial declaration omitted exact "
                    "question segments identified by the server ranges. Reclassify ALL original "
                    "segments using the SAME schema. Preserve each substantive question and "
                    "its source/output constraints; contextual lead-ins belong with relevant "
                    "obligations, not new invented facts. No requirements have been frozen. "
                    "All scope, coverage and factual gates still apply. One correction only."
                    if classification['error_class'] == 'requirement_validation' else
                    "Server format-repair notice: return ONE complete JSON object matching "
                    "the SAME supplied schema and output cap. Keep the original question, "
                    "requirements, frozen scope, context and evidence constraints. Respect "
                    "all array bounds; never split one bounded claim into extra rows. This "
                    "notice repairs syntax/schema only and grants no factual support."
                ) + (
                    ' The typed project operation exceeded the 1000-character serialized '
                    'query bound after JSON escaping. Keep the SAME bound workspace and '
                    'code scope. Use a smaller unique replacement; split a larger change '
                    'across subsequent actions. Do not increase limits or modify tests.'
                    if classification['error_class'] == 'project_operation_encoding' else ''
                ) + (
                    ' This release counts 1000 UTF-16 code units, matching Java; use valid '
                    'Unicode and count supplementary characters as two units.'
                    if (classification['error_class'] == 'project_operation_encoding'
                        and policy == 'project-format-recovery/3') else ''
                ),
            },
        },
        "request_binding": {
            **request.request_binding,
            "decision_format_repair": VERSION,
            "repair_of": key,
            "repair_failure_sha256": hashlib.sha256(encoded.encode()).hexdigest(),
            **transport,
        },
    })
    # model_copy bypasses validation. Keep the original 12,000-character prompt
    # and purpose-specific output allocation enforced before any admission.
    ModelRequest.model_validate(repaired.model_dump(by_alias=True))
    return key + "-repair-1", repaired
