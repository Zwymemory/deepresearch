"""Historical bridge bounds and replay, using local substitutes only."""

import copy
import hashlib
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from deepresearch_workflow import long_term_memory as ltm
from deepresearch_workflow.agent_budget import canonical
from deepresearch_workflow.agent_protocol import AgentDecision
from deepresearch_workflow.graph import WorkflowExecutionError

TEXT = "汉😀e\u0301\nz" + "正文😀" * 1000


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def context():
    row = {
        "entry_id": "lmi-" + "1" * 40,
        "index_revision": 1,
        "source_kind": "evidence",
        "source_run_id": "wf-history",
        "source_id": "evidence-history",
        "source_version": "a" * 64,
        "original_sha256": sha(TEXT),
        "original_codepoints": len(TEXT),
        "topic": "历史诊断",
        "version_key": "native-record-version-1",
        "preview": TEXT[:256],
        "cautions": ["REVERIFY_BEFORE_USE", "HISTORICAL_SOURCE", "NOT_INDEPENDENT_EVIDENCE"],
    }
    return {
        "agent_scope": {"project_id": "project-owned"},
        "personal_memory_enabled": True,
        "code_workspace_binding": {"long_term_memory_policy": ltm.POLICY},
        "long_term_memory": {
            "schema_version": ltm.CONTEXT,
            "trusted_as_evidence": False,
            "project_id": "project-owned",
            "records": [row],
            "selection": {
                "method": "local-source-index/1",
                "candidate_limit": 200,
                "max_records": 4,
                "limit_bytes": 8192,
                "mode": "local_only",
                "degraded_reason": "RAGFLOW_DISABLED",
                "omitted": 0,
                "scan_truncated": False,
            },
        },
        "long_term_memory_binding": {
            "project_id": "project-owned",
            "projection_sha256": "b" * 64,
            "canonical_bytes": 2048,
            "policy": ltm.POLICY,
        },
    }


def query(c=None, start=1, end=4):
    row = (c or context())["long_term_memory"]["records"][0]
    return {
        "profile": ltm.POLICY,
        "operation": "read",
        "entry_id": row["entry_id"],
        "index_revision": row["index_revision"],
        "source_version": row["source_version"],
        "original_sha256": row["original_sha256"],
        "start": start,
        "end": end,
    }


def short_query(c=None, start=1, end=4, *, alias=False):
    full = query(c, start, end)
    return {
        "profile": ltm.POLICY,
        "source_id" if alias else "entry_id": full["entry_id"],
        "start": start,
        "end": end,
    }


def page(c=None, q=None):
    c = c or context()
    q = q or query(c)
    row = c["long_term_memory"]["records"][0]
    text = TEXT[q["start"] : q["end"]]
    return {
        "schema_version": ltm.PAGE,
        "trusted_as_evidence": False,
        **{
            key: row[key]
            for key in (
                "entry_id",
                "index_revision",
                "source_kind",
                "source_run_id",
                "source_id",
                "source_version",
                "original_sha256",
            )
        },
        "page_sha256": sha(text),
        "offset_unit": "unicode_codepoint",
        "start": q["start"],
        "end": q["end"],
        "total_codepoints": row["original_codepoints"],
        "text": text,
    }


def state():
    return {
        "run_id": "wf-current",
        "decision_steps": 1,
        "claim_token": "old-claim",
        "context_snapshot": context(),
        "requested_scopes": ["run_verification"],
        "decision": {"action": "search", "query": "frozen"},
        "evidence": [{"evidence_id": "current-original"}],
        "tasks": [
            {"task_id": "native-current", "evidence_ids": ["current-original"], "status": "running"}
        ],
    }


def assert_invalid(call):
    with pytest.raises(WorkflowExecutionError) as failure:
        call()
    assert failure.value.error_code == ltm.INVALID


def test_legacy_absence_is_an_exact_noop_and_java_hash_is_not_reinterpreted():
    payload = {"question": "旧问题", "evidence": []}
    assert ltm.frozen({}) is None and ltm.projection(payload, {}) is payload
    assert ltm.request_binding(payload, {}) == {}
    c = context()
    frozen, binding = ltm.frozen(c)
    assert sha(canonical(frozen)) != binding["projection_sha256"]
    frozen["records"].clear()
    binding["policy"] = "mutated"
    assert (
        c["long_term_memory"]["records"] and c["long_term_memory_binding"]["policy"] == ltm.POLICY
    )
    c["long_term_memory"]["records"] = []
    assert ltm.frozen(c)[0]["records"] == []


@pytest.mark.parametrize(
    "change",
    [
        "missing_context",
        "missing_binding",
        "schema",
        "trusted",
        "policy",
        "missing_flag",
        "unknown_flag",
        "memory_opt_out",
        "project",
        "scope_project",
        "hash",
        "bytes_bool",
        "bytes_large",
        "extra_context",
        "extra_binding",
        "records_count",
        "duplicate",
        "entry",
        "revision_bool",
        "source_kind",
        "source_version",
        "original_hash",
        "codepoints_bool",
        "codepoints_zero",
        "preview_large",
        "cautions",
        "surrogate",
        "selection_nonjson",
        "actual_bytes",
    ],
)
def test_frozen_member_scope_limits_and_shapes_are_strict(change):
    c = context()
    row = c["long_term_memory"]["records"][0]
    b = c["long_term_memory_binding"]
    if change == "missing_context":
        c.pop("long_term_memory")
    if change == "missing_binding":
        c.pop("long_term_memory_binding")
    if change == "schema":
        c["long_term_memory"]["schema_version"] = "memory/next"
    if change == "trusted":
        c["long_term_memory"]["trusted_as_evidence"] = True
    if change == "policy":
        b["policy"] = "unknown"
    if change == "missing_flag":
        c.pop("code_workspace_binding")
    if change == "unknown_flag":
        c["code_workspace_binding"]["long_term_memory_policy"] = "unknown"
    if change == "memory_opt_out":
        c["personal_memory_enabled"] = False
    if change == "project":
        b["project_id"] = "foreign"
    if change == "scope_project":
        c["agent_scope"]["project_id"] = "foreign"
    if change == "hash":
        b["projection_sha256"] = "z" * 64
    if change == "bytes_bool":
        b["canonical_bytes"] = True
    if change == "bytes_large":
        b["canonical_bytes"] = 8193
    if change == "extra_context":
        c["long_term_memory"]["authority"] = "supported"
    if change == "extra_binding":
        b["owner_id"] = "model-issued"
    if change == "records_count":
        c["long_term_memory"]["records"] *= 5
    if change == "duplicate":
        c["long_term_memory"]["records"] *= 2
    if change == "entry":
        row["entry_id"] = "arbitrary-source"
    if change == "revision_bool":
        row["index_revision"] = True
    if change == "source_kind":
        row["source_kind"] = []
    if change == "source_version":
        row["source_version"] = "revision-1"
    if change == "original_hash":
        row["original_sha256"] = "bad"
    if change == "codepoints_bool":
        row["original_codepoints"] = True
    if change == "codepoints_zero":
        row["original_codepoints"] = 0
    if change == "preview_large":
        row["preview"] = "x" * 257
    if change == "cautions":
        row["cautions"] = ["REVERIFY_BEFORE_USE"]
    if change == "surrogate":
        row["preview"] = "\ud800"
    if change == "selection_nonjson":
        c["long_term_memory"]["selection"] = {"x": float("nan")}
    if change == "actual_bytes":
        row["topic"] = "汉" * 3000
    assert_invalid(lambda: ltm.frozen(c))


@pytest.mark.parametrize(
    "change",
    [
        {"entry_id": "lmi-" + "9" * 40},
        {"index_revision": 2},
        {"index_revision": True},
        {"source_version": "c" * 64},
        {"original_sha256": "d" * 64},
        {"start": True},
        {"start": -1},
        {"end": 1},
        {"end": 1402},
        {"end": 99999},
        {"operation": "query"},
        {"source_id": "arbitrary"},
    ],
)
def test_query_cannot_expand_authority_or_range(change):
    q = {**query(), **change}
    assert_invalid(lambda: ltm.checked_query(context(), q))


def test_query_interception_is_only_the_explicit_profile_and_duplicate_keys_are_rejected():
    ordinary = AgentDecision(
        action="search", tool="run_verification", query='{"operation":"read"}', reason="Read"
    )
    assert ltm.query_for(ordinary) is None
    decision = ordinary.model_copy(update={"query": canonical(query())})
    assert ltm.query_for(decision) == query()
    decision = decision.model_copy(
        update={"query": '{"profile":"long-term-memory/1","entry_id":"x","entry_id":"y"}'}
    )
    assert ltm.query_for(decision) == {"profile": ltm.POLICY, "invalid": True}


@pytest.mark.parametrize("alias", [False, True])
@pytest.mark.parametrize("include_metadata", [False, True])
def test_short_actor_read_normalizes_exact_frozen_identity(alias, include_metadata):
    c = context()
    q = short_query(c, alias=alias)
    if include_metadata:
        q.update(
            {
                key: query(c)[key]
                for key in ("operation", "index_revision", "source_version", "original_sha256")
            }
        )
    assert ltm.canonical_query(c, q) == query(c)
    assert ltm.checked_query(c, q) == ltm.checked_query(c, query(c))
    assert ltm.checked_page(c, q, page(c)) == page(c)


@pytest.mark.parametrize(
    "change",
    [
        {"entry_id": "lmi-" + "2" * 40},
        {"entry_id": "evidence-history"},
        {"source_id": "lmi-" + "1" * 40},
        {"source_id": "lmi-" + "2" * 40},
        {"operation": "query"},
        {"operation": None},
        {"operation": True},
        {"index_revision": True},
        {"index_revision": 2},
        {"source_version": "c" * 64},
        {"original_sha256": "d" * 64},
        {"text": "match a preview"},
        {"source_run_id": "wf-history"},
        {"start": -1},
        {"start": True},
        {"end": 1402},
        {"end": 99999},
    ],
)
def test_short_read_rejects_unknown_old_ids_two_ids_metadata_changes_and_extra_fields(change):
    assert_invalid(lambda: ltm.canonical_query(context(), {**short_query(), **change}))


@pytest.mark.parametrize(
    "duplicate",
    [
        '"source_id":"lmi-' + "1" * 40 + '","source_id":"lmi-' + "1" * 40 + '"',
        '"entry_id":"lmi-' + "1" * 40 + '","entry_id":"lmi-' + "2" * 40 + '"',
        '"start":0,"start":1',
        '"profile":"other"',
    ],
)
def test_duplicate_short_fields_including_profile_override_are_intercepted_and_rejected(duplicate):
    raw = '{"profile":"long-term-memory/1",' + duplicate + ',"end":4}'
    decision = AgentDecision(action="search", tool="run_verification", query=raw, reason="Read")
    assert ltm.query_for(decision) == {"profile": ltm.POLICY, "invalid": True}


@pytest.mark.asyncio
async def test_short_and_full_reads_send_identical_native_http_payload_with_unicode_range():
    calls = []

    def handler(request):
        calls.append(json.loads(request.content))
        return httpx.Response(200, json=page())

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        memory = SimpleNamespace(
            client=client,
            base="http://java.test",
            timeout=20,
            tokens=SimpleNamespace(authorization_header=lambda: "Bearer fixture-only"),
        )
        for q in (query(), short_query(), short_query(alias=True)):
            result = await ltm.read_from_client(memory, "wf-current", "fresh", context(), q)
            assert result["text"] == "😀e\u0301"
    assert calls[0] == calls[1] == calls[2]


def test_unicode_half_open_page_has_exact_utf8_hash_and_is_detached():
    c, q = context(), query()
    data = page(c, q)
    assert data["text"] == "😀e\u0301" and len(data["text"]) == 3
    detached = ltm.checked_page(c, q, data)
    detached["text"] = "changed"
    assert data["text"] == "😀e\u0301"


@pytest.mark.parametrize(
    "change",
    [
        {"entry_id": "lmi-" + "9" * 40},
        {"index_revision": True},
        {"index_revision": 2},
        {"source_kind": "progress"},
        {"source_run_id": "foreign"},
        {"source_id": "different"},
        {"source_version": "c" * 64},
        {"original_sha256": "d" * 64},
        {"page_sha256": "e" * 64},
        {"start": True},
        {"start": 0},
        {"end": 5},
        {"total_codepoints": 2},
        {"offset_unit": "utf16"},
        {"trusted_as_evidence": True},
        {"text": "same-length?"},
        {"schema_version": "page/2"},
        {"authority": "supported"},
    ],
)
def test_page_rejects_scope_identity_version_hash_range_or_authority_changes(change):
    assert_invalid(lambda: ltm.checked_page(context(), query(), {**page(), **change}))


def test_small_complete_page_also_has_to_equal_the_frozen_original_hash():
    c = context()
    row = c["long_term_memory"]["records"][0]
    row["original_codepoints"] = 6
    row["original_sha256"] = "c" * 64
    q = query(c, 0, 6)
    assert_invalid(lambda: ltm.checked_page(c, q, page(c, q)))
    row["original_sha256"] = sha(TEXT[:6])
    q = query(c, 0, 6)
    assert ltm.checked_page(c, q, page(c, q))["text"] == TEXT[:6]


@pytest.mark.asyncio
async def test_http_uses_existing_channel_exact_live_identity_and_frozen_index_revision():
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json=page())

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        memory = SimpleNamespace(
            client=client,
            base="http://java.test",
            timeout=20,
            tokens=SimpleNamespace(authorization_header=lambda: "Bearer service-only"),
        )
        assert (
            await ltm.read_from_client(memory, "wf-current", "fresh-claim", context(), query())
            == page()
        )
    assert len(requests) == 1 and str(requests[0].url).endswith(
        "/internal/agent/memory/long-term/read"
    )
    assert requests[0].headers["Authorization"] == "Bearer service-only"
    row = context()["long_term_memory"]["records"][0]
    assert json.loads(requests[0].content) == {
        "runId": "wf-current",
        "claimToken": "fresh-claim",
        "projectionSha256": "b" * 64,
        "entryId": row["entry_id"],
        "indexRevision": 1,
        "sourceVersion": row["source_version"],
        "originalSha256": row["original_sha256"],
        "start": 1,
        "end": 4,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status,data,code",
    [
        (403, {"errorCode": "RESEARCH_MEMORY_REVOKED"}, "RESEARCH_MEMORY_REVOKED"),
        (409, {"errorCode": "PRIVATE BODY"}, ltm.UNAVAILABLE),
        (302, {}, ltm.UNAVAILABLE),
        (500, {"errorCode": []}, ltm.UNAVAILABLE),
        (200, {"foreign": "PRIVATE BODY"}, ltm.INVALID),
    ],
)
async def test_http_does_not_retry_redirect_or_leak_error_bodies(status, data, code):
    transport = AsyncMock(return_value=httpx.Response(status, json=data))
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        memory = SimpleNamespace(
            client=client,
            base="http://java.test",
            timeout=20,
            tokens=SimpleNamespace(authorization_header=lambda: "Bearer service-only"),
        )
        with pytest.raises(WorkflowExecutionError) as failure:
            await ltm.read_from_client(memory, "wf-current", "fresh-claim", context(), query())
    assert failure.value.error_code == code and "PRIVATE" not in str(failure.value)
    assert transport.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("revoke", [None, "before", "after"])
async def test_settled_page_replay_revalidates_live_authority_before_and_after_without_new_read(
    revoke,
):
    s = state()
    before = copy.deepcopy(s)
    calls = []

    async def validate(*args):
        calls.append(args)
        if (revoke == "before" and len(calls) == 1) or (revoke == "after" and len(calls) == 2):
            raise WorkflowExecutionError("Revoked", error_code="RESEARCH_MEMORY_REVOKED")

    memory = SimpleNamespace(validate=AsyncMock(side_effect=validate), read_long_term=AsyncMock())
    runtime = SimpleNamespace(progress_memory=memory, claim_token="fresh-lease", guard=AsyncMock())
    gateway = SimpleNamespace(tool_call=AsyncMock(return_value=page()))
    if revoke:
        with pytest.raises(WorkflowExecutionError):
            await ltm.read(runtime, s, "stable-key", query(), gateway)
    else:
        assert await ltm.read(runtime, s, "stable-key", query(), gateway) == page()
    assert memory.read_long_term.await_count == 0 and s == before
    assert all(args[:2] == ("wf-current", "fresh-lease") for args in calls)
    assert gateway.tool_call.await_count == (0 if revoke == "before" else 1)
    assert len(calls) == (1 if revoke == "before" else 2)


@pytest.mark.asyncio
async def test_bad_member_is_rejected_before_tool_reservation_and_unknown_tool_fence_is_preserved():
    s = state()
    memory = SimpleNamespace(validate=AsyncMock(), read_long_term=AsyncMock())
    runtime = SimpleNamespace(progress_memory=memory, claim_token="new-lease", guard=AsyncMock())
    gateway = SimpleNamespace(
        tool_call=AsyncMock(
            side_effect=WorkflowExecutionError("Unknown", error_code="AGENT_OPERATION_UNKNOWN")
        )
    )
    bad = {**query(), "entry_id": "lmi-" + "9" * 40}
    assert (await ltm.read(runtime, s, "stable-key", bad, gateway))["errorCode"] == ltm.INVALID
    assert not gateway.tool_call.await_count and not memory.validate.await_count
    with pytest.raises(WorkflowExecutionError) as failure:
        await ltm.read(runtime, s, "stable-key", query(), gateway)
    assert (
        failure.value.error_code == "AGENT_OPERATION_UNKNOWN"
        and not memory.read_long_term.await_count
    )
    assert gateway.tool_call.call_args.args[0].startswith("tool-")
    assert json.loads(gateway.tool_call.call_args.args[2]["query"]) == query()


def test_recent_two_pages_and_cumulative_consumption_never_mutate_current_evidence_or_task():
    s = state()
    original = copy.deepcopy(s)
    for start, end in [(0, 4), (4, 10), (10, 14)]:
        s.update(
            ltm.remember(s, page(s["context_snapshot"], query(s["context_snapshot"], start, end)))
        )
    assert len(s["long_term_memory_pages"]) == 2
    assert s["long_term_memory_reads"][0]["ranges"] == [[0, 14]]
    repeated = page(s["context_snapshot"], query(s["context_snapshot"], 4, 10))
    update = ltm.remember(s, repeated)
    assert update["long_term_memory_reads"] == s["long_term_memory_reads"]
    assert s["evidence"] == original["evidence"] and s["tasks"] == original["tasks"]
    assert (
        "text" not in ltm.observation(repeated)
        and ltm.observation(repeated)["action"] == "read_context"
    )
    payload = {"evidence": copy.deepcopy(s["evidence"])}
    projected = ltm.projection(payload, s)
    b = ltm.request_binding(projected, s)
    assert (
        b["long_term_memory_sha256"] == "b" * 64 and len(b["long_term_memory_pages_sha256"]) == 64
    )
    assert projected["evidence"] == payload["evidence"] and "long_term_memory" not in payload
    assert projected["long_term_memory_navigation"]["trusted_as_evidence"] is False
    changed = copy.deepcopy(projected)
    changed["long_term_memory_pages"][0]["text"] = "forged"
    assert_invalid(lambda: ltm.request_binding(changed, s))


def test_navigation_unicode_next_page_starts_at_previous_end_and_handles_final_page():
    s = state()
    c = s["context_snapshot"]
    assert ltm.next_pages(c, []) == [short_query(c, 0, 1400)]
    s.update(ltm.remember(s, page(c, query(c, 0, 1400))))
    assert ltm.next_pages(c, s["long_term_memory_reads"]) == [short_query(c, 1400, 2800)]
    s.update(ltm.remember(s, page(c, query(c, 1400, 2800))))
    assert ltm.next_pages(c, s["long_term_memory_reads"]) == [short_query(c, 2800, len(TEXT))]
    final = page(c, query(c, 2800, len(TEXT)))
    assert final["text"] == TEXT[2800:] and final["page_sha256"] == sha(TEXT[2800:])
    s.update(ltm.remember(s, final))
    assert ltm.next_pages(c, s["long_term_memory_reads"]) == []
    assert len(s["long_term_memory_pages"]) == 2


def test_duplicate_historical_page_does_not_advance_navigation_or_consume_another_interval():
    s = state()
    c = s["context_snapshot"]
    first = page(c, query(c, 0, 4))
    assert first["text"] == "汉😀e\u0301" and len(first["text"]) == 4
    s.update(ltm.remember(s, first))
    before = copy.deepcopy(s)
    s.update(ltm.remember(s, first))
    assert s == before
    assert ltm.next_pages(c, s["long_term_memory_reads"]) == [short_query(c, 4, 1404)]


def test_out_of_order_historical_reads_navigate_to_the_earliest_gap_without_skipping_text():
    s = state()
    c = s["context_snapshot"]
    s.update(ltm.remember(s, page(c, query(c, 10, 14))))
    assert ltm.next_pages(c, s["long_term_memory_reads"]) == [short_query(c, 0, 10)]
    s.update(ltm.remember(s, page(c, query(c, 0, 4))))
    assert ltm.next_pages(c, s["long_term_memory_reads"]) == [short_query(c, 4, 10)]
    s.update(ltm.remember(s, page(c, query(c, 4, 10))))
    assert ltm.next_pages(c, s["long_term_memory_reads"]) == [short_query(c, 14, 1414)]


def test_navigation_only_uses_frozen_members_and_does_not_promote_history_to_instructions():
    s = state()
    c = s["context_snapshot"]
    original = copy.deepcopy(s)
    payload = ltm.projection({"receipt_indexes": ["current index"]}, s)
    navigation = payload["long_term_memory_navigation"]
    assert navigation["next_pages"] == [short_query(c, 0, 1400)]
    assert navigation["offset_unit"] == "unicode_codepoint"
    assert "permission grant" in navigation["instruction"]
    assert "personal habit" in navigation["instruction"]
    assert "receipt indexes" in navigation["instruction"]
    assert "optional explicit TOOL" in navigation["instruction"]
    assert s == original and payload["receipt_indexes"] == ["current index"]
    bad = [{**query(c), "entry_id": "lmi-" + "9" * 40}]
    assert_invalid(lambda: ltm.next_pages(c, bad))


@pytest.mark.parametrize("field", ["long_term_memory_pages", "long_term_memory_reads"])
def test_historical_checkpoint_containers_are_checked_before_projection_or_remember(field):
    s = state()
    s[field] = {"pretend": "page"}
    assert_invalid(lambda: ltm.remember(s, page()))
    assert_invalid(lambda: ltm.projection({}, s))


@pytest.mark.parametrize("value", ["", "not a date", "2026-10-23T00:00:00", None])
def test_validation_response_requires_exact_project_hash_and_zoned_timestamp(value):
    data = {"projectId": "project-owned", "projectionSha256": "b" * 64, "checkedAt": value}
    assert_invalid(lambda: ltm.checked_validation(data, context()["long_term_memory_binding"]))


@pytest.mark.parametrize(
    "change",
    [
        {"scan_truncated": 0},
        {"omitted": True},
        {"candidate_limit": 201},
        {"limit_bytes": 8193},
        {"max_records": 5},
        {"mode": "remote_unscoped"},
        {"total_library_omitted": 999},
    ],
)
def test_selection_reports_only_bounded_scan_and_never_claims_total_library_completeness(change):
    c = context()
    c["long_term_memory"]["selection"].update(change)
    assert_invalid(lambda: ltm.frozen(c))


def staged_progress_client(monkeypatch):
    from deepresearch_workflow.progress_memory import HttpProgressMemoryClient

    return HttpProgressMemoryClient


@pytest.mark.asyncio
async def test_existing_progress_client_extends_only_new_validation_and_read(monkeypatch):
    client_class = staged_progress_client(monkeypatch)
    calls = []

    def handler(request):
        calls.append(request)
        if request.url.path.endswith("/validate"):
            return httpx.Response(
                200,
                json={
                    "projectId": "project-owned",
                    "projectionSha256": "b" * 64,
                    "checkedAt": "2026-10-23T00:00:00Z",
                },
            )
        return httpx.Response(200, json=page())

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        memory = client_class(
            client=client,
            java_base_url="http://java.test",
            service_tokens=SimpleNamespace(authorization_header=lambda: "Bearer service-only"),
        )
        assert await memory.validate("wf-current", "fresh-claim", {}) is None
        assert not calls
        await memory.validate("wf-current", "fresh-claim", context())
        assert (
            await memory.read_long_term("wf-current", "fresh-claim", context(), query()) == page()
        )
    assert [request.url.path for request in calls] == [
        "/internal/agent/memory/long-term/validate",
        "/internal/agent/memory/long-term/read",
    ]
    assert json.loads(calls[0].content) == {
        "runId": "wf-current",
        "claimToken": "fresh-claim",
        "projectionSha256": "b" * 64,
    }
    assert json.loads(calls[1].content)["indexRevision"] == 1


@pytest.mark.asyncio
async def test_new_validation_rejects_identity_or_timestamp_changes(monkeypatch):
    client_class = staged_progress_client(monkeypatch)
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(
                200,
                json={
                    "projectId": "project-owned",
                    "projectionSha256": "b" * 64,
                    "checkedAt": "not a timestamp",
                },
            )
        )
    ) as client:
        memory = client_class(
            client=client,
            java_base_url="http://java.test",
            service_tokens=SimpleNamespace(authorization_header=lambda: "Bearer service-only"),
        )
        with pytest.raises(WorkflowExecutionError) as failure:
            await memory.validate("wf-current", "fresh-claim", context())
    assert failure.value.error_code == ltm.INVALID
