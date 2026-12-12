"""Offline decision repair, durable identity fences and native freeze readers."""

import copy
import hashlib
import json
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from deepresearch_workflow.agent_budget import AgentBudgetGateway, SqlAgentLedger
from deepresearch_workflow.agent_decision_repair import VERSION, build_repair, repairable_failure
from deepresearch_workflow.agent_model import OpenAIAgentModel
from deepresearch_workflow.agent_protocol import AgentRunBudget, ModelRequest, ModelResult
from deepresearch_workflow.agent_verifier import RECOVERABLE_RELIABILITY_POLICY
from deepresearch_workflow.graph import (
    ModelCallError,
    RunBudgetExceededError,
    RunCancelledError,
    RunTimedOutError,
    StaleClaimError,
    WorkflowExecutionError,
)

from .test_agent_json_transport import json_settings
from .test_agent_runtime import LedgerSubstitute
from .test_agent_verifier_reliability import scenario
from .test_evidence_coverage_calibrated import run5
from .test_evidence_coverage_flat import flat_fixture, full_capacity_followup_fixture

FAILURE = {"failure_kind": "SCHEMA", "retryable": False,
           "error_class": "schema_validation", "validation_stage": "result_schema"}


def request(name="AgentDecision"):
    return ModelRequest(
        name=name, instruction="x" * 11991,
        payload={"question": "Original question", "prior_progress": {"text": "untrusted lead"},
                 "requirements": [{"id": "keep-me"}], "scope": {"project": "original"}},
        schema={"type": "object", "properties": {
            "claims": {"type": "array", "items": {"type": "string"}, "maxItems": 2}
        }, "required": ["claims"], "additionalProperties": False},
        max_output_tokens=2048 if name == "AgentDecision" else 1024,
        request_binding={"context_encoding": "shared-context-values/1", "scope": "frozen"},
    )


class Ledger(LedgerSubstitute):
    async def reserve(self, run, claim, key, kind, purpose, *args):
        if key in self.rows and self.rows[key]["result"] is None:
            raise WorkflowExecutionError("UNKNOWN fence", error_code="AGENT_MODEL_NOT_RETRYABLE")
        result = await super().reserve(run, claim, key, kind, purpose, *args)
        self.rows[key]["purpose"] = purpose
        return result

    async def recorded_schema_failure(self, run, claim, key, purpose):
        row = self.rows.get(key)
        if row and row["kind"] == "MODEL" and row["purpose"] == purpose and not row["result"]:
            return {"request_hash": row["hash"], "failure": row["usage"].get("model_failure")}

    async def settled_model_receipt(self, run, claim, key, purpose):
        row = self.rows.get(key)
        if row and row["kind"] == "MODEL" and row["purpose"] == purpose and row["result"]:
            return {"request_hash": row["hash"], "result": row["result"],
                    "input_reserved": row["input_reserved"]}


def setup(*, budget=None):
    ledger, calls = Ledger(), []

    async def invoke(req):
        calls.append(copy.deepcopy(req))
        value = {"claims": ["a", "b", "overflow"]} if len(calls) == 1 else {"claims": ["a"]}
        return ModelResult(value=value, input_tokens=31, output_tokens=17)

    gw = AgentBudgetGateway(
        run_id="run", claim_token="lease", budget=budget or AgentRunBudget(runtime="agent"),
        ledger=ledger, model=SimpleNamespace(invoke=invoke), guard=AsyncMock(),
        validate_memory=AsyncMock(),
    )
    return gw, ledger, calls


async def failed_request(gw, req):
    with pytest.raises(ModelCallError):
        await gw.model_call("model:decision", "DECISION", req)
    return await gw.recorded_schema_failure("model:decision", "DECISION", req)


def test_repair_is_a_bounded_new_identity_with_identical_prompt_schema_cap_and_memory():
    req = request()
    original = req.model_dump(by_alias=True)
    key, repair = build_repair(req, FAILURE, "model:decision")
    assert key == "model:decision-repair-1"
    assert repair.instruction == req.instruction and len(repair.instruction) == 11991
    assert repair.result_schema == req.result_schema and repair.max_output_tokens == 2048
    assert {k: v for k, v in repair.payload.items() if k != "decision_format_repair"} == req.payload
    assert repair.request_binding["decision_format_repair"] == VERSION
    assert repair.request_binding["repair_of"] == "model:decision"
    assert req.model_dump(by_alias=True) == original
    assert build_repair(req, FAILURE, "model:decision") == (key, repair)
    ModelRequest.model_validate(repair.model_dump(by_alias=True))
    with pytest.raises(ValueError):
        build_repair(repair, FAILURE, key)
    with pytest.raises(ValueError):
        build_repair(request("ClaimDraftCuration"), FAILURE, "model:curation")


@pytest.mark.parametrize("metadata", [
    {}, {**FAILURE, "failure_kind": "AUTH"}, {**FAILURE, "retryable": True},
    {**FAILURE, "validation_stage": "domain_validation"},
    {**FAILURE, "validation_stage": "planning_requirements"},
    {**FAILURE, "error_class": "request_encoding"},
    {"failure_kind": "TRANSIENT", "error_class": "timeout", "retryable": False},
    {"failure_kind": "SCHEMA", "error_class": "validator_rejected", "retryable": False,
     "domain_error_code": "REQUIREMENT_SEGMENT_BINDING_INVALID"},
])
def test_only_fixed_output_schema_or_wire_errors_authorize_format_repair(metadata):
    assert repairable_failure(metadata) is None
    with pytest.raises(ValueError):
        build_repair(request(), metadata, "model:decision")


@pytest.mark.parametrize("error", [
    "result_json", "result_shape", "function_json", "function_shape", "output_truncated",
])
def test_fixed_wire_errors_are_content_free(error):
    assert repairable_failure({"failure_kind": "SCHEMA", "retryable": False,
                               "error_class": error, "private": "never copied"}) == {
        "error_class": error
    }


async def test_once_accounted_repair_and_crash_replay_never_reopens_unknown_original():
    gw, ledger, calls = setup()
    req = request()
    failure = await failed_request(gw, req)
    assert failure == FAILURE
    key, repaired = build_repair(req, failure, "model:decision")
    result = await gw.model_call(key, "DECISION", repaired)
    # Simulated crash after SETTLED, before runtime checkpoint: reconstruct same request.
    gw.claim_token = "new-lease"
    with pytest.raises(WorkflowExecutionError) as fenced:
        await gw.model_call("model:decision", "DECISION", req)
    assert fenced.value.error_code == "AGENT_MODEL_NOT_RETRYABLE"
    replay_failure = await gw.recorded_schema_failure("model:decision", "DECISION", req)
    replay_key, replay_request = build_repair(req, replay_failure, "model:decision")
    replay = await gw.model_call(replay_key, "DECISION", replay_request)
    assert replay == result and len(calls) == 2
    assert ledger.rows["model:decision"]["result"] is None
    summary = await ledger.summary("run", "new-lease")
    assert summary["modelCalls"] == 2 and summary["inputTokens"] == 62
    assert summary["outputTokens"] == 34
    assert all(row["output_reserved"] == 2048 for row in ledger.rows.values())


async def test_second_call_is_subject_to_hard_model_budget_after_first_failure():
    gw, ledger, calls = setup(budget=AgentRunBudget(runtime="agent", max_model_calls=1))
    req = request()
    failure = await failed_request(gw, req)
    key, repaired = build_repair(req, failure, "model:decision")
    with pytest.raises(RunBudgetExceededError):
        await gw.model_call(key, "DECISION", repaired)
    assert len(calls) == len(ledger.rows) == 1


@pytest.mark.parametrize("error", [RunCancelledError, RunTimedOutError, StaleClaimError])
async def test_current_lifecycle_guard_blocks_failure_read_and_repair_admission(error):
    gw, ledger, calls = setup()
    req = request()
    await failed_request(gw, req)
    gw.guard.side_effect = error("stop")
    with pytest.raises(error):
        await gw.recorded_schema_failure("model:decision", "DECISION", req)
    assert len(calls) == len(ledger.rows) == 1


@pytest.mark.parametrize("mutation", ["payload", "schema", "instruction", "name", "purpose"])
async def test_failure_reader_requires_exact_named_decision_transport_identity(mutation):
    gw, _, _ = setup()
    req = request()
    await failed_request(gw, req)
    updated = req.model_copy(deep=True)
    purpose = "DECISION"
    if mutation == "payload":
        updated.payload["scope"]["project"] = "changed"
    elif mutation == "schema":
        updated.result_schema["properties"]["claims"]["maxItems"] = 4
    elif mutation == "instruction":
        updated = updated.model_copy(update={"instruction": "changed"})
    elif mutation == "name":
        updated = updated.model_copy(update={"name": "SyntheticCheck", "max_output_tokens": 1024})
    else:
        purpose = "CHECK"
    assert await gw.recorded_schema_failure("model:decision", purpose, updated) is None


async def test_curation_failure_may_be_inspected_but_cannot_use_decision_repair_builder():
    gw, _, _ = setup()
    req = request("ClaimDraftCuration")
    assert await failed_request(gw, req) == FAILURE
    with pytest.raises(ValueError):
        build_repair(req, FAILURE, "model:decision")


async def test_real_adapter_reader_hashes_identical_prepared_transport_identity_without_http():
    gw, ledger, _ = setup()
    gw.model = OpenAIAgentModel(json_settings(), None)
    req = request()
    digest = hashlib.sha256(gw.model.prepare(req).identity).hexdigest()
    ledger.recorded_schema_failure = AsyncMock(return_value={
        "request_hash": digest, "failure": FAILURE,
    })
    assert await gw.recorded_schema_failure("original", "DECISION", req) == FAILURE
    ledger.recorded_schema_failure.assert_awaited_once_with("run", "lease", "original", "DECISION")
    gw.model.settings.model_name = "changed-adapter-model"
    assert await gw.recorded_schema_failure("original", "DECISION", req) is None


def sql_repository(row=None, rows=None):
    conn = SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(
        fetchone=AsyncMock(return_value=row), fetchall=AsyncMock(return_value=rows or []),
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
    return repository, conn


@pytest.mark.parametrize("kind,purpose,status", [
    ("MODEL", "DECISION", "UNKNOWN"), ("MODEL", "DECISION", "SETTLED"),
    ("MODEL", "DECISION", "RESERVED"), ("TOOL", "DECISION", "UNKNOWN"),
    ("MODEL", "CHECK", "UNKNOWN"),
])
async def test_sql_failure_reader_checks_lease_and_durable_model_decision_unknown(
    kind, purpose, status
):
    repository, conn = sql_repository(row={
        "kind": kind, "purpose": purpose, "status": status,
        "request_hash": "a" * 64, "actual_usage": {"model_failure": FAILURE},
    })
    ledger = SqlAgentLedger(repository)
    result = await ledger.recorded_schema_failure("run", "lease", "key", "DECISION")
    eligible = (kind,purpose,status) == ("MODEL", "DECISION", "UNKNOWN")
    assert result == ({"request_hash": "a" * 64, "failure": FAILURE} if eligible else None)
    repository._lock_active_budget_run.assert_awaited_once_with(conn, "run", "lease")
    repository._lock_active_budget_run.side_effect = StaleClaimError("rotated")
    with pytest.raises(StaleClaimError):
        await ledger.recorded_schema_failure("run", "old", "key", "DECISION")
    assert conn.execute.await_count == 1


async def test_native_freeze_reader_includes_db_binding_when_checkpoint_lags():
    frozen = {"criterion_id": "c1", "expected_claim": {"text": "frozen"},
              "expected_hash": "a" * 64, "investigation": "b" * 64}
    unfrozen = {"criterion_id": "c2", "expected_claim": None,
                "expected_hash": None, "investigation": None}
    repository, conn = sql_repository(rows=[frozen, unfrozen])
    ledger = SqlAgentLedger(repository)
    assert await ledger.native_criterion_freeze("run", "lease", "task", ["c1", "c2"]) == [
        frozen, unfrozen
    ]
    assert conn.execute.call_args.args[1] == ("run", "task", ["c1", "c2"])
    with pytest.raises(WorkflowExecutionError):
        await ledger.native_criterion_freeze("run", "lease", "task", ["c1", "missing"])
    repository._lock_active_budget_run.side_effect = RunCancelledError("cancelled")
    with pytest.raises(RunCancelledError):
        await ledger.native_criterion_freeze("run", "lease", "task", ["c1"])


@pytest.mark.parametrize("kind,purpose,status", [
    ("MODEL", "DECISION", "SETTLED"), ("MODEL", "DECISION", "UNKNOWN"),
    ("MODEL", "DECISION", "RESERVED"), ("TOOL", "DECISION", "SETTLED"),
    ("MODEL", "CHECK", "SETTLED"),
])
async def test_sql_settled_reader_only_exposes_current_lease_decision_receipts(
    kind, purpose, status
):
    receipt = {"value": {"claims": []}}
    repository, conn = sql_repository(row={
        "kind": kind, "purpose": purpose, "status": status,
        "request_hash": "c" * 64, "safe_result": receipt, "input_reserved": 12345,
    })
    ledger = SqlAgentLedger(repository)
    result = await ledger.settled_model_receipt("run", "lease", "key", "DECISION")
    eligible = (kind, purpose, status) == ("MODEL", "DECISION", "SETTLED")
    assert result == ({"request_hash": "c" * 64, "result": receipt,
                       "input_reserved": 12345} if eligible else None)
    repository._lock_active_budget_run.assert_awaited_once_with(conn, "run", "lease")


async def test_settled_receipt_reader_is_exact_identity_bound_and_never_calls_provider():
    gw, ledger, calls = setup()
    req = request("ClaimDraftCuration")
    await failed_request(gw, req)
    result = await gw.model_call("model:curation", "DECISION", req)
    before = len(calls)
    assert await gw.settled_model_receipt("model:curation", "DECISION", req) == result
    assert len(calls) == before
    assert await gw.settled_model_receipt("model:decision", "DECISION", req) is None
    assert await gw.settled_model_receipt("model:curation", "DECISION", request()) is None
    ledger.rows["model:curation"]["result"]["value"] = {"claims": ["tampered"]}
    assert await gw.settled_model_receipt("model:curation", "DECISION", req) is None


async def test_settled_receipt_revalidates_memory_and_hard_usage_bounds():
    gw, ledger, _ = setup()
    req = request("ClaimDraftCuration")
    await failed_request(gw, req)
    await gw.model_call("model:curation", "DECISION", req)
    gw.validate_memory.side_effect = WorkflowExecutionError(
        "revoked", error_code="RESEARCH_MEMORY_UNAVAILABLE"
    )
    with pytest.raises(WorkflowExecutionError):
        await gw.settled_model_receipt("model:curation", "DECISION", req)
    gw.validate_memory.side_effect = None
    ledger.rows["model:curation"]["result"]["output_tokens"] = 1025
    with pytest.raises(RunBudgetExceededError):
        await gw.settled_model_receipt("model:curation", "DECISION", req)


async def test_policy6_verifier_inherits5_exact_semantic_prompt_and_preserves_old_bytes():
    data = flat_fixture()
    bad = copy.deepcopy(data[1])
    bad.pop("factual_coverage")
    old = run5(data, [bad, data[1]])
    new = scenario([bad, data[1]], fixture_data=data,
                   reliability_policy=RECOVERABLE_RELIABILITY_POLICY)
    await old.check()
    await new.check()
    witness = json.loads((Path(__file__).parent / "fixtures" /
                         "verifier-policy5-wire-witness.json").read_text())["memory-reliability/5"]
    adapter = OpenAIAgentModel(json_settings(), None)
    for previous, current, expected in zip(old.calls, new.calls, witness, strict=True):
        prepared = adapter.prepare(previous)
        assert hashlib.sha256(prepared.wire).hexdigest() == expected["wire_sha256"]
        assert hashlib.sha256(prepared.identity).hexdigest() == expected["identity_sha256"]
        assert previous.instruction == current.instruction
        assert previous.payload == current.payload
        assert previous.result_schema == current.result_schema
        assert current.request_binding["memory_reliability_policy"] == (
            RECOVERABLE_RELIABILITY_POLICY
        )
        assert current.request_binding["factual_coverage_encoding"] == (
            "claim-factual-coverage-map/1"
        )


async def test_policy6_modern_maximum_followup_repair_stays_bounded_and_fully_grounded():
    data = full_capacity_followup_fixture()
    bad = copy.deepcopy(data[1])
    bad.pop("factual_coverage")
    run = scenario([bad, data[1]], fixture_data=data,
                   reliability_policy=RECOVERABLE_RELIABILITY_POLICY)
    result = await run.check()
    assert result["verifier_repair"]["status"] == "VALIDATED"
    for req in run.calls:
        ModelRequest.model_validate(req.model_dump(by_alias=True))
        assert len(req.instruction) <= 11500
        assert "rejection on A OR B does not establish A implies B" in req.instruction
    assert result["proposal"]["claims"][0]["relations"][0]["relation"] == "supports"


def test_received_empty_project_json_can_get_one_format_repair_but_transport_and_legacy_cannot():
    failure = {'failure_kind': 'SCHEMA', 'retryable': False, 'error_class': 'result_content',
               'json_diagnostic': {'version': 'agent-json-diagnostic/1',
                                   'category': 'empty_content',
                                   'stage': 'result_content', 'finish_reason': 'stop'}}
    assert repairable_failure(failure) is None
    req = request()
    with pytest.raises(ValueError):
        build_repair(req, failure, 'model:decision')
    req = req.model_copy(update={'request_binding': {
        **req.request_binding, 'project_model_recovery': 'project-format-recovery/1'}})
    key, repaired = build_repair(req, failure, 'model:decision')
    assert key == 'model:decision-repair-1'
    assert repaired.result_schema == req.result_schema and repaired.instruction == req.instruction
    assert repaired.payload['requirements'] == req.payload['requirements']
    with pytest.raises(ValueError):
        build_repair(repaired, failure, key)
    for changed in [{'failure_kind': 'TRANSPORT'}, {'error_class': 'identity_validation'},
                    {'json_diagnostic': {**failure['json_diagnostic'], 'category': 'input_type'}},
                    {'json_diagnostic': {**failure['json_diagnostic'], 'finish_reason': 'length'}}]:
        assert repairable_failure({**failure, **changed}, allow_empty=True) is None


async def test_received_empty_json_repair_is_two_accounted_calls_and_replay_never_resends():
    import httpx

    from .test_agent_json_transport import envelope
    from .test_project_reasoning import request as engineering_request

    calls=[]
    def transport(sent):
        calls.append(sent)
        result=envelope('{}',usage={'prompt_tokens':31,'completion_tokens':17})
        if len(calls)==1:
            result['choices'][0]['message']['content']=' ' * 64
        return httpx.Response(200,json=result)
    req=engineering_request()
    req=req.model_copy(update={'request_binding': {
        **req.request_binding,'project_model_recovery':'project-format-recovery/1'}})
    ledger=Ledger()
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as client:
        gw=AgentBudgetGateway(run_id='run',claim_token='lease',
            budget=AgentRunBudget(runtime='agent',projectEngineering=True),ledger=ledger,
            model=OpenAIAgentModel(json_settings(),client),guard=AsyncMock())
        with pytest.raises(ModelCallError):
            await gw.model_call('model:decision','DECISION',req)
        failure=await gw.recorded_schema_failure('model:decision','DECISION',req)
        assert failure['error_class']=='result_content'
        key,repaired=build_repair(req,failure,'model:decision')
        first=await gw.model_call(key,'DECISION',repaired)
        second=await gw.model_call(key,'DECISION',repaired)
        assert first.value==second.value=={}
        assert len(calls)==2 and len(ledger.rows)==2
        assert all(row['usage']['input_tokens']==31 for row in ledger.rows.values())
        assert all(row['usage']['output_tokens']==17 for row in ledger.rows.values())


def test_repair_preserves_previously_admitted_navigation_envelope_with_bounded_notice():
    from deepresearch_workflow.agent_decision_repair import repair_context_fits
    req=request()
    req=req.model_copy(update={'payload':{'project_navigation':'actual code '*700},
        'request_binding': {**req.request_binding,
                            'project_model_recovery':'project-format-recovery/1'}})
    _, repaired=build_repair(req,FAILURE,'model:decision')
    policy={'enabled':True,'budget_bytes':2000}
    assert repair_context_fits(req,repaired,policy)
    assert not repair_context_fits(req.model_copy(update={'request_binding':{}}),repaired,policy)
    oversized=repaired.model_copy(update={'payload':{**repaired.payload,'unbounded_notice':'X'*1025}})
    assert not repair_context_fits(req,oversized,policy)
