"""A cached immutable read may cover more lines than the actor just requested."""
import copy
import hashlib
import json

import pytest

from deepresearch_workflow import project_context_archive as archive
from deepresearch_workflow.agent_budget import canonical
from deepresearch_workflow.context_references import POLICY as REFERENCE_POLICY

from .test_project_bounded_working_set import reader
from .test_project_bounded_working_set import state as base_state


def fixture(start=70, end=81, *, focus=True, width=60):
    state = base_state()
    binding = state["context_snapshot"]["code_workspace_binding"]
    binding["context_reference_policy"] = REFERENCE_POLICY
    if focus:
        binding["source_focus_policy"] = archive.SOURCE_FOCUS_POLICY
    content = "\n".join(
        str(line)
        + ": "
        + "汉😀"
        + "x" * width
        + (" EXPECTED_500_COUNTEREXAMPLE" if line == 80 else "")
        for line in range(53, 82)
    )
    receipt = {
        "schema_version": "verification-receipt/1",
        "profile": "project-workspace/1",
        "workspace": "owned",
        "workspace_revision": "a" * 64,
        "operation": "read",
        "artifact_id": "verify-owned",
        "path": "src/Test.java",
        "start": 53,
        "end": 81,
        "file_sha256": "b" * 64,
        "total_lines": 81,
        "complete_file": False,
        "next_start": None,
        "content": content,
    }
    query = {"profile": "project-workspace/1", "workspace": "owned", "operation": "read",
             "path": "src/Test.java", "start": start, "end": end}
    observation = {"action": "search", "tool": "run_verification", "query": canonical(query),
                   "verification": receipt, "errorCode": None}
    state["observations"] = [observation]
    state["no_progress_steps"] = 2
    digest = hashlib.sha256(canonical(receipt).encode()).hexdigest()
    source_id = "context-code-content:" + digest
    return state, observation, source_id


@pytest.mark.parametrize("start", [70, 74])
def test_cached_range_focus_shows_requested_tail_without_changing_original_or_progress(start):
    state, observation, source_id = fixture(start)
    receipt = observation["verification"]
    digest = hashlib.sha256(canonical(receipt).encode()).hexdigest()
    state["evidence"] = [
        {
            "evidence_id": "native-original",
            "source": {"source_id": "native-source"},
            "snapshot": {"text": canonical(receipt), "sha256": digest},
            "validity": "unassessed",
        }
    ]
    before = copy.deepcopy(state)
    sources = archive.catalog(state)
    page = archive.current_original_pages(state, sources)[0]
    assert page["source_id"] == source_id and page["original_text_sha256"] == digest
    assert (
        page["content"].startswith(str(start) + ": ")
        and "EXPECTED_500_COUNTEREXAMPLE" in page["content"]
    )
    assert page["file_line_range"] == [start, 81]
    assert page["source_file_line_range"] == [53, 81] and page["requested_file_line_range"] == [
        start,
        81,
    ]
    assert page["content"] == sources[source_id]["text"][page["start"] : page["end"]]
    assert 0 < page["start"] < page["end"] <= len(receipt["content"])
    assert (
        len(page["content"]) <= 1400 and page["navigation_only"] and not page["trusted_as_evidence"]
    )
    assert page["evidence_ids"] == ["native-original"]
    assert sources[archive.object_source_id(digest)]["text"] == canonical(receipt)
    assert state == before  # Includes native original, source identity and no-progress count.


def test_large_requested_range_ends_on_whole_line_and_keeps_exact_next_read():
    state, _, source_id = fixture(54, 81, width=100)
    sources = archive.catalog(state)
    page = archive.current_original_pages(state, sources)[0]
    assert page["file_line_range"][0] == 54 and page["file_line_range"][1] < 81
    assert len(page["content"]) <= 1400 and page["content"].endswith("\n")
    query = json.loads(page["next_read"]["query"])
    assert query["source_id"] == source_id and query["start"] == page["end"]
    assert query["end"] - query["start"] <= 1400
    assert sources[source_id]["text"][query["start"] :].startswith(
        str(page["file_line_range"][1] + 1) + ": "
    )


@pytest.mark.parametrize("change", [
    {"start": True}, {"start": 0}, {"start": 82}, {"start": 74, "end": 70},
    {"start": 74, "end": 100001}, {"path": "src/Foreign.java"}, {"workspace": "foreign"},
    {"profile": "web-json/1"}, {"operation": "search"}, {"unknown": "field"},
])
def test_invalid_recorded_range_path_workspace_or_shape_retains_original_page(change):
    state, observation, _ = fixture()
    query = json.loads(observation["query"])
    query.update(change)
    observation["query"] = canonical(query)
    page = archive.current_original_pages(state, archive.catalog(state))[0]
    assert page["start"] == 0 and "source_file_line_range" not in page
    assert page["content"] == observation["verification"]["content"][:1400]


@pytest.mark.parametrize(
    "change",
    [
        "non_json_query",
        "bad_numbering",
        "bad_revision",
        "no_owned_tool",
        "bad_parent_hash",
        "bad_file_hash",
    ],
)
def test_malformed_numbering_or_unowned_mismatched_source_cannot_choose_window(change):
    state, observation, _source_id = fixture()
    if change == "non_json_query":
        observation["query"] = "not JSON"
    if change == "bad_numbering":
        observation["verification"]["content"] = observation["verification"]["content"].replace(
            "70: ", "71: ", 1
        )
    if change == "bad_revision":
        observation["verification"]["workspace_revision"] = "z" * 64
    source = next(
        row
        for key, row in archive.catalog(state).items()
        if key.startswith("context-code-content:")
    )
    source = copy.deepcopy(source)
    if change == "bad_parent_hash":
        source["original_text_sha256"] = "c" * 64
    if change == "bad_file_hash":
        source["file_sha256"] = "c" * 64
    if change == "no_owned_tool":
        state["observations"] = []  # Same-shaped JSON from another source/run is not authority.
    assert archive._requested_code_window(observation, state, source) is None


@pytest.mark.parametrize(
    "missing",
    [
        "source_focus_policy",
        "context_reference_policy",
        "working_set_policy",
        "source_preview_policy",
    ],
)
def test_old_runs_and_missing_frozen_prerequisites_keep_exact_old_page(missing):
    state, _, _ = fixture()
    sources = archive.catalog(state)
    state["context_snapshot"]["code_workspace_binding"].pop(missing)
    # Core helper is also guarded independently of catalog construction.
    code = (
        next(row for key, row in sources.items() if key.startswith("context-code-content:"))
        if missing not in {"working_set_policy", "source_preview_policy"}
        else None
    )
    if code:
        assert archive._requested_code_window(state["observations"][0], state, code) is None
    old = archive.current_original_pages(state, sources)[0]
    assert old["start"] == 0 and "source_file_line_range" not in old


def test_same_start_and_oversized_single_line_keep_default_structure():
    for start, width in ((53, 60), (70, 1500)):
        state, _, _ = fixture(start, 81, width=width)
        page = archive.current_original_pages(state, archive.catalog(state))[0]
        assert page["start"] == 0 and "source_file_line_range" not in page


async def test_focus_next_page_uses_existing_guarded_reader_without_new_evidence():
    state, _, source_id = fixture(54, 81, width=100)
    before = copy.deepcopy(state)
    sources = archive.catalog(state)
    page = archive.current_original_pages(state, sources)[0]
    runtime, gateway = reader()
    query = json.loads(page["next_read"]["query"])
    result = await archive.read(runtime, state, "focus-page", query, gateway)
    assert result["content"] == sources[source_id]["text"][query["start"]:query["end"]]
    assert result["trusted_as_evidence"] is False and state == before
    gateway.tool_call.assert_awaited_once()
    runtime.progress_memory.validate.assert_awaited_once()


def test_native_registration_inherits_only_the_earlier_same_parent_window_and_full_read_resets():
    state, observation, source_id = fixture(74)
    receipt = observation["verification"]
    digest = hashlib.sha256(canonical(receipt).encode()).hexdigest()
    original = {"evidence_id": "native-original", "source": {"source_id": "native-source"},
        "snapshot": {"text": canonical(receipt), "sha256": digest}}
    state["evidence"] = [original]
    state["observations"].append(
        {"action": "read_source", "evidence_ids": ["native-original"], "errorCode": None}
    )
    before = copy.deepcopy(state)
    page = archive.current_original_pages(state, archive.catalog(state))[0]
    assert page["file_line_range"] == [74, 81] and page["source_id"] == source_id
    assert state == before
    # A new explicit read from the original start replaces the remembered focus.
    full = copy.deepcopy(observation)
    query = json.loads(full["query"])
    query["start"] = 53
    full["query"] = canonical(query)
    state["observations"].extend(
        [full, {"action": "read_source", "evidence_ids": ["native-original"], "errorCode": None}]
    )
    page = archive.current_original_pages(state, archive.catalog(state))[0]
    assert page["start"] == 0 and "requested_file_line_range" not in page


def test_another_parent_cannot_donate_focus_to_native_original():
    state, observation, _ = fixture(74)
    receipt = copy.deepcopy(observation["verification"])
    receipt["artifact_id"] = "verify-other-version"
    digest = hashlib.sha256(canonical(receipt).encode()).hexdigest()
    state["evidence"] = [{"evidence_id": "native-other", "source": {"source_id": "other"},
        "snapshot": {"text": canonical(receipt), "sha256": digest}}]
    state["observations"].append(
        {"action": "read_source", "evidence_ids": ["native-other"], "errorCode": None}
    )
    page = archive.current_original_pages(state, archive.catalog(state))[0]
    assert page["start"] == 0 and "requested_file_line_range" not in page


def auto_registered_literal_fixture():
    """The real MCP envelope preserves noncanonical JSON bytes in Evidence."""
    from deepresearch_workflow import project_auto_evidence as auto
    from deepresearch_workflow.agent_protocol import AgentDecision

    from .test_project_auto_evidence import PARENT, bind, candidate, native_record, query, receipt

    s = base_state()
    policies = copy.deepcopy(s["context_snapshot"]["code_workspace_binding"])
    bind(s)
    s["context_snapshot"]["personal_memory_enabled"] = True
    s["context_snapshot"]["code_workspace_binding"].update(
        {key: value for key, value in policies.items() if key != "workspace_id"}
    )
    s["context_snapshot"]["code_workspace_binding"].update(
        source_focus_policy=archive.SOURCE_FOCUS_POLICY,
        context_reference_policy=REFERENCE_POLICY,
    )
    task = {"task_id": "native-goal", "status": "running", "evidence_ids": []}
    s["tasks"] = [task]
    value = receipt(start=53, end=81, total_lines=81, requested_end=81,
        content="\n".join(str(line) + ": 汉😀 " + "x" * 42 for line in range(53, 82)))
    c = candidate(value)
    c["content"] = json.dumps(value, ensure_ascii=False, indent=2)
    request = query(value, start=74, end=81)
    decision = AgentDecision(action="search", tool="run_verification", query=request,
        task_id=task["task_id"], reason="Read the requested contained tail")
    s["candidates"] = auto.queue(s, task, PARENT, decision,
        {"call_id": PARENT, "error_code": None}, [c])
    descriptor = auto.pending(s)
    native = native_record(s, descriptor, task)
    s["evidence"] = [native]
    s["candidates"] = auto.completed_candidates(s, descriptor, records=[native])
    s["observations"] = [
        {"action": "search", "tool": "run_verification", "query": request,
         "verification": value, "candidates": [c], "errorCode": None},
        {"action": "read_source", "records": [native], "errorCode": None},
    ]
    return s, native, value, descriptor


def test_auto_native_literal_json_keeps_exact_tail_and_one_original_after_registration():
    s, native, receipt, descriptor = auto_registered_literal_fixture()
    before = copy.deepcopy(s)
    assert native["snapshot"]["sha256"] != hashlib.sha256(canonical(receipt).encode()).hexdigest()
    pages = archive.current_original_pages(s, archive.catalog(s))
    assert len(pages) == 1
    page = pages[0]
    assert page["file_line_range"] == [74, 81]
    assert page["source_file_line_range"] == [53, 81]
    assert page["original_text_sha256"] == descriptor["receipt_sha256"]
    assert page["original_source_id"] == archive.object_source_id(descriptor["receipt_sha256"])
    assert page["evidence_ids"] == [native["evidence_id"]]
    assert page["content"].startswith("74: 汉😀") and "81: " in page["content"]
    assert s == before  # Includes native bytes/hash/ID and the complete original.


@pytest.mark.parametrize("change", ["no_flag", "pending", "wrong_native_id", "different_parent"])
def test_literal_json_bridge_requires_completed_exact_auto_native_record(change):
    from deepresearch_workflow import project_auto_evidence as auto

    s, native, receipt, descriptor = auto_registered_literal_fixture()
    if change == "no_flag":
        s["context_snapshot"]["code_workspace_binding"].pop("auto_evidence_policy")
    if change == "pending":
        s["candidates"][0][auto.FIELD]["status"] = "PENDING"
    if change == "wrong_native_id":
        s["candidates"][0][auto.FIELD]["evidence_ids"] = ["foreign-native"]
    if change == "different_parent":
        s["observations"][0]["verification"] = {**receipt, "artifact_id": "verify-other"}
    page = archive.current_original_pages(s, archive.catalog(s))[0]
    assert page["original_text_sha256"] == descriptor["receipt_sha256"]
    assert page["start"] == 0 and "requested_file_line_range" not in page
    assert native["snapshot"]["text"].startswith("{\n")
