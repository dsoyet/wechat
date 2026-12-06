import asyncio
from datetime import UTC, datetime

from .ilink import ProtocolError
from .llm import ModelError


def day_utc():
    return datetime.now(UTC).date().isoformat()


class Agent:
    def __init__(self, config, store, adapter, provider):
        self.config = config
        self.store = store
        self.adapter = adapter
        self.provider = provider
        self.active = {}
        self.active_inputs = {}
        self.commands = {
            "/help": self.help, "/status": self.status, "/reset": self.reset, "/new": self.reset,
            "/model": self.model, "/usage": self.usage, "/mute": self.mute, "/unmute": self.unmute,
            "/cancel": self.cancel,
        }

    def reply(self, db, binding, message, text):
        self.store.enqueue("!reply", f"{binding.bot}:{message['seq']}", binding.bot,
                           message["peer"], "info", text[:24000], self.config.message_chars, db=db)
        db.execute("UPDATE inbox SET handled=1 WHERE seq=?", (message["seq"],))

    def answer(self, binding, message, text):
        with self.store.connect(write=True) as db:
            self.reply(db, binding, message, text)

    async def run(self, binding):
        try:
            while True:
                for peer, task in list(self.active.items()):
                    if task.done():
                        del self.active[peer]
                        self.active_inputs.pop(peer, None)
                        if not task.cancelled():
                            task.result()
                for message in self.store.pending(binding.bot):
                    peer = message["peer"]
                    ai = self.config.ai
                    if peer != binding.owner and not (ai and peer in ai.allowed_users):
                        self.store.handled(message["seq"])
                    elif message["text"].strip() == "/cancel":
                        self.answer(binding, message, self.cancel(binding, peer, ""))
                    elif peer not in self.active and len(self.active) < (ai.concurrency if ai else 1):
                        self.active_inputs[peer] = message["seq"]
                        self.active[peer] = asyncio.create_task(self.route(binding, message))
                await asyncio.sleep(0.25)
        finally:
            for task in self.active.values():
                task.cancel()
            await asyncio.gather(*self.active.values(), return_exceptions=True)

    async def route(self, binding, message):
        peer, text = message["peer"], message["text"].strip()
        if text.startswith("/"):
            command, _, args = text.partition(" ")
            handler = self.commands.get(command)
            self.answer(binding, message, handler(binding, peer, args.strip()) if handler else "未知命令。发送 /help 查看。")
        elif self.provider:
            await self.converse(binding, message)
        else:
            self.store.handled(message["seq"])

    def help(self, *_):
        return "可用命令：" + " ".join(self.commands)

    def status(self, binding, peer, _):
        ai = self.config.ai
        prefs = self.store.preferences(binding.bot, peer)
        model = (prefs["model"] or ai.models[0]) if ai else "未配置"
        return f"微信已绑定。当前模型 {model}。通知静音 {bool(prefs['muted'])}。"

    def reset(self, binding, peer, _):
        self.store.preferences(binding.bot, peer, reset=True)
        return "已开启新会话。"

    def model(self, binding, peer, args):
        ai = self.config.ai
        if not ai:
            return "未配置模型。"
        if args and args not in ai.models:
            return "可用模型：" + "、".join(ai.models)
        prefs = self.store.preferences(binding.bot, peer, model=args or None)
        return f"当前模型 {prefs['model'] or ai.models[0]}。可用模型：" + "、".join(ai.models)

    def usage(self, binding, peer, _):
        used = self.store.used(binding.bot, peer, day_utc())
        return f"UTC 今日已计入 {used} tokens。"

    def mute(self, binding, peer, _):
        self.store.preferences(binding.bot, peer, muted=True)
        return "已暂停普通通知。"

    def unmute(self, binding, peer, _):
        self.store.preferences(binding.bot, peer, muted=False)
        return "已恢复普通通知。"

    def cancel(self, binding, peer, _):
        task = self.active.get(peer)
        if task and not task.done():
            self.store.handled(self.active_inputs[peer])
            task.cancel()
            return "已请求取消。"
        return "当前没有进行中的请求。"

    async def typing(self, binding, peer, active, ticket=None):
        try:
            async with asyncio.timeout(2):
                return await self.adapter.typing(binding, peer, self.store.context(binding.bot, peer), active, ticket)
        except (TimeoutError, ProtocolError):
            return None

    async def converse(self, binding, message):
        peer, text = message["peer"], message["text"]
        ai = self.config.ai
        prefs = self.store.preferences(binding.bot, peer)
        model = prefs["model"] if prefs["model"] in ai.models else ai.models[0]
        prompt = ai.system_prompt[:ai.context_chars // 2]
        if len(text) > ai.context_chars - len(prompt):
            self.answer(binding, message, "消息太长，请缩短后重试。")
            return
        budget = ai.context_chars - len(prompt) - len(text)
        history = []
        for turn in reversed(self.store.history(prefs["session"])):
            size = len(turn["user_text"]) + len(turn["reply"])
            if size > budget:
                break
            history[0:0] = [{"role": "user", "content": turn["user_text"]},
                           {"role": "assistant", "content": turn["reply"]}]
            budget -= size
        messages = [{"role": "system", "content": prompt}, *history, {"role": "user", "content": text}]
        reservation = ai.max_tokens + sum(len(m["content"].encode()) + 12 for m in messages)
        day = day_utc()
        if not self.store.reserve_usage(binding.bot, peer, day, reservation, ai.daily_tokens):
            self.answer(binding, message, "今日 AI 用量达到上限。")
            return
        indicating = asyncio.create_task(self.typing(binding, peer, True))
        try:
            result = await self.provider.complete(model, messages)
            with self.store.connect(write=True) as db:
                if result.tokens is not None:
                    self.store.add_usage(db, binding.bot, peer, day, result.tokens - reservation)
                db.execute("INSERT INTO turns(session,user_text,reply) VALUES(?,?,?)",
                           (prefs["session"], text, result.text))
                self.reply(db, binding, message, result.text)
        except (ModelError, TimeoutError, OSError, ValueError):
            self.answer(binding, message, "AI 请求暂时失败，请稍后重试。")
        finally:
            ticket = await indicating
            if ticket:
                await self.typing(binding, peer, False, ticket)
