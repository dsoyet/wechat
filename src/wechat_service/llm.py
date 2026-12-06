import asyncio
import json
from typing import NamedTuple, Protocol

import httpx

from .config import AIConfig, secret


class ModelError(Exception):
    pass


class Completion(NamedTuple):
    text: str
    tokens: int | None


class Provider(Protocol):
    async def complete(self, model: str, messages: list[dict[str, str]]) -> Completion: ...


class OpenAICompatible:
    def __init__(self, http: httpx.AsyncClient, config: AIConfig):
        self.http = http
        self.config = config
        self.slots = asyncio.Semaphore(config.concurrency)

    async def complete(self, model, messages):
        config = self.config
        payload = {"model": model, "messages": messages, "max_tokens": config.max_tokens, "stream": config.stream}
        if config.stream:
            payload["stream_options"] = {"include_usage": True}
        headers = {"Authorization": f"Bearer {secret(config.key_file)}"}
        async with self.slots, asyncio.timeout(config.timeout):
            for attempt in range(3):
                try:
                    async with self.http.stream("POST", config.base_url.rstrip("/") + "/chat/completions",
                                                json=payload, headers=headers, follow_redirects=False) as response:
                        if response.status_code in (429, 502, 503, 504) and attempt < 2:
                            pass
                        elif not response.is_success:
                            raise ModelError(f"llm_http_{response.status_code}")
                        elif config.stream:
                            return await self.stream(response)
                        else:
                            body = json.loads(await response.aread())
                            return self.extract(body)
                except (httpx.ConnectError, httpx.ConnectTimeout):
                    if attempt == 2:
                        raise ModelError("llm_connect_error") from None
                except (httpx.TransportError, ValueError, KeyError, IndexError, TypeError):
                    raise ModelError("llm_response_error") from None
                await asyncio.sleep(2 ** attempt)
        raise ModelError("llm_unavailable")

    @staticmethod
    def usage(payload):
        amount = (payload.get("usage") or {}).get("total_tokens")
        return amount if type(amount) is int and amount >= 0 else None

    @classmethod
    def extract(cls, payload):
        text = payload["choices"][0]["message"].get("content")
        if not isinstance(text, str) or not text.strip():
            raise ModelError("llm_empty_reply")
        return Completion(text, cls.usage(payload))

    @classmethod
    async def stream(cls, response):
        tokens = None
        chunks = []
        complete = False
        async for line in response.aiter_lines():
            if not line.startswith("data:"):
                continue
            value = line[5:].strip()
            if value == "[DONE]":
                complete = True
                break
            data = json.loads(value)
            tokens = cls.usage(data) if data.get("usage") else tokens
            for choice in data.get("choices", []):
                text = choice.get("delta", {}).get("content")
                if text:
                    chunks.append(text)
        if not complete or not chunks:
            raise ModelError("llm_incomplete_stream")
        return Completion("".join(chunks), tokens)
