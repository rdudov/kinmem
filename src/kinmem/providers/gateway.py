"""Model classes to providers: the route table, the measured presets and the one factory that reads keys."""

from __future__ import annotations

import os
from dataclasses import replace
from typing import Mapping, Optional

import aiohttp

from ..contracts import MODEL_CLASSES, READER, SERVICE, STRONG, WRITER, EventSink, ModelCall, ModelReply, no_events
from .adapter import DEFAULT_TIMEOUT, Adapter, Route
from .deepseek import DeepSeek
from .gemini import Gemini
from .openrouter import OpenRouter

ADAPTERS: dict[str, type[Adapter]] = {"deepseek": DeepSeek, "gemini": Gemini, "openrouter": OpenRouter}

# The measured route (docs/MODELS.md), called directly. Each class has its own model:
# a fast structured-output model selects, a cheap reasoning model writes, a long-context
# model reads search hits, a strong model compacts stories.
# The library's WRITER (6,096 / 12,000) and READER (5,096) budgets already include reasoning
# headroom, as in the measured run, so their reserve is 0. Compaction was not measured; its
# 16,000-token budget gets the same 4,096 reserve the original service gave thinking models.
MEASURED_ROUTES: Mapping[str, Route] = {
    SERVICE: Route("gemini", "gemini-3.1-flash-lite", reasoning="minimal"),
    WRITER: Route("deepseek", "deepseek-flash", reasoning="low"),
    READER: Route("gemini", "gemini-4-hydrogen", reasoning="low"),
    STRONG: Route("gemini", "gemini-4-neon", reasoning="low", reserve_tokens=4096),
}

# The same models through OpenRouter, for a host with only an OpenRouter key.
# deepseek-v4.1-flash-1214 is the build DeepSeek serves as `deepseek-flash`.
OPENROUTER_ROUTES: Mapping[str, Route] = {
    SERVICE: Route("openrouter", "google/gemini-3.1-flash-lite", reasoning="minimal"),
    WRITER: Route("openrouter", "deepseek/deepseek-v4.1-flash-1214", reasoning="low"),
    READER: Route("openrouter", "google/gemini-4-hydrogen", reasoning="low"),
    STRONG: Route("openrouter", "google/gemini-4-neon", reasoning="low", reserve_tokens=4096),
}


class ProviderGateway:
    """A `ModelGateway` that sends each call to the route of its model class."""

    def __init__(self, routes: Mapping[str, Route], adapters: Mapping[str, Adapter]):
        missing = MODEL_CLASSES - routes.keys()
        if missing:
            raise ValueError(f"no route for model classes {sorted(missing)}")
        unknown = {route.provider for route in routes.values()} - adapters.keys()
        if unknown:
            raise ValueError(f"no adapter for providers {sorted(unknown)}")
        self.routes = dict(routes)
        self.adapters = dict(adapters)

    async def complete(self, call: ModelCall) -> ModelReply:
        route = self.routes[call.model_class]
        return await self.adapters[route.provider].complete(call, route)


def from_env(environ: Optional[Mapping[str, str]] = None, *, routes: Optional[Mapping[str, Route]] = None,
             session: Optional[aiohttp.ClientSession] = None, default_timeout: float = DEFAULT_TIMEOUT,
             events: EventSink = no_events) -> ProviderGateway:
    """Build a gateway from API keys and optional model overrides. The only reader of the environment.

    Keys: DEEPSEEK_API_KEY, GEMINI_API_KEY, OPENROUTER_API_KEY. Without `routes`, the
    direct MEASURED_ROUTES are used when both DEEPSEEK_API_KEY and GEMINI_API_KEY are set,
    otherwise OPENROUTER_ROUTES when OPENROUTER_API_KEY is set.
    Model overrides keep the class's provider, reasoning level and reserve:
    KINMEM_SERVICE_MODEL, KINMEM_WRITER_MODEL, KINMEM_READER_MODEL, KINMEM_STRONG_MODEL.
    Raises ValueError naming the missing key.
    """
    env = os.environ if environ is None else environ
    keys = {
        "deepseek": env.get("DEEPSEEK_API_KEY"),
        "gemini": env.get("GEMINI_API_KEY"),
        "openrouter": env.get("OPENROUTER_API_KEY"),
    }
    if routes is None:
        if keys["deepseek"] and keys["gemini"]:
            routes = MEASURED_ROUTES
        elif keys["openrouter"]:
            routes = OPENROUTER_ROUTES
        else:
            raise ValueError("set DEEPSEEK_API_KEY and GEMINI_API_KEY, or OPENROUTER_API_KEY")
    overrides = {
        SERVICE: env.get("KINMEM_SERVICE_MODEL"),
        WRITER: env.get("KINMEM_WRITER_MODEL"),
        READER: env.get("KINMEM_READER_MODEL"),
        STRONG: env.get("KINMEM_STRONG_MODEL"),
    }
    routes = {cls: replace(route, model=overrides.get(cls) or route.model) for cls, route in routes.items()}
    names = {"deepseek": "DEEPSEEK_API_KEY", "gemini": "GEMINI_API_KEY", "openrouter": "OPENROUTER_API_KEY"}
    adapters = {}
    for provider in sorted({route.provider for route in routes.values()}):
        if provider not in ADAPTERS:
            raise ValueError(f"unknown provider {provider!r}")
        if not keys[provider]:
            raise ValueError(f"{names[provider]} is not set")
        adapters[provider] = ADAPTERS[provider](keys[provider], session=session,
                                                default_timeout=default_timeout, events=events)
    return ProviderGateway(routes, adapters)
