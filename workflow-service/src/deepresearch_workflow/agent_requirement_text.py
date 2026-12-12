"""Pre-freeze /9 requirement display text from verified original question spans.

The raw planner declaration remains unchanged. This projection adds no obligation,
removes none, and is replayed identically by the receipt and native authority.
Coordinates are checked structurally; role meaning still requires planning_alignment.
"""

import copy

from .agent_requirements import RequirementError, _draft, canonical

MEMORY_POLICY = "memory-reliability/9"
MEMORY_POLICIES = frozenset({MEMORY_POLICY, "memory-reliability/10"})
INSTRUCTION_POLICY = "agent-obligation-instruction/4"
TEXT_POLICY = "question-span-literal/1"


def binding_for(state):
    policy = state.get("context_snapshot", {}).get("memory_reliability_policy")
    if (state.get("instruction_policy") == INSTRUCTION_POLICY
            and type(policy) is str and policy in MEMORY_POLICIES
            and not state.get("original_requirements")):
        return {"memory_reliability_policy": policy,
                "instruction_policy": INSTRUCTION_POLICY, "requirement_text_policy": TEXT_POLICY}
    return {}


def native_policy_matches(snapshot, binding):
    if "requirement_text_policy" not in binding:
        return True  # Old frozen declarations retain their old contract on newer defaults.
    policy = binding.get("memory_reliability_policy")
    return (binding.get("requirement_text_policy") == TEXT_POLICY
            and type(policy) is str and policy in MEMORY_POLICIES
            and binding.get("instruction_policy") == INSTRUCTION_POLICY
            and isinstance(snapshot, dict)
            and snapshot.get("memory_reliability_policy") == policy)


def literal_drafts(question, drafts, binding, *, wire=None):
    selected = binding.get("requirement_text_policy")
    policy = binding.get("memory_reliability_policy")
    current = type(policy) is str and policy in MEMORY_POLICIES
    if "requirement_text_policy" not in binding:
        return copy.deepcopy(drafts)
    if (selected != TEXT_POLICY or not current
            or binding.get("instruction_policy") != INSTRUCTION_POLICY):
        raise RequirementError("REQUIREMENT_TEXT_POLICY_INVALID")
    if not isinstance(question, str) or not isinstance(drafts, list) or not drafts:
        raise RequirementError("REQUIREMENT_INVALID")
    from .agent_question_segments import question_segments

    units = {u["segment_id"]: u for u in question_segments(question)["segments"]}
    obligations = wire.get("obligations") if isinstance(wire, dict) else None
    if not isinstance(obligations, list) or len(obligations) != len(drafts):
        raise RequirementError("REQUIREMENT_TEXT_POLICY_INVALID")
    result = copy.deepcopy(drafts)
    for row, raw in zip(result, obligations, strict=True):
        _draft(row)  # Scope and complete adapted anchors remain structurally validated.
        refs = raw.get("segment_ids") if isinstance(raw, dict) else None
        if (not isinstance(refs, list) or not 1 <= len(refs) <= 16
                or any(not isinstance(r, str) or r not in units for r in refs)
                or len(set(refs)) != len(refs)):
            raise RequirementError("REQUIREMENT_TEXT_POLICY_INVALID")
        selected_units = sorted((units[r] for r in refs), key=lambda u: u["start"])
        # Only the RAW obligation's role references form its factual/question text.
        # Adapted anchors also contain source/output constraints, which stay in
        # conditions/spans/constraint mapping but must not become factual goals.
        text = "".join(question[u["start"]:u["end"]] for u in selected_units)
        if len(text) > 400:
            return copy.deepcopy(drafts)  # Whole-group fallback, never truncate the question.
        row["text"] = text
    if len({canonical(_draft(row)) for row in result}) != len(result):
        return copy.deepcopy(drafts)  # Do not merge or invalidate distinct declared obligations.
    return result
