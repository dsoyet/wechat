import os
import stat
import tomllib
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from platformdirs import user_config_path, user_data_path
from pydantic import BaseModel, ConfigDict, Field, model_validator


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _systemd_credential(path: Path, info: os.stat_result) -> bool:
    directory = os.environ.get("CREDENTIALS_DIRECTORY")
    if not directory or info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o440:
        return False
    container = Path(directory).resolve()
    if path.resolve().parent != container:
        return False
    owner = container.stat()
    return owner.st_uid == 0 and not owner.st_mode & 0o027


def secret(path: Path) -> str:
    if os.name == "posix":
        info = path.stat()
        if info.st_mode & 0o077 and not _systemd_credential(path, info):
            raise ValueError("secret_file_permissions")
    value = path.read_text(encoding="utf-8").strip()
    if not value or any(ch.isspace() for ch in value):
        raise ValueError("invalid_secret_file")
    return value


class ClientPolicy(Strict):
    key_file: Path
    permissions: set[Literal["status", "submit", "read"]] = Field(
        default_factory=lambda: {"status", "submit", "read"}
    )
    rate_per_minute: int = Field(60, ge=1, le=600)


class AIConfig(Strict):
    base_url: str = "https://api.deepseek.com"
    key_file: Path
    models: list[str] = Field(min_length=1)
    system_prompt: str = "你是一个简洁、准确的助手。使用用户选择的语言回答。"
    context_chars: int = Field(16000, ge=512, le=250000)
    max_tokens: int = Field(2048, ge=32, le=32768)
    daily_tokens: int = Field(40000, ge=128)
    concurrency: int = Field(2, ge=1, le=16)
    timeout: float = Field(60, ge=1, le=180)
    stream: bool = False
    allowed_users: set[str] = Field(default_factory=set)

    @model_validator(mode="after")
    def validate_endpoint(self):
        url = urlsplit(self.base_url)
        if url.scheme != "https" or not url.hostname or url.username or url.query or url.fragment:
            raise ValueError("AI endpoint must be HTTPS")
        return self


class Config(Strict):
    data_dir: Path = Field(default_factory=lambda: user_data_path("wechat-service"))
    listen: str = "127.0.0.1"
    port: int = Field(8765, ge=1, le=65535)
    channel_version: str = Field("3.0.0-beta-1", pattern=r"^\d{1,3}\.\d{1,3}\.\d{1,3}(?:-[\w.-]+)?$")
    send_interval: float = Field(2, ge=0.25, le=120)
    message_chars: int = Field(1000, ge=100, le=4000)
    clients: dict[str, ClientPolicy] = Field(default_factory=dict)
    ai: AIConfig | None = None


def load(path: Path | None = None) -> Config:
    override = os.environ.get("WECHAT_SERVICE_CONFIG")
    explicit = path or (Path(override) if override else None)
    path = explicit or user_config_path("wechat-service") / "config.toml"
    values = {}
    if explicit or path.exists():
        with path.open("rb") as file:
            values = tomllib.load(file)
    for field, environment in (("data_dir", "WECHAT_SERVICE_DATA_DIR"), ("listen", "WECHAT_SERVICE_LISTEN"),
                               ("port", "WECHAT_SERVICE_PORT")):
        if environment in os.environ:
            values[field] = os.environ[environment]
    config = Config.model_validate(values)
    config.data_dir = (path.parent / config.data_dir).resolve()
    policies = [*config.clients.values(), *([config.ai] if config.ai else [])]
    credentials = os.environ.get("CREDENTIALS_DIRECTORY")
    for policy in policies:
        if not policy.key_file.is_absolute():
            policy.key_file = (Path(credentials) if credentials else path.parent) / policy.key_file
    return config
