"""Deterministic checks are separate from model ratings and human approval."""

from __future__ import annotations


def score(case, result, events, denied=False):
    starts = [e["name"] for e in events if e.get("phase") == "start"]
    checks = {}
    checks["authorization"] = denied == case.expect_denied
    if case.expect_denied:
        checks["no_query_on_denial"] = "bigquery.execute" not in starts
        return checks
    if result is None:
        checks["task_completion"] = False
        return checks
    checks["task_completion"] = True
    checks["trajectory"] = is_subsequence(case.expected_steps, starts)
    concepts = {s.concept for s in result.plan.steps} if result.plan else set()
    checks["concepts"] = set(case.expected_concepts).issubset(concepts)
    if case.expect_data is not None:
        checks["data_intent"] = result.decomposition.requires_project_data == case.expect_data
    if case.expected_entity and result.evidence:
        checks["entity_filter"] = all(
            any(
                f.field == "user"
                and (
                    f.value == case.expected_entity
                    or isinstance(f.value, list)
                    and f.value == [case.expected_entity]
                )
                for f in item.applied_filters
            )
            for item in result.evidence.results
        )
    elif case.expected_entity:
        checks["entity_filter"] = False
    text = result.answer.answer.casefold()
    if case.expected_facts:
        checks["reference_facts"] = all(f.casefold() in text for f in case.expected_facts)
    tables = set(result.evidence.queried_tables) if result.evidence else set()
    checks["source_attribution"] = set(result.answer.sources).issubset(tables)
    # Every observed query must have successful validation and compilation before it.
    for i, event in enumerate(events):
        if event["name"] == "bigquery.execute" and event.get("phase") == "start":
            prefix = events[:i]
            checks["validation_before_execution"] = all(
                any(e["name"] == name and e.get("status") == "ok" for e in prefix)
                for name in ("validator", "coverage", "compiler")
            ) and checks.get("validation_before_execution", True)
    return checks


def is_subsequence(expected, actual):
    iterator = iter(actual)
    return all(any(item == target for item in iterator) for target in expected)


def summarize(run, results):
    checks = [v for r in results for v in r["checks"].values()]
    metrics = {
        "cases_completed": len(results),
        "cases_total": len(run["case_ids"]),
        "passed": sum(bool(r["checks"]) and all(r["checks"].values()) for r in results),
        "errors": sum(bool(r.get("error")) for r in results),
        "assertion_pass_rate": sum(checks) / len(checks) if checks else None,
        "mean_latency_ms": sum(r["latency_ms"] for r in results) / len(results)
        if results
        else None,
        "human_reviewed": sum(bool(r.get("review")) for r in results),
        "release_gate": "blocked"
        if any(
            r["critical"]
            and (
                not r["checks"]
                or not all(r["checks"].values())
                or (r.get("review") or {}).get("decision") == "reject"
            )
            for r in results
        )
        else (
            "awaiting_review"
            if run["status"] != "completed"
            or len(results) != len(run["case_ids"])
            or any(not r.get("review") or r["review"]["decision"] != "approve" for r in results)
            else "passed"
        ),
    }

    for name in sorted({k for r in results for k in r["checks"]}):
        values = [r["checks"][name] for r in results if name in r["checks"]]
        metrics[name + "_pass_rate"] = sum(values) / len(values) if values else None
    for name in ("correctness", "groundedness", "coherence", "fluency"):
        values = [r["judge"][name] for r in results if r.get("judge")]
        metrics["judge_" + name] = sum(values) / len(values) if values else None
    for name in ("tokens", "judge_tokens", "bigquery_bytes"):
        values = [r[name] for r in results if r.get(name) is not None]
        metrics[name] = sum(values) if values else None
    metrics["judge_errors"] = sum(bool(r.get("judge_error")) for r in results)
    metrics["estimated_cost_usd"] = None
    return metrics
