from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from test_web_api import FakeChatVerifier, FakeGemini, FakeMCP

from iam_agent.api import Container, create_app
from iam_agent.authentication import WebAuthenticationError, verify_scheduler_token
from iam_agent.authorization import AuthorizationService, PrincipalGrant
from iam_agent.config import Settings
from iam_agent.models import UserRole
from iam_agent.reporting import ReportService, ReportStore
from iam_agent.workspace import WorkspaceStore
from iam_agent.workspace_api import AutomationInput, next_occurrence, run_automation

OWNER = "analyst@example.com"
OTHER = "other@example.com"


class Identity:
    def verify(self, header):
        if header not in {"Bearer owner", "Bearer other"}:
            raise WebAuthenticationError("Invalid identity")
        return {"email": OWNER if header == "Bearer owner" else OTHER, "name": "Analyst"}


class Analyst:
    def __init__(self):
        self.calls = []
        self.fail = False
        self.report_service = ReportService(ReportStore())

    async def answer(self, **kwargs):
        self.calls.append(kwargs)
        if self.fail:
            raise RuntimeError("Simulated dependency failure")
        from test_reporting import sample_result
        result = sample_result()
        result.answer.answer = "Risk analysis result"
        result.answer.key_findings = []
        result.answer.sources = []
        result.answer.caveats = []
        result.reports, _ = await self.report_service.create_reports(
            owner=kwargs["actor"].principal, result=result, formats=kwargs["report_formats"],
        )
        return result


class Chat:
    def __init__(self):
        self.orchestrator = Analyst()

    async def handle(self, event, *, include_reports=False):
        return {"text": "Answer for " + event["message"]["text"]}


@pytest.fixture
def runtime():
    chat = Chat()
    return Container(
        settings=Settings(_env_file=None), gemini=FakeGemini(), verifier=FakeChatVerifier(),
        web_verifier=Identity(), mcp_client=FakeMCP(), chat=chat,
        report_store=chat.orchestrator.report_service.store,
        workspace=WorkspaceStore(), authorization=AuthorizationService([
            PrincipalGrant(principal=owner, role=UserRole.ANALYST, scope="/company")
            for owner in (OWNER, OTHER)
        ]),
    )


@pytest.fixture
def client(runtime):
    with TestClient(create_app(runtime), headers={"Authorization": "Bearer owner"}) as value:
        yield value


def test_new_chat_preserves_history_and_owner_isolation(client):
    first = client.post("/web/conversations", json={}).json()["id"]
    client.post("/web/messages", json={"text": "First question", "conversation_id": first})
    second = client.post("/web/conversations", json={}).json()["id"]
    assert first != second
    assert len(client.get("/web/conversations").json()["conversations"]) == 2
    history = client.get(f"/web/conversations/{first}").json()
    assert history["exchanges"][0]["question"] == "First question"
    assert history["exchanges"][0]["answer"]["text"] == "Answer for First question"
    assert client.get(f"/web/conversations/{second}").json()["exchanges"] == []
    other = {"Authorization": "Bearer other"}
    assert client.get(f"/web/conversations/{first}", headers=other).status_code == 404
    assert client.get("/web/conversations", headers=other).json()["conversations"] == []
    assert client.patch(f"/web/conversations/{first}", json={"title": "Private"},
                        headers=other).status_code == 404
    assert client.patch(f"/web/conversations/{first}", json={"title": "Renamed"}).status_code == 200
    assert client.get(f"/web/conversations/{first}").json()["title"] == "Renamed"


def test_workspace_requires_authentication_and_rejects_owner_injection(client):
    assert client.get("/web/conversations", headers={"Authorization": "bad"}).status_code == 401
    response = client.post("/web/automations", json={"name": "Task", "prompt": "Risk",
                                                   "owner": OTHER})
    assert response.status_code == 422
    assert client.post("/internal/automations/tick").status_code == 401


def test_pagination_preserves_all_exchanges_and_no_credentials(runtime, client):
    for n in range(63):
        runtime.workspace.append_exchange(OWNER, "long", f"Question {n}", {
            "text": f"Answer {n}", "email_draft": {"body": "Draft", "access_token": "secret",
                                                    "review_token": "private"},
        })
    last = client.get("/web/conversations/long").json()
    assert len(last["exchanges"]) == 50
    previous = client.get("/web/conversations/long", params={"before": last["next_before"]}).json()
    assert len(previous["exchanges"]) == 13
    assert previous["exchanges"][0]["question"] == "Question 0"
    assert "secret" not in str(last) and "private" not in str(last)


def test_automation_lifecycle_and_analysis_only_execution(runtime, client):
    spec = {"name": "Daily risks", "prompt": "Summarise identity risk", "timezone": "Asia/Kolkata"}
    response = client.post("/web/automations", json=spec)
    assert response.status_code == 201
    item = response.json()
    assert item["next_run"] > time.time()
    path = "/web/automations/" + item["id"]
    assert client.post(path + "/run", headers={"Authorization": "Bearer other"}).status_code == 404
    run = client.post(path + "/run").json()
    assert run["status"] == "succeeded"
    assert runtime.chat.orchestrator.calls[0]["allow_actions"] is False
    assert runtime.chat.orchestrator.calls[0]["actor"].principal == OWNER
    assert client.get(path + "/runs").json()["runs"][0]["text"] == "Risk analysis result"
    assert client.get("/web/conversations/" + run["conversation_id"]).status_code == 200
    paused = client.put(path, json={**spec, "enabled": False}).json()
    assert paused["next_run"] is None
    assert runtime.workspace.due(time.time() + 999999) == []
    assert client.post(path + "/run").json()["status"] == "succeeded"
    assert client.put(path, json={**spec, "enabled": True}).json()["next_run"] > time.time()
    assert client.delete(path).status_code == 200
    assert client.get("/web/automations").json()["automations"] == []
    assert client.post(path + "/run").status_code == 404


def test_invalid_schedule_and_failed_run_are_visible(runtime, client):
    spec = {"name": "Risk", "prompt": "Analyse risk"}
    for extra in ({"timezone": "not/a/timezone"}, {"time": "25:10"}, {"weekday": 7},
                  {"frequency": "every second"}, {"name": "   "}):
        assert client.post("/web/automations", json={**spec, **extra}).status_code == 422
    item = client.post("/web/automations", json=spec).json()
    runtime.chat.orchestrator.fail = True
    run = client.post(f"/web/automations/{item['id']}/run").json()
    assert run["status"] == "failed"
    assert "Simulated" not in run["text"]
    saved = runtime.workspace.get("automations", OWNER, item["id"])
    assert saved["lease_until"] == 0
    assert saved["last_status"] == "failed"


@pytest.mark.parametrize(("frequency", "expected"), [
    ("hourly", "2026-10-09T14:00:00+00:00"),
    ("daily", "2026-10-10T03:30:00+00:00"),
    ("weekly", "2026-10-12T03:30:00+00:00"),
])
def test_schedule_calculation(frequency, expected):
    spec = AutomationInput(name="Test", prompt="Risk", frequency=frequency).model_dump()
    now = datetime(2026, 10, 9, 13, tzinfo=UTC).timestamp()
    assert datetime.fromtimestamp(next_occurrence(spec, now), UTC).isoformat() == expected


def test_dst_gap_is_skipped():
    spec = AutomationInput(name="Test", prompt="Risk", time="02:30",
                           timezone="America/New_York").model_dump()
    now = datetime(2026, 3, 8, 6, tzinfo=UTC).timestamp()
    assert datetime.fromtimestamp(next_occurrence(spec, now), UTC).isoformat() == \
        "2026-03-09T06:30:00+00:00"


@pytest.mark.parametrize("zone", ["Asia/Kolkata", "Asia/Calcutta", " Asia/Kolkata "])
def test_browser_timezone_without_system_timezone_database(zone):
    import zoneinfo

    original_path = zoneinfo.TZPATH
    try:
        # A slim deployment image must work using the packaged tzdata alone.
        zoneinfo.reset_tzpath(())
        zoneinfo.ZoneInfo.clear_cache()
        spec = AutomationInput(name="Review", prompt="Risk", timezone=zone).model_dump()
        assert spec["timezone"] == "Asia/Kolkata"
        now = datetime(2026, 10, 9, 13, tzinfo=UTC).timestamp()
        expected = datetime(2026, 10, 10, 3, 30, tzinfo=UTC).timestamp()
        assert next_occurrence(spec, now) == expected
    finally:
        zoneinfo.reset_tzpath(original_path)
        zoneinfo.ZoneInfo.clear_cache()


async def test_concurrent_run_claim_and_scheduled_advance(runtime):
    spec = AutomationInput(name="Risk", prompt="Risk").model_dump()
    runtime.workspace.put("automations", OWNER, "task", {**spec, "next_run": time.time() - 1})
    gate = asyncio.Event()
    original = runtime.chat.orchestrator.answer

    async def blocking(**kwargs):
        await gate.wait()
        return await original(**kwargs)

    runtime.chat.orchestrator.answer = blocking
    task = asyncio.create_task(run_automation(runtime, OWNER, "task", scheduled=True))
    for _ in range(100):
        if runtime.workspace.get("automations", OWNER, "task").get("lease_until"):
            break
        await asyncio.sleep(.01)
    with pytest.raises(Exception, match="409"):
        await run_automation(runtime, OWNER, "task", scheduled=True)
    with pytest.raises(ValueError, match="running"):
        runtime.workspace.update_automation(OWNER, "task", {"enabled": False})
    assert runtime.workspace.due(time.time()) == []
    gate.set()
    assert (await task)["status"] == "succeeded"
    assert len(runtime.chat.orchestrator.calls) == 1


def test_scheduler_checks_audience_and_service_account(monkeypatch):
    from google.oauth2 import id_token

    settings = Settings(automation_scheduler_audience="https://service/internal/automations/tick",
                        automation_scheduler_service_account="scheduler@example.iam.gserviceaccount.com",
                        _env_file=None)
    seen = []

    def verify(token, request, audience):
        seen.append(audience)
        return {"email": settings.automation_scheduler_service_account, "email_verified": True}

    monkeypatch.setattr(id_token, "verify_oauth2_token", verify)
    verify_scheduler_token(settings, "Bearer test")
    assert seen == [settings.automation_scheduler_audience]
    monkeypatch.setattr(id_token, "verify_oauth2_token", lambda *a: {
        "email": "intruder@example.com", "email_verified": True,
    })
    with pytest.raises(PermissionError):
        verify_scheduler_token(settings, "Bearer test")


def test_email_automation_preserves_template_and_prepares_reviewable_draft(runtime, client):
    from test_conversation_actions import build_actions
    from test_reporting import sample_result

    actions, model = build_actions()
    runtime.email_service = actions.emails
    runtime.chat.orchestrator.actions = actions

    async def fresh_answer(**kwargs):
        runtime.chat.orchestrator.calls.append(kwargs)
        result = sample_result()
        result.reports, _ = await actions.reports.create_reports(
            owner=OWNER, result=result, formats=kwargs["report_formats"],
        )
        return result

    runtime.chat.orchestrator.answer = fresh_answer
    template = {"recipient": "reviewer@example.com", "subject": "Daily risk review",
                "body": "Please summarise the latest evidence for leadership.", "formats": ["xlsx"]}
    spec = {"name": "Review", "prompt": "Which users are riskiest?", "email_template": template}
    response = client.post("/web/automations", json=spec)
    assert response.status_code == 201
    item = response.json()
    path = "/web/automations/" + item["id"]
    assert client.put(path, json={**spec, "enabled": False}).json()["email_template"] == template
    run = client.post(path + "/run").json()
    assert run["status"] == "succeeded"
    assert runtime.chat.orchestrator.calls[0]["allow_actions"] is False
    history_path = "/web/conversations/" + run["conversation_id"]
    exchange = client.get(history_path).json()["exchanges"][0]
    saved = exchange["answer"]["saved_draft"]
    assert saved["recipient"] == template["recipient"]
    assert saved["subject"] == template["subject"]
    assert saved["source_question"] == spec["prompt"]
    assert len(saved["attachment_ids"]) == 1
    assert template["body"] in model.prompts[-1]["instruction"]
    assert "review_token" not in saved
    prepare_path = history_path + "/drafts/" + exchange["id"] + "/prepare"
    assert client.post(prepare_path, headers={"Authorization": "Bearer other"}).status_code == 404
    draft = client.post(prepare_path).json()
    assert draft["state"] == "draft"
    assert draft["review_token"] == ""
    assert draft["attachment_ids"] == saved["attachment_ids"]
    # An unavailable file must never silently disappear from a scheduled email.
    actions.reports.store._reports.clear()
    expired = client.post(prepare_path)
    assert expired.status_code == 400
    assert "expired" in expired.json()["detail"]


def test_email_automation_rejects_unsafe_template_and_send_settings(client):
    spec = {"name": "Review", "prompt": "Risk", "email_template": {
        "recipient": "reviewer@example.com", "subject": "Review", "body": "Please review",
        "formats": ["pdf"],
    }}
    for changes in ({"recipient": "bad-address"}, {"subject": "Hi\nBcc: other@example.com"},
                    {"formats": ["exe"]}, {"access_token": "secret"}, {"auto_send": True}):
        response = client.post("/web/automations", json={
            **spec, "email_template": {**spec["email_template"], **changes},
        })
        assert response.status_code == 422
