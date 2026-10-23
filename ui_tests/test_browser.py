"""Browser smoke tests with fictitious identity, evidence and email. No Google calls."""

import json
import os
import unittest
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
REPORT = {
    "report_id": "fixture-report", "filename": "identity-risk.xlsx", "format": "xlsx",
    "download_url": "/web/reports/fixture-report",
    "mime_type": "application/octet-stream",
}
GOOGLE_STUB = """
window.google = {accounts: {
  id: {initialize(config) {setTimeout(() => {
    config.callback({credential: 'fixture.' +
      btoa(JSON.stringify({email: 'analyst@example.com'})) + '.fixture'});
  });}, renderButton() {}, disableAutoSelect() {}},
  oauth2: {initTokenClient(config) {return {requestAccessToken() {
    config.callback({access_token: 'fixture-token'});
  }};}, hasGrantedAllScopes() {return true;}}
}};
"""


class BrowserWorkflow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runtime = sync_playwright().start()
        cls.browser = cls.runtime.chromium.launch(executable_path=os.environ.get("CHROMIUM_EXECUTABLE"))

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.runtime.stop()

    def setUp(self):
        self.context = self.browser.new_context()
        self.page = self.context.new_page()
        self.requests = []
        self.chats = {}
        self.automations = {}
        self.runs = {}
        self.approvals = {}
        self.gmail_connected = True
        self.page_errors = []
        self.page.on("pageerror", lambda error: self.page_errors.append(str(error)))
        self.page.add_init_script(GOOGLE_STUB)
        self.page.route("**/*", self.route)
        self.page.goto("http://localhost:8765")
        expect(
            self.page.get_by_placeholder("Ask anything about the IAM analytics data…")
        ).to_be_enabled()

    def snapshot(self, name):
        folder = os.environ.get("UI_SCREENSHOT_DIR")
        if folder:
            Path(folder).mkdir(parents=True, exist_ok=True)
            self.page.screenshot(path=str(Path(folder) / (name + ".png")), full_page=True)

    def tearDown(self):
        self.context.close()

    def route(self, route):
        request = route.request
        if not request.url.startswith("http://localhost:8765"):
            route.abort()  # Never load the live Google client or call a real mailbox.
            return
        from urllib.parse import urlparse
        path = urlparse(request.url).path
        def reply(payload, status=200):
            route.fulfill(status=status, content_type="application/json", body=json.dumps(payload))
        if path == "/web/workspace":
            reply({"persistent": True, "scheduler_enabled": True,
                   "automatic_email_available": self.gmail_connected,
                   "automatic_email_sender": "analyst@example.com",
                   "gmail": {"configured": True, "connected": self.gmail_connected,
                             "email": "analyst@example.com"}}); return
        if path == "/web/gmail/connection" and request.method == "DELETE":
            self.gmail_connected = False
            reply({"connected": False, "revoked": True}); return
        if path == "/web/conversations":
            if request.method == "POST":
                cid = "chat-" + str(len(self.chats) + 1)
                self.chats[cid] = {"id": cid, "title": "New chat", "exchanges": []}
                reply(self.chats[cid], 201)
            else:
                reply({"conversations": list(reversed(list(self.chats.values())))})
            return
        if path.startswith("/web/conversations/"):
            item = self.chats[path.rsplit("/", 1)[-1]]
            if request.method == "PATCH":
                item["title"] = request.post_data_json["title"]
            reply({**item, "next_before": None}); return
        if path == "/web/approvals":
            pending = [
                {**item, "id": key} for key, item in self.approvals.items()
                if item["state"] == "pending"
            ]
            reply({"approvals": pending, "pending_count": len(pending)})
            return
        if path.startswith("/web/approvals/"):
            aid = path.split("/")[3]
            if aid not in self.approvals:
                reply({"detail": "Not found"}, 404)
            elif path.endswith("/reject"):
                self.approvals[aid]["state"] = "rejected"
                reply(self.approvals[aid])
            elif path.endswith("/prepare"):
                item = self.approvals[aid]
                reply({
                    "draft_id": "fixture-draft",
                    "approval_id": aid,
                    "state": "draft",
                    "subject": item["subject"],
                    "body": item["body"],
                    "recipient": item["recipient"],
                    "available_attachments": [],
                    "attachment_ids": [],
                })
            else:
                reply({"detail": "Unknown endpoint"}, 404)
            return
        if path == "/web/automations":
            if request.method == "POST":
                aid = "task-" + str(len(self.automations) + 1)
                self.automations[aid] = {**request.post_data_json, "id": aid,
                                        "next_run": 1800000000, "last_status": "never run"}
                reply(self.automations[aid], 201)
            else:
                reply({"automations": list(self.automations.values())})
            return
        if path.startswith("/web/automations/"):
            aid = path.split("/")[3]
            if path.endswith("/run"):
                cid = "result-" + aid
                self.chats[cid] = {"id": cid, "title": "Automation result", "exchanges": [
                    {"question": self.automations[aid]["prompt"],
                     "answer": {"text": "Scheduled risk analysis complete."}}
                ]}
                run = {"id": "run-1", "status": "succeeded", "conversation_id": cid,
                       "text": "Scheduled risk analysis complete.", "trigger": "manual",
                       "started_at": 1800000000, "reports": [REPORT],
                       "delivery_status": "sent" if self.automations[aid].get("send_email")
                       else "not_requested"}
                self.runs[aid] = [run]; reply(run)
            elif path.endswith("/runs"):
                reply({"runs": self.runs.get(aid, [])})
            elif request.method == "DELETE":
                self.automations.pop(aid); reply({"archived": True})
            else:
                self.automations[aid].update(request.post_data_json)
                reply(self.automations[aid])
            return
        if request.method == "GET":
            route.fulfill(
                content_type="text/html", body=(ROOT / "iam_agent/web_ui.html").read_text(),
            )
            return
        data = request.post_data_json
        self.requests.append((request.url, data))
        if request.url.endswith("/web/messages"):
            if "email" in data["text"].lower():
                payload = {
                    "text": "Draft ready. Enter a recipient and preview.", "email_draft": {
                        "draft_id": "fixture-draft", "recipient": "",
                        "source_question": "Which users are riskiest?",
                        "subject": "Identity risk review",
                        "body": "Please review the historical risk analysis in the spreadsheet.",
                        "available_attachments": [REPORT],
                        "attachment_ids": [REPORT["report_id"]],
                    },
                }
            elif "download" in data["text"].lower():
                payload = {
                    "text": "The saved analysis is ready to download.",
                    "reports": [REPORT], "result_id": "fixture-result",
                    "suggested_questions": ["Draft an email with this Excel"],
                }
            else:
                payload = {
                    "text": "user12 has an observed risk score of 91.",
                    "result_id": "fixture-result",
                    "suggested_questions": ["Download this as Excel", "Why is user12 risky?"],
                }
        elif request.url.endswith("/preview"):
            payload = {
                **data, "draft_id": "fixture-draft", "review_token": "fixture-review",
                "available_attachments": [REPORT],
                "attachments": [
                    {"filename": REPORT["filename"], "size_bytes": 2048},
                ] if data["attachment_ids"] else [],
            }
        elif request.url.endswith("/send"):
            payload = {"state": "sent", "message_id": "fixture-only-no-real-send"}
        else:
            route.fulfill(status=404, body="Unknown test endpoint")
            return
        if path == "/web/messages":
            item = self.chats[data["conversation_id"]]
            if item["title"] == "New chat":
                item["title"] = data["text"][:80]
            item["exchanges"].append({"question": data["text"], "answer": payload})
        route.fulfill(content_type="application/json", body=json.dumps(payload))

    def ask(self, text):
        self.page.get_by_placeholder("Ask anything about the IAM analytics data…").fill(text)
        self.page.get_by_role("button", name="Send", exact=True).click()

    def test_suggestion_posts_immediately_with_correct_result_anchor(self):
        self.ask("Who is riskiest?")
        self.page.get_by_role("button", name="Download this as Excel", exact=True).click()
        expect(self.page.get_by_role("button", name="Download Excel", exact=True)).to_be_visible()
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(self.requests[1][1]["text"], "Download this as Excel")
        self.assertEqual(self.requests[1][1]["source_result_id"], "fixture-result")
        self.assertEqual(
            self.requests[0][1]["conversation_id"], self.requests[1][1]["conversation_id"],
        )
        self.assertFalse(self.page_errors)

    def test_email_requires_recipient_then_preview_then_explicit_send(self):
        self.ask("Draft an email with the previous Excel")
        expect(self.page.get_by_role("button", name="Preview email")).to_be_visible()
        expect(self.page.get_by_role("button", name="Send email", exact=True)).to_have_count(0)
        self.page.get_by_role("button", name="Preview email").click()
        self.assertFalse(any(url.endswith("/preview") for url, _ in self.requests))
        self.page.get_by_label("To — who should receive this?").fill("recipient@example.com")
        self.page.get_by_label("Subject", exact=True).fill("Reviewed subject")
        self.page.get_by_role("button", name="Preview email").click()
        expect(self.page.get_by_role("heading", name="Review before sending")).to_be_visible()
        expect(self.page.get_by_text("identity-risk.xlsx · 2.0 KB", exact=True)).to_be_visible()
        self.assertFalse(any(url.endswith("/send") for url, _ in self.requests))
        self.page.get_by_role("button", name="Send email", exact=True).click()
        expect(self.page.get_by_text(
            "Sent to recipient@example.com. You can find it in Gmail Sent.", exact=True,
        )).to_be_visible()
        sends = [data for url, data in self.requests if url.endswith("/send")]
        self.assertEqual(len(sends), 1)
        self.assertTrue(sends[0]["confirmed"])
        self.assertEqual(sends[0]["review_token"], "fixture-review")
        self.assertNotIn("recipient", sends[0])  # Send uses only the frozen server-side draft.
        self.assertFalse(self.page_errors)

    def test_editing_preview_requires_another_preview(self):
        self.ask("Draft an email")
        self.page.get_by_label("To — who should receive this?").fill("first@example.com")
        self.page.get_by_role("button", name="Preview email").click()
        self.page.get_by_role("button", name="Edit draft").click()
        expect(self.page.get_by_role("button", name="Send email", exact=True)).to_have_count(0)
        self.page.get_by_label("To — who should receive this?").fill("second@example.com")
        self.page.get_by_label("identity-risk.xlsx", exact=True).uncheck()
        self.page.get_by_role("button", name="Preview email").click()
        expect(self.page.get_by_text("To: second@example.com", exact=True)).to_be_visible()
        expect(self.page.get_by_text("Attachments (0)", exact=True)).to_be_visible()
        self.assertFalse(any(url.endswith("/send") for url, _ in self.requests))

    def test_new_chat_history_reopen_and_reload(self):
        self.ask("Who is riskiest?")
        expect(self.page.get_by_role("button", name="Download this as Excel")).to_be_visible()
        self.page.get_by_role("button", name="＋ New chat", exact=True).click()
        expect(self.page.get_by_role("heading", name="What would you like to understand?")).to_be_visible()
        history = self.page.get_by_role("navigation", name="Chat history")
        expect(history.get_by_role("button", name="Who is riskiest?", exact=True)).to_be_visible()
        self.ask("Explain access drift")
        expect(self.page.get_by_role("button", name="Download this as Excel")).to_be_visible()
        history.get_by_role("button", name="Who is riskiest?", exact=True).click()
        expect(self.page.get_by_text("user12 has an observed risk score of 91.", exact=True)).to_be_visible()
        self.assertNotEqual(self.requests[0][1]["conversation_id"], self.requests[1][1]["conversation_id"])
        self.page.get_by_role("button", name="Rename chat", exact=True).click()
        self.page.get_by_role("textbox", name="Chat title", exact=True).fill("My risk review")
        self.page.get_by_role("button", name="Save title", exact=True).click()
        expect(history.get_by_role("button", name="My risk review", exact=True)).to_be_visible()
        self.page.reload()
        expect(history.get_by_role("button", name="My risk review", exact=True)).to_be_visible()
        expect(self.page.get_by_text("user12 has an observed risk score of 91.", exact=True)).to_be_visible()
        self.snapshot("chat-history")
        self.assertFalse(self.page_errors)

    def test_create_edit_pause_run_automation_and_open_result(self):
        self.page.get_by_role("button", name="◷ Automations", exact=True).click()
        self.page.get_by_role("button", name="＋ Create automation", exact=True).click()
        self.page.get_by_label("Automatically email reports after each successful run").uncheck()
        self.page.get_by_label("Name", exact=True).fill("Morning IAM review")
        self.page.get_by_label("What should the agent analyse?", exact=True).fill("Summarise risk")
        self.page.get_by_label("Frequency", exact=True).select_option("weekly")
        self.page.get_by_label("Day", exact=True).select_option("4")
        self.page.get_by_role("button", name="Save automation", exact=True).click()
        expect(self.page.get_by_role("heading", name="Morning IAM review", exact=True)).to_be_visible()
        self.page.get_by_role("button", name="Pause", exact=True).click()
        expect(self.page.get_by_role("button", name="Resume", exact=True)).to_be_visible()
        self.page.get_by_role("button", name="Edit", exact=True).click()
        self.page.get_by_label("Name", exact=True).fill("Weekly IAM review")
        self.page.get_by_role("button", name="Save automation", exact=True).click()
        self.snapshot("automations")
        self.page.get_by_role("button", name="Run now", exact=True).click()
        expect(self.page.get_by_text("Scheduled risk analysis complete.", exact=True)).to_be_visible()
        self.snapshot("automation-result")
        self.page.get_by_role("button", name="Open result chat", exact=True).click()
        expect(self.page.get_by_role("heading", name="Automation result", exact=True)).to_be_visible()
        expect(self.page.locator("#messages").get_by_text("Scheduled risk analysis complete.", exact=True)).to_be_visible()
        self.assertFalse(self.page_errors)


    def test_gmail_disconnect_updates_automation_delivery_controls(self):
        self.page.get_by_role("button", name="◷ Automations", exact=True).click()
        expect(self.page.locator("#gmail-connection-status")).to_contain_text("analyst@example.com")
        self.page.on("dialog", lambda dialog: dialog.accept())
        self.page.locator("#gmail-disconnect").click()
        expect(self.page.locator("#gmail-connect")).to_be_visible()
        expect(self.page.locator("#gmail-connect")).to_be_enabled()
        self.page.get_by_role("button", name="＋ Create automation", exact=True).click()
        expect(self.page.locator("#automation-gmail-connect")).to_be_visible()
        self.assertFalse(self.gmail_connected)
        self.assertFalse(self.page_errors)

    def test_automatic_email_and_report_formats_round_trip(self):
        self.page.get_by_role("button", name="◷ Automations", exact=True).click()
        self.page.get_by_role("button", name="＋ Create automation", exact=True).click()
        expect(self.page.get_by_label("Choose format automatically", exact=True)).to_be_checked()
        expect(self.page.get_by_label("Automatically email reports after each successful run")).to_be_checked()
        self.page.get_by_label("Choose format automatically", exact=True).uncheck()
        self.page.get_by_label("PDF", exact=True).check()
        self.page.get_by_label("Name", exact=True).fill("Delivered risk report")
        self.page.get_by_label("What should the agent analyse?", exact=True).fill("Risk report")
        auto = self.page.get_by_label("Automatically email reports after each successful run")
        auto.check()
        self.page.get_by_label("Recipient email addresses").fill(
            "one@example.com; two@example.com"
        )
        self.page.get_by_label("Excel (.xlsx)", exact=True).check()
        self.page.get_by_label("Word (.docx)", exact=True).check()
        self.snapshot("automatic-email-form")
        self.page.get_by_role("button", name="Save automation", exact=True).click()
        expect(self.page.get_by_role("heading", name="Delivered risk report")).to_be_visible()
        item = list(self.automations.values())[0]
        self.assertEqual(item["recipients"], ["one@example.com", "two@example.com"])
        self.assertEqual(item["report_formats"], ["pdf", "xlsx", "docx"])
        self.assertTrue(item["send_email"])
        self.page.get_by_role("button", name="Edit", exact=True).click()
        expect(auto).to_be_checked()
        expect(self.page.get_by_label("Recipient email addresses")).to_have_value(
            "one@example.com, two@example.com"
        )
        self.page.get_by_role("button", name="Cancel", exact=True).click()
        self.page.get_by_role("button", name="Run now", exact=True).click()
        expect(self.page.get_by_text("Email delivery: sent", exact=True)).to_be_visible()
        expect(self.page.locator("#run-history .download")).to_have_count(1)
        self.snapshot("automatic-email-result")
        self.assertFalse(self.page_errors)

    def test_default_email_requires_recipients_and_uses_auto_format(self):
        self.page.get_by_role("button", name="◷ Automations", exact=True).click()
        self.page.get_by_role("button", name="＋ Create automation", exact=True).click()
        self.page.get_by_label("Name", exact=True).fill("Automatic report")
        self.page.get_by_label("What should the agent analyse?", exact=True).fill("Risk")
        self.page.get_by_role("button", name="Save automation", exact=True).click()
        expect(self.page.locator("#automation-dialog")).to_be_visible()
        self.assertFalse(self.automations)
        self.page.get_by_label("Recipient email addresses").fill("one@example.com")
        self.page.get_by_role("button", name="Save automation", exact=True).click()
        expect(self.page.get_by_role("heading", name="Automatic report")).to_be_visible()
        item = list(self.automations.values())[0]
        self.assertTrue(item["send_email"])
        self.assertEqual(item["report_formats"], [])
        self.assertEqual(item["recipients"], ["one@example.com"])
        self.assertFalse(any(url.endswith("/send") for url, _ in self.requests))

    def test_empty_report_selection_is_blocked(self):
        self.page.get_by_role("button", name="◷ Automations", exact=True).click()
        self.page.get_by_role("button", name="＋ Create automation", exact=True).click()
        self.page.get_by_label("Name", exact=True).fill("Report")
        self.page.get_by_label("What should the agent analyse?", exact=True).fill("Risk")
        self.page.get_by_label("Automatically email reports after each successful run").uncheck()
        self.page.get_by_label("Choose format automatically", exact=True).uncheck()
        self.page.get_by_role("button", name="Save automation", exact=True).click()
        expect(self.page.get_by_text("Select a report format or choose automatically.")).to_be_visible()
        self.assertFalse(self.automations)

    def test_email_draft_opens_prefilled_automation_without_sending(self):
        self.ask("Draft an email with the previous Excel")
        self.page.get_by_label("To — who should receive this?").fill("reviewer@example.com")
        self.page.get_by_label("Subject", exact=True).fill("Leadership review")
        self.page.get_by_label("Message", exact=True).fill("Summarise the latest risk evidence.")
        self.page.locator(".mail-panel").get_by_role("button", name="Create automation").click()
        expect(self.page.locator("#automations-view")).to_be_visible()
        expect(self.page.get_by_role("heading", name="Create automation", exact=True)).to_be_visible()
        expect(self.page.locator("#automation-name")).to_have_value("Leadership review")
        expect(self.page.locator("#automation-prompt")).to_have_value("Which users are riskiest?")
        self.page.get_by_label("Prepare an email for approval instead").check()
        expect(self.page.locator("#automation-recipient")).to_have_value("reviewer@example.com")
        expect(self.page.locator("#automation-body")).to_have_value("Summarise the latest risk evidence.")
        expect(self.page.locator("#automation-frequency")).to_have_value("daily")
        expect(self.page.locator("#automation-time")).to_have_value("09:00")
        expect(self.page.locator("#automation-attachments")).to_contain_text("XLSX")
        self.page.get_by_role("button", name="Save automation", exact=True).click()
        expect(self.page.get_by_role("heading", name="Leadership review", exact=True)).to_be_visible()
        item = list(self.automations.values())[0]
        self.assertEqual(item["email_template"]["formats"], ["xlsx"])
        self.assertEqual(item["email_template"]["subject"], "Leadership review")
        self.assertFalse(any(url.endswith("/send") for url, _ in self.requests))
        self.page.get_by_role("button", name="Edit", exact=True).click()
        expect(self.page.locator("#automation-recipient")).to_have_value("reviewer@example.com")
        self.page.get_by_role("button", name="Cancel", exact=True).click()
        self.assertFalse(self.page_errors)
        self.snapshot("email-automation-prefill")

    def test_review_create_automation_preserves_deselected_attachments_and_cancel(self):
        self.ask("Draft an email with the previous Excel")
        self.page.get_by_label("To — who should receive this?").fill("reviewer@example.com")
        self.page.get_by_label("identity-risk.xlsx").uncheck()
        self.page.get_by_role("button", name="Preview email").click()
        self.page.locator(".mail-panel").get_by_role("button", name="Create automation").click()
        self.page.get_by_label("Prepare an email for approval instead").check()
        expect(self.page.locator("#automation-attachments")).to_contain_text("suitable report format")
        expect(self.page.locator("#automation-prompt")).to_have_value("Which users are riskiest?")
        self.page.get_by_role("button", name="Cancel", exact=True).click()
        self.assertFalse(self.automations)
        self.assertFalse(any(url.endswith("/send") for url, _ in self.requests))
        self.assertFalse(self.page_errors)


if __name__ == "__main__":
    unittest.main()

    def test_pending_approval_badge_and_reject(self):
        self.approvals["pending-1"] = {
            "state": "pending",
            "subject": "Weekly risk report",
            "recipient": "manager@example.com",
            "body": "Please review.",
            "source_question": "Review privileged access",
        }
        self.page.get_by_role("button", name="◷ Automations", exact=True).click()
        expect(self.page.locator("#approvals-badge")).to_have_text("1")
        expect(self.page.get_by_role("button", name="Review email")).to_be_visible()
        self.page.on("dialog", lambda dialog: dialog.accept())
        self.page.get_by_role("button", name="Reject", exact=True).click()
        expect(self.page.locator("#approvals-badge")).to_be_hidden()
        self.assertEqual(self.approvals["pending-1"]["state"], "rejected")
        self.assertFalse(self.page_errors)
