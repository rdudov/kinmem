"""OpenRouter Chat Completions (https://openrouter.ai/docs/api/reference/overview)."""

from __future__ import annotations

from ..contracts import ModelCall
from .adapter import Adapter, Answer, Route, chat_messages, first_choice


class OpenRouter(Adapter):
    """`reasoning` becomes `reasoning.effort` with the reasoning text excluded from the reply.

    Requests are pinned: `provider.allow_fallbacks` is false and `require_parameters` is
    true, so a call is served only by an endpoint that honours the reasoning level, the
    token limit and the schema, and fails (empty reply) rather than silently dropping them.
    A JSON schema is sent as a non-strict `response_format.json_schema`: strict mode would
    require every property, and the library's selection schema has optional ones.
    """

    name = "openrouter"
    base_url = "https://openrouter.ai/api/v1"
    stop = frozenset({"stop"})
    length = "length"

    def url(self, route: Route) -> str:
        return f"{self.base_url}/chat/completions"

    def headers(self) -> dict:
        return {"Authorization": f"Bearer {self.api_key}"}

    def body(self, call: ModelCall, route: Route) -> dict:
        body = {"model": route.model, "messages": chat_messages(call),
                "max_tokens": call.max_tokens + route.reserve_tokens,
                "provider": {"allow_fallbacks": False, "require_parameters": True}}
        if route.reasoning is not None:
            body["reasoning"] = {"effort": route.reasoning, "exclude": True}
        if call.temperature is not None:
            body["temperature"] = call.temperature
        if call.json_schema is not None:
            body["response_format"] = {"type": "json_schema", "json_schema": {
                "name": call.purpose, "strict": False, "schema": call.json_schema}}
        return body

    def parse(self, body: dict) -> Answer:
        usage = body.get("usage") or {}
        # OpenRouter can report a failure in a 200 body, at the top or on the choice.
        if isinstance(body.get("error"), dict):
            return _reported_error(body["error"], usage)
        choice, message = first_choice(body)
        if isinstance(choice.get("error"), dict):
            return _reported_error(choice["error"], usage, choice.get("finish_reason"))
        finish_reason = choice.get("finish_reason")
        refused = "content_filter" if finish_reason == "content_filter" else (
            "refusal" if message.get("refusal") else None)
        return Answer(message.get("content") or "", finish_reason, usage, refused)


def _reported_error(error: dict, usage: dict, finish_reason: str | None = None) -> Answer:
    code = error.get("code")
    return Answer("", finish_reason, usage, "provider_error",
                  error_status=code if type(code) is int else None)
