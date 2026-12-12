"""Fixed validation metadata vocabulary; never exception messages or model content."""

import re

_INTERNAL_TYPES = frozenset({
    'ValueError', 'TypeError', 'KeyError', 'IndexError', 'AttributeError', 'NameError',
    'RuntimeError', 'AssertionError', 'OverflowError', 'ZeroDivisionError', 'OtherException',
})
_INTERNAL_FILES = frozenset({
    'agent_runtime.py', 'agent_budget.py', 'project_action.py', 'agent_obligations.py',
    'agent_requirements.py', 'agent_question_segments.py', 'agent_model.py', 'agent_draft.py',
})


def internal_failure_diagnostic(error):
    """Record code location/type only; never str(error), arguments, source text or locals."""
    name = type(error).__name__
    value = {'version': 'agent-internal-diagnostic/1',
             'exception_type': name if name in _INTERNAL_TYPES else 'OtherException'}
    trace = error.__traceback__
    while trace is not None:
        code = trace.tb_frame.f_code
        file = code.co_filename.replace('\\', '/').rsplit('/', 1)[-1]
        if file in _INTERNAL_FILES and re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,63}', code.co_name):
            value['location'] = {'file': file, 'function': code.co_name, 'line': trace.tb_lineno}
        trace = trace.tb_next
    return safe_internal_diagnostic(value)


def safe_internal_diagnostic(value):
    if (type(value) is not dict or set(value) - {'version', 'exception_type', 'location'}
            or value.get('version') != 'agent-internal-diagnostic/1'
            or type(value.get('exception_type')) is not str
            or value.get('exception_type') not in _INTERNAL_TYPES):
        return None
    result = {'version': value['version'], 'exception_type': value['exception_type']}
    if 'location' in value:
        location = value['location']
        if (type(location) is not dict or set(location) != {'file', 'function', 'line'}
                or type(location.get('file')) is not str
                or location.get('file') not in _INTERNAL_FILES
                or type(location.get('function')) is not str
                or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,63}', location['function'])
                or type(location.get('line')) is not int or not 1 <= location['line'] <= 1000000):
            return None
        result['location'] = dict(location)
    return result

REQUIREMENT_ERROR_CODES = frozenset(
    {
        "REQUIREMENTS_CHANGED",
        "REQUIREMENTS_MISSING_OR_LIMIT",
        "REQUIREMENT_ANCHOR_INVALID",
        "REQUIREMENT_BINDING_CHANGED",
        "REQUIREMENT_BINDING_DUPLICATE",
        "REQUIREMENT_BINDING_INVALID",
        "REQUIREMENT_CHECK_BINDING_INVALID",
        "REQUIREMENT_CHECK_CLAIM_REUSED",
        "REQUIREMENT_CHECK_STATE_INVALID",
        "REQUIREMENT_CLAIM_SCOPE_CHANGED",
        "REQUIREMENT_CLAIM_REFERENCE_INVALID",
        "REQUIREMENT_CONSTRAINT_INVALID",
        "REQUIREMENT_CRITERION_DUPLICATE",
        "REQUIREMENT_CRITERION_INVALID",
        "REQUIREMENT_CRITERION_MISSING",
        "REQUIREMENT_CRITERION_REUSED",
        "REQUIREMENT_DUPLICATE",
        "REQUIREMENT_DUPLICATE_SPAN",
        "REQUIREMENT_EXPECTED_CLAIM_INVALID",
        "REQUIREMENT_IDENTITY_CHANGED",
        "REQUIREMENT_INVALID",
        "REQUIREMENT_MANIFEST_INVALID",
        "REQUIREMENT_ORIGINAL_BINDING_CHANGED",
        "REQUIREMENT_QUESTION_INVALID",
        "REQUIREMENT_QUESTION_LIMIT",
        "REQUIREMENT_QUESTION_REGION_UNASSIGNED",
        "REQUIREMENT_PLANNER_VERSION_INVALID",
        "REQUIREMENT_SEGMENT_INVALID",
        "REQUIREMENT_SEGMENT_DUPLICATE",
        "REQUIREMENT_SEGMENT_UNKNOWN",
        "REQUIREMENT_SEGMENT_BINDING_INVALID",
        "REQUIREMENT_DECLARATION_LIMIT",
        "REQUIREMENT_RUN_INVALID",
        "REQUIREMENT_TASK_INVALID",
        "REQUIREMENT_TASK_LIMIT",
        "REQUIREMENT_UNKNOWN",
    }
)
VALIDATION_STAGES = frozenset(
    {
        "result_schema",
        "domain_validation",
        "planning_decision",
        "planning_requirements",
    }
)
CHECK_ERROR_CODES = frozenset(
    {
        "CHECK_TOO_LARGE",
        "CHECK_JSON_INVALID",
        "CHECK_RESPONSE_INVALID",
        "CHECK_REQUEST_BINDING_INVALID",
        "CHECK_REQUEST_INVALID",
        "CHECK_ORIGINAL_CONTEXT_INVALID",
        "CHECK_SNAPSHOT_CHANGED",
        "CHECK_QUOTE_BINDING_INVALID",
        "CHECK_QUOTE_INVALID",
        "CHECK_QUOTE_CONTEXT_INCOMPLETE",
        "CHECK_DUPLICATE_JSON_KEY",
        "CHECK_NONFINITE_JSON",
        "CHECK_CLAIM_BINDING_INVALID",
        "CHECK_EVIDENCE_BINDING_INVALID",
        "CHECK_ACTION_INVALID",
    }
)


def safe_requirement_code(value):
    return value if type(value) is str and value in REQUIREMENT_ERROR_CODES else None


def safe_validation_stage(value):
    return value if type(value) is str and value in VALIDATION_STAGES else None


def safe_domain_code(value):
    return (
        value
        if type(value) is str and value in REQUIREMENT_ERROR_CODES | CHECK_ERROR_CODES
        else None
    )


def safe_check_code(value):
    return value if type(value) is str and value in CHECK_ERROR_CODES else None


def safe_segment_diagnostic(value):
    """Only a bounded server mapping hash/count/ranges; never arbitrary values or IDs."""
    if type(value) is not dict or set(value) != {
        "mapping_version", "mapping_sha256", "missing_count", "missing_ranges"
    }:
        return None
    digest, count, ranges = value["mapping_sha256"], value["missing_count"], value["missing_ranges"]
    if (value["mapping_version"] != "agent-question-segments/1"
            or type(digest) is not str or len(digest) != 64
            or any(c not in "0123456789abcdef" for c in digest)
            or type(count) is not int or not 1 <= count <= 16
            or type(ranges) is not list or len(ranges) != count):
        return None
    previous = -1
    for span in ranges:
        if (type(span) is not dict or set(span) != {"start", "end"}
                or type(span["start"]) is not int or type(span["end"]) is not int
                or not 0 <= span["start"] < span["end"] <= 4000
                or span["start"] < previous):
            return None
        previous = span["end"]
    return {"mapping_version": value["mapping_version"], "mapping_sha256": digest,
            "missing_count": count, "missing_ranges": [dict(span) for span in ranges]}
