"""One received initial coverage correction; never repair factual/scope adjudication."""
from .agent_diagnostics import safe_segment_diagnostic
from .agent_question_segments import question_segments

POLICY = 'project-question-coverage/1'
CODE = 'REQUIREMENT_QUESTION_REGION_UNASSIGNED'


def coverage_failure(request, value):
    binding = request.request_binding
    if (binding.get('project_question_recovery') != POLICY
            or binding.get('planning_phase') != 'initial'
            or type(value) is not dict or value.get('failure_kind') != 'SCHEMA'
            or value.get('retryable') is not False
            or value.get('error_class') != 'requirement_validation'
            or value.get('validation_stage') != 'planning_requirements'
            or value.get('domain_error_code') != CODE):
        return None
    diagnostic = safe_segment_diagnostic(value.get('question_segments'))
    if diagnostic is None or diagnostic['mapping_sha256'] != binding.get('question_mapping_sha256'):
        return None
    try:
        payload = request.payload
        if payload.get('context_encoding') == 'shared-context-values/1':
            from .context_dictionary import unpack
            payload = unpack(payload)
        if payload.get('original_requirements') or payload.get('requirements_ref'):
            return None
        supplied = payload['question_segments']
        question = ''.join(s['text'] for s in supplied['segments'])
        mapping = question_segments(question)
        spans = {(s['start'], s['end']) for s in mapping['segments'] if s['text'].strip()}
        if (mapping != supplied or mapping['mapping_sha256'] != diagnostic['mapping_sha256']
                or mapping['question_sha256'] != binding.get('question_sha256')
                or any((s['start'], s['end']) not in spans for s in diagnostic['missing_ranges'])):
            return None
    except (KeyError, TypeError, ValueError, RecursionError):
        return None
    return {'error_class': 'requirement_validation', 'validation_stage': 'planning_requirements',
            'domain_error_code': CODE, 'question_segments': diagnostic}
