"""Tier one runs only the fixed offline regression suite, never caller-supplied code."""

from __future__ import annotations

import asyncio
import hashlib
import sys
import tempfile
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4


async def run_components(store):
    run_id = uuid4().hex
    with tempfile.TemporaryDirectory() as directory:
        report = Path(directory) / "results.xml"
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "pytest",
            "tests",
            "-q",
            f"--junitxml={report}",
            cwd=Path(__file__).resolve().parents[1],
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            await asyncio.wait_for(process.wait(), 180)
        except BaseException:
            process.kill()
            await process.wait()
            raise
        if not report.exists():
            raise RuntimeError("Component test report unavailable")
        root = ET.parse(report).getroot()
        cases = list(root.iter("testcase"))
        run = {
            "id": run_id,
            "suite": "components",
            "judge": False,
            "created_at": datetime.now(UTC).isoformat(),
            "status": "pending",
            "next_index": 0,
            "case_ids": [],
            "cases": [],
            "revision": "offline",
            "model": "none",
            "dataset": "mocked",
            "benchmark_version": "1",
        }
        rows = []
        for case in cases:
            name = case.get("classname", "") + "." + case.get("name", "")
            case_id = hashlib.sha256(name.encode()).hexdigest()[:32]
            failed = case.find("failure") is not None or case.find("error") is not None
            skipped = case.find("skipped") is not None
            rows.append(
                {
                    "case_id": case_id,
                    "question": name,
                    "category": "component",
                    "critical": True,
                    "checks": {"component": not failed and not skipped},
                    "latency_ms": float(case.get("time", 0)) * 1000,
                    "trace": [],
                    "result": None,
                    "error": {"type": "TestFailure"} if failed else None,
                    "skipped": skipped,
                    "review": None,
                    "judge": None,
                    "tokens": None,
                    "judge_tokens": None,
                    "bigquery_bytes": 0,
                }
            )
            run["case_ids"].append(case_id)
        run["test_exit_code"] = process.returncode
        if not cases:
            raise RuntimeError("Component suite collected no tests")
        await asyncio.to_thread(store.create, run)
        for row in rows:
            await asyncio.to_thread(store.finish, run, row)
        return run
