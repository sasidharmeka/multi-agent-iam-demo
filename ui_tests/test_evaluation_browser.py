"""Evaluation dashboard flows with mocked owner authentication and API data."""

import json
import os
import unittest
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
GOOGLE = """window.google={accounts:{id:{initialize(c){window.signIn=c.callback;},
renderButton(){},disableAutoSelect(){}}}};"""


class EvaluationBrowser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runtime = sync_playwright().start()
        cls.browser = cls.runtime.chromium.launch(
            executable_path=os.environ.get("CHROMIUM_EXECUTABLE")
        )

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.runtime.stop()

    def setUp(self):
        self.context = self.browser.new_context()
        self.page = self.context.new_page()
        self.errors = []
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        self.page.add_init_script(GOOGLE)
        self.review = None
        self.failed_case = False
        self.requests = []
        self.page.route("**/*", self.route)
        self.page.goto("http://localhost:8766/")

    def tearDown(self):
        self.context.close()

    def run_data(self):
        return {
            "id": "run1",
            "suite": "smoke",
            "revision": "abc123",
            "model": "fake",
            "case_ids": ["case1"],
            "status": "completed",
            "created_at": "2026-10-13",
            "next_index": 1,
        }

    def route(self, route):
        request = route.request
        if not request.url.startswith("http://localhost:8766"):
            route.abort()
            return
        path = urlparse(request.url).path
        self.requests.append((path, request.method, request.headers.get("authorization")))

        def reply(value, status=200):
            route.fulfill(status=status, content_type="application/json", body=json.dumps(value))

        if path == "/":
            route.fulfill(
                content_type="text/html", body=(ROOT / "iam_eval/dashboard.html").read_text()
            )
        elif path == "/config":
            reply({"client_id": "fake"})
        elif path == "/api/me":
            reply({"email": "sasi02.meka@gmail.com"})
        elif path == "/api/runs":
            reply([self.run_data()] if request.method == "GET" else self.run_data())
        elif path == "/api/runs/run1/next":
            reply(None)
        elif path == "/api/runs/run1/cases/case1/review":
            self.review = request.post_data_json
            reply(self.review)
        elif path == "/api/runs/run1/cases/case1/rerun":
            reply(self.run_data())
        elif path == "/api/runs/run1":
            reply(
                {
                    "run": self.run_data(),
                    "metrics": {"passed": 1, "judge_fluency": None},
                    "results": [
                        {
                            "case_id": "case1",
                            "question": "<script>alert(1)</script>",
                            "checks": {"task_completion": True},
                            "latency_ms": 12,
                            "trace": [],
                            "review": self.review,
                            "error": {
                                "code": "plan_rejected",
                                "stage": "evidence_query",
                                "rejection_code": "unknown_metric",
                                "reason": "Unknown metric: churn_rate",
                            }
                            if self.failed_case
                            else None,
                            "diagnostics": {
                                "plan_attempts": [
                                    {
                                        "attempt": 1,
                                        "plan": {"steps": [{"metrics": ["churn_rate"]}]},
                                        "rejections": [{"reason": "Unknown metric: churn_rate"}],
                                    }
                                ]
                            }
                            if self.failed_case
                            else None,
                        }
                    ],
                }
            )
        else:
            reply({"detail": "Not found"}, 404)

    def sign_in(self):
        self.page.wait_for_function("typeof window.signIn === 'function'")
        self.page.evaluate("window.signIn({credential:'owner-token'})")
        expect(self.page.locator("#app")).to_be_visible()
        expect(self.page.locator("#history button")).to_have_count(1)

    def test_sign_in_case_review_and_sign_out(self):
        self.sign_in()
        self.page.get_by_role("button", name="Open", exact=True).click()
        self.page.locator("summary").click()
        expect(self.page.locator("summary")).to_contain_text("<script>alert(1)</script>")
        self.page.get_by_placeholder("Review notes and failure explanation").fill("Verified")
        self.page.get_by_role("button", name="Save review").click()
        expect(self.page.locator("#status")).to_have_text("Review saved.")
        self.assertEqual(self.review["comment"], "Verified")
        self.page.get_by_role("button", name="Sign out", exact=True).click()
        expect(self.page.locator("#app")).to_be_hidden()
        self.assertEqual(self.page.locator("#cases").inner_text(), "")
        self.assertFalse(self.errors)
        self.assertTrue(
            all(
                auth == "Bearer owner-token"
                for path, _, auth in self.requests
                if path.startswith("/api/")
            )
        )

    def test_benchmark_controls_execute_authenticated_run(self):
        self.sign_in()
        self.page.get_by_role("button", name="Start run", exact=True).click()
        expect(self.page.locator("#status")).to_contain_text("Run completed")
        self.assertTrue(any(path.endswith("/next") for path, _, _ in self.requests))
        self.assertFalse(self.errors)

    def test_dashboard_preserves_google_popup_browser_apis(self):
        # Google Identity Services opens its chooser with window.open. A dashboard
        # helper must never replace that browser API or the History object.
        self.assertTrue(self.page.evaluate("window.open.toString().includes('[native code]')"))
        self.assertTrue(self.page.evaluate("window.history instanceof History"))

    def test_failure_reason_attempted_plan_and_targeted_rerun(self):
        self.failed_case = True
        self.sign_in()
        self.page.get_by_role("button", name="Open", exact=True).click()
        self.page.locator("#cases > details > summary").click()
        expect(self.page.get_by_role("heading", name="Failure diagnosis")).to_be_visible()
        expect(self.page.get_by_text("Unknown metric: churn_rate", exact=True)).to_be_visible()
        self.page.get_by_text("Attempted plans and rejection reasons", exact=True).click()
        expect(self.page.locator("#cases pre").first).to_contain_text("churn_rate")
        self.page.get_by_role("button", name="Rerun this case", exact=True).click()
        expect(self.page.locator("#status")).to_contain_text("Run completed")
        self.assertTrue(
            any(path.endswith("/rerun") and method == "POST" for path, method, _ in self.requests)
        )
        self.assertFalse(self.errors)
