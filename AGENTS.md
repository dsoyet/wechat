# WeChat Service

- 遵守 Codex 项目根目录的 Git 配置隔离规范。使用 `uv sync --locked`、`uv run pytest`、`uv run ruff check .` 和 `nix flake check` 验证。
- 集中处理 iLink 协议。一个 Bot 只运行一个轮询进程。入站消息和游标在同一 SQLite 事务内提交。
- 明确区分上游接受、确定失败和发送结果未知。超时后的不确定发送不自动重发，也不得报告微信客户端已接收。
- 凭据使用运行时文件和系统原生配置目录。不得将 Bot Token、Context Token、登录二维码、PIN、API Key 或真实聊天内容写入 Git、日志和构建产物。
- 自动化测试使用模拟上游。真人扫码、真实推送、真实模型工具调用与日常测试分开执行。MCP 接入须经独立权限评审。
