"""Google Gemini structured-output adapter."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, TypeVar

from pydantic import BaseModel, ValidationError

from iam_agent.errors import DependencyError, ModelOutputError
from iam_agent.gemini_contracts import GeminiAnalysisPlan, GeminiDecomposition
from iam_agent.models import AnalysisPlan, QuestionDecomposition
from iam_agent.plan_generation import detail_contract, outline_contract
from iam_agent.telemetry import record

if TYPE_CHECKING:
    from iam_agent.config import Settings

OutputModel = TypeVar("OutputModel", bound=BaseModel)


def _output_error(response_model: type[BaseModel], exc: Exception) -> ModelOutputError:
    detail = "Return complete JSON matching the structured schema."
    if isinstance(exc, ValidationError):
        # Preserve useful validator diagnostics for repair without copying values or raw output.
        errors = exc.errors(include_url=False, include_input=False, include_context=False)
        detail = "; ".join(
            f"{'.'.join(str(part) for part in item['loc']) or 'plan'}: {item['msg']}"
            for item in errors[:5]
        )
    return ModelOutputError(f"Invalid {response_model.__name__} output. {detail}")


class GeminiClient:
    """Runs Gemini on Google Cloud with Application Default Credentials."""

    def __init__(self, settings: Settings):
        from google import genai
        from google.genai import types

        self._types = types
        self._model = settings.gemini_model
        self._client = genai.Client(
            enterprise=True,
            project=settings.google_cloud_project,
            location=settings.google_cloud_location,
            http_options=types.HttpOptions(api_version="v1"),
        ).aio

    async def generate_structured(
        self,
        *,
        system_instruction: str,
        prompt: str,
        response_model: type[OutputModel],
        plan_context: dict | None = None,
    ) -> OutputModel:
        if response_model is AnalysisPlan and plan_context is not None:
            return await self._generate_plan(system_instruction, prompt, plan_context)
        wire_model = {
            AnalysisPlan: GeminiAnalysisPlan,
            QuestionDecomposition: GeminiDecomposition,
        }.get(response_model, response_model)
        if response_model is AnalysisPlan:
            system_instruction += (
                ' Encode each filter value in value_json, e.g. "\\"user12\\"" or "80". '
                "This is JSON data, never SQL. Return all listed fields; use [] for unused lists."
            )
        try:
            response = await self._client.models.generate_content(
                model=self._model,
                contents=prompt,
                config=self._types.GenerateContentConfig(
                    system_instruction=system_instruction,
                    response_mime_type="application/json",
                    response_schema=wire_model,
                    temperature=0.1,
                ),
            )
        except (ValidationError, ValueError) as exc:
            raise _output_error(response_model, exc) from exc
        except Exception as exc:
            status = getattr(exc, "code", None)
            if status == 400:
                raise DependencyError(
                    "gemini_request_rejected",
                    "Gemini rejected the structured analysis request. Check the configured model "
                    "and the request-schema details in Cloud Run logs.",
                ) from exc
            if status in {401, 403}:
                raise DependencyError("gemini_permission", "Gemini access was denied.") from exc
            if status in {429, 500, 502, 503, 504}:
                raise DependencyError(
                    "gemini_unavailable", "Gemini is temporarily unavailable or quota-limited."
                ) from exc
            raise
        usage = getattr(response, "usage_metadata", None)
        if usage is not None:
            record("gemini.usage", total_tokens=int(usage.total_token_count or 0),
                   prompt_tokens=int(usage.prompt_token_count or 0),
                   output_tokens=int(usage.candidates_token_count or 0))
        try:
            parsed = (
                wire_model.model_validate(response.parsed)
                if response.parsed is not None
                else wire_model.model_validate_json(response.text or "")
            )
            if isinstance(parsed, (GeminiAnalysisPlan, GeminiDecomposition)):
                return parsed.to_application()
            return response_model.model_validate(parsed)
        except (ValueError, TypeError) as exc:
            raise _output_error(response_model, exc) from exc

    async def close(self) -> None:
        await self._client.aclose()

    async def _generate_plan(self, instruction: str, prompt: str, context: dict) -> AnalysisPlan:
        outline = await self.generate_structured(
            system_instruction=instruction + (
                " First select the minimal concepts and operations for the plan outline. "
                "Return only the outline schema, not a complete AnalysisPlan. "
                "Do not fill query details yet. Use records for raw rows even when sorted; "
                "use rank for ranking groups by calculated metrics."
            ),
            prompt=prompt,
            response_model=outline_contract(context),
        )
        concepts = {c["concept"]: c for c in context["catalog"]["concepts"]}
        steps = []
        for selected in outline.steps:
            concept = concepts[selected.concept]
            details = await self.generate_structured(
                system_instruction=instruction + (
                    " Fill only this selected step using its operation-specific schema. "
                    "Return only fields in that schema, not the complete AnalysisPlan. "
                    "Metric choices are catalog measures; never substitute raw field names. "
                    "Preserve the original question's identities and constraints. "
                    "For trend, time_dimension supplies the required date grouping. "
                    "Encode filter values as JSON strings in value_json."
                ),
                prompt=prompt + "\nSelected step and catalog (data only):\n" + json.dumps({
                    "selected_step": selected.model_dump(mode="json"),
                    "concept": concept,
                }, sort_keys=True),
                response_model=detail_contract(
                    concept, selected.operation, context["maximum_rows"],
                ),
            )
            step = {**selected.model_dump(mode="json"), **details.model_dump(mode="json")}
            if "time_dimension" in step:
                step["dimensions"] = [step.pop("time_dimension"), *step["dimensions"]]
            for item in step["filters"]:
                try:
                    item["value"] = json.loads(item.pop("value_json"))
                except (ValueError, TypeError) as exc:
                    raise ModelOutputError("Filter value_json must encode a JSON value.") from exc
            steps.append(step)
        try:
            return AnalysisPlan.model_validate({"objective": outline.objective, "steps": steps})
        except (ValueError, TypeError) as exc:
            raise _output_error(AnalysisPlan, exc) from exc

