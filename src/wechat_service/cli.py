import argparse
import asyncio
import getpass
import json
import logging
from pathlib import Path
from uuid import uuid4

import httpx
import qrcode
import uvicorn
from filelock import FileLock, Timeout

from .api import create_app
from .config import load, secret
from .ilink import ILink, ProtocolError
from .llm import OpenAICompatible
from .service import Service
from .store import Store


def show_qr(content):
    code = qrcode.QRCode(border=2)
    code.add_data(content)
    code.print_ascii(invert=True)


def print_json(value):
    print(json.dumps(value, ensure_ascii=False))


def require_binding(store):
    binding = store.binding()
    if not binding:
        raise ValueError("wechat_unbound")
    return binding


async def run_network(args, config, store):
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=20) as http:
        adapter = ILink(http, config.channel_version)
        if args.command == "login":
            prior = store.binding()
            bound = await adapter.login(show_qr, lambda: getpass.getpass("微信 PIN（不会回显）: "),
                                        prior=prior.token if prior else None, verify_pin=args.verify_pin)
            store.bind(bound)
            print_json({"state": "bound"})
        else:
            provider = OpenAICompatible(http, config.ai) if config.ai else None
            service = Service(config, store, adapter, provider)
            server = uvicorn.Server(uvicorn.Config(create_app(service), host=config.listen, port=config.port,
                                                  access_log=False, timeout_graceful_shutdown=10))
            async def watch():
                while not server.should_exit:
                    if service.failed():
                        server.should_exit = True
                        return True
                    await asyncio.sleep(1)
                return False

            watcher = asyncio.create_task(watch())
            try:
                await server.serve()
                failed = watcher.done() and watcher.result()
            finally:
                watcher.cancel()
                await asyncio.gather(watcher, return_exceptions=True)
            if failed or not server.started:
                raise ValueError("service_start_failed")


def make_parser():
    parser = argparse.ArgumentParser(prog="wechat-service")
    parser.add_argument("--config", type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("login").add_argument("--verify-pin", action="store_true")
    commands.add_parser("logout")
    commands.add_parser("status")
    commands.add_parser("serve")
    commands.add_parser("doctor")
    commands.add_parser("send").add_argument("--message", required=True)
    notifications = commands.add_parser("notifications").add_subparsers(dest="action", required=True)
    notifications.add_parser("list")
    notifications.add_parser("retry").add_argument("id")
    audit = commands.add_parser("audit").add_subparsers(dest="action", required=True)
    audit.add_parser("start")
    audit.add_parser("status")
    observe = audit.add_parser("observe")
    observe.add_argument("id")
    observe.add_argument("observed", choices=["received", "not_received"])
    return parser


def main():
    args = make_parser().parse_args()
    logging.basicConfig(level=logging.INFO)
    for logger in ("httpx", "httpcore"):
        logging.getLogger(logger).setLevel(logging.WARNING)
    try:
        config = load(args.config)
        store = Store(config.data_dir)
        lock = FileLock(store.directory / "worker.lock", timeout=0, mode=0o600)
        if args.command in ("serve", "login", "logout"):
            with lock:
                if args.command == "logout":
                    store.unbind()
                    print_json({"state": "unbound"})
                else:
                    asyncio.run(run_network(args, config, store))
        elif args.command in ("status", "doctor"):
            value = store.binding()
            if args.command == "doctor":
                for client in config.clients.values():
                    secret(client.key_file)
                if config.ai:
                    secret(config.ai.key_file)
            print_json({"binding": "unbound" if not value else "expired" if value.expired else "bound",
                        "clients": len(config.clients), "ai_configured": config.ai is not None})
        elif args.command == "send":
            binding = require_binding(store)
            if not 1 <= len(args.message) <= 16000:
                raise ValueError("invalid_message_length")
            ident = store.enqueue("!cli", uuid4().hex, binding.bot, binding.owner,
                                  "info", args.message, config.message_chars)
            print_json(store.summarize(ident))
        elif args.command == "notifications":
            if args.action == "retry":
                print_json({"retried_parts": store.retry(args.id)})
            else:
                print_json([store.summarize(ident) for ident in store.notices()])
        elif args.action == "start":
            print_json(store.start_audit(require_binding(store), config.message_chars))
        elif args.action == "status":
            print_json(store.audit_results())
        elif args.action == "observe":
            print_json({"recorded": bool(store.observe(args.id, args.observed))})
    except Timeout:
        raise SystemExit("worker_active") from None
    except ProtocolError as exc:
        raise SystemExit(exc.code) from None
    except (OSError, ValueError):
        # Validation exceptions can contain configuration values.
        raise SystemExit("configuration_or_local_state_error") from None
    except KeyboardInterrupt:
        raise SystemExit(130) from None


if __name__ == "__main__":
    main()
