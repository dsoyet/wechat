import asyncio
import json

import httpx
import pytest
from test_core import binding, inbound, private_file

from wechat_service.agent import Agent, day_utc
from wechat_service.config import Config
from wechat_service.llm import Completion, OpenAICompatible
from wechat_service.store import Store


@pytest.mark.parametrize("stream", [False, True])
def test_model_content_and_usage_never_include_reasoning(tmp_path, stream):
    async def run():
        config = Config(ai={"key_file": private_file(tmp_path / "model", "TEST-LLM"), "models": ["configured"],
                            "stream": stream})
        seen = []

        def mock(request):
            data = json.loads(request.content)
            seen.append(data["model"])
            assert request.headers["authorization"] == "Bearer TEST-LLM"
            if stream:
                events = [{"choices": [{"delta": {"reasoning_content": "hidden"}}]},
                          {"choices": [{"delta": {"content": "可见"}}]},
                          {"choices": [], "usage": {"total_tokens": 32}}]
                return httpx.Response(200, text="\n\n".join("data: " + json.dumps(e) for e in events)
                                      + "\n\ndata: [DONE]\n\n")
            return httpx.Response(200, json={"choices": [{"message": {
                "reasoning_content": "hidden", "content": "可见",
            }}], "usage": {"total_tokens": 32}})

        async with httpx.AsyncClient(transport=httpx.MockTransport(mock)) as http:
            provider = OpenAICompatible(http, config.ai)
            assert await provider.complete("configured", [{"role": "user", "content": "ask"}]) == Completion("可见", 32)
        assert seen == ["configured"]

    asyncio.run(run())


def test_agent_persists_conversation_usage_and_mute(tmp_path):
    async def run():
        class Adapter:
            async def typing(self, *args):
                return None

        class Provider:
            def __init__(self):
                self.messages = []

            async def complete(self, model, messages):
                self.messages.append(messages)
                return Completion("回答", 50)

        cfg = Config(data_dir=tmp_path, ai={"key_file": tmp_path / "unused", "models": ["chosen"],
                                           "max_tokens": 64, "daily_tokens": 1000})
        bound = binding()
        store = Store(tmp_path)
        provider = Provider()
        for i, text in enumerate(["第一条", "第二条", "/mute", "/usage", "/reset", "新对话"], start=1):
            store = Store(tmp_path)
            store.ingest("BOT", [inbound(text, i)], str(i))
            await Agent(cfg, store, Adapter(), provider).route(bound, store.pending("BOT")[0])
        assert provider.messages[1][1] == {"role": "user", "content": "第一条"}
        assert len(provider.messages[2]) == 2
        assert store.used("BOT", "OWNER", day_utc()) == 150
        assert store.preferences("BOT", "OWNER")["muted"]
        store.enqueue("app", "ordinary", "BOT", "OWNER", "info", "muted", 100)
        critical = store.enqueue("app", "critical", "BOT", "OWNER", "critical", "urgent", 100)
        for _ in range(7):
            row = store.claim("BOT")
            assert row
            store.settle(row, "accepted")
        assert row["notice"] == critical
        assert store.claim("BOT") is None

    asyncio.run(run())
