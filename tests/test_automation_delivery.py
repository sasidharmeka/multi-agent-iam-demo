"""Opt-in delivery, real report exports and SMTP boundary tests; no real email is sent."""

from __future__ import annotations

import asyncio
import io
import smtplib
import time
from unittest.mock import Mock

import pytest
from docx import Document
from openpyxl import load_workbook
from test_workspace import OWNER

from iam_agent.automation_mail import AutomationMailer, AutomationMailError
from iam_agent.config import Settings
from iam_agent.workspace_api import run_automation

pytest_plugins = ("test_workspace",)


def configure(runtime, monkeypatch):
    settings = Settings(
        _env_file=None, automation_smtp_host="smtp.example.com",
        automation_smtp_username="reports", automation_smtp_password="test-only",
        automation_email_from="reports@example.com",
    )
    runtime.automation_mailer = AutomationMailer(settings, runtime.report_store)
    send = Mock(return_value={"status": "sent", "accepted": ["one@example.com"],
                              "failed": [], "message_id": "receipt"})
    monkeypatch.setattr(runtime.automation_mailer, "_send", send)
    return send


def create(client, **extra):
    response = client.post("/web/automations", json={
        "name": "Risk report", "prompt": "Summarise risk", **extra,
    })
    assert response.status_code == 201, response.text
    return "/web/automations/" + response.json()["id"]


def test_automatic_format_and_all_selected_files_download_without_email(runtime, client):
    path = create(client)
    result = client.post(path + "/run").json()
    assert result["delivery_status"] == "not_requested"
    assert [r["format"] for r in result["reports"]] == ["xlsx"]
    report = result["reports"][0]
    assert load_workbook(io.BytesIO(client.get(report["download_url"]).content)).sheetnames
    assert client.get(report["download_url"],
                      headers={"Authorization": "Bearer other"}).status_code == 404
    history = client.get("/web/conversations/" + result["conversation_id"]).json()
    assert history["exchanges"][0]["answer"]["reports"] == result["reports"]
    assert client.get(path + "/runs").json()["runs"][0]["reports"] == result["reports"]
    path = create(client, report_formats=["pdf", "xlsx", "docx"])
    result = client.post(path + "/run").json()
    files = {r["format"]: client.get(r["download_url"]).content for r in result["reports"]}
    assert files["pdf"].startswith(b"%PDF")
    assert load_workbook(io.BytesIO(files["xlsx"])).sheetnames
    assert Document(io.BytesIO(files["docx"])).paragraphs
    assert client.get("/web/approvals").json()["pending_count"] == 0


def test_opt_in_sends_exact_reports_to_validated_recipients(runtime, client, monkeypatch):
    send = configure(runtime, monkeypatch)
    path = create(client, send_email=True, recipients=["one@example.com", "two@example.com"],
                  report_formats=["pdf", "xlsx", "docx"])
    assert not send.called  # Saving authorizes future runs; does not send now.
    run = client.post(path + "/run").json()
    assert run["status"] == "succeeded"
    assert run["delivery_status"] == "sent"
    message, sender, recipients = send.call_args.args
    assert recipients == ["one@example.com", "two@example.com"]
    assert sender == "reports@example.com"
    assert message["Reply-To"] == OWNER
    assert "two@example.com" not in str(message["To"])
    assert {a.get_filename() for a in message.iter_attachments()} == {
        r["filename"] for r in run["reports"]
    }
    assert send.call_count == 1
    assert client.get("/web/approvals").json()["pending_count"] == 0
    saved = runtime.workspace.get("automations", OWNER, path.split("/")[-1])
    assert saved["email_authorized_by"] == OWNER
    assert saved["email_authorized_at"] > 0
    assert runtime.chat.orchestrator.calls[0]["allow_actions"] is False
    assert "test-only" not in str(client.get("/web/automations").json())
    assert client.post(path + "/run", headers={"Authorization": "Bearer other"}).status_code == 404


def test_unconfigured_sender_and_invalid_recipients_are_rejected(client):
    spec = {"name": "Risk", "prompt": "Risk", "send_email": True}
    for recipients in ([], ["bad"], ["a@example.com\r\nBcc: b@example.com"],
                       [f"user{i}@example.com" for i in range(11)]):
        assert client.post("/web/automations", json={
            **spec, "recipients": recipients,
        }).status_code == 422
    assert client.post("/web/automations", json={
        **spec, "recipients": ["one@example.com"],
    }).status_code == 503
    assert client.get("/web/workspace").json()["automatic_email_available"] is False
    assert client.post("/web/automations", json={
        "name": "Risk", "prompt": "Risk", "report_formats": [],
    }).status_code == 201


@pytest.mark.parametrize("uncertain", [False, True])
def test_delivery_failure_retains_downloadable_reports(runtime, client, monkeypatch, uncertain):
    send = configure(runtime, monkeypatch)
    send.side_effect = AutomationMailError("Safe delivery error", uncertain=uncertain)
    path = create(client, send_email=True, recipients=["one@example.com"])
    run = client.post(path + "/run").json()
    assert run["status"] == "partial_failure"
    assert run["delivery_status"] == ("unknown" if uncertain else "failed")
    assert client.get(run["reports"][0]["download_url"]).status_code == 200
    assert client.get("/web/conversations/" + run["conversation_id"]).status_code == 200
    assert send.call_count == 1


def test_generation_failure_never_sends(runtime, client, monkeypatch):
    send = configure(runtime, monkeypatch)
    path = create(client, send_email=True, recipients=["one@example.com"])
    runtime.chat.orchestrator.fail = True
    assert client.post(path + "/run").json()["status"] == "failed"
    assert not send.called
    runtime.chat.orchestrator.fail = False

    async def broken_exports(**kwargs):
        return [], ["pdf"]

    runtime.chat.orchestrator.report_service.create_reports = broken_exports
    run = client.post(path + "/run").json()
    assert run["status"] == "failed"
    assert "No email was sent" in run["text"]
    assert not send.called


@pytest.mark.asyncio
async def test_repeated_scheduler_dispatch_does_not_send_twice(runtime, client, monkeypatch):
    send = configure(runtime, monkeypatch)
    path = create(client, send_email=True, recipients=["one@example.com"])
    item_id = path.split("/")[-1]
    runtime.workspace.update_automation(OWNER, item_id, {"next_run": time.time() - 1})
    results = await asyncio.gather(
        run_automation(runtime, OWNER, item_id, scheduled=True),
        run_automation(runtime, OWNER, item_id, scheduled=True), return_exceptions=True,
    )
    assert sum(isinstance(r, dict) and r["delivery_status"] == "sent" for r in results) == 1
    assert send.call_count == 1


def test_smtp_tls_auth_and_partial_recipient_outcome(runtime, monkeypatch):
    configure(runtime, monkeypatch)
    mailer = AutomationMailer(runtime.automation_mailer.settings, runtime.report_store)
    smtp = Mock()
    smtp.send_message.return_value = {"two@example.com": (550, b"rejected")}
    factory = Mock(return_value=smtp)
    monkeypatch.setattr(smtplib, "SMTP", factory)
    from email.message import EmailMessage
    message = EmailMessage()
    message["Message-ID"] = "test-message"
    result = mailer._send(message, "reports@example.com", ["one@example.com", "two@example.com"])
    smtp.starttls.assert_called_once()
    smtp.login.assert_called_once_with("reports", "test-only")
    assert result["status"] == "partial"
    assert result["accepted"] == ["one@example.com"]
    assert result["failed"] == ["two@example.com"]
    assert smtp.send_message.call_count == 1
    smtp.close.assert_called_once()
    smtp.send_message.side_effect = smtplib.SMTPServerDisconnected("test disconnect")
    with pytest.raises(AutomationMailError) as failure:
        mailer._send(message, "reports@example.com", ["one@example.com"])
    assert failure.value.uncertain


def test_explicit_prompt_format_overrides_automatic_choice(client):
    path = create(client, prompt="Summarise risk as a Word document")
    result = client.post(path + "/run").json()
    assert result["report_formats"] == ["docx"]
    assert result["reports"][0]["format"] == "docx"
    path = create(client, prompt="Summarise risk as a Word document", report_formats=["pdf"])
    result = client.post(path + "/run").json()
    assert result["report_formats"] == ["pdf"]


def test_narrative_auto_format_uses_content():
    from test_reporting import sample_result

    from iam_agent.workspace_api import suitable_report_formats
    result = sample_result()
    result.evidence = None
    assert suitable_report_formats(result) == ["pdf"]
    result.answer.answer = "Long narrative. " * 500
    assert suitable_report_formats(result) == ["docx"]
