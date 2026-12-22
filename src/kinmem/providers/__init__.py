"""Direct provider adapters: a ready `ModelGateway` for DeepSeek, Gemini and OpenRouter.

Install with `pip install "kinmem[providers]"` (adds aiohttp). The core library never
imports this package; import it explicitly:

    from kinmem.providers import from_env
    gateway = from_env()          # reads DEEPSEEK_API_KEY / GEMINI_API_KEY / OPENROUTER_API_KEY
    stores = QueryMemoryStores(gateway, profile_store)

Each model class has its own route (provider, model, reasoning level, reasoning reserve);
see MEASURED_ROUTES and docs/MODELS.md.
"""

from .adapter import DEFAULT_TIMEOUT, Adapter, Answer, Route
from .deepseek import DeepSeek
from .gateway import ADAPTERS, MEASURED_ROUTES, OPENROUTER_ROUTES, ProviderGateway, from_env
from .gemini import Gemini
from .openrouter import OpenRouter

__all__ = [
    "ADAPTERS", "Adapter", "Answer", "DEFAULT_TIMEOUT", "DeepSeek", "Gemini", "MEASURED_ROUTES",
    "OPENROUTER_ROUTES", "OpenRouter", "ProviderGateway", "Route", "from_env",
]
