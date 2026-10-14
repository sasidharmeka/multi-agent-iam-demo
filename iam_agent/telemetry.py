"""Request-local traces with redacted plan diagnostics; no raw prompts or evidence rows."""

from __future__ import annotations

import inspect
import re
from contextvars import ContextVar
from functools import wraps
from time import perf_counter
from uuid import uuid4

TRACE: ContextVar[list | None] = ContextVar("iam_trace", default=None)


def record(name: str, **metadata) -> None:
    events = TRACE.get()
    if events is not None:
        events.append({"name": name, **metadata})


def safe_reason(message: str) -> str:
    """Bound diagnostic text and remove common credential-bearing forms."""
    text = str(message)[:2000]
    text = re.sub(r"(?i)\bBearer\s+\S+", "Bearer [redacted]", text)
    text = re.sub(
        r"(?i)(password|secret|access_token|api_key)\s*[:=]\s*\S+", r"\1=[redacted]", text
    )
    text = re.sub(r"https?://\S+", "[URL redacted]", text)
    text = re.sub(r"[A-Za-z0-9_.+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", "[email redacted]", text)
    text = re.sub(r"[A-Za-z0-9_./+=-]{65,}", "[opaque value redacted]", text)
    return text


def diagnostic_plan(plan) -> dict:
    """Capture analytical choices without objectives, credentials or arbitrary filter text."""
    payload = plan.model_dump(mode="json")
    payload.pop("objective", None)
    for step in payload.get("steps", []):
        step.pop("purpose", None)
        for item in step.get("filters", []):
            value = item.get("value")
            item["value_type"] = type(value).__name__

            def safe_value(v):
                if isinstance(v, (int, float, bool)) or v is None:
                    return v
                if isinstance(v, str) and (
                    re.fullmatch(r"user[0-9]+", v, re.I)
                    or re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:[T ][0-9:.+Z-]+)?", v)
                ):
                    return v
                return "[text value redacted]"

            item["value"] = (
                [safe_value(v) for v in value] if isinstance(value, list) else safe_value(value)
            )
    return payload


def failure_diagnostics(events: list) -> dict:
    attempts = []
    for event in events:
        if event["name"] == "planner.plan":
            attempts.append({"attempt": event["attempt"], "plan": event["plan"], "rejections": []})
        elif event.get("rejection") and attempts:
            attempts[-1]["rejections"].append({"stage": event["name"], **event["rejection"]})
        elif event["name"] == "planner.rejection":
            if not attempts or attempts[-1]["attempt"] != event["attempt"]:
                attempts.append({"attempt": event["attempt"], "plan": None, "rejections": []})
            if not attempts[-1]["rejections"]:
                attempts[-1]["rejections"].append(
                    {
                        "stage": event.get("stage", "query_planning"),
                        "code": event["code"],
                        "reason": event["reason"],
                    }
                )
    rejections = [r for attempt in attempts for r in attempt["rejections"]]
    return {
        "plan_attempts": attempts,
        "repair_attempted": any(e["name"] == "planner.repair" for e in events),
        "final_rejection": rejections[-1] if rejections else None,
    }


def traced(name: str):
    def decorate(fn):
        @wraps(fn)
        async def asynchronous(*args, **kwargs):
            started = perf_counter()
            span = uuid4().hex
            record(name, phase="start", span_id=span)
            try:
                result = await fn(*args, **kwargs)
            except BaseException as exc:
                record(
                    name,
                    phase="end",
                    span_id=span,
                    status="error",
                    error_type=type(exc).__name__,
                    **({"rejection": exc.diagnostic} if hasattr(exc, "diagnostic") else {}),
                    duration_ms=(perf_counter() - started) * 1000,
                )
                raise
            record(
                name,
                phase="end",
                span_id=span,
                status="ok",
                duration_ms=(perf_counter() - started) * 1000,
            )
            return result

        @wraps(fn)
        def synchronous(*args, **kwargs):
            started = perf_counter()
            span = uuid4().hex
            record(name, phase="start", span_id=span)
            try:
                result = fn(*args, **kwargs)
            except BaseException as exc:
                record(
                    name,
                    phase="end",
                    span_id=span,
                    status="error",
                    error_type=type(exc).__name__,
                    **({"rejection": exc.diagnostic} if hasattr(exc, "diagnostic") else {}),
                    duration_ms=(perf_counter() - started) * 1000,
                )
                raise
            record(
                name,
                phase="end",
                span_id=span,
                status="ok",
                duration_ms=(perf_counter() - started) * 1000,
            )
            return result

        return asynchronous if inspect.iscoroutinefunction(fn) else synchronous

    return decorate
