"""Offline Gmail consent, account binding, token encryption, and unattended delivery."""
from __future__ import annotations

import base64
import time
from email import policy
from email.parser import BytesParser
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from cryptography.fernet import Fernet
from test_workspace import OTHER, OWNER

from iam_agent.automation_mail import AutomationMailer, AutomationMailError
from iam_agent.config import Settings
from iam_agent.email_service import EmailError
from iam_agent.gmail_connection import GMAIL_SCOPE, GmailConnection

pytest_plugins = ("test_workspace",)


@pytest.fixture
def gmail(runtime):
    settings = Settings(
        _env_file=None, web_google_client_id="test.apps.googleusercontent.com",
        gmail_oauth_client_secret="test-client-secret",
        gmail_token_encryption_key=Fernet.generate_key().decode(),
        gmail_oauth_redirect_uri="https://testserver/web/gmail/callback",
    )
    behavior = {"email": OWNER, "verified": True, "scope": "openid email " + GMAIL_SCOPE,
                "refresh": "private-refresh-token", "invalid_grant": False,
                "send_status": 200, "requests": []}

    def respond(request):
        behavior["requests"].append(request)
        if request.url.path == "/token":
            data = parse_qs(request.content.decode())
            if data["grant_type"] == ["refresh_token"]:
                if behavior["invalid_grant"]:
                    return httpx.Response(400, json={"error": "invalid_grant"})
                assert data["refresh_token"] == ["private-refresh-token"]
                return httpx.Response(200, json={"access_token": "renewed-access"})
            assert len(data["code_verifier"][0]) >= 43
            return httpx.Response(200, json={"access_token": "initial-access",
                                           "refresh_token": behavior["refresh"],
                                           "scope": behavior["scope"]})
        if request.url.path == "/v1/userinfo":
            return httpx.Response(200, json={"email": behavior["email"],
                                           "email_verified": behavior["verified"]})
        if request.url.path == "/revoke":
            return httpx.Response(200)
        if request.url.path.endswith("/messages/send"):
            if behavior.get("timeout"):
                raise httpx.ReadTimeout("simulated", request=request)
            return httpx.Response(behavior["send_status"], json={"id": "gmail-message"})
        raise AssertionError(str(request.url))

    connection = GmailConnection(
        settings, runtime.workspace, transport=httpx.MockTransport(respond),
    )
    runtime.gmail_connection = connection
    runtime.settings = settings
    runtime.automation_mailer = AutomationMailer(connection, runtime.report_store,
                                                transport=httpx.MockTransport(respond))
    return connection, behavior


@pytest.mark.asyncio
async def test_offline_consent_is_owner_bound_encrypted_and_replay_protected(runtime, gmail):
    connection, behavior = gmail
    state, url = await connection.begin(OWNER)
    query = parse_qs(urlsplit(url).query)
    assert query["access_type"] == ["offline"]
    assert query["login_hint"] == [OWNER]
    assert query["code_challenge_method"] == ["S256"]
    assert query["scope"] == ["openid email " + GMAIL_SCOPE]
    assert "private-refresh-token" not in url
    assert await connection.complete(state, "single-use-code") == OWNER
    record = runtime.workspace.get("gmail_connections", OWNER, "gmail")
    assert "private-refresh-token" not in str(record)
    assert "initial-access" not in str(record)
    assert (await connection.status(OWNER))["connected"]
    assert not (await connection.status(OTHER))["connected"]
    assert await connection.access_token(OWNER) == "renewed-access"
    with pytest.raises(EmailError):
        await connection.access_token(OTHER)
    with pytest.raises(EmailError):
        connection.unseal(OTHER, record["encrypted_token"])
    count = len(behavior["requests"])
    with pytest.raises(EmailError, match="expired"):
        await connection.complete(state, "single-use-code")
    assert len(behavior["requests"]) == count
    # A fresh service instance can refresh after an app restart.
    restarted = GmailConnection(connection.settings, runtime.workspace,
                                transport=connection.transport)
    assert await restarted.access_token(OWNER) == "renewed-access"


@pytest.mark.asyncio
@pytest.mark.parametrize("changes", [
    {"email": OTHER}, {"verified": False}, {"scope": "openid email"}, {"refresh": ""},
])
async def test_wrong_account_missing_permission_and_missing_offline_grant_rejected(gmail, changes):
    connection, behavior = gmail
    behavior.update(changes)
    state, _ = await connection.begin(OWNER)
    with pytest.raises(EmailError):
        await connection.complete(state, "code")
    assert not (await connection.status(OWNER))["connected"]


@pytest.mark.asyncio
async def test_expired_state_and_disconnect_during_consent_cannot_connect(runtime, gmail):
    connection, _ = gmail
    state, _ = await connection.begin(OWNER)
    record = runtime.workspace.get("gmail_oauth_states", "oauth", state)
    runtime.workspace.put("gmail_oauth_states", "oauth", state,
                          {**record, "expires_at": time.time() - 1})
    with pytest.raises(EmailError):
        await connection.complete(state, "code")
    state, _ = await connection.begin(OWNER)
    await connection.disconnect(OWNER)
    with pytest.raises(EmailError, match="changed"):
        await connection.complete(state, "code")


@pytest.mark.asyncio
async def test_revoked_permission_and_disconnect_disable_future_sends(runtime, gmail):
    connection, behavior = gmail
    state, _ = await connection.begin(OWNER)
    await connection.complete(state, "code")
    behavior["invalid_grant"] = True
    with pytest.raises(EmailError, match="revoked"):
        await connection.access_token(OWNER)
    assert not (await connection.status(OWNER))["connected"]
    state, _ = await connection.begin(OWNER)
    await connection.complete(state, "new-code")
    await connection.disconnect(OWNER)
    record = runtime.workspace.get("gmail_connections", OWNER, "gmail")
    assert "encrypted_token" not in record
    assert behavior["requests"][-1].url.path == "/revoke"
    with pytest.raises(EmailError):
        await connection.access_token(OWNER)


def connect_via_browser(client):
    response = client.post("/web/gmail/connect")
    assert response.status_code == 200
    assert "HttpOnly" in response.headers["set-cookie"]
    assert "Secure" in response.headers["set-cookie"]
    state = parse_qs(urlsplit(response.json()["authorization_url"]).query)["state"][0]
    return state, {"Cookie": "__Host-gmail-oauth=" + state}


def test_callback_requires_browser_cookie_and_never_exposes_tokens(client, gmail):
    _, behavior = gmail
    state, cookie = connect_via_browser(client)
    response = client.get("/web/gmail/callback", params={"state": state, "code": "code"})
    assert "could not be verified" in response.text
    assert not behavior["requests"]
    response = client.get("/web/gmail/callback", params={"state": state, "code": "code"},
                          headers=cookie)
    assert "Gmail connected" in response.text
    assert "private-refresh-token" not in response.text
    assert response.headers["cache-control"] == "no-store"
    status = client.get("/web/workspace").json()
    assert status["automatic_email_sender"] == OWNER
    assert "encrypted_token" not in str(status)
    assert not client.get("/web/workspace", headers={"Authorization": "Bearer other"})\
        .json()["automatic_email_available"]
    assert client.delete("/web/gmail/connection").json()["connected"] is False
    assert not client.get("/web/workspace").json()["automatic_email_available"]


def test_consent_denied_does_not_connect(client, gmail):
    state, cookie = connect_via_browser(client)
    response = client.get("/web/gmail/callback", params={"state": state, "error": "access_denied"},
                          headers=cookie)
    assert "not granted" in response.text
    assert not client.get("/web/workspace").json()["automatic_email_available"]


def test_automation_sends_from_login_with_refreshed_token_and_real_report(client, gmail):
    _, behavior = gmail
    state, cookie = connect_via_browser(client)
    client.get("/web/gmail/callback", params={"state": state, "code": "code"}, headers=cookie)
    item = client.post("/web/automations", json={
        "name": "Scheduled report", "prompt": "Risk", "send_email": True,
        "recipients": ["one@example.com", "two@example.com"], "report_formats": ["pdf"],
    }).json()
    run = client.post("/web/automations/" + item["id"] + "/run").json()
    assert run["delivery_status"] == "sent"
    request = next(r for r in behavior["requests"] if r.url.path.endswith("/messages/send"))
    import json
    message = BytesParser(policy=policy.default).parsebytes(
        base64.urlsafe_b64decode(json.loads(request.content)["raw"])
    )
    assert request.headers["authorization"] == "Bearer renewed-access"
    assert message["From"] == OWNER
    assert message["Bcc"] == "one@example.com, two@example.com"
    assert len(list(message.iter_attachments())) == 1
    assert client.get(run["reports"][0]["download_url"]).content.startswith(b"%PDF")


@pytest.mark.asyncio
@pytest.mark.parametrize("status,uncertain", [(403, False), (500, True)])
async def test_rejected_or_uncertain_gmail_send_is_not_retried(runtime, gmail, status, uncertain):
    connection, behavior = gmail
    state, _ = await connection.begin(OWNER)
    await connection.complete(state, "code")
    behavior["send_status"] = status
    from email.message import EmailMessage
    with pytest.raises(AutomationMailError) as error:
        await runtime.automation_mailer._send(EmailMessage(), OWNER, ["one@example.com"])
    assert error.value.uncertain == uncertain
    assert sum(r.url.path.endswith("/messages/send") for r in behavior["requests"]) == 1
