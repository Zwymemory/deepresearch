"""Registered-tool and section reads; no provider calls or production execution."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from deepresearch_workflow.agent_decision_instruction import POLICY_VERSION
from deepresearch_workflow.agent_obligations import CONTINUATION_VERSION, PLANNER_VERSION
from deepresearch_workflow.agent_protocol import ModelRequest
from deepresearch_workflow.domain import ToolName
from deepresearch_workflow.evidence_client import HttpEvidenceBackend
from deepresearch_workflow.mcp import arguments_for
from deepresearch_workflow.project_summary import DEFAULT_POLICY, ProjectSummaryCoordinator

from .test_agent_first_planning import PlanningLedger, graph, state
from .test_project_summary import Store


def test_registered_profile_uses_a_separate_argument_not_a_shell_expression():
    spec = '{"profile":"cache-key-isolation/1","strategy":"query_only"}'
    assert arguments_for(ToolName.RUN_VERIFICATION, spec) == {"requestJson": spec}
    assert arguments_for(ToolName.CALCULATOR, "2+3") == {"expression": "2+3"}


@pytest.mark.parametrize("workspace", [False, True])
async def test_native_lossless_planning_with_both_tools_stays_inside_instruction_budget(workspace):
    s = state("Compare registered fixture strategies and verify the official API documentation.")
    s.update(planner_contract=PLANNER_VERSION, continuation_contract=CONTINUATION_VERSION,
             instruction_policy=POLICY_VERSION)
    s["requested_scopes"].append("run_verification")
    if workspace:
        s["context_snapshot"]["code_workspace_binding"] = {
            "workspace_id": "example", "operation_contract": "project-operation/1"}
    s["context_snapshot"].update({
        "memory_reliability_policy": "memory-reliability/10",
        "recentConversation": ["Repeated historical context. " * 150] * 3,
        "project_summary_policy": {**DEFAULT_POLICY, "trigger_bytes": 1000,
                                   "budget_bytes": 64000,
                                   "projection_encoding": "shared-context-values/1"},
    })
    runtime = graph(None, PlanningLedger(), legacy_fixture=False)
    s.update(await ProjectSummaryCoordinator(Store()).prepare(
        s, runtime.planning_context(s), SimpleNamespace(guard=AsyncMock(), claim_token="fixture")))
    captured = []

    class Captured(Exception):
        pass

    class Probe:
        async def model_call(self, *args, **kwargs):
            request = args[2]
            ModelRequest.model_validate(request.model_dump(by_alias=True))
            captured.append(request)
            raise Captured()

    runtime.gateway = lambda _: Probe()
    with pytest.raises(Captured):
        await runtime.decide(s)
    assert captured[0].payload["context_encoding"] == "shared-context-values/1"
    assert len(captured[0].instruction) <= 12000
    assert "run_verification" in captured[0].result_schema["properties"]["tool"]["description"]
    assert "source_section" in captured[0].result_schema["properties"]
    tool_contract = captured[0].result_schema["properties"]["tool"]["description"]
    assert ("project-workspace/1" in tool_contract) == workspace
    assert ("cache-key-isolation/1" in tool_contract) != workspace
    if workspace:
        assert captured[0].payload["code_workspace"] == {
            "workspace_id": "example", "operation_contract": "project-operation/1"}
        assert captured[0].instruction.startswith('REAL PROJECT EXECUTION.')
        assert 'project_operation' in captured[0].result_schema['properties']['action']['enum']
        assert captured[0].request_binding['project_operation_contract'] == 'project-operation/1'
    else:
        assert 'REAL PROJECT EXECUTION.' not in captured[0].instruction


@pytest.mark.parametrize("section", [None, "functools.lru_cache"])
async def test_section_selection_is_forwarded_without_changing_legacy_reads(section):
    def handler(request):
        import json
        body = json.loads(request.content)
        assert body.get("section") == section
        assert ("section" in body) == (section is not None)
        return httpx.Response(200, json={"record_type": "Evidence", "evidence_id": "e1"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        backend = HttpEvidenceBackend(client=client, java_base_url="http://java",
                                      service_tokens=SimpleNamespace(
                                          authorization_header=lambda: "Bearer fixture"))
        s = {"run_id": "r", "claim_token": "c", "context_snapshot": {
            "agent_scope": {"project_id": "p"}}, "decision": {"source_section": section}}
        result = await backend.read(s, {"task_id": "t"}, "call", "source")
        assert result["records"][0]["evidence_id"] == "e1"
