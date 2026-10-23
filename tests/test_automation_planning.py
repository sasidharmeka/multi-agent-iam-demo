"""Regression coverage for historical risk reports and shared plan repair."""

import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_catalog_and_query import dependencies
from test_orchestrator import FakeMCPClient, FakeModel, build_orchestrator

from iam_agent.errors import WorkflowError
from iam_agent.models import AnalysisPlan, QuestionDecomposition
from iam_agent.planner import QuestionPlanner
from iam_agent.standard_plans import risk_ranking_plan
from iam_agent.workspace import WorkspaceStore
from iam_agent.workspace_api import AutomationInput, run_automation
from iam_mcp.retrieval import CatalogRetriever, EvidenceCoverageValidator

QUESTION = "Summary of Top Historical IAM Risk Scores"
OWNER = "analyst@example.com"


@pytest.mark.parametrize("question", [
    QUESTION, "Show top 5 historical risk scores", "Which users are riskiest?",
])
def test_historical_risk_plan_passes_real_validation_and_compiles(question):
    _, catalog, _, validator, compiler = dependencies()
    retrieval = CatalogRetriever(catalog).retrieve(question)
    context = dict(retrieval.catalog_context)
    context["evidence_requirements"] = [r.model_dump() for r in retrieval.requirements]
    plan = risk_ranking_plan(question, context, 7)
    assert plan is not None
    users = validator.validate(plan, OWNER)
    EvidenceCoverageValidator(catalog).validate(plan, retrieval)
    step = plan.steps[0]
    assert step.metrics == ["maximum_risk_score"]
    assert step.dimensions == ["user"]
    assert step.time_range_days is None
    assert step.limit == (5 if "top 5" in question else 7)
    sql = compiler.compile(step, users).sql
    assert "MAX(t.`risk_score`)" in sql
    assert "GROUP BY 1" in sql
    assert "ORDER BY `maximum_risk_score` DESC" in sql
    assert "IN UNNEST(@authorized_users)" in sql


@pytest.mark.parametrize("question", [
    "Top historical IAM risk scores for user12",
    "Top historical IAM risk scores in Finance",
    "Top risk scores in the last 7 days",
    "Top average risk scores", "Top historical risk scores and MFA bypasses",
    "Top 0 historical risk scores", "Top historical risk scores above 80",
])
def test_standard_plan_does_not_discard_constraints(question):
    _, catalog, _, _, _ = dependencies()
    context = CatalogRetriever(catalog).retrieve(question).catalog_context
    assert risk_ranking_plan(question, context, 100) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("scheduled", [False, True])
async def test_historical_risk_automation_uses_shared_planner(tmp_path, scheduled):
    model = FakeModel(data_question=True)
    mcp = FakeMCPClient()
    orchestrator = build_orchestrator(tmp_path, model, mcp)
    store = WorkspaceStore()
    spec = AutomationInput(name=QUESTION, prompt=QUESTION).model_dump()
    store.put("automations", OWNER, "risk", {**spec, "next_run": time.time() - 1})
    runtime = SimpleNamespace(workspace=store, chat=SimpleNamespace(orchestrator=orchestrator))
    result = await run_automation(runtime, OWNER, "risk", scheduled=scheduled)
    assert result["status"] == "succeeded"
    assert result["trigger"] == ("schedule" if scheduled else "manual")
    assert len(mcp.plans) == 1
    assert mcp.plans[0].steps[0].metrics == ["maximum_risk_score"]
    # No fragile generated ranking plan is needed for this governed request.
    assert AnalysisPlan not in model.response_models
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
