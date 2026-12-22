"""Google Gemini native `generateContent` (https://ai.google.dev/api/generate-content)."""

from __future__ import annotations

from ..contracts import ModelCall
from .adapter import Adapter, Answer, Route


class Gemini(Adapter):
    """`reasoning` becomes `thinkingConfig.thinkingLevel` (upper case).

    `maxOutputTokens` counts thinking together with the answer. A JSON schema is sent as
    `responseJsonSchema` with `responseMimeType: application/json`: that field takes JSON
    Schema as the library writes it (`additionalProperties`, `required`), unlike the older
    OpenAPI-subset `responseSchema`. Thought parts are left out of the reply.
    """

    name = "gemini"
    base_url = "https://generativelanguage.googleapis.com/v1beta"
    stop = frozenset({"STOP"})
    length = "MAX_TOKENS"

    def url(self, route: Route) -> str:
        return f"{self.base_url}/models/{route.model}:generateContent"

    def headers(self) -> dict:
        return {"x-goog-api-key": self.api_key}

    def body(self, call: ModelCall, route: Route) -> dict:
        config = {"maxOutputTokens": call.max_tokens + route.reserve_tokens}
        if call.temperature is not None:
            config["temperature"] = call.temperature
        if route.reasoning is not None:
            config["thinkingConfig"] = {"thinkingLevel": route.reasoning.upper()}
        if call.json_schema is not None:
            config.update(responseMimeType="application/json", responseJsonSchema=call.json_schema)
        body = {"contents": [{"role": "user", "parts": [{"text": call.prompt}]}], "generationConfig": config}
        if call.system_prompt:
            body["systemInstruction"] = {"parts": [{"text": call.system_prompt}]}
        return body

    def parse(self, body: dict) -> Answer:
        usage = body.get("usageMetadata") or {}
        blocked = (body.get("promptFeedback") or {}).get("blockReason")
        if blocked:
            return Answer("", None, usage, f"prompt_blocked:{blocked}")
        candidates = body.get("candidates")
        if not isinstance(candidates, list) or not candidates or not isinstance(candidates[0], dict):
            return Answer("", None, usage, "no_candidates")
        candidate = candidates[0]
        parts = (candidate.get("content") or {}).get("parts") or []
        text = "".join(str(part.get("text", "")) for part in parts
                       if isinstance(part, dict) and not part.get("thought"))
        return Answer(text, candidate.get("finishReason"), usage)
