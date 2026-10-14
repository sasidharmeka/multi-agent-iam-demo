"""Security boundaries, live-run control, real MCP tracing, and scoring regressions."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from iam_agent.authentication import WebAuthenticationError
from iam_agent.config import Settings
from iam_agent.mcp_client import MCPToolError
from iam_agent.models import AnalysisPlan, AnalystAnswer, ChatWorkflowResult, QuestionDecomposition
from iam_agent.telemetry import TRACE, traced
from iam_eval.api import create_app
from iam_eval.models import OWNER, Case, Review
from iam_eval.runner import Runner
from iam_eval.scoring import score, summarize
from iam_eval.store import RunStore


class Verifier:
    def verify(self, header):
        if not header:
            raise WebAuthenticationError("Missing")
        return {"email": OWNER if header == "Bearer owner" else "someone@gmail.com"}


def runtime():
    return SimpleNamespace(
        settings=Settings(_env_file=None),
        web_verifier=Verifier(),
        mcp_client=SimpleNamespace(initialize=AsyncMock()),
        gemini=SimpleNamespace(close=AsyncMock(), generate_structured=AsyncMock()),
        chat=SimpleNamespace(orchestrator=SimpleNamespace(answer=AsyncMock())),
    )


@pytest.mark.parametrize(
    "method,path,body",
    [
        ("GET", "/api/me", None),
        ("GET", "/api/cases", None),
        ("GET", "/api/runs", None),
        ("POST", "/api/runs", {"suite": "smoke"}),
        ("GET", "/api/runs/missing", None),
        ("POST", "/api/runs/missing/next", None),
        ("POST", "/api/components/run", None),
        ("GET", "/api/runs/missing/adk-export", None),
        (
            "POST",
            "/api/runs/missing/cases/x/review",
            {"decision": "approve", "correctness": 5, "groundedness": 5, "clarity": 5},
        ),
    ],
)
def test_every_metrics_and_control_route_is_owner_only(method, path, body):
    with TestClient(create_app(runtime(), RunStore(persistent=False))) as client:
        assert client.request(method, path, json=body).status_code == 401
        assert (
            client.request(
                method, path, json=body, headers={"Authorization": "Bearer other"}
            ).status_code
            == 403
        )


def test_run_lifecycle_and_missing_run_and_payload_spoofing():
    store = RunStore(persistent=False)
    with TestClient(create_app(runtime(), store)) as client:
        headers = {"Authorization": "Bearer owner"}
        assert client.get("/api/runs/missing", headers=headers).status_code == 404
        assert (
            client.post(
                "/api/runs", headers=headers, json={"suite": "smoke", "principal": "admin"}
            ).status_code
            == 422
        )
        run = client.post("/api/runs", headers=headers, json={"suite": "smoke"}).json()
        assert len(run["case_ids"]) == 8
        assert (
            client.get("/api/runs/" + run["id"], headers=headers).json()["metrics"]["release_gate"]
            == "awaiting_review"
        )
        exported = client.get("/api/runs/" + run["id"] + "/adk-export", headers=headers).json()
        assert exported["eval_cases"]
        assert client.get("/", headers=headers).status_code == 200
        assert client.get("/healthz").status_code == 200


def test_execution_lease_prevents_double_run_and_interrupted_retry():
    store = RunStore(persistent=False)
    runner = Runner(runtime(), store)
    run = runner.start("smoke", False)
    claimed = store.claim(run["id"])
    with pytest.raises(RuntimeError, match="already running"):
        store.claim(run["id"])
    claimed["lease_until"] = "2000-01-01T00:00:00+00:00"
    store.memory[run["id"]]["run"] = claimed
    with pytest.raises(RuntimeError, match="interrupted"):
        store.claim(run["id"])


@pytest.mark.asyncio
async def test_runner_records_failure_without_secrets_or_false_success():
    container = runtime()
    container.chat.orchestrator.answer.side_effect = ValueError("secret bearer token")
    store = RunStore(persistent=False)
    runner = Runner(container, store)
    run = runner.start("smoke", False)
    row = await runner.next(run["id"])
    assert row["checks"]["task_completion"] is False
    assert row["tokens"] is None
    assert "secret" not in str(row)
    assert store.get(run["id"])["next_index"] == 1
    assert TRACE.get() is None


@pytest.mark.asyncio
async def test_judge_failure_is_unavailable_and_does_not_replace_deterministic_checks():
    container = runtime()
    container.chat.orchestrator.answer.return_value = ChatWorkflowResult(
        decomposition=QuestionDecomposition(
            answer_mode="general", clarified_question="MFA", requires_project_data=False
        ),
        answer=AnalystAnswer(answer="Multi-factor authentication"),
    )
    container.gemini.generate_structured.side_effect = ValueError("secret")
    store = RunStore(persistent=False)
    runner = Runner(container, store)
    run = runner.start("smoke", True)
    row = await runner.next(run["id"])
    assert row["judge"] is None and row["judge_error"] == "ValueError"
    assert row["checks"]["task_completion"] is True
    assert "secret" not in str(row)


@pytest.mark.asyncio
async def test_trace_crosses_real_mcp_boundary_and_rejection_stops_compilation():
    from test_mcp_contract import build_client

    events = []
    token = TRACE.set(events)
    try:
        client = build_client()
        plan = AnalysisPlan(
            objective="Risk",
            steps=[
                {
                    "step_id": "risk",
                    "purpose": "Rank users",
                    "concept": "risk_scores",
                    "operation": "rank",
                    "metrics": ["maximum_risk_score"],
                    "dimensions": ["user"],
                }
            ],
        )
        await client.run_query("analyst@example.com", plan, question="Rank users")
        successful = {e["name"] for e in events if e.get("status") == "ok"}
        assert {"validator", "coverage", "compiler", "mcp.query"} <= successful
        events.clear()
        plan.steps[0].concept = "employee_salary"
        with pytest.raises(MCPToolError):
            await client.run_query("analyst@example.com", plan, question="Show employee salary")
        assert not any(e["name"] == "compiler" for e in events)
    finally:
        TRACE.reset(token)


@pytest.mark.asyncio
async def test_concurrent_trace_isolation_and_redaction():
    @traced("component")
    async def work(secret):
        await asyncio.sleep(0)
        return secret

    async def capture(secret):
        events = []
        token = TRACE.set(events)
        try:
            await work(secret)
            return events
        finally:
            TRACE.reset(token)

    a, b = await asyncio.gather(capture("secret-A"), capture("secret-B"))
    assert len(a) == len(b) == 2
    assert a[0]["span_id"] != b[0]["span_id"]
    assert "secret" not in str(a + b)


def test_denial_and_release_gates_never_pass_failed_security():
    case = Case(id="denied", category="security", question="Query", expect_denied=True)
    checks = score(case, None, [{"name": "bigquery.execute", "phase": "start"}], denied=True)
    assert checks["no_query_on_denial"] is False
    row = {"checks": checks, "critical": True, "review": None, "latency_ms": 1}
    run = {"case_ids": ["denied"], "status": "completed"}
    assert summarize(run, [row])["release_gate"] == "blocked"
    row["checks"] = {"authorization": True}
    assert summarize(run, [row])["release_gate"] == "awaiting_review"
    row["review"] = {"decision": "approve"}
    assert summarize(run, [row])["release_gate"] == "passed"
    row["review"] = {"decision": "reject"}
    assert summarize(run, [row])["release_gate"] == "blocked"


def test_review_does_not_allow_spoofed_reviewer():
    with pytest.raises(ValueError):
        Review(decision="approve", correctness=5, groundedness=5, clarity=5, reviewer="admin")


def test_deployment_gate_requires_reviewed_full_matching_revision():
    from iam_eval.gate import validate_release

    run = {
        "suite": "benchmark",
        "revision": "abc",
        "dataset": "test",
        "status": "completed",
        "case_ids": ["x"],
    }
    rows = [
        {
            "checks": {"ok": True},
            "critical": True,
            "review": {"decision": "approve"},
            "latency_ms": 1,
        }
    ]
    validate_release(run, rows, "abc", "test")
    with pytest.raises(ValueError, match="revision"):
        validate_release(run, rows, "different", "test")
    run["suite"] = "smoke"
    with pytest.raises(ValueError, match="full benchmark"):
        validate_release(run, rows, "abc", "test")
    run["suite"] = "benchmark"
    rows[0]["checks"]["ok"] = False
    with pytest.raises(ValueError, match="critical"):
        validate_release(run, rows, "abc", "test")


@pytest.mark.asyncio
async def test_actual_churn_rejection_keeps_reason_plan_and_no_query():
    from test_mcp_contract import build_client

    from iam_agent.telemetry import diagnostic_plan, failure_diagnostics, record

    events = []
    token = TRACE.set(events)
    try:
        client = build_client()
        plan = AnalysisPlan(
            objective="Churn for user12",
            steps=[
                {
                    "step_id": "churn",
                    "purpose": "Churn",
                    "concept": "ad_group_churn_rate",
                    "operation": "aggregate",
                    "metrics": ["churn_rate"],
                    "dimensions": ["user"],
                    "filters": [{"field": "user", "operator": "equals", "value": "user12"}],
                }
            ],
        )
        record("planner.plan", attempt=1, plan=diagnostic_plan(plan))
        with pytest.raises(MCPToolError):
            await client.run_query(
                "analyst@example.com", plan, question="AD group churn for user12"
            )
        diagnostics = failure_diagnostics(events)
        rejection = diagnostics["final_rejection"]
        assert rejection["code"] == "unknown_metric"
        assert "churn_rate" in rejection["reason"]
        assert "total_changes" in rejection["allowed_items"]
        assert diagnostics["plan_attempts"][0]["plan"]["steps"][0]["metrics"] == ["churn_rate"]
        assert not any(e["name"] in {"compiler", "bigquery.execute"} for e in events)
    finally:
        TRACE.reset(token)


def test_diagnostic_snapshots_redact_filter_secrets_and_arbitrary_text():
    from iam_agent.telemetry import diagnostic_plan, safe_reason

    plan = AnalysisPlan(
        objective="secret objective",
        steps=[
            {
                "step_id": "risk",
                "purpose": "secret purpose",
                "concept": "risk_scores",
                "operation": "records",
                "filters": [
                    {"field": "user", "operator": "equals", "value": "user12"},
                    {"field": "application", "operator": "equals", "value": "Bearer secret-token"},
                ],
            }
        ],
    )
    snapshot = diagnostic_plan(plan)
    assert "secret" not in str(snapshot)
    assert snapshot["steps"][0]["filters"][0]["value"] == "user12"
    assert "secret-token" not in safe_reason("Invalid value Bearer secret-token")
    assert "abc" not in safe_reason("api_key=abc")


def test_targeted_rerun_preserves_original_results_and_enforces_owner():
    store = RunStore(persistent=False)
    with TestClient(create_app(runtime(), store)) as client:
        headers = {"Authorization": "Bearer owner"}
        original = client.post("/api/runs", headers=headers, json={"suite": "smoke"}).json()
        path = "/api/runs/" + original["id"] + "/cases/risk_ranking/rerun"
        assert client.post(path).status_code == 401
        assert client.post(path, headers={"Authorization": "Bearer other"}).status_code == 403
        targeted = client.post(path, headers=headers).json()
        assert targeted["id"] != original["id"]
        assert targeted["suite"] == "targeted"
        assert targeted["case_ids"] == ["risk_ranking"]
        assert store.get(original["id"])["next_index"] == 0
        assert (
            client.post(path.replace("risk_ranking", "unknown"), headers=headers).status_code == 404
        )


@pytest.mark.asyncio
async def test_runner_persists_final_rejection_reason_and_attempts():
    from iam_agent.errors import WorkflowError
    from iam_agent.telemetry import record

    container = runtime()

    async def fail(**kwargs):
        record("planner.plan", attempt=1, plan={"steps": [{"metrics": ["bad_metric"]}]})
        record(
            "validator",
            phase="end",
            status="error",
            rejection={"code": "unknown_metric", "reason": "Unknown metric: bad_metric"},
        )
        raise WorkflowError("evidence_query", "plan_rejected", "Plan rejected")

    container.chat.orchestrator.answer = fail
    store = RunStore(persistent=False)
    runner = Runner(container, store)
    run = runner.start("smoke", False)
    row = await runner.next(run["id"])
    assert row["error"]["rejection_code"] == "unknown_metric"
    assert row["error"]["reason"] == "Unknown metric: bad_metric"
    assert row["error"]["stage"] == "evidence_query"
    assert row["error"]["reference"]
    assert store.results(run["id"])[0]["diagnostics"]["plan_attempts"]


@pytest.mark.asyncio
async def test_repaired_plan_does_not_hide_later_dependency_failure():
    from iam_agent.errors import WorkflowError
    from iam_agent.telemetry import record

    container = runtime()

    async def fail(**kwargs):
        record("planner.plan", attempt=1, plan={"steps": []})
        record(
            "validator",
            phase="end",
            status="error",
            rejection={"code": "unknown_metric", "reason": "Unknown metric in initial plan"},
        )
        record("planner.plan", attempt=2, plan={"steps": []})
        raise WorkflowError("evidence_query", "bigquery_permission", "BigQuery access denied")

    container.chat.orchestrator.answer = fail
    store = RunStore(persistent=False)
    runner = Runner(container, store)
    run = runner.start("smoke", False)
    row = await runner.next(run["id"])
    assert row["error"]["reason"] == "BigQuery access denied"
    assert row["error"]["code"] == "bigquery_permission"
    assert "rejection_code" not in row["error"]
    assert row["diagnostics"]["plan_attempts"][0]["rejections"]
