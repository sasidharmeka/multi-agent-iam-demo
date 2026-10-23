"""Server-side delivery for explicitly opted-in automation reports; no model send tool."""

from __future__ import annotations

import asyncio
import smtplib
import ssl
from email.message import EmailMessage
from email.policy import SMTP

from iam_agent.email_service import EmailError, validate_recipient


class AutomationMailError(EmailError):
    def __init__(self, message: str, *, uncertain: bool = False):
        super().__init__(message, 502)
        self.uncertain = uncertain


class AutomationMailer:
    def __init__(self, settings, reports):
        self.settings = settings
        self.reports = reports

    @property
    def configured(self) -> bool:
        s = self.settings
        return bool(s.automation_smtp_host and s.automation_smtp_username
                    and s.automation_smtp_password.get_secret_value() and s.automation_email_from)

    async def send(self, *, owner, recipients, subject, body, reports, run_id):
        if not self.configured:
            raise AutomationMailError("Automatic email delivery is not configured on the server.")
        recipients = list(dict.fromkeys(validate_recipient(r).casefold() for r in recipients))
        if not 1 <= len(recipients) <= 10:
            raise AutomationMailError("Choose between one and ten recipients.")
        if not subject.strip() or len(subject) > 200 or "\r" in subject or "\n" in subject:
            raise AutomationMailError("The email subject must be a single line.")
        message = EmailMessage(policy=SMTP)
        sender = validate_recipient(self.settings.automation_email_from)
        message["From"] = sender
        message["Reply-To"] = validate_recipient(owner)
        # Envelope recipients receive the email without exposing each other's addresses.
        message["To"] = "undisclosed-recipients:;"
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
        try:
            return await asyncio.wait_for(
                asyncio.to_thread(self._send, message, sender, recipients), timeout=45,
            )
        except TimeoutError as exc:
            # The worker may have submitted DATA already. Never retry automatically.
            raise AutomationMailError(
                "Email delivery is unconfirmed. Check with recipients before running again.",
                uncertain=True,
            ) from exc

    def _send(self, message, sender, recipients):
        s = self.settings
        connection = None
        submitting = False
        try:
            context = ssl.create_default_context()
            if s.automation_smtp_port == 465:
                connection = smtplib.SMTP_SSL(s.automation_smtp_host, 465,
                                             timeout=15, context=context)
            else:
                connection = smtplib.SMTP(s.automation_smtp_host, s.automation_smtp_port,
                                         timeout=15)
                connection.starttls(context=context)
            connection.login(s.automation_smtp_username,
                             s.automation_smtp_password.get_secret_value())
            submitting = True
            refused = connection.send_message(message, from_addr=sender, to_addrs=recipients)
            return {"status": "partial" if refused else "sent",
                    "accepted": [r for r in recipients if r not in refused],
                    "failed": list(refused), "message_id": str(message["Message-ID"])}
        except (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused,
                smtplib.SMTPDataError) as exc:
            raise AutomationMailError("The mail server rejected this email. Reports are saved.") \
                from exc
        except (OSError, smtplib.SMTPException) as exc:
            raise AutomationMailError(
                "Email delivery is unconfirmed. Check with recipients before running again."
                if submitting else "Could not connect or authenticate to the mail server.",
                uncertain=submitting,
            ) from exc
        finally:
            if connection is not None:
                # QUIT failure after successful DATA must not turn a confirmed send into a retry.
                connection.close()
