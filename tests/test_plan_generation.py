"""Exercise operation-specific schemas through the actual Gemini SDK adapter."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from google.genai import _transformers, types
from pydantic import ValidationError
from test_catalog_and_query import dependencies

from iam_agent.errors import ModelOutputError
from iam_agent.gemini import GeminiClient
from iam_agent.models import AnalysisPlan, QueryOperation
from iam_agent.plan_generation import detail_contract, outline_contract


@pytest.fixture
def context():
    _, catalog, *_ = dependencies()
    return {
        "catalog": catalog.planner_context([], concept_names=list(catalog.concepts)),
        "maximum_steps": 6, "maximum_rows": 100,
    }


def risk(context):
    return next(c for c in context["catalog"]["concepts"] if c["concept"] == "risk_scores")


def details(operation):
    value = {
        "filters": [{"field": "user", "operator": "equals", "value_json": '"user12"'}],
        "time_range_days": 30, "limit": 5, "order_by": [],
    }
    if operation == "records":
        value["fields"] = ["user", "risk_score"]
        value["order_by"] = [{"field": "risk_score", "direction": "descending"}]
    else:
        value.update(metrics=["maximum_risk_score"], dimensions=["user"])
        if operation == "trend":
            value["time_dimension"] = "event_date"
    return value


@pytest.mark.parametrize("operation", list(QueryOperation))
def test_sdk_schema_enforces_shape_for_every_catalog_concept(context, operation):
    _transformers.t_schema(None, outline_contract(context))
    for concept in context["catalog"]["concepts"]:
        if operation == QueryOperation.TREND and "event_date" not in concept["dimensions"]:
            continue
        schema = _transformers.t_schema(None, detail_contract(concept, operation, 100))
        if operation == QueryOperation.RECORDS:
            assert "metrics" not in schema.properties
            assert schema.properties["fields"].min_items == 1
        else:
            assert "metrics" in schema.required
            assert schema.properties["metrics"].min_items == 1
            assert set(schema.properties["metrics"].items.enum) == set(concept["metrics"])
        if operation == QueryOperation.TREND:
            assert "time_dimension" in schema.required
            assert schema.properties["time_dimension"].enum == ["event_date"]


@pytest.mark.parametrize("operation", ["aggregate", "rank", "trend"])
@pytest.mark.parametrize("metrics", [None, [], ["risk_score"], ["invented_metric"]])
def test_invalid_metrics_cannot_form_generated_details(context, operation, metrics):
    value = details(operation)
    if metrics is None:
        del value["metrics"]
    else:
        value["metrics"] = metrics
    with pytest.raises(ValidationError):
        detail_contract(risk(context), QueryOperation(operation), 100).model_validate(value)


def adapter(responses):
    client = GeminiClient.__new__(GeminiClient)
    client._types = types
    client._model = "gemini-2.5-flash"
    generate = AsyncMock(side_effect=[
        SimpleNamespace(parsed=None, text=json.dumps(value)) for value in responses
    ])
    client._client = SimpleNamespace(models=SimpleNamespace(generate_content=generate))
    return client, generate


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["records", "aggregate", "rank", "trend"])
async def test_adapter_preserves_constraints_and_uses_selected_schema(context, operation):
    outline = {"objective": "Inspect user12", "steps": [{
        "step_id": "risk", "purpose": "Inspect user12", "concept": "risk_scores",
        "operation": operation,
    }]}
    client, generate = adapter([outline, details(operation)])
    prompt = "Inspect user12, last 30 days, limit 5; preserve all constraints"
    result = await client.generate_structured(
        system_instruction="Plan", prompt=prompt, response_model=AnalysisPlan,
        plan_context=context,
    )
    step = result.steps[0]
    assert step.filters[0].value == "user12"
    assert step.time_range_days == 30
    assert step.limit == 5
    assert step.metrics == ([] if operation == "records" else ["maximum_risk_score"])
    if operation == "records":
        assert step.order_by[0].field == "risk_score"
        assert step.dimensions == []
    if operation == "trend":
        assert step.dimensions == ["event_date", "user"]
    _, _, _, validator, compiler = dependencies()
    users = validator.validate(result, "analyst@example.com")
    sql = compiler.compile(step, users).sql
    assert ("MAX(" in sql) == (operation != "records")
    assert ("GROUP BY" in sql) == (operation != "records")
    assert "@start_date" in sql
    assert generate.await_count == 2
    assert all(prompt in call.kwargs["contents"] for call in generate.call_args_list)
    schema = generate.call_args.kwargs["config"].response_schema.model_json_schema()
    assert ("metrics" in schema["required"]) == (operation != "records")


@pytest.mark.asyncio
async def test_missing_metric_fails_without_injecting_a_default(context):
    outline = {"objective": "Rank users", "steps": [{
        "step_id": "risk", "purpose": "Rank users", "concept": "risk_scores",
        "operation": "rank",
    }]}
    bad = details("rank")
    bad["metrics"] = []
    client, generate = adapter([outline, bad])
    with pytest.raises(ModelOutputError, match="metrics"):
        await client.generate_structured(
            system_instruction="Plan", prompt="Rank users", response_model=AnalysisPlan,
            plan_context=context,
        )
    assert generate.await_count == 2
