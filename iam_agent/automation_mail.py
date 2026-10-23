"""Server-side delivery for explicitly opted-in automation reports; no model send tool."""

from __future__ import annotations

import base64
from email.message import EmailMessage
from email.policy import SMTP

import httpx

from iam_agent.email_service import EmailError, validate_recipient


class AutomationMailError(EmailError):
    def __init__(self, message: str, *, uncertain: bool = False):
        super().__init__(message, 502)
        self.uncertain = uncertain


class AutomationMailer:
    def __init__(self, connection, reports, *, transport=None):
        self.connection = connection
        self.reports = reports
        self.transport = transport

    @property
    def configured(self) -> bool:
        return self.connection.configured

    async def ready(self, owner):
        return (await self.connection.status(owner))["connected"]

    async def send(self, *, owner, recipients, subject, body, reports, run_id):
        if not self.configured:
            raise AutomationMailError("Automatic email delivery is not configured on the server.")
        recipients = list(dict.fromkeys(validate_recipient(r).casefold() for r in recipients))
        if not 1 <= len(recipients) <= 10:
            raise AutomationMailError("Choose between one and ten recipients.")
        if not subject.strip() or len(subject) > 200 or "\r" in subject or "\n" in subject:
            raise AutomationMailError("The email subject must be a single line.")
        message = EmailMessage(policy=SMTP)
        sender = validate_recipient(owner)
        message["From"] = sender
        message["Reply-To"] = validate_recipient(owner)
        # Envelope recipients receive the email without exposing each other's addresses.
        message["To"] = "undisclosed-recipients:;"
        message["Bcc"] = ", ".join(recipients)
        message["Subject"] = subject
        message["Message-ID"] = f"<iam-{run_id}@{sender.split('@')[1]}>"
        message.set_content(body)
        if not reports:
            raise AutomationMailError("No report attachments were generated; email was not sent.")
        for report in reports:
            artifact = await self.reports.get(report.report_id, owner)
            if artifact is None:
                raise AutomationMailError("A report attachment is unavailable; email was not sent.")
            major, minor = artifact.mime_type.split(";", 1)[0].split("/", 1)
            message.add_attachment(artifact.content, maintype=major, subtype=minor,
                                   filename=artifact.filename)
        if len(message.as_bytes()) > 20_000_000:
            raise AutomationMailError("The email exceeds the 20 MB limit; download reports in app.")
        return await self._send(message, owner, recipients)

    async def _send(self, message, owner, recipients):
        try:
            access_token = await self.connection.access_token(owner)
        except EmailError as exc:
            raise AutomationMailError(str(exc)) from exc
        raw = base64.urlsafe_b64encode(message.as_bytes()).decode("ascii")
        try:
            async with httpx.AsyncClient(timeout=30, transport=self.transport) as client:
                response = await client.post(
                    "https://gmail.googleapis.com/gmail/v1/users/me/messages/send",
                    headers={"Authorization": "Bearer " + access_token}, json={"raw": raw},
                )
        except httpx.HTTPError as exc:
            raise AutomationMailError(
                "Gmail delivery is unconfirmed. Check Sent before running again.", uncertain=True,
            ) from exc
        if response.status_code >= 500:
            raise AutomationMailError(
                "Gmail delivery is unconfirmed. Check Sent before running again.", uncertain=True,
            )
        if response.status_code >= 400:
            raise AutomationMailError(
                "Gmail rejected this email. Check sending permission and quota, or reconnect Gmail."
            )
        try:
            message_id = response.json()["id"]
        except (KeyError, ValueError) as exc:
            raise AutomationMailError("Gmail delivery is unconfirmed. Check Sent before retrying.",
                                      uncertain=True) from exc
        return {"status": "sent", "accepted": recipients, "failed": [],
                "message_id": str(message_id)}
