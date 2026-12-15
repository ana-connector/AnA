"""AI Route's OpenAI-compatible model catalog and OpenCode provider config."""

import hashlib
import json
import logging
import os
import time
from typing import AsyncIterator, Optional
from urllib.request import Request, urlopen

from packages.adapters.base import AdapterEvent
from packages.adapters.opencode import OpenCodeAdapter

logger = logging.getLogger(__name__)
DEFAULT_BASE_URL = "https://aiapi.hoj.kr/api/v1"
MODEL_TTL_SECONDS = 600
_models_cache: dict[str, tuple[float, tuple[dict, ...]]] = {}


class AiRouteAdapter(OpenCodeAdapter):
    """Reuse OpenCode's tools and sessions without inventing dollar prices."""

    def __init__(self, *args, catalog_models: tuple[dict, ...] = (), **kwargs):
        super().__init__(*args, **kwargs)
        self.catalog_models = catalog_models

    def select_model(self, requested: Optional[str]) -> None:
        self.model = model_for_account(requested, self.catalog_models)

    async def run_stream(
        self, prompt: str, session_id: Optional[str] = None
    ) -> AsyncIterator[AdapterEvent]:
        async for event in super().run_stream(prompt, session_id):
            if event.type == "error" and "model_not_in_plan" in (
                event.text + repr(event.raw or {})
            ):
                _models_cache.clear()
            if event.type == "result":
                # AI Route bills in credits, not the local OpenCode price table.
                event.cost_usd = None
            yield event


def base_url() -> str:
    return (os.environ.get("AI_ROUTE_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")


def api_key(env: dict[str, str]) -> str:
    key = env.get("AI_ROUTE_API_KEY", "").strip()
    if not key:
        raise RuntimeError("AI_ROUTE_API_KEY is not set; cannot build the AI Route adapter")
    return key


def _get_json(path: str, key: str) -> dict:
    request = Request(
        f"{base_url()}/{path}",
        headers={
            "Authorization": f"Bearer {key}",
            "Accept": "application/json",
            # Cloudflare blocks urllib's default Python-urllib signature with
            # 1010 even when the key is valid; a named client is accepted.
            "User-Agent": "AnA/0.2",
        },
    )
    with urlopen(request, timeout=8) as response:
        return json.load(response)


def available_models(key: str) -> tuple[dict, ...]:
    """Only chat models this account can use, in the server's order."""
    cache_key = hashlib.sha256(f"{base_url()}\0{key}".encode()).hexdigest()
    cached = _models_cache.get(cache_key)
    if cached and time.monotonic() - cached[0] < MODEL_TTL_SECONDS:
        return cached[1]
    try:
        data = _get_json("models", key).get("data", [])
        models = tuple(
            model for model in data
            if isinstance(model, dict)
            and isinstance(model.get("id"), str)
            and model["id"]
            and model.get("chat") is not False
        )
        _models_cache[cache_key] = (time.monotonic(), models)
        return models
    except Exception:  # noqa: BLE001 - keep a last-known list during an outage
        logger.info("AI Route model discovery failed", exc_info=True)
        return cached[1] if cached else ()


def model_for_account(requested: Optional[str], models: tuple[dict, ...]) -> str:
    """Use the account catalog instead of assuming the plan includes auto."""
    ids = [item["id"] for item in models]
    model_id = (requested or "").removeprefix("airoute/")
    if ids and model_id not in ids:
        model_id = "auto" if "auto" in ids else ids[0]
    return f"airoute/{model_id or 'auto'}"


def provider_config(models: tuple[dict, ...]) -> dict:
    entries = {}
    for model in models:
        model_id = model["id"]
        entry: dict = {"name": model.get("name") or model_id}
        context = model.get("context_length")
        output = model.get("max_output")
        if isinstance(context, int) and context > 0 and isinstance(output, int) and output > 0:
            entry["limit"] = {"context": context, "output": output}
        entries[model_id] = entry
    return {
        "airoute": {
            "name": "AI Route",
            "env": ["AI_ROUTE_API_KEY"],
            "package": "@opencode/ai/providers/openai-compatible",
            "settings": {"baseURL": base_url(), "apiKey": "{env:AI_ROUTE_API_KEY}"},
            "models": entries,
        }
    }
