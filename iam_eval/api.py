"""Independent dashboard application; every data/action route requires its owner."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import HTMLResponse

from iam_agent.api import build_container
from iam_agent.authentication import WebAuthenticationError
from iam_agent.config import Settings
from iam_agent.conversation import ConversationStore
from iam_eval.components import run_components
from iam_eval.models import OWNER, Review, StartRun
from iam_eval.runner import Runner
from iam_eval.scoring import summarize
from iam_eval.store import RunStore


def create_app(container=None, store=None):
    @asynccontextmanager
    async def lifespan(app):
        if container is None:
            settings = Settings().model_copy(
                update={
                    "enable_web_ui": True,
                    "web_analyst_principals": OWNER,
                    "chat_analyst_principals": "",
                    "firestore_conversations_enabled": False,
                    "workspace_persistence_enabled": False,
                    "reports_gcs_bucket": "",
                }
            )
            runtime = build_container(settings)
            # Evaluation conversations never populate the user's production workspace.
            runtime.chat.orchestrator.conversations = ConversationStore(
                max_sessions=250, max_turns=settings.conversation_max_turns
            )
        else:
            runtime = container
        app.state.runtime = runtime
        app.state.store = (
            store if store is not None else RunStore(runtime.settings.google_cloud_project)
        )
        app.state.runner = Runner(runtime, app.state.store)
        await runtime.mcp_client.initialize()
        try:
            yield
        finally:
            await runtime.gemini.close()

    app = FastAPI(title="IAM Reliability and Evaluation", lifespan=lifespan)

    @app.middleware("http")
    async def private_responses(request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    def owner(authorization: str | None = Header(default=None)):
        try:
            identity = app.state.runtime.web_verifier.verify(authorization)
        except WebAuthenticationError as exc:
            raise HTTPException(401, "Valid Google sign-in required") from exc
        if identity["email"].strip().casefold() != OWNER:
            raise HTTPException(403, "This evaluation dashboard is restricted to its owner")
        return OWNER

    @app.exception_handler(KeyError)
    async def not_found(request, exc):
        from fastapi.responses import JSONResponse

        return JSONResponse({"detail": "Run or case not found"}, status_code=404)

    @app.get("/healthz")
    def health():
        return {"status": "ok", "service": "iam-evaluation"}

    @app.get("/", response_class=HTMLResponse)
    def index():
        return Path(__file__).with_name("dashboard.html").read_text()

    @app.get("/config")
    def config():
        # Public OAuth client ID is necessary to load sign-in; no metrics here.
        return {"client_id": app.state.runtime.settings.web_google_client_id}

    @app.get("/api/me", dependencies=[Depends(owner)])
    def me():
        return {"email": OWNER}

    @app.post("/api/components/run", dependencies=[Depends(owner)])
    async def components():
        try:
            return await run_components(app.state.store)
        except (RuntimeError, TimeoutError) as exc:
            raise HTTPException(
                503, "Component suite could not finish; check deployment logs"
            ) from exc

    @app.get("/api/cases", dependencies=[Depends(owner)])
    def cases():
        return [c.model_dump(mode="json") for c in app.state.runner.cases]

    @app.get("/api/runs", dependencies=[Depends(owner)])
    def runs():
        return [{k: v for k, v in r.items() if k != "cases"} for r in app.state.store.list()]

    @app.post("/api/runs", dependencies=[Depends(owner)])
    def start(body: StartRun):
        return app.state.runner.start(body.suite, body.judge)

    @app.post("/api/runs/{run_id}/cases/{case_id}/rerun", dependencies=[Depends(owner)])
    def rerun_case(run_id: str, case_id: str):
        return app.state.runner.rerun(run_id, case_id)

    @app.get("/api/runs/{run_id}", dependencies=[Depends(owner)])
    def detail(run_id: str):
        run = app.state.store.get(run_id)
        results = app.state.store.results(run_id)
        return {"run": run, "results": results, "metrics": summarize(run, results)}

    @app.post("/api/runs/{run_id}/next", dependencies=[Depends(owner)])
    async def next_case(run_id: str):
        try:
            return await app.state.runner.next(run_id)
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/api/runs/{run_id}/cases/{case_id}/review", dependencies=[Depends(owner)])
    def review(run_id: str, case_id: str, body: Review):
        from datetime import UTC, datetime

        payload = {
            **body.model_dump(),
            "reviewer": OWNER,
            "reviewed_at": datetime.now(UTC).isoformat(),
        }
        app.state.store.review(run_id, case_id, payload)
        return payload

    @app.get("/api/runs/{run_id}/adk-export", dependencies=[Depends(owner)])
    def adk_export(run_id: str):
        run = app.state.store.get(run_id)
        # Reference-only export, not a claim that the custom orchestrator is an ADK agent.
        return {
            "eval_set_id": run_id,
            "name": "IAM benchmark reference conversations",
            "eval_cases": [
                {
                    "eval_id": c["id"],
                    "conversation": [
                        {
                            "invocation_id": "turn_1",
                            "user_content": {"role": "user", "parts": [{"text": c["question"]}]},
                            "final_response": {
                                "role": "model",
                                "parts": [
                                    {
                                        "text": c.get("reference_answer")
                                        or "; ".join(c["expected_facts"])
                                    }
                                ],
                            },
                        }
                    ],
                }
                for c in run["cases"]
                if (c.get("reference_answer") or c["expected_facts"]) and not c["setup_turns"]
            ],
        }

    return app
