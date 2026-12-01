from dataclasses import dataclass
from typing import Any

from mediaforge.config import get_settings
from mediaforge.models.job import BatchSubmitPayload, generation_slots


@dataclass
class TokenUsage:
    model: str
    prompt_tokens: int
    completion_tokens: int


class CostTracker:
    MODEL_RATES = {
        "google/gemini-3.1-flash-image": {"per_image": 0.04},
        "openai/gpt-image-2": {"per_image": 0.03},
        "qwen/qwen-image-3-pro": {"per_image": 0.03},
        "openai/gpt-4o-mini": {"prompt_per_million": 0.15, "completion_per_million": 0.60},
        "google/veo-3.1": {"per_video": 0.35},
        "bytedance/seedance-2.0": {"per_video": 0.25},
    }

    def __init__(self):
        settings = get_settings()
        self.project = settings.langsmith_project
        self.client = None
        if settings.langsmith_api_key:
            try:
                from langsmith import Client
                self.client = Client(
                    api_key=settings.langsmith_api_key,
                    api_url=settings.langsmith_endpoint,
                )
            except Exception:
                pass

    def estimate_cost(self, usage: TokenUsage | dict) -> float:
        if isinstance(usage, TokenUsage):
            rates = self.MODEL_RATES.get(usage.model, {})
            return rates.get("per_image", rates.get("per_video", 0.0))
        model = usage.get("model", "")
        count = usage.get("count", 1)
        rates = self.MODEL_RATES.get(model, {})
        if "prompt_per_million" in rates:
            prompt_cost = usage.get("prompt_tokens", 0) * rates["prompt_per_million"] / 1_000_000
            completion_cost = usage.get("completion_tokens", 0) * rates["completion_per_million"] / 1_000_000
            return prompt_cost + completion_cost
        unit_cost = rates.get("per_image", rates.get("per_video", 0.0))
        return unit_cost * count

    async def record(self, tenant_id: str, job_id: str, usages: list[Any]):
        total = sum(self.estimate_cost(u) for u in usages)
        if self.client is None:
            return
        try:
            self.client.create_run(
                name="batch_cost",
                run_type="chain",
                project_name=self.project,
                inputs={"tenant_id": tenant_id, "job_id": job_id},
                outputs={"estimated_cost_usd": total},
            )
        except Exception:
            pass


def image_cost_estimate(payload: BatchSubmitPayload, model_id: str, *, custom: bool = False) -> dict:
    slots = 0
    extra_attempts = 0
    for sku in payload.skus:
        planned = len(generation_slots(sku.target_platforms, sku.output_types, sku.skipped_image_slots))
        slots += planned
        # A staged retry fabricates a reference and then generates the final output.
        extra_attempts += planned * sku.quality_retries * 2
    unit = None if custom else CostTracker.MODEL_RATES.get(model_id, {}).get("per_image")
    attempts = slots + extra_attempts
    return {
        "currency": "USD", "model_id": model_id, "slots": slots, "maximum_image_calls": attempts,
        "minimum_usd": round(slots * unit, 6) if unit is not None else None,
        "maximum_usd": round(attempts * unit, 6) if unit is not None else None,
        "maximum_output_audits": slots + extra_attempts // 2,
    }
