import asyncio
import logging
from time import monotonic

from .agent import Agent
from .ilink import ProtocolError

log = logging.getLogger(__name__)


class Service:
    def __init__(self, config, store, adapter, provider=None):
        self.config = config
        self.store = store
        self.adapter = adapter
        self.binding = store.binding()
        self.agent = Agent(config, store, adapter, provider)
        self.last_poll_ok = None
        self.tasks = []

    def status(self):
        poll_ok = self.last_poll_ok is not None and monotonic() - self.last_poll_ok < 95
        state = ("unbound" if not self.binding else "reauth_required" if self.binding.expired else
                 "worker_failed" if self.failed() else "ready" if poll_ok else "connecting")
        return {"state": state, "ready": state == "ready", "ai_configured": self.config.ai is not None}

    def failed(self):
        return any(task.done() and not task.cancelled() and task.exception() is not None for task in self.tasks)

    def start(self):
        self.store.recover()
        if self.binding and not self.binding.expired:
            self.tasks = [asyncio.create_task(operation(self.binding))
                          for operation in (self.receive, self.deliver, self.agent.run)]

    async def close(self):
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)

    def expired(self, binding):
        binding.expired = True
        self.binding = binding
        self.last_poll_ok = None
        self.store.bind(binding)
        log.warning("ilink_binding_requires_login")

    async def receive(self, binding):
        cursor = self.store.cursor(binding.bot)
        delay = 1
        while not binding.expired:
            try:
                started = monotonic()
                messages, next_cursor = await self.adapter.poll(binding, cursor)
                self.store.ingest(binding.bot, messages, next_cursor)
                cursor = next_cursor
                self.last_poll_ok = monotonic()
                delay = 1
                if not messages and monotonic() - started < 1:
                    await asyncio.sleep(0.5)
            except ProtocolError as exc:
                if exc.disposition == "expired":
                    self.expired(binding)
                    return
                if exc.code != "read_timeout":
                    self.last_poll_ok = None
                    log.info("ilink_poll_backoff %s", exc.code)
                    await asyncio.sleep(delay)
                    delay = min(delay * 2, 60)

    async def deliver(self, binding):
        while not binding.expired:
            row = self.store.claim(binding.bot)
            if not row:
                await asyncio.sleep(0.25)
                continue
            await self.send_claimed(binding, row)
            await asyncio.sleep(self.config.send_interval)

    async def send_claimed(self, binding, row):
        context = self.store.context(binding.bot, row["peer"])
        if row["anchor_seq"] is not None:
            latest = self.store.last_inbound(binding.bot, row["peer"])
            if latest and latest["seq"] != row["anchor_seq"]:
                self.store.settle(row, "failed", "audit_interaction")
                return
        if not context:
            if row["client"] == "!audit":
                self.store.settle(row, "failed", "no_context_token")
            else:
                self.store.settle(row, "queued", "waiting_for_context", delay=10)
            return
        try:
            await self.adapter.send(binding, row["peer"], row["text"], f"{row['notice']}-{row['n']}", context)
        except ProtocolError as exc:
            if exc.disposition == "expired":
                self.store.settle(row, "queued", exc.code, delay=5)
                self.expired(binding)
            elif exc.disposition == "retry" and row["attempts"] < 4 and row["client"] != "!audit":
                self.store.settle(row, "queued", exc.code, delay=min(60, 2 ** (row["attempts"] + 1)))
            else:
                self.store.settle(row, "unknown" if exc.disposition == "unknown" else "failed", exc.code)
        else:
            self.store.settle(row, "accepted")
