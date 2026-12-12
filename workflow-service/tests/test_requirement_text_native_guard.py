"""Native policy tie before first immutable manifest INSERT; no provider or real DB."""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from deepresearch_workflow.agent_budget import SqlAgentLedger
from deepresearch_workflow.agent_requirement_text import (
    INSTRUCTION_POLICY,
    MEMORY_POLICY,
    TEXT_POLICY,
)
from deepresearch_workflow.graph import WorkflowExecutionError
from tests.test_agent_requirements import QUESTION, drafts, fixture


class Cursor:
    def __init__(self, row=None, rows=None):
        self.row, self.rows = row, rows or []
        self.rowcount = 1

    async def fetchone(self):
        return self.row

    async def fetchall(self):
        return self.rows


@pytest.mark.parametrize(
    "native_policy,marker,receipt_policy,instruction,allowed",
    [
        (MEMORY_POLICY, TEXT_POLICY, MEMORY_POLICY, INSTRUCTION_POLICY, True),
        ("memory-reliability/8", TEXT_POLICY, MEMORY_POLICY, INSTRUCTION_POLICY, False),
        (None, TEXT_POLICY, MEMORY_POLICY, INSTRUCTION_POLICY, False),
        (
            MEMORY_POLICY,
            "unknown-text-policy",
            MEMORY_POLICY,
            INSTRUCTION_POLICY,
            False,
        ),
        (MEMORY_POLICY, TEXT_POLICY, "memory-reliability/8", INSTRUCTION_POLICY, False),
        (
            MEMORY_POLICY,
            TEXT_POLICY,
            MEMORY_POLICY,
            "agent-obligation-instruction/3",
            False,
        ),
        (MEMORY_POLICY, None, "memory-reliability/8", INSTRUCTION_POLICY, True),
        (
            "memory-reliability/8",
            None,
            "memory-reliability/8",
            INSTRUCTION_POLICY,
            True,
        ),
    ],
)
async def test_initial_freeze_marker_requires_native_policy_and_never_reinterprets_unmarked_legacy(
    monkeypatch,
    native_policy,
    marker,
    receipt_policy,
    instruction,
    allowed,
):
    manifest, state, bindings = fixture()
    queries = []
    inserts = []
    binding = {
        "memory_reliability_policy": receipt_policy,
        "instruction_policy": instruction,
    }
    if marker is not None:
        binding["requirement_text_policy"] = marker
    receipt = {"request_binding": binding, "value": {}}
    monkeypatch.setattr(
        "deepresearch_workflow.agent_question_segments.declaration_drafts",
        lambda question, stored: drafts(),
    )

    class Connection:
        @asynccontextmanager
        async def transaction(self):
            yield self

        async def execute(self, sql, args):
            queries.append(sql)
            if sql.startswith("SELECT question,context_snapshot"):
                return Cursor(
                    {
                        "question": QUESTION,
                        "context_snapshot": {
                            "memory_reliability_policy": native_policy
                        },
                    }
                )
            if sql.startswith("SELECT question FROM"):
                return Cursor({"question": QUESTION})
            if sql.startswith("SELECT manifest"):
                return Cursor()
            if sql.startswith("SELECT attempt,safe_result"):
                return Cursor({"attempt": 1, "safe_result": receipt})
            if sql.startswith("SELECT requirement_id,criterion_id"):
                return Cursor(rows=bindings)
            if sql.startswith("INSERT INTO agent_research_requirements"):
                inserts.append(args)
            return Cursor()

    connection = Connection()

    @asynccontextmanager
    async def pool_connection():
        yield connection

    repository = SimpleNamespace(
        pool=SimpleNamespace(connection=pool_connection),
        _lock_active_budget_run=AsyncMock(),
    )
    ledger = SqlAgentLedger(repository)
    if allowed:
        await ledger.save_requirements(
            "run-coverage",
            "current-claim",
            manifest,
            bindings,
            state["tasks"],
            "model:initial",
        )
        assert len(inserts) == 1
    else:
        with pytest.raises(WorkflowExecutionError) as caught:
            await ledger.save_requirements(
                "run-coverage",
                "current-claim",
                manifest,
                bindings,
                state["tasks"],
                "model:initial",
            )
        assert caught.value.error_code == "REQUIREMENT_TEXT_POLICY_INVALID"
        assert not inserts
    assert any(sql.startswith("SELECT question,context_snapshot") for sql in queries)
    repository._lock_active_budget_run.assert_awaited_once_with(
        connection, "run-coverage", "current-claim"
    )
