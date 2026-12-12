"""Already-checked source previews never erase originals, counterevidence or unresolved scopes."""
import copy
import hashlib
from types import SimpleNamespace
from unittest.mock import AsyncMock

from deepresearch_workflow import project_context_archive as archive

from .test_project_context_archive import state


def fixture():
    frozen = state()
    frozen["context_snapshot"]["code_workspace_binding"]["source_preview_policy"] = (
        archive.SOURCE_PREVIEW_POLICY
    )
    text = "a" * 1700 + "原始完整性错误优先于回滚连接错误😀" * 70
    original = {"evidence_id": "current-owned", "source": {"title": "current original"},
                "snapshot": {"text": text, "sha256": hashlib.sha256(text.encode()).hexdigest()}}
    frozen["evidence"] = [original]
    frozen["investigations"] = {"one": {"attempt_status": "accepted", "packet": {
        "check_id": "actual-completed", "required_evidence_ids": ["current-owned"],
        "records": [{"record_type": "Claim", "decision_status": "contested"}],
        "gaps": ["remaining branch not verified"], "counterevidence_ids": ["current-owned"]}}}
    frozen["original_requirements"] = {"scope": "immutable original question"}
    payload = {"evidence": copy.deepcopy(frozen["evidence"]), "projection_notes": {},
               "original_requirements": copy.deepcopy(frozen["original_requirements"]),
               "investigations": copy.deepcopy(frozen["investigations"])}
    return frozen, payload, text


async def test_checked_preview_can_reopen_exact_unicode_original_without_becoming_new_evidence():
    frozen, payload, text = fixture()
    before_state, before_payload = copy.deepcopy(frozen), copy.deepcopy(payload)
    view = archive.source_previews(archive.projection(payload, frozen), frozen)
    assert frozen == before_state and payload == before_payload
    snapshot = view["evidence"][0]["snapshot"]
    assert snapshot["text"] == text[:256] and snapshot["context_preview_only"] is True
    assert snapshot["sha256"] == hashlib.sha256(text.encode()).hexdigest()
    assert snapshot["projection"]["omitted_codepoints"] == len(text) - 256
    assert view["investigations"] == payload["investigations"]
    assert view["original_requirements"] == payload["original_requirements"]
    source = archive.catalog(frozen)["context-evidence:current-owned"]
    assert source["text"] == text and source["text_sha256"] == snapshot["sha256"]
    async def invoke(*args): return await args[-1]()

    runtime = SimpleNamespace(
        guard=AsyncMock(),
        claim_token="owned",
        progress_memory=SimpleNamespace(validate=AsyncMock()),
    )
    page = await archive.read(
        runtime,
        frozen,
        "budgeted-current-page",
        {
            "profile": archive.PROFILE,
            "source_id": "context-evidence:current-owned",
            "start": 1700,
            "end": 1900,
        },
        SimpleNamespace(tool_call=AsyncMock(side_effect=invoke)),
    )
    assert page["content"] == text[1700:1900] and page["trusted_as_evidence"] is False
    assert frozen == before_state


def test_unchecked_source_invalid_hash_and_old_policy_are_never_hidden_by_projection():
    for kind in ["not_checked", "invalid_hash", "old_policy"]:
        frozen, payload, _ = fixture()
        if kind == "not_checked":
            frozen["investigations"] = {}
        elif kind == "invalid_hash":
            frozen["evidence"][0]["snapshot"]["sha256"] = "bad"
        else:
            frozen["context_snapshot"]["code_workspace_binding"].pop("source_preview_policy")
        view = archive.source_previews(archive.projection(payload, frozen), frozen)
        assert view["evidence"] == payload["evidence"]
        if kind != "not_checked":
            assert "context-evidence:current-owned" not in archive.catalog(frozen)


async def test_paged_reopens_unchecked_original_late_exception_without_changing_verifier_inputs():
    frozen, payload, text = fixture()
    frozen["context_snapshot"]["code_workspace_binding"]["source_preview_policy"] = (
        archive.PAGED_SOURCE_POLICY
    )
    frozen['investigations'] = {}
    before = copy.deepcopy(frozen)
    projected = archive.source_previews(archive.projection(payload, frozen), frozen)
    assert projected['evidence'][0]['snapshot']['text'] == text[:256]
    assert (
        "decisive exceptions"
        in projected["projection_notes"]["paged_source_previews"]["instruction"]
    )
    source_id = projected["evidence"][0]["snapshot"]["context_archive_source_id"]
    assert any(
        row["source_id"] == source_id for row in projected["frozen_context_archive"]["sources"]
    )
    runtime = SimpleNamespace(
        guard=AsyncMock(),
        claim_token="owned",
        progress_memory=SimpleNamespace(validate=AsyncMock()),
    )

    async def invoke(*args): return await args[-1]()
    page = await archive.read(runtime, frozen, 'late-exception', {
        'profile': archive.PROFILE, 'source_id': source_id, 'start': 1700, 'end': 1900},
        SimpleNamespace(tool_call=AsyncMock(side_effect=invoke)))
    assert page['content'] == text[1700:1900]
    assert '原始完整性错误优先于回滚连接错误' in page['content']
    assert page['trusted_as_evidence'] is False and frozen == before


def test_paged_policy_keeps_existing_short_receipt_and_unknown_hash_whole():
    frozen, payload, _ = fixture()
    frozen["context_snapshot"]["code_workspace_binding"]["source_preview_policy"] = (
        archive.PAGED_SOURCE_POLICY
    )
    payload['evidence'][0]['snapshot']['text'] = '[Archived original receipt]'
    assert archive.source_previews(payload, frozen)['evidence'] == payload['evidence']
    frozen['evidence'][0]['snapshot']['sha256'] = 'invalid'
    _, original_payload, _ = fixture()
    assert (
        archive.source_previews(original_payload, frozen)["evidence"]
        == original_payload["evidence"]
    )
