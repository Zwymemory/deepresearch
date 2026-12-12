"""Bounded verifier repair with real gateway/validators; model and HTTP are substitutes."""

import copy
import hashlib
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from deepresearch_workflow.agent_budget import AgentBudgetGateway, SqlAgentLedger, canonical
from deepresearch_workflow.agent_decision_instruction import POLICY_VERSION
from deepresearch_workflow.agent_json import JsonDecodeFailure
from deepresearch_workflow.agent_model import AgentModelFailure, strict_result
from deepresearch_workflow.agent_protocol import AgentRunBudget, ModelResult
from deepresearch_workflow.agent_verifier import (
    KEYED_RELIABILITY_POLICY,
    RELIABILITY_POLICY,
    repairable_failure,
)
from deepresearch_workflow.evidence_check import EvidenceCheckError
from deepresearch_workflow.evidence_client import HttpEvidenceBackend
from deepresearch_workflow.evidence_quotes import KEYED_ENCODING, expand
from deepresearch_workflow.graph import (
    RunBudgetExceededError,
    RunCancelledError,
    RunTimedOutError,
    StaleClaimError,
    WorkflowExecutionError,
)

from .test_agent_runtime import LedgerSubstitute
from .test_evidence_quotes import fixture


class FailureLedger(LedgerSubstitute):
    """SQL UNKNOWN non-retryable fence, including its durable failure metadata."""

    async def reserve(self, run, claim, key, kind, purpose, digest, inp, out, budget):
        row = self.rows.get(key)
        if row and row["hash"] != digest:
            raise WorkflowExecutionError("replay mismatch", error_code="AGENT_REPLAY_MISMATCH")
        if row and row.get("result") is None and row["usage"].get("model_failure"):
            raise WorkflowExecutionError("not retryable", error_code="AGENT_MODEL_NOT_RETRYABLE")
        return await super().reserve(run, claim, key, kind, purpose, digest, inp, out, budget)

    async def recorded_check_failure(self, run, claim, key):
        row = self.rows.get(key)
        if row and row["kind"] == "MODEL" and row["result"] is None:
            return copy.deepcopy(row["usage"].get("model_failure"))
        return None


def scenario(
    responses, *, followup=False, reliability=True, budget=None,
    reliability_policy=RELIABILITY_POLICY, fixture_data=None, workspace_binding=None,
):
    request, valid, digest = fixture_data or fixture(followup)
    calls, completions = [], []
    ledger = FailureLedger()

    async def invoke(req):
        calls.append(copy.deepcopy(req))
        index = len(calls) - 1
        response = responses[index] if index < len(responses) else valid
        if isinstance(response, BaseException):
            raise response
        return ModelResult(value=copy.deepcopy(response), input_tokens=31, output_tokens=17)

    guard, memory_guard = AsyncMock(), AsyncMock()
    gateway = AgentBudgetGateway(
        run_id="run", claim_token="claim", ledger=ledger,
        model=SimpleNamespace(invoke=invoke),
        budget=budget or AgentRunBudget(runtime="agent"),
        guard=guard, validate_memory=memory_guard,
    )
    backend = HttpEvidenceBackend(
        client=None, java_base_url="http://fixture.test", service_tokens=None
    )

    async def post(path, body):
        if path.endswith("prepare"):
            return {
                "check_id": request["check_id"], "request": request,
                "request_sha256": digest, "requires_model": True,
            }
        if path.endswith("complete"):
            receipt = ledger.rows[body["model_call_id"]]["result"]
            assert receipt is not None and receipt["value"] == body["response"]
            assert receipt["request_binding"]["request_sha256"] == digest
            assert receipt["request_binding"]["check_id"] == body["check_id"]
            assert receipt["request_binding"]["response_sha256"] == hashlib.sha256(
                canonical(body["response"]).encode()
            ).hexdigest()
            completions.append(copy.deepcopy(body))
            # Native adjudication is outside this unit substitute. Keep the
            # actual proposal so tests cannot label a repaired shape supported.
            return {
                "records": [], "proposal": body["response"],
                "follow_up_actions": body["response"].get("follow_up_actions", []),
            }
        return {"packet_id": "packet", "gaps": []}

    backend.post = AsyncMock(side_effect=post)
    snapshot = {"agent_scope": {"project_id": "project"}}
    if reliability:
        snapshot["memory_reliability_policy"] = reliability_policy
    if workspace_binding is not None:
        snapshot["code_workspace_binding"] = workspace_binding
    state = {
        "run_id": "run", "claim_token": "claim", "instruction_policy": POLICY_VERSION,
        "context_snapshot": snapshot, "evidence": request["evidence"],
    }

    async def check():
        return await backend.check(state, {"task_id": "task"}, "call", request["claims"], gateway)

    return SimpleNamespace(
        check=check, calls=calls, completions=completions, ledger=ledger,
        backend=backend, gateway=gateway, valid=valid, request=request,
        guard=guard, memory_guard=memory_guard,
    )


async def test_wide_check_repair_payload_keeps_instruction_and_settles_exact_proposal_once():
    import httpx

    from deepresearch_workflow.agent_model import OpenAIAgentModel
    from deepresearch_workflow.agent_verifier import (
        PROJECT_REPAIR_PAYLOAD_POLICY,
        TEXT_ONLY_RELIABILITY_POLICY,
    )
    from deepresearch_workflow.evidence_check import PROJECT_PAYLOAD_POLICY, sha

    from .test_agent_json_transport import envelope, json_settings
    from .test_learning_notes import learning_context
    from .test_project_check_payload import fixture as wide_fixture

    _, native, valid = wide_fixture()
    native['original_context'].update(contract_version='agent-obligation-context/2',
        conversation_context=learning_context()['conversation_context'])
    for row in native['claims']:
        row['claim_id'] = (row['claim_id'] + '-' + 'c' * 96)[:128]
    valid["claims"] = dict(
        zip((row["claim_id"] for row in native["claims"]), valid["claims"].values(), strict=True)
    )
    valid["factual_coverage"] = {
        row["claim_id"]: {"status": "uncertain", "unverified_parts": ["Fixture only"]}
        for row in native["claims"]
    }
    digest = sha(canonical(native))
    original = copy.deepcopy(native)
    bad = {key: value for key, value in valid.items() if key != 'claims'}
    workspace = {'evidence_capacity_policy': 'project-evidence-capacity/1',
                 'check_payload_capacity_policy': PROJECT_PAYLOAD_POLICY,
                 'verifier_partition_policy': 'project-check-partition/1'}
    outcomes = []
    for new_policy in (False, True):
        binding = dict(workspace)
        if new_policy:
            binding['check_repair_policy'] = PROJECT_REPAIR_PAYLOAD_POLICY
        run = scenario([], reliability_policy=TEXT_ONLY_RELIABILITY_POLICY,
                       fixture_data=(native, valid, digest), workspace_binding=binding)
        provider_requests = []

        def receive(request, provider_requests=provider_requests):
            provider_requests.append(request.content)
            response = bad if len(provider_requests) == 1 else valid
            return httpx.Response(200, json=envelope(canonical(response)))

        async with httpx.AsyncClient(transport=httpx.MockTransport(receive)) as client:
            run.gateway.model = OpenAIAgentModel(json_settings(), client)
            result = await run.check()
            run.gateway.claim_token = 'recovered-lease'
            assert await run.check() == result
        key = next(iter(run.ledger.rows))
        failed = run.ledger.rows[key]
        assert (
            failed["result"] is None
            and failed["usage"]["model_failure"]["validation_stage"] == "result_schema"
        )
        assert failed["usage"]["model_failure"]["schema_diagnostic"]["issues"] == [
            {"code": "MISSING", "path": "claims"}
        ]
        if new_policy:
            repair_key = key + '-repair-1'
            assert list(run.ledger.rows) == [key, repair_key]
            assert len(provider_requests) == len(run.completions) == 2
            assert all(row['model_call_id'] == repair_key for row in run.completions)
            assert result['verifier_repair']['status'] == 'VALIDATED'
            assert (
                failed["output_reserved"] == run.ledger.rows[repair_key]["output_reserved"] == 4096
            )
            assert run.ledger.rows[repair_key]['input_reserved'] == len(provider_requests[1]) + 1024
            first, repair = map(json.loads, provider_requests)
            assert first['messages'][0] == repair['messages'][0]
            first_input, repaired_input = (
                json.loads(req["messages"][1]["content"]) for req in (first, repair)
            )
            cue = repaired_input.pop("verifier_format_repair")
            assert cue["version"] == PROJECT_REPAIR_PAYLOAD_POLICY
            assert cue["failure"] == {
                "error_class": "schema_validation",
                "validation_stage": "result_schema",
            }
            assert repaired_input == first_input
            assert all(row['relation'] == 'insufficient' for claim in result['proposal']['claims']
                       for row in claim['relations'])
        else:
            assert list(run.ledger.rows) == [key]
            assert len(provider_requests) == 1 and not run.completions
            assert result['errorCode'] == 'MODEL_SCHEMA_INVALID'
        outcomes.append(provider_requests[0])
    assert outcomes[0] == outcomes[1] and native == original


async def test_check_repair_payload_flag_without_capacity_preserves_legacy_repair():
    from deepresearch_workflow.agent_verifier import (
        PROJECT_REPAIR_PAYLOAD_POLICY,
        TEXT_ONLY_RELIABILITY_POLICY,
    )

    from .test_evidence_coverage_flat import flat_fixture

    data = flat_fixture()
    bad = {key: value for key, value in data[1].items() if key != 'claims'}
    before = scenario(
        [bad, data[1]], reliability_policy=TEXT_ONLY_RELIABILITY_POLICY, fixture_data=data
    )
    after = scenario(
        [bad, data[1]],
        reliability_policy=TEXT_ONLY_RELIABILITY_POLICY,
        fixture_data=data,
        workspace_binding={"check_repair_policy": PROJECT_REPAIR_PAYLOAD_POLICY},
    )
    assert await before.check() == await after.check()
    assert before.calls == after.calls


def mapped_response(response):
    value = copy.deepcopy(response)
    value["claims"] = {
        row["claim_id"]: {
            **{key: item for key, item in row.items() if key not in {"claim_id", "relations"}},
            "relations": {
                relation["evidence_id"]: {
                    key: item for key, item in relation.items() if key != "evidence_id"
                }
                for relation in row["relations"]
            },
        }
        for row in value["claims"]
    }
    return value


async def test_v2_fresh_context_uses_exact_id_slots_and_native_request_remains_unchanged():
    request, response, digest = fixture(False)
    original = copy.deepcopy(request)
    mapped = mapped_response(response)
    run = scenario([mapped], reliability_policy=KEYED_RELIABILITY_POLICY)
    result = await run.check()
    replay = await run.check()
    assert result == replay and len(run.calls) == 1
    assert "verifier_repair" not in result
    req = run.calls[0]
    assert req.payload["original_context"]["contract_version"] == "agent-obligation-context/1"
    assert req.payload["quote_encoding"] == KEYED_ENCODING
    assert req.request_binding["evidence_quote_encoding"] == KEYED_ENCODING
    assert req.request_binding["memory_reliability_policy"] == KEYED_RELIABILITY_POLICY
    assert req.request_binding["request_sha256"] == digest
    claim_schema = req.result_schema["properties"]["claims"]
    assert claim_schema["type"] == "object"
    assert claim_schema["required"] == [request["claims"][0]["claim_id"]]
    assert claim_schema["additionalProperties"] is False
    assert run.request == request == original
    native = expand(mapped, request, digest, encoding=KEYED_ENCODING)
    assert run.completions[0]["response"] == native
    assert native["claims"][0]["relations"][0]["quote"]["text"].endswith("仅适用于 v1。")


@pytest.mark.parametrize("mutation", [
    "missing_claim", "extra_claim", "missing_source", "extra_source", "array_claims",
    "array_relations", "id_inside_claim", "id_inside_source", "out_of_range", "empty_quote",
])
async def test_v2_missing_extra_or_invalid_slots_cannot_become_native_evidence(mutation):
    request, response, _ = fixture(False)
    valid = mapped_response(response)
    invalid = copy.deepcopy(valid)
    claim_id = request["claims"][0]["claim_id"]
    source_id = request["evidence"][0]["evidence_id"]
    claim = invalid["claims"][claim_id]
    if mutation == "missing_claim":
        invalid["claims"].pop(claim_id)
    elif mutation == "extra_claim":
        invalid["claims"]["foreign-claim"] = copy.deepcopy(claim)
    elif mutation == "missing_source":
        claim["relations"].pop(source_id)
    elif mutation == "extra_source":
        claim["relations"]["foreign-evidence"] = copy.deepcopy(claim["relations"][source_id])
    elif mutation == "array_claims":
        invalid["claims"] = response["claims"]
    elif mutation == "array_relations":
        claim["relations"] = response["claims"][0]["relations"]
    elif mutation == "id_inside_claim":
        claim["claim_id"] = claim_id
    elif mutation == "id_inside_source":
        claim["relations"][source_id]["evidence_id"] = source_id
    elif mutation == "out_of_range":
        claim["relations"][source_id]["quote"]["end_paragraph"] = 99999
    elif mutation == "empty_quote":
        claim["relations"][source_id]["quote"] = {"start_paragraph": 1, "end_paragraph": 1}
    run = scenario([invalid, valid], reliability_policy=KEYED_RELIABILITY_POLICY)
    result = await run.check()
    assert result["verifier_repair"]["status"] == "VALIDATED"
    assert len(run.calls) == 2 and len(run.completions) == 1
    assert all(
        req.request_binding["evidence_quote_encoding"] == KEYED_ENCODING for req in run.calls
    )
    assert next(iter(run.ledger.rows.values()))["result"] is None


def test_v2_duplicate_json_slots_are_rejected_before_dictionary_construction():
    for raw in (
        '{"claims":{"claim-a":{},"claim-a":{}}}',
        '{"claims":{"claim-a":{"relations":{"source-a":{},"source-a":{}}}}}',
    ):
        with pytest.raises(JsonDecodeFailure) as rejected:
            strict_result(raw.encode())
        assert rejected.value.diagnostic["category"] == "duplicate_key"


def test_v2_override_still_checks_native_request_hash_and_complete_literal_quote():
    request, response, digest = fixture(False)
    mapped = mapped_response(response)
    changed = copy.deepcopy(request)
    changed["evidence"][0]["snapshot"]["text"] += "外部更改"
    with pytest.raises(EvidenceCheckError):
        expand(mapped, changed, digest, encoding=KEYED_ENCODING)
    expanded = expand(mapped, request, digest, encoding=KEYED_ENCODING)
    quote = expanded["claims"][0]["relations"][0]["quote"]
    assert quote["text"] == request["evidence"][0]["snapshot"]["text"][quote["start"]:quote["end"]]
    assert json.loads(json.dumps(expanded, ensure_ascii=False)) == expanded


@pytest.mark.parametrize("followup", [False, True])
async def test_wrong_claim_cardinality_gets_one_bound_repair_and_replays(followup):
    _, valid, _ = fixture(followup)
    invalid = copy.deepcopy(valid)
    invalid["claims"] = {} if followup else []
    run = scenario([invalid, valid], followup=followup)
    first = await run.check()
    replay = await run.check()
    assert first == replay
    assert first["verifier_repair"]["status"] == "VALIDATED"
    assert len(run.calls) == 2 and len(run.ledger.rows) == 2
    original, repair = run.ledger.rows.values()
    assert original["result"] is None
    assert original["usage"]["model_failure"]["error_class"] == "schema_validation"
    assert repair["result"] is not None
    assert sum(row["usage"]["input_tokens"] for row in run.ledger.rows.values()) == 62
    assert sum(row["usage"]["output_tokens"] for row in run.ledger.rows.values()) == 34
    assert run.calls[0].payload == run.calls[1].payload
    assert run.calls[0].result_schema == run.calls[1].result_schema
    assert run.calls[1].max_output_tokens == run.calls[0].max_output_tokens == 4096
    assert (
        run.calls[1].request_binding["repair_of"]
        == first["verifier_repair"]["original_model_call_id"]
    )
    assert all(len(req.instruction) <= 12000 for req in run.calls)
    assert run.completions[0]["model_call_id"].endswith("-repair-1")
    assert run.completions[0]["response"] == run.completions[1]["response"]


async def test_wire_json_failure_retains_measured_usage_and_uses_one_fresh_proposal():
    failure = AgentModelFailure(
        "result_json", "SCHEMA", retryable=False, input_tokens=19, output_tokens=7
    )
    run = scenario([failure])
    result = await run.check()
    assert result["verifier_repair"]["status"] == "VALIDATED"
    assert len(run.calls) == 2
    original = next(iter(run.ledger.rows.values()))
    assert original["usage"]["input_tokens"] == 19
    assert original["usage"]["output_tokens"] == 7
    assert "result_json" in run.calls[1].instruction


async def test_failed_repair_stays_insufficient_and_cannot_start_third_provider_call():
    _, valid, _ = fixture()
    invalid = {**valid, "claims": []}
    run = scenario([invalid, invalid])
    first = await run.check()
    replay = await run.check()
    assert first == replay and first["non_retryable_check"] is True
    assert first["verifier_repair"]["status"] == "FAILED"
    assert len(run.calls) == 2 and not run.completions
    assert all(row["result"] is None for row in run.ledger.rows.values())


@pytest.mark.parametrize("relation", ["insufficient", "refutes"])
async def test_shape_repair_never_changes_semantic_relation_or_alignment(relation):
    _, valid, _ = fixture()
    unsupported = copy.deepcopy(valid)
    unsupported["claims"][0]["relations"][0]["relation"] = relation
    unsupported["claims"][0]["answer_alignment"] = "unresolved"
    unsupported["claims"][0]["relations"][0]["source_alignment"] = "unresolved"
    invalid = {**valid, "claims": []}
    run = scenario([invalid, unsupported])
    result = await run.check()
    proposal = result["proposal"]
    assert proposal["claims"][0]["relations"][0]["relation"] == relation
    assert proposal["claims"][0]["answer_alignment"] == "unresolved"
    assert proposal["claims"][0]["relations"][0]["source_alignment"] == "unresolved"
    assert proposal["planning_alignment"]["status"] == "complete"
    assert "an insufficient relation" in run.calls[0].instruction
    assert "A truly omitted question/condition" in run.calls[0].instruction


@pytest.mark.parametrize("error", [
    AgentModelFailure("identity_validation", "PROVIDER"),
    AgentModelFailure("http_auth", "PROVIDER", status_code=401),
    AgentModelFailure("transport_error", "PROVIDER"),
    AgentModelFailure("request_encoding", "SCHEMA"),
    ValueError("application-private-message-must-not-be-sent"),
])
async def test_identity_auth_transport_encoding_and_internal_errors_never_authorize_repair(error):
    run = scenario([error])
    result = await run.check()
    assert result["non_retryable_check"] is True
    assert "verifier_repair" not in result
    assert len(run.calls) == 1 and not run.completions


async def test_old_frozen_runs_keep_original_instructions_and_do_not_gain_repair():
    _, valid, _ = fixture()
    run = scenario([{**valid, "claims": []}], reliability=False)
    result = await run.check()
    assert result["non_retryable_check"] is True
    assert len(run.calls) == 1
    assert "CHECK RESPONSE CARDINALITY" not in run.calls[0].instruction
    assert "memory_reliability_policy" not in run.calls[0].request_binding


async def test_repair_budget_exhaustion_is_a_budget_stop_and_preserves_first_failure_usage():
    _, valid, _ = fixture()
    run = scenario(
        [{**valid, "claims": []}], budget=AgentRunBudget(runtime="agent", max_model_calls=1)
    )
    with pytest.raises(RunBudgetExceededError):
        await run.check()
    assert len(run.calls) == 1 and len(run.ledger.rows) == 1 and not run.completions
    assert next(iter(run.ledger.rows.values()))["usage"]["input_tokens"] == 31


@pytest.mark.parametrize("lifecycle", [RunCancelledError, RunTimedOutError, StaleClaimError])
async def test_lifecycle_guard_blocks_repair_before_second_admission(lifecycle):
    _, valid, _ = fixture()
    run = scenario([{**valid, "claims": []}])
    read = run.ledger.recorded_check_failure

    async def rotate_after_failure(*args):
        result = await read(*args)
        run.guard.side_effect = lifecycle("guard has changed")
        return result

    run.ledger.recorded_check_failure = rotate_after_failure
    with pytest.raises(lifecycle):
        await run.check()
    assert len(run.calls) == 1 and not run.completions


async def test_crash_after_repair_settlement_reuses_receipt_without_model_resubmission():
    class Crash(BaseException):
        pass

    _, valid, _ = fixture()
    run = scenario([{**valid, "claims": []}, valid])
    original_post = run.backend.post.side_effect
    crash = True

    async def interrupt_before_native_complete(path, body):
        nonlocal crash
        if path.endswith("complete") and crash:
            crash = False
            raise Crash("after repair settlement, before native completion")
        return await original_post(path, body)

    run.backend.post.side_effect = interrupt_before_native_complete
    with pytest.raises(Crash):
        await run.check()
    assert len(run.calls) == 2 and not run.completions
    run.gateway.claim_token = "claim-after-restart"
    result = await run.check()
    assert result["verifier_repair"]["status"] == "VALIDATED"
    assert len(run.calls) == 2 and len(run.completions) == 1
    assert list(run.ledger.rows.values())[1]["result"]["request_binding"]["repair_of"]


@pytest.mark.parametrize("metadata", [
    {}, {"failure_kind": "SCHEMA", "error_class": "schema_validation", "retryable": True},
    {"failure_kind": "SCHEMA", "error_class": "schema_validation", "retryable": False},
    {"failure_kind": "SCHEMA", "error_class": {"private": "not-a-class"}, "retryable": False},
    {"failure_kind": "SCHEMA", "error_class": "schema_validation", "retryable": False,
     "validation_stage": ["not-a-stage"]},
    {"failure_kind": "SCHEMA", "error_class": "validator_rejected", "retryable": False,
     "validation_stage": "domain_validation", "domain_error_code": "CHECK_SNAPSHOT_CHANGED"},
])
def test_incomplete_ambiguous_or_changed_request_failure_is_not_repairable(metadata):
    assert repairable_failure(metadata) is None


@pytest.mark.parametrize("kind,purpose,status", [
    ("MODEL", "CHECK", "UNKNOWN"), ("MODEL", "CHECK", "SETTLED"),
    ("MODEL", "DECISION", "UNKNOWN"), ("TOOL", "CHECK", "UNKNOWN"),
    ("MODEL", "CHECK", "RESERVED"),
])
async def test_sql_classification_reader_requires_current_lease_and_unknown_check(
    kind, purpose, status
):
    failure = {"failure_kind": "SCHEMA", "error_class": "result_json", "retryable": False}
    conn = SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(
        fetchone=AsyncMock(return_value={
            "kind": kind, "purpose": purpose, "status": status,
            "actual_usage": {"model_failure": failure},
        })
    )))

    @asynccontextmanager
    async def transaction():
        yield

    @asynccontextmanager
    async def connection():
        yield conn

    conn.transaction = transaction
    repository = SimpleNamespace(
        pool=SimpleNamespace(connection=connection), _lock_active_budget_run=AsyncMock()
    )
    ledger = SqlAgentLedger(repository)
    result = await ledger.recorded_check_failure("run", "lease", "model:check")
    repository._lock_active_budget_run.assert_awaited_once_with(conn, "run", "lease")
    assert conn.execute.call_args.args[1] == ("run", "model:check")
    assert result == (failure if (kind, purpose, status) == ("MODEL", "CHECK", "UNKNOWN") else None)
    repository._lock_active_budget_run.side_effect = StaleClaimError("stale lease")
    with pytest.raises(StaleClaimError):
        await ledger.recorded_check_failure("run", "old-lease", "model:check")
    assert conn.execute.await_count == 1
