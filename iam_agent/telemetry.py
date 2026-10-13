"""Request-local traces: metadata only, never prompts, tokens, parameters or rows."""

from __future__ import annotations

import inspect
from contextvars import ContextVar
from functools import wraps
from time import perf_counter
from uuid import uuid4

TRACE: ContextVar[list | None] = ContextVar("iam_trace", default=None)


def record(name: str, **metadata) -> None:
    events = TRACE.get()
    if events is not None:
        events.append({"name": name, **metadata})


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
