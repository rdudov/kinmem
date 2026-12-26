"""DeepSeek Chat Completions (https://api-docs.deepseek.com)."""

from __future__ import annotations

from ..contracts import ModelCall
from .adapter import Adapter, Answer, Route, chat_messages, first_choice


class DeepSeek(Adapter):
    """`reasoning` becomes `reasoning_effort` with thinking on; "none" turns thinking off.

    DeepSeek's `response_format` accepts only `text` and `json_object`, not a JSON schema,
    so `ModelCall.json_schema` is not sent. The library parses JSON replies itself.
    """

    name = "deepseek"
    base_url = "https://api.deepseek.com"
    stop = frozenset({"stop"})
    length = "length"

    def url(self, route: Route) -> str:
        return f"{self.base_url}/chat/completions"

    def headers(self) -> dict:
        return {"Authorization": f"Bearer {self.api_key}"}

    def body(self, call: ModelCall, route: Route) -> dict:
        body = {"model": route.model, "messages": chat_messages(call),
                "max_tokens": call.max_tokens + route.reserve_tokens, "stream": False}
        if route.reasoning == "none":
            body["thinking"] = {"type": "disabled"}
        elif route.reasoning is not None:
            body["thinking"] = {"type": "enabled"}
            body["reasoning_effort"] = route.reasoning
        if call.temperature is not None:
            body["temperature"] = call.temperature   # DeepSeek ignores it while thinking
        return body

    def parse(self, body: dict) -> Answer:
        choice, message = first_choice(body)
        finish_reason = choice.get("finish_reason")
        refused = "content_filter" if finish_reason == "content_filter" else (
            "refusal" if message.get("refusal") else None)
        if finish_reason == "insufficient_system_resource":
            return Answer("", finish_reason, body.get("usage") or {}, "provider_unavailable", error_status=503)
        return Answer(message.get("content") or "", finish_reason, body.get("usage") or {}, refused)
