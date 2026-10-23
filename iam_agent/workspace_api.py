"""Authenticated conversations and durable, read-only scheduled analyses."""
from __future__ import annotations

import asyncio
import json
import logging
import secrets
import time
from datetime import UTC, datetime, timedelta
from typing import Literal
from urllib.parse import urlsplit
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from iam_agent.authorization import AuthorizationError
from iam_agent.automation_mail import AutomationMailError
from iam_agent.chat import _render
from iam_agent.email_service import EmailError, validate_recipient
from iam_agent.errors import WorkflowError
from iam_agent.models import ChatActor, EmailContent, ReportDescriptor, ReportFormat
from iam_agent.reporting import requested_report_formats

logger = logging.getLogger(__name__)


class ConversationInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(default="New chat", min_length=1, max_length=100)


class AutomationEmail(BaseModel):
    model_config = ConfigDict(extra="forbid")
    recipient: str = Field(default="", max_length=254)
    subject: str = Field(min_length=1, max_length=200, pattern=r"^[^\r\n]+$")
    body: str = Field(min_length=1, max_length=12000)
    formats: list[ReportFormat] = Field(default_factory=list, max_length=5)

    @field_validator("recipient")
    @classmethod
    def valid_recipient(cls, value):
        try:
            return validate_recipient(value) if value.strip() else ""
        except EmailError as exc:
            raise ValueError(str(exc)) from exc


class AutomationInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=100)
    prompt: str = Field(min_length=1, max_length=2000)
    frequency: Literal["hourly", "daily", "weekly"] = "daily"
    time: str = Field(default="09:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    timezone: str = "Asia/Kolkata"
    weekday: int = Field(default=0, ge=0, le=6)
    enabled: bool = True
    email_template: AutomationEmail | None = None
    send_email: bool = False
    recipients: list[str] = Field(default_factory=list, max_length=10)
    report_formats: list[ReportFormat] = Field(
        default_factory=list, max_length=5,
    )

    @field_validator("recipients")
    @classmethod
    def valid_recipients(cls, values):
        try:
            return list(dict.fromkeys(validate_recipient(v).casefold() for v in values))
        except EmailError as exc:
            raise ValueError("Enter valid recipient email addresses.") from exc

    @model_validator(mode="after")
    def delivery_requirements(self):
        if self.send_email and not self.recipients:
            raise ValueError("Automatic email delivery requires at least one recipient.")
        # Preserve formats on older draft-based automations when edited by older clients.
        if "report_formats" not in self.model_fields_set and self.email_template:
            self.report_formats = self.email_template.formats
        self.report_formats = list(dict.fromkeys(self.report_formats))
        return self

    @field_validator("name", "prompt")
    @classmethod
    def nonblank(cls, value):
        value = value.strip()
        if not value:
            raise ValueError("Cannot be empty")
        return value

    @field_validator("timezone")
    @classmethod
    def valid_zone(cls, value):
        value = value.strip()
        if value == "Asia/Calcutta":
            value = "Asia/Kolkata"
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("Use an IANA time zone such as Asia/Kolkata") from exc
        return value


def suitable_report_formats(answer) -> list[ReportFormat]:
    """Choose from the actual result: tables for analysis, documents for narrative."""
    if answer.evidence and any(step.rows for step in answer.evidence.results):
        return [ReportFormat.EXCEL]
    if len(answer.answer.answer) > 6000:
        return [ReportFormat.WORD]
    return [ReportFormat.PDF]


def next_occurrence(spec: dict, now: float) -> float:
    if spec["frequency"] == "hourly":
        return now + 3600
    # Iterate UTC minutes: nonexistent local times are skipped, DST folds work.
    zone = ZoneInfo(spec["timezone"])
    candidate = datetime.fromtimestamp(now, UTC).replace(second=0, microsecond=0)
    for _ in range(60 * 24 * 9):
        candidate += timedelta(minutes=1)
        local = candidate.astimezone(zone)
        if local.strftime("%H:%M") == spec["time"] and (
            spec["frequency"] == "daily" or local.weekday() == spec["weekday"]
        ):
            return candidate.timestamp()
    raise ValueError("No scheduled time in the next nine days")


async def run_automation(runtime, owner, item_id, *, scheduled=False):
    store = runtime.workspace
    item = await asyncio.to_thread(store.get, "automations", owner, item_id)
    if not item or item.get("archived"):
        raise HTTPException(404, "Automation not found")
    now = time.time()
    item = await asyncio.to_thread(
        store.claim, owner, item_id, now, lambda spec: next_occurrence(spec, now),
        scheduled=scheduled,
    )
    if not item:
        raise HTTPException(409, "Automation is already running or is no longer due")
    run_id = uuid4().hex
    conversation_id = "auto_" + run_id
    result = {"id": run_id, "status": "failed", "started_at": now,
              "updated_at": now, "trigger": "schedule" if scheduled else "manual",
              "conversation_id": conversation_id, "name": item["name"]}
    try:
        # Model actions remain disabled. Only the saved, explicit delivery setting can send.
        # The owner's current grants are rechecked by the orchestrator on every run.
        template = item.get("email_template")
        # Explicit form selection wins; otherwise honor a format in the saved question.
        formats = [ReportFormat(f) for f in (
            item.get("report_formats") or (template or {}).get("formats")
            or requested_report_formats(item["prompt"])
        )]
        answer = await asyncio.wait_for(runtime.chat.orchestrator.answer(
            actor=ChatActor(principal=owner), question=item["prompt"],
            conversation_key=f"web-spaces/browser-demo:{conversation_id}:{owner.casefold()}",
            allow_actions=False,
            report_formats=formats,
        ), timeout=195)
        if not formats:
            formats = suitable_report_formats(answer)
            answer.reports, _ = await runtime.chat.orchestrator.report_service.create_reports(
                owner=owner, result=answer, formats=formats,
            )
        result["report_formats"] = [f.value for f in formats]
        payload = {"text": _render(answer, suggestions=False),
                   "reports": [r.model_dump(mode="json") for r in answer.reports]}
        result["reports"] = payload["reports"]
        if not set(formats).issubset({r.format for r in answer.reports}):
            raise EmailError("A report could not be generated. No email was sent; try again.")
        if template:
            content = await asyncio.wait_for(
                runtime.chat.orchestrator.actions.author.email(answer, json.dumps({
                    "task": "Write a fresh draft using the current analysis. Use this template "
                            "for tone and structure. Replace stale findings with current evidence.",
                    "template": template,
                })), timeout=45,
            )
        if template and not item.get("send_email"):
            payload["email_draft"] = {
                "recipient": template["recipient"], "subject": template["subject"],
                "body": content.body, "source_question": item["prompt"],
                "available_attachments": payload["reports"],
                "attachment_ids": [r.report_id for r in answer.reports],
            }
            payload["text"] += "\n\nEmail draft prepared for review. Nothing has been sent."
        if template and not item.get("send_email"):
            approval = {
                "automation_id": item_id,
                "run_id": run_id,
                "conversation_id": conversation_id,
                "state": "pending",
                "created_at": time.time(),
                "updated_at": time.time(),
                "recipient": template["recipient"],
                "subject": template["subject"],
                "body": payload["email_draft"]["body"],
                "source_question": item["prompt"],
                "available_attachments": payload["email_draft"]["available_attachments"],
                "attachment_ids": payload["email_draft"]["attachment_ids"],
                "review_required": True,
            }
            approval_id = uuid4().hex
            await asyncio.to_thread(
                store.put, "approvals", owner, approval_id, approval,
            )
            payload["approval_id"] = approval_id
            result["approval_id"] = approval_id
        await asyncio.to_thread(
            store.create_conversation, owner, conversation_id,
            f"{item['name']} · {datetime.now(UTC):%d %b %H:%M} UTC",
        )
        await asyncio.to_thread(
            store.append_exchange, owner, conversation_id, item["prompt"], payload,
        )
        result.update(status="succeeded", text=payload["text"], delivery_status="not_requested")
        if result.get("approval_id"):
            result["delivery_status"] = "awaiting_approval"
        if item.get("send_email"):
            # Persist intent before the network side effect. A timed-out send is never retried.
            result["delivery_status"] = "sending"
            await asyncio.to_thread(store.put, "runs", owner, run_id,
                                    {**result, "automation_id": item_id})
            try:
                mailer = getattr(runtime, "automation_mailer", None)
                if not mailer or not await mailer.ready(owner):
                    raise AutomationMailError("Connect Gmail for automatic sending in Automations.")
                receipt = await mailer.send(
                    owner=owner, recipients=item["recipients"],
                    subject=template["subject"] if template else item["name"],
                    body=content.body if template else payload["text"],
                    reports=answer.reports, run_id=run_id,
                )
                result["delivery_status"] = receipt["status"]
                result["email_delivery"] = receipt
                if receipt["status"] != "sent":
                    result["status"] = "partial_failure"
                    result["text"] += "\n\nEmail was not accepted for every recipient."
            except Exception as exc:
                result["status"] = "partial_failure"
                result["delivery_status"] = (
                    "unknown" if not isinstance(exc, AutomationMailError) or exc.uncertain
                    else "failed"
                )
                result["delivery_error"] = (
                    str(exc) if isinstance(exc, AutomationMailError)
                    else "Email delivery is unconfirmed. Check before running again."
                )
                result["text"] += "\n\n" + result["delivery_error"]
    except EmailError as exc:
        result["text"] = str(exc)
    except WorkflowError as exc:
        logger.exception("Automation run failed: %s", run_id)
        result.update(
            text=f"{exc} Reference: {exc.reference}",
            error_code=exc.code, error_stage=exc.stage, error_reference=exc.reference,
        )
    except Exception:
        logger.exception("Automation run failed: %s", run_id)
        result["text"] = "Analysis failed. Check access and service availability, then run again."
    finally:
        result["updated_at"] = time.time()
        await asyncio.to_thread(store.finish_run, owner, item_id, item["lease_id"], result)
    return result


def workspace_router(get_runtime, verify_identity):
    router = APIRouter()

    async def access(authorization):
        runtime = get_runtime()
        identity = await asyncio.to_thread(verify_identity, runtime, authorization)
        if not runtime.authorization:
            raise HTTPException(503, "Workspace authorization is not configured")
        try:
            runtime.authorization.require_query(identity["email"])
        except AuthorizationError as exc:
            raise HTTPException(403, "Not authorized for this workspace") from exc
        return runtime, identity["email"].casefold()

    async def existing(store, kind, owner, item_id):
        item = await asyncio.to_thread(store.get, kind, owner, item_id)
        if not item or item.get("archived"):
            raise HTTPException(404, "Not found")
        return item

    def public(item):
        return {k: v for k, v in item.items() if k not in {"owner", "lease_id"}}

    @router.get("/web/workspace")
    async def status(authorization: str | None = Header(default=None)):
        runtime, owner = await access(authorization)
        connection = runtime.gmail_connection
        gmail = await connection.status(owner) if connection else {
            "configured": False, "connected": False, "email": "",
        }
        return {"gmail": gmail, "persistent": runtime.workspace.persistent,
                "scheduler_enabled": bool(
                    runtime.settings.automation_scheduler_audience
                    and runtime.settings.automation_scheduler_service_account
                ),
                "delivery": "in-app",
                "automatic_email_available": gmail["connected"],
                "automatic_email_sender": gmail["email"],
                "durable_reports": bool(runtime.settings.reports_gcs_bucket)}

    @router.post("/web/gmail/connect")
    async def connect_gmail(authorization: str | None = Header(default=None)):
        runtime, owner = await access(authorization)
        if not runtime.gmail_connection:
            raise HTTPException(503, "Gmail connection is not configured on the server.")
        try:
            state, url = await runtime.gmail_connection.begin(owner)
        except EmailError as exc:
            raise HTTPException(exc.status, str(exc)) from exc
        response = JSONResponse({"authorization_url": url}, headers={"Cache-Control": "no-store"})
        response.set_cookie("__Host-gmail-oauth", state, max_age=600, secure=True,
                            httponly=True, samesite="lax", path="/")
        return response

    @router.get("/web/gmail/callback")
    async def gmail_callback(request: Request, state: str = "", code: str = "", error: str = ""):
        runtime = get_runtime()
        cookie = request.cookies.get("__Host-gmail-oauth", "")
        connected = False
        notice = "Gmail connection was not completed. Return to the app and try again."
        try:
            if not state or not cookie or not secrets.compare_digest(state, cookie):
                raise EmailError("Gmail connection could not be verified. Start again in the app.")
            if error or not code or not runtime.gmail_connection:
                raise EmailError("Gmail permission was not granted. You can reconnect in the app.")
            pending = await asyncio.to_thread(runtime.workspace.get, "gmail_oauth_states",
                                              "oauth", state)
            if not pending:
                raise EmailError("Gmail connection expired. Start again from the app.")
            runtime.authorization.require_query(pending["principal"])
            await runtime.gmail_connection.complete(state, code)
            connected = True
            notice = "Gmail connected. You can close this window and return to the app."
        except (EmailError, AuthorizationError) as exc:
            notice = str(exc) if isinstance(exc, EmailError) else "App access is no longer allowed."
        except Exception:
            # Never log codes, refresh tokens, or provider responses.
            notice = "Gmail connection failed. Return to the app and reconnect."
        import html
        uri = urlsplit(runtime.settings.gmail_oauth_redirect_uri)
        origin = json.dumps(f"{uri.scheme}://{uri.netloc}")
        data = json.dumps({"type": "iam-gmail-connected", "connected": connected,
                           "message": notice}).replace("<", "\\u003c")
        nonce = secrets.token_urlsafe(24)
        body = (f"<!doctype html><title>Gmail connection</title><p>{html.escape(notice)}</p>"
                f'<script nonce="{nonce}">if(window.opener){{'
                f"window.opener.postMessage({data}, {origin});window.close();}}</script>")
        response = HTMLResponse(body, headers={
            "Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": f"default-src 'none'; script-src 'nonce-{nonce}'",
        })
        response.delete_cookie("__Host-gmail-oauth", secure=True, httponly=True,
                               samesite="lax", path="/")
        return response

    @router.delete("/web/gmail/connection")
    async def disconnect_gmail(authorization: str | None = Header(default=None)):
        runtime, owner = await access(authorization)
        if not runtime.gmail_connection:
            raise HTTPException(503, "Gmail connection is not configured.")
        return await runtime.gmail_connection.disconnect(owner)

    @router.get("/web/conversations")
    async def conversations(authorization: str | None = Header(default=None)):
        runtime, owner = await access(authorization)
        items = await asyncio.to_thread(runtime.workspace.list, "conversations", owner)
        return {"conversations": [public(i) for i in items]}

    @router.post("/web/conversations", status_code=201)
    async def create(request: ConversationInput, authorization: str | None = Header(default=None)):
        runtime, owner = await access(authorization)
        return public(await asyncio.to_thread(runtime.workspace.create_conversation, owner,
                                              title=request.title))

    @router.get("/web/conversations/{item_id}")
    async def history(item_id: str, before: float | None = Query(default=None, ge=0),
                      authorization: str | None = Header(default=None)):
        runtime, owner = await access(authorization)
        item = await existing(runtime.workspace, "conversations", owner, item_id)
        exchanges = await asyncio.to_thread(runtime.workspace.exchanges, owner, item_id, before)
        return {**public(item), "exchanges": exchanges,
                "next_before": exchanges[0]["created_at"] if len(exchanges) == 50 else None}

    @router.patch("/web/conversations/{item_id}")
    async def rename(item_id: str, request: ConversationInput,
                     authorization: str | None = Header(default=None)):
        runtime, owner = await access(authorization)
        item = await existing(runtime.workspace, "conversations", owner, item_id)
        item.update(title=request.title, updated_at=time.time())
        return public(await asyncio.to_thread(runtime.workspace.put, "conversations", owner,
                                              item_id, item))

    @router.post("/web/conversations/{item_id}/drafts/{exchange_id}/prepare")
    async def prepare_saved_draft(item_id: str, exchange_id: str,
                                  authorization: str | None = Header(default=None)):
        runtime, owner = await access(authorization)
        await existing(runtime.workspace, "conversations", owner, item_id)
        exchanges = await asyncio.to_thread(runtime.workspace.exchanges, owner, item_id)
        saved = next((e["answer"].get("saved_draft") for e in exchanges
                      if e["id"] == exchange_id), None)
        if not saved:
            raise HTTPException(404, "Saved draft not found in recent history")
        if not runtime.email_service:
            raise HTTPException(503, "Email is not configured")
        approval_id = saved.get("approval_id", "")
        if approval_id:
            approval = await existing(runtime.workspace, "approvals", owner, approval_id)
            if approval.get("state") != "pending":
                raise HTTPException(409, "The associated email approval is not pending")
        try:
            return await runtime.email_service.create(
                owner=owner,
                conversation_key=f"web-spaces/browser-demo:{item_id}:{owner}",
                content=EmailContent(subject=saved["subject"], body=saved["body"]),
                recipient=saved["recipient"],
                available=[ReportDescriptor.model_validate(r)
                           for r in saved.get("available_attachments", [])],
                selected_ids=saved.get("attachment_ids", []),
                source_question=saved.get("source_question", ""),
                approval_id=approval_id,
            )
        except EmailError as exc:
            raise HTTPException(exc.status, str(exc)) from exc

    @router.get("/web/approvals")
    async def approvals(authorization: str | None = Header(default=None)):
        runtime, owner = await access(authorization)
        items = await asyncio.to_thread(runtime.workspace.list, "approvals", owner)
        visible = [public(i) for i in items if i.get("state") == "pending"]
        return {"approvals": visible, "pending_count": len(visible)}

    @router.post("/web/approvals/{approval_id}/reject")
    async def reject_approval(
        approval_id: str, authorization: str | None = Header(default=None),
    ):
        runtime, owner = await access(authorization)
        await existing(runtime.workspace, "approvals", owner, approval_id)
        try:
            item = await asyncio.to_thread(
                runtime.workspace.transition_approval,
                owner, approval_id, "pending", "rejected",
            )
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return public(item)

    @router.post("/web/approvals/{approval_id}/prepare")
    async def prepare_approval(
        approval_id: str, authorization: str | None = Header(default=None),
    ):
        runtime, owner = await access(authorization)
        approval = await existing(runtime.workspace, "approvals", owner, approval_id)
        if approval.get("state") != "pending":
            raise HTTPException(409, "This approval is no longer pending")
        if runtime.email_service is None:
            raise HTTPException(503, "Email is not configured")
        try:
            return await runtime.email_service.create(
                owner=owner,
                conversation_key=(
                    f"web-spaces/browser-demo:{approval['conversation_id']}:{owner}"
                ),
                content=EmailContent(
                    subject=approval["subject"], body=approval["body"],
                ),
                recipient=approval["recipient"],
                available=[
                    ReportDescriptor.model_validate(r)
                    for r in approval["available_attachments"]
                ],
                selected_ids=approval["attachment_ids"],
                source_question=approval["source_question"],
                approval_id=approval_id,
            )
        except EmailError as exc:
            raise HTTPException(exc.status, str(exc)) from exc

    @router.get("/web/automations")
    async def automations(authorization: str | None = Header(default=None)):
        runtime, owner = await access(authorization)
        items = await asyncio.to_thread(runtime.workspace.list, "automations", owner)
        return {"automations": [public(i) for i in items]}

    async def check_delivery(runtime, request, owner):
        if request.send_email and request.enabled and not (
            runtime.automation_mailer and await runtime.automation_mailer.ready(owner)
        ):
            raise HTTPException(409, "Connect your signed-in Gmail for automatic sending first. "
                                "You can also save with email off.")

    @router.post("/web/automations", status_code=201)
    async def create_automation(request: AutomationInput,
                                authorization: str | None = Header(default=None)):
        runtime, owner = await access(authorization)
        items = await asyncio.to_thread(runtime.workspace.list, "automations", owner)
        if len(items) >= 20:
            raise HTTPException(409, "Limit reached: 20 automations per account")
        await check_delivery(runtime, request, owner)
        spec = request.model_dump()
        if request.send_email:
            spec["email_authorized_at"] = time.time()
            spec["email_authorized_by"] = owner
        now = time.time()
        spec.update(created_at=now, updated_at=now, lease_until=0, last_status="never run",
                    next_run=next_occurrence(spec, now) if spec["enabled"] else None)
        return public(await asyncio.to_thread(runtime.workspace.put, "automations", owner,
                                              uuid4().hex, spec))

    @router.put("/web/automations/{item_id}")
    async def edit_automation(item_id: str, request: AutomationInput,
                              authorization: str | None = Header(default=None)):
        runtime, owner = await access(authorization)
        await existing(runtime.workspace, "automations", owner, item_id)
        await check_delivery(runtime, request, owner)
        spec = request.model_dump()
        if request.send_email:
            spec["email_authorized_at"] = time.time()
            spec["email_authorized_by"] = owner
        spec["next_run"] = next_occurrence(spec, time.time()) if spec["enabled"] else None
        try:
            item = await asyncio.to_thread(
                runtime.workspace.update_automation, owner, item_id, spec,
            )
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return public(item)

    @router.delete("/web/automations/{item_id}")
    async def archive_automation(item_id: str, authorization: str | None = Header(default=None)):
        runtime, owner = await access(authorization)
        await existing(runtime.workspace, "automations", owner, item_id)
        try:
            await asyncio.to_thread(runtime.workspace.update_automation, owner, item_id,
                                    {"archived": True, "enabled": False, "next_run": None})
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"archived": True}

    @router.post("/web/automations/{item_id}/run")
    async def run_now(item_id: str, authorization: str | None = Header(default=None)):
        runtime, owner = await access(authorization)
        return await run_automation(runtime, owner, item_id)

    @router.get("/web/automations/{item_id}/runs")
    async def runs(item_id: str, authorization: str | None = Header(default=None)):
        runtime, owner = await access(authorization)
        await existing(runtime.workspace, "automations", owner, item_id)
        items = await asyncio.to_thread(runtime.workspace.list, "runs", owner)
        return {"runs": [public(i) for i in items if i["automation_id"] == item_id][:30]}

    @router.post("/internal/automations/tick")
    async def tick(authorization: str | None = Header(default=None)):
        runtime = get_runtime()
        from iam_agent.authentication import verify_scheduler_token
        try:
            await asyncio.to_thread(verify_scheduler_token, runtime.settings, authorization)
        except PermissionError as exc:
            raise HTTPException(401, "Invalid scheduler identity") from exc
        due = await asyncio.to_thread(runtime.workspace.due, time.time())
        # Bounded parallel batch completes within Cloud Run's request deadline.
        results = await asyncio.gather(*[
            run_automation(runtime, i["owner"], i["id"], scheduled=True) for i in due
        ], return_exceptions=True)
        return {"processed": sum(isinstance(r, dict) for r in results)}

    return router
