import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from wechat_service.api import create_app
from wechat_service.config import Config, _systemd_credential
from wechat_service.ilink import Binding, ILink, ProtocolError
from wechat_service.service import Service
from wechat_service.store import Store


def inbound(text="hello", mid=1):
    return {"message_id": mid, "message_type": 1, "from_user_id": "OWNER", "context_token": "TEST-CONTEXT",
            "item_list": [{"type": 1, "text_item": {"text": text}}]}


def binding():
    return Binding(token="TEST-BOT-TOKEN", bot="BOT", owner="OWNER")


def private_file(path: Path, text: str):
    path.write_text(text, encoding="utf-8")
    path.chmod(0o600)
    return path


def test_systemd_credentials_require_root_owned_protected_container(tmp_path, monkeypatch):
    class CredentialDirectory(type(tmp_path)):
        def resolve(self):
            return self

        def stat(self):
            return SimpleNamespace(st_uid=0, st_mode=0o550)

    directory = CredentialDirectory(tmp_path)
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(directory))
    monkeypatch.setattr("wechat_service.config.Path", lambda _: directory)
    assert _systemd_credential(directory / "key", SimpleNamespace(st_uid=0, st_mode=0o440))
    assert not _systemd_credential(directory / "key", SimpleNamespace(st_uid=1, st_mode=0o440))
    assert not _systemd_credential(directory / "key", SimpleNamespace(st_uid=0, st_mode=0o444))
    assert not _systemd_credential(directory / "outside" / "key", SimpleNamespace(st_uid=0, st_mode=0o440))


def test_mock_ilink_pin_persistence_and_bearer(tmp_path):
    async def run():
        states = iter([{"status": "need_verifycode"}, {"status": "scaned"}, {
            "status": "confirmed", "bot_token": "TEST-BOT-TOKEN", "ilink_bot_id": "BOT", "ilink_user_id": "OWNER",
        }])
        shown = []
        turns = []

        def upstream(request):
            endpoint = request.url.path.split("/")[-1]
            assert request.headers["iLink-App-Id"] == "bot"
            if endpoint == "get_bot_qrcode":
                assert request.method == "POST" and request.url.params["bot_type"] == "3"
                assert json.loads(request.content)["local_token_list"] == []
                return httpx.Response(200, json={"qrcode": "qr-id", "qrcode_img_content": "QR-IMAGE"})
            if endpoint == "get_qrcode_status":
                assert "Authorization" not in request.headers
                turns.append(request.url.params.get("verify_code"))
                return httpx.Response(200, json=next(states))
            assert request.headers["Authorization"] == "Bearer TEST-BOT-TOKEN"
            data = json.loads(request.content)
            if endpoint == "getupdates":
                assert data["get_updates_buf"] == "prior"
                return httpx.Response(200, json={"msgs": [inbound()], "get_updates_buf": "next"})
            assert data["msg"]["context_token"] == "TEST-CONTEXT"
            assert data["msg"]["client_id"] == "message-0"
            return httpx.Response(200, json={"ret": 0})

        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as http:
            adapter = ILink(http, "3.0.0-beta-1")
            connected = await adapter.login(shown.append, lambda: "123456", verify_pin=True)
            assert shown == ["QR-IMAGE"] and turns == [None, "123456", None]
            store = Store(tmp_path)
            store.bind(connected)
            restored = Store(tmp_path).binding()
            assert restored == connected
            messages, cursor = await adapter.poll(restored, "prior")
            store.ingest(restored.bot, messages, cursor)
            store.ingest(restored.bot, messages, cursor)
            assert store.cursor(restored.bot) == "next" and len(store.pending(restored.bot)) == 1
            await adapter.send(restored, "OWNER", "hello", "message-0", store.context(restored.bot, "OWNER"))
            store.unbind()
            assert store.binding() is None and store.context(restored.bot, "OWNER") is None

    asyncio.run(run())


@pytest.mark.parametrize("error,outcome", [("connect", "retry"), ("read", "unknown"),
                                            ("auth", "expired"), ("business", "permanent")])
def test_send_classifies_network_and_token_errors(error, outcome):
    async def run():
        def upstream(request):
            if error == "connect":
                raise httpx.ConnectError("protected", request=request)
            if error == "read":
                raise httpx.ReadTimeout("protected", request=request)
            if error == "auth":
                return httpx.Response(200, json={"ret": 0, "errcode": -14})
            return httpx.Response(200, json={"ret": -2})

        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as http:
            with pytest.raises(ProtocolError) as caught:
                await ILink(http, "3.0.0").send(binding(), "OWNER", "text", "id", "context")
            assert caught.value.disposition == outcome
            assert "protected" not in str(caught.value)

    asyncio.run(run())


def test_http_scope_idempotency_and_privacy(tmp_path):
    async def run():
        a = private_file(tmp_path / "a", "CLIENT-A")
        b = private_file(tmp_path / "b", "CLIENT-B")
        config = Config(data_dir=tmp_path, clients={
            "app_a": {"key_file": a}, "app_b": {"key_file": b, "permissions": ["read"], "rate_per_minute": 1},
        })
        store = Store(tmp_path)
        store.bind(binding())
        app = create_app(Service(config, store, None), manage_workers=False)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as http:
            path = "/api/v1/notifications"
            body = {"source": "app_a", "message": "Hello", "idempotency_key": "once"}
            auth_a, auth_b = {"Authorization": "Bearer CLIENT-A"}, {"Authorization": "Bearer CLIENT-B"}
            assert (await http.post(path, json=body)).status_code == 401
            assert (await http.post(path, headers=auth_b, json=body)).status_code == 403
            assert (await http.post(path, headers=auth_a, json={**body, "source": "app_b"})).status_code == 403
            sent = await http.post(path, headers=auth_a, json=body)
            assert sent.status_code == 202 and sent.json()["delivery"] == "unconfirmed"
            ident = sent.json()["id"]
            assert (await http.post(path, headers=auth_a, json=body)).json()["id"] == ident
            assert (await http.post(path, headers=auth_a, json={**body, "message": "different"})).status_code == 409
            assert (await http.get(f"{path}/{ident}", headers=auth_b)).status_code == 404
            assert (await http.get(f"{path}/{ident}", headers=auth_b)).status_code == 429
            reply = await http.get(f"{path}/{ident}", headers=auth_a)
            assert "Hello" not in reply.text and "TOKEN" not in reply.text
            assert (await http.post(path, headers=auth_a, content=b"x" * 65537)).status_code == 413
            assert (await http.get("/openapi.json")).json()["components"]["securitySchemes"]["HTTPBearer"]

    asyncio.run(run())


def test_queue_recovery_and_audit_idle_windows(tmp_path):
    store = Store(tmp_path)
    bound = binding()
    store.bind(bound)
    store.ingest("BOT", [inbound()], "cursor")
    assert [r["hours"] for r in store.start_audit(bound, 100)] == [1, 6, 12, 24, 48, 72, 168]
    assert len(store.start_audit(bound, 100)) == 7
    ident = store.enqueue("app", "key", "BOT", "OWNER", "info", "x" * 170, 100)
    row = store.claim("BOT")
    assert row["notice"] == ident and row["n"] == 0
    restored = Store(tmp_path)
    restored.recover()
    assert restored.summarize(ident)["state"] == "unknown"
    assert restored.claim("BOT") is None
    assert restored.retry(ident) == 0
    assert restored.observe(ident, "received") == 0


def test_backoff_recovery_preserves_cursor_and_expiry(tmp_path, monkeypatch):
    async def run():
        delays = []
        calls = []

        class Adapter:
            async def poll(self, bound, cursor):
                calls.append(cursor)
                if len(calls) == 1:
                    raise ProtocolError("connect_failed", "retry")
                if len(calls) == 2:
                    return [inbound()], "after"
                raise ProtocolError("expired", "expired")

        async def fast_sleep(delay):
            delays.append(delay)

        monkeypatch.setattr("wechat_service.service.asyncio.sleep", fast_sleep)
        store = Store(tmp_path)
        bound = binding()
        store.bind(bound)
        service = Service(Config(data_dir=tmp_path), store, Adapter())
        await service.receive(bound)
        assert delays == [1] and calls == ["", "", "after"]
        assert service.status()["state"] == "reauth_required"
        assert store.binding().expired and store.cursor("BOT") == "after"

    asyncio.run(run())
