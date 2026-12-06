import asyncio

class Agent:
    def __init__(self, config, store, adapter, provider):
        self.config = config
        self.store = store

    async def run(self, binding):
        while True:
            for message in self.store.pending(binding.bot):
                command = message["text"].strip()
                if message["peer"] == binding.owner and command in ("/status", "/help"):
                    with self.store.connect(write=True) as db:
                        self.store.enqueue("!reply", f"{binding.bot}:{message['seq']}", binding.bot,
                                           binding.owner, "info", "WeChat Service 已绑定。可使用 /status。",
                                           self.config.message_chars, db=db)
                        db.execute("UPDATE inbox SET handled=1 WHERE seq=?", (message["seq"],))
                else:
                    self.store.handled(message["seq"])
            await asyncio.sleep(0.25)
