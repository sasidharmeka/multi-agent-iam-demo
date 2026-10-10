"""Approval review, isolation, and send-state regression coverage."""

from __future__ import annotations

from test_workspace import OTHER, OWNER

from iam_agent.email_service import EmailService

pytest_plugins = ("test_workspace",)


class Sender:
    def __init__(self):
        self.calls = 0

    async def send(self, **kwargs):
        self.calls += 1
        return "gmail-approved-1"


def pending_approval(runtime, name="queue-test"):
    runtime.workspace.put(
        "approvals", OWNER, name,
        {
            "automation_id": "auto-1",
            "run_id": "run-1",
            "conversation_id": "auto_run1",
            "state": "pending",
            "created_at": 1,
            "updated_at": 1,
            "recipient": "manager@example.com",
            "subject": "Risk review",
            "body": "Please review.",
            "source_question": "Which users are riskiest?",
            "available_attachments": [],
            "attachment_ids": [],
            "review_required": True,
        },
    )
    return name


def test_approval_queue_owner_isolation_and_reject(runtime, client):
    first = pending_approval(runtime)
    url = "/web/approvals/" + first
    queue = client.get("/web/approvals").json()
    assert queue["pending_count"] == 1
    assert queue["approvals"][0]["subject"] == "Risk review"
    assert client.get(
        "/web/approvals", headers={"Authorization": "Bearer other"},
    ).json()["pending_count"] == 0
    assert client.post(
        url + "/reject", headers={"Authorization": "Bearer other"},
    ).status_code == 404
    assert client.post(url + "/reject").status_code == 200
    assert client.get("/web/approvals").json()["pending_count"] == 0
    assert client.post(url + "/reject").status_code == 409
    assert client.post(url + "/prepare").status_code == 409
    assert runtime.workspace.get("approvals", OWNER, first)["state"] == "rejected"
    assert runtime.workspace.get("approvals", OTHER, first) is None


def test_reviewed_send_resolves_approval_and_prevents_duplicate(runtime, client):
    sender = Sender()
    runtime.email_service = EmailService(runtime.report_store, sender=sender)
    approval_id = pending_approval(runtime)
    url = "/web/approvals/" + approval_id
    draft = client.post(url + "/prepare").json()
    assert draft["approval_id"] == approval_id
    assert draft["state"] == "draft"
    preview = client.post(
        "/web/email/" + draft["draft_id"] + "/preview",
        json={
            "recipient": "manager@example.com",
            "subject": "Risk review",
            "body": "Exact content approved by user",
            "attachment_ids": [],
        },
    ).json()
    path = "/web/email/" + draft["draft_id"] + "/send"
    invalid = {"review_token": "bad", "confirmed": True, "access_token": "token"}
    assert client.post(path, json=invalid).status_code == 409
    assert client.get("/web/approvals").json()["pending_count"] == 1
    valid = {
        "review_token": preview["review_token"],
        "confirmed": True,
        "access_token": "token",
    }
    assert client.post(path, json=valid).status_code == 200
    assert runtime.workspace.get("approvals", OWNER, approval_id)["state"] == "sent"
    assert client.get("/web/approvals").json()["pending_count"] == 0
    assert sender.calls == 1
    assert client.post(path, json=valid).status_code == 409
    assert sender.calls == 1


def test_reject_blocks_previously_prepared_draft(runtime, client):
    sender = Sender()
    runtime.email_service = EmailService(runtime.report_store, sender=sender)
    approval_id = pending_approval(runtime)
    url = "/web/approvals/" + approval_id
    draft = client.post(url + "/prepare").json()
    preview = client.post(
        "/web/email/" + draft["draft_id"] + "/preview",
        json={
            "recipient": "manager@example.com",
            "subject": "Risk review",
            "body": "Reviewed",
            "attachment_ids": [],
        },
    ).json()
    assert client.post(url + "/reject").status_code == 200
    response = client.post(
        "/web/email/" + draft["draft_id"] + "/send",
        json={
            "review_token": preview["review_token"],
            "confirmed": True,
            "access_token": "token",
        },
    )
    assert response.status_code == 409
    assert sender.calls == 0
