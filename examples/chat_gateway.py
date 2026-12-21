"""Optional adapter for a Chat Completions endpoint with JSON schema support."""

import asyncio
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from openai import APIError, AsyncOpenAI

from kinmem import MODEL_CLASSES, ModelCall, ModelReply, QueryMemoryStores
from quickstart import create_profile


class ChatGateway:
    def __init__(self, client: AsyncOpenAI, models: dict[str, str]):
        self.client = client
        self.models = models

    async def complete(self, call: ModelCall) -> ModelReply:
        messages = []
        if call.system_prompt:
            messages.append({"role": "system", "content": call.system_prompt})
        messages.append({"role": "user", "content": call.prompt})
        options = {}
        if call.temperature is not None:
            options["temperature"] = call.temperature
        if call.json_schema is not None:
            options["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": call.purpose, "schema": call.json_schema, "strict": False},
            }
        try:
            async with asyncio.timeout(call.timeout or 120):
                response = await self.client.chat.completions.create(
                    model=self.models[call.model_class],
                    messages=messages,
                    max_completion_tokens=call.max_tokens,
                    **options,
                )
        except (APIError, TimeoutError):
            return ModelReply("")
        if not response.choices:
            return ModelReply("")
        message = response.choices[0].message
        return ModelReply("" if message.refusal else (message.content or ""))


async def main():
    # Override individual roles (e.g. KINMEM_READER_MODEL) when your endpoint offers several models.
    default = os.environ["KINMEM_MODEL"]
    models = {role: os.getenv(f"KINMEM_{role.upper()}_MODEL", default) for role in MODEL_CLASSES}
    async with AsyncOpenAI(max_retries=0) as client:
        with TemporaryDirectory() as folder:
            path = Path(folder) / "profile.json"
            create_profile(path, {"id": 1, "role": "user", "timestamp": "2026-03-04",
                                  "content": "Please call me Sam."})
            stores = QueryMemoryStores(ChatGateway(client, models), user_store_paths={"u1": str(path)})
            result = await stores.for_user("u1").synthesize("What should you call me?", "u1")
            if result.path != "synthesized":
                raise RuntimeError(f"Check endpoint and model options ({result.fallback_reason})")
            print(result.context)


if __name__ == "__main__":
    asyncio.run(main())
