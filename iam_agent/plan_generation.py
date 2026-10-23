"""Catalog-derived generation contracts, selected before filling query details."""

from typing import Literal

from pydantic import BaseModel, Field, create_model

from iam_agent.errors import ModelOutputError
from iam_agent.gemini_contracts import GeminiFilter
from iam_agent.models import QueryOperation, SortDirection


def choices(names):
    values = tuple(dict.fromkeys(names))
    if not values:
        raise ModelOutputError("The catalog has no choices for this required query field.")
    return Literal[values]


def outline_contract(context: dict) -> type[BaseModel]:
    catalog = context["catalog"]
    step = create_model(
        "PlanOutlineStep",
        step_id=(str, ...),
        purpose=(str, ...),
        concept=(choices(c["concept"] for c in catalog["concepts"]), ...),
        operation=(QueryOperation, ...),
    )
    return create_model(
        "PlanOutline",
        objective=(str, ...),
        steps=(list[step], Field(min_length=1, max_length=min(context["maximum_steps"], 8))),
    )


def detail_contract(concept: dict, operation: QueryOperation, maximum_rows: int) -> type[BaseModel]:
    """A small schema for one selected concept/operation, never a union of all concepts."""
    filter_names = concept.get("filterable_fields", [])
    filter_type = (
        create_model("PlanFilter", __base__=GeminiFilter, field=(choices(filter_names), ...))
        if filter_names else GeminiFilter
    )
    definition = {
        "filters": (list[filter_type], Field(max_length=12 if filter_names else 0)),
        "time_range_days": (int | None, Field(ge=1)),
        "limit": (int, Field(ge=1, le=maximum_rows)),
    }
    if operation == QueryOperation.RECORDS:
        fields = concept.get("selectable_fields", {})
        definition["fields"] = (list[choices(fields)], Field(min_length=1, max_length=20))
        sort_names = list(fields)
    else:
        metrics = concept.get("metrics", {})
        definition["metrics"] = (list[choices(metrics)], Field(min_length=1, max_length=10))
        dimensions = list(concept.get("dimensions", {}))
        if operation == QueryOperation.TREND:
            if "event_date" not in dimensions:
                raise ModelOutputError("The selected concept does not support daily trends.")
            # A required scalar makes the time grouping structural, without unsupported contains.
            definition["time_dimension"] = (Literal["event_date"], ...)
            dimensions.remove("event_date")
        definition["dimensions"] = (
            list[choices(dimensions)] if dimensions else list[str],
            Field(max_length=(9 if operation == QueryOperation.TREND else 10) if dimensions else 0),
        )
        sort_names = list(metrics) + list(concept.get("dimensions", {}))
    sort = create_model(
        "PlanSort", field=(choices(sort_names), ...), direction=(SortDirection, ...),
    )
    definition["order_by"] = (list[sort], Field(max_length=5))
    return create_model("PlanDetails", **definition)
