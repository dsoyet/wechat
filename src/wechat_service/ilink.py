import asyncio
import base64
import re
import secrets
from collections.abc import Callable
from time import monotonic
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, Field, SecretStr

ORIGIN = "https://ilinkai.weixin.qq.com"


def trusted_origin(value: str) -> str:
    url = urlsplit(value)
    if (
        url.scheme != "https" or url.port not in (None, 443) or url.username or url.password
        or url.path not in ("", "/") or url.query or url.fragment or not url.hostname
        or not url.hostname.endswith(".weixin.qq.com")
    ):
        raise ProtocolError("untrusted_ilink_origin")
    return f"https://{url.hostname}"


class ProtocolError(Exception):
    def __init__(self, code, disposition="permanent"):
        super().__init__(code)
        self.code = code
        self.disposition = disposition


class Binding(BaseModel):
    token: SecretStr
    bot: str = Field(min_length=1)
    owner: str = Field(min_length=1)
    origin: str = ORIGIN
    expired: bool = False


class ILink:
    def __init__(self, http: httpx.AsyncClient, version: str):
        self.http = http
        self.version = version
        numbers = tuple(map(int, version.split("-", 1)[0].split(".")))
        if any(number > 255 for number in numbers):
            raise ValueError("invalid_channel_version")
        self.app_version = str((numbers[0] << 16) | (numbers[1] << 8) | numbers[2])

    async def request(self, endpoint, *, origin=ORIGIN, params=None, payload=None, token=None, timeout=15):
        headers = {"iLink-App-Id": "bot", "iLink-App-ClientVersion": self.app_version}
        if payload is not None:
            headers["AuthorizationType"] = "ilink_bot_token"
            headers["X-WECHAT-UIN"] = base64.b64encode(str(secrets.randbits(32)).encode()).decode()
        if token:
            headers["Authorization"] = "Bearer " + token.get_secret_value()
        sending = endpoint == "sendmessage"
        try:
            response = await self.http.request(
                "POST" if payload is not None else "GET",
                f"{trusted_origin(origin)}/ilink/bot/{endpoint}", headers=headers,
                params=params, json=payload, timeout=httpx.Timeout(timeout, connect=8), follow_redirects=False,
            )
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
            raise ProtocolError("connect_failed", "retry") from None
        except httpx.ReadTimeout:
            raise ProtocolError("read_timeout", "unknown" if sending else "retry") from None
        except httpx.TransportError:
            raise ProtocolError("transport_failed", "unknown" if sending else "retry") from None
        if response.status_code in (401, 403) and token:
            raise ProtocolError("bot_auth_failed", "expired")
        if response.status_code == 429:
            raise ProtocolError("ilink_rate_limit", "retry")
        if response.status_code >= 500:
            raise ProtocolError("ilink_unavailable", "unknown" if sending else "retry")
        if not response.is_success:
            raise ProtocolError(f"ilink_http_{response.status_code}")
        try:
            body = response.json()
        except ValueError:
            raise ProtocolError("ilink_bad_response", "unknown" if sending else "retry") from None
        if not isinstance(body, dict):
            raise ProtocolError("ilink_bad_response", "unknown" if sending else "retry")
        codes = [body.get(k) for k in ("ret", "errcode")]
        if -14 in codes:
            raise ProtocolError("bot_session_rejected", "expired")
        if any(code not in (None, 0) for code in codes):
            raise ProtocolError("ilink_business_rejection")
        return body

    async def login(self, show: Callable[[str], None], read_pin: Callable[[], str], *, prior=None, verify_pin=False):
        body = {"local_token_list": [prior.get_secret_value()] if prior else []}
        if verify_pin:
            body["bot_spam_business_data"] = base64.b64encode(b'{"verify_pin":1}').decode()
        deadline = monotonic() + 480
        for _ in range(4):
            qr = await self.request("get_bot_qrcode", params={"bot_type": "3"}, payload=body)
            if not all(isinstance(qr.get(key), str) and qr[key] for key in ("qrcode", "qrcode_img_content")):
                raise ProtocolError("missing_qr_code")
            show(qr["qrcode_img_content"])
            poll_origin = ORIGIN
            pin = None
            while monotonic() < deadline:
                params = {"qrcode": qr["qrcode"]}
                if pin:
                    params["verify_code"] = pin
                try:
                    status = await self.request("get_qrcode_status", origin=poll_origin, params=params, timeout=35)
                except ProtocolError as exc:
                    if exc.disposition != "retry":
                        raise
                    await asyncio.sleep(1)
                    continue
                state = status.get("status", "")
                if state == "confirmed":
                    try:
                        return Binding(token=status["bot_token"], bot=status["ilink_bot_id"],
                                       owner=status["ilink_user_id"], origin=trusted_origin(status.get("baseurl") or ORIGIN))
                    except (KeyError, ValueError):
                        raise ProtocolError("incomplete_binding") from None
                if state in ("expired", "verify_code_blocked"):
                    break
                if state == "binded_redirect":
                    raise ProtocolError("already_bound_no_new_credentials")
                if state == "scaned_but_redirect":
                    poll_origin = trusted_origin("https://" + status.get("redirect_host", ""))
                elif "need_verifycode" in state:
                    pin = await asyncio.to_thread(read_pin)
                    if not re.fullmatch(r"[0-9]{4,8}", pin):
                        raise ProtocolError("invalid_pin_format")
                elif state == "scaned":
                    pin = None
                await asyncio.sleep(0.5)
            else:
                raise ProtocolError("qr_login_timeout")
        raise ProtocolError("qr_refresh_limit")

    async def bot(self, binding, endpoint, payload, timeout=15):
        return await self.request(endpoint, origin=binding.origin, token=binding.token, timeout=timeout,
                                  payload={**payload, "base_info": {
                                      "channel_version": self.version, "bot_agent": "WeChatService/0.1.0"
                                  }})

    async def poll(self, binding, cursor):
        result = await self.bot(binding, "getupdates", {"get_updates_buf": cursor}, timeout=37)
        messages, next_cursor = result.get("msgs", []), result.get("get_updates_buf", cursor)
        if not isinstance(messages, list) or not isinstance(next_cursor, str):
            raise ProtocolError("invalid_update_response", "retry")
        return messages, next_cursor

    async def send(self, binding, peer, text, client_id, context):
        message = {"from_user_id": "", "to_user_id": peer, "client_id": client_id, "message_type": 2,
                   "message_state": 2, "item_list": [{"type": 1, "text_item": {"text": text}}]}
        if context:
            message["context_token"] = context
        await self.bot(binding, "sendmessage", {"msg": message})

    async def typing(self, binding, peer, context, active, ticket=None):
        if active:
            result = await self.bot(binding, "getconfig", {"ilink_user_id": peer, "context_token": context})
            ticket = result.get("typing_ticket")
        if ticket:
            await self.bot(binding, "sendtyping", {"ilink_user_id": peer, "typing_ticket": ticket,
                                                   "status": 1 if active else 2})
        return ticket
