# WeChat Service

在单个 Headless Python 进程中运行微信长轮询、持久化通知和可选的 DeepSeek 对话。当前支持个人账号自绑定和双向文本。MCP 工具调用、多媒体、Webhooks 和多账号属于后续阶段。

## 快速开始

```sh
uv sync --locked
uv run wechat-service login
uv run wechat-service serve
```

在终端扫描二维码。微信要求 PIN 时在终端输入。绑定后打开手机微信中的 ClawBot 对话并发送 `/status`，用于验证收发并建立 Context Token。再运行 `uv run wechat-service send --message "通知验证"`。配置外部通知调用方或 AI 时，参照 [配置示例](examples/service.example.toml) 和 [部署说明](docs/deployment.md)。

命令行支持 `doctor`、`status`、`login --verify-pin`、`logout`、`send`、`notifications list`、`notifications retry ID`。微信支持 `/help`、`/status`、`/reset`、`/new`、`/model`、`/usage`、`/mute`、`/unmute` 和 `/cancel`。

- [协议与选型](docs/research.md)
- [架构与运行状态](docs/architecture.md)
- [通知 API](docs/api.md)
- [部署、凭据和真实推送验收](docs/deployment.md)
- [安全边界](docs/security.md)
- [验收记录](docs/verification.md)
