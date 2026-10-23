"""Regression coverage for historical risk reports and shared plan repair."""

import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_orchestrator import FakeMCPClient, FakeModel, build_orchestrator

from iam_agent.errors import WorkflowError
from iam_agent.models import AnalysisPlan, QuestionDecomposition
from iam_agent.planner import QuestionPlanner
from iam_agent.reporting import ReportService, ReportStore
from iam_agent.workspace import WorkspaceStore
from iam_agent.workspace_api import AutomationInput, run_automation

QUESTION = "Summary of Top Historical IAM Risk Scores"
OWNER = "analyst@example.com"


@pytest.mark.asyncio
@pytest.mark.parametrize("scheduled", [False, True])
async def test_historical_risk_automation_uses_shared_planner(tmp_path, scheduled):
    model = FakeModel(data_question=True)
    mcp = FakeMCPClient()
    orchestrator = build_orchestrator(tmp_path, model, mcp)
    orchestrator.report_service = ReportService(ReportStore())
    store = WorkspaceStore()
    spec = AutomationInput(name=QUESTION, prompt=QUESTION).model_dump()
    store.put("automations", OWNER, "risk", {**spec, "next_run": time.time() - 1})
    runtime = SimpleNamespace(workspace=store, chat=SimpleNamespace(orchestrator=orchestrator))
    result = await run_automation(runtime, OWNER, "risk", scheduled=scheduled)
    assert result["status"] == "succeeded"
    assert result["trigger"] == ("schedule" if scheduled else "manual")
    assert len(mcp.plans) == 1
    assert mcp.plans[0].steps[0].metrics == ["maximum_risk_score"]
    # This request follows the model path, just like other catalog queries.
    assert AnalysisPlan in model.response_models
    assert store.get("automations", OWNER, "risk")["lease_until"] == 0


@pytest.mark.asyncio
async def test_repair_receives_operation_rules_and_rejection():
    model = SimpleNamespace(generate_structured=AsyncMock())
    planner = QuestionPlanner(model)
    await planner.repair_plan(
        question="Top risk scores for user12",
        decomposition=QuestionDecomposition(
            answer_mode="data", clarified_question="Top risk scores for user12",
            requires_project_data=True,
        ),
        history=[], catalog_context={"concepts": []}, rejected_plan=None,
        rejection_reason="Aggregate, rank, and trend queries require at least one metric",
        maximum_steps=6, maximum_rows=100,
    )
    args = model.generate_structured.call_args.kwargs
    assert args["plan_context"] == {
        "catalog": {"concepts": []}, "maximum_steps": 6, "maximum_rows": 100,
    }
    assert "MUST include at least one metric" in args["system_instruction"]
    assert "not rank with empty metrics" in args["system_instruction"]
    assert "require at least one metric" in json.loads(
        args["prompt"].split("\n", 1)[1]
    )["validator_rejection"]


@pytest.mark.asyncio
async def test_failed_automation_preserves_safe_planning_diagnostics():
    store = WorkspaceStore()
    spec = AutomationInput(name=QUESTION, prompt=QUESTION).model_dump()
    store.put("automations", OWNER, "risk", {**spec, "next_run": time.time() - 1})
    error = WorkflowError("query_planning", "plan_unresolved", "Unable to build a valid plan.")
    runtime = SimpleNamespace(workspace=store, chat=SimpleNamespace(
        orchestrator=SimpleNamespace(answer=AsyncMock(side_effect=error)),
    ))
    result = await run_automation(runtime, OWNER, "risk")
    assert result["status"] == "failed"
    assert result["error_stage"] == "query_planning"
    assert result["error_code"] == "plan_unresolved"
    assert result["error_reference"] == error.reference
    assert str(error) in result["text"]
    assert "Check access" not in result["text"]
    assert store.get("automations", OWNER, "risk")["lease_until"] == 0
