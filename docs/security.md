# 安全边界

通知 API 默认只监听环回地址。跨服务器使用受控私网或有 TLS 的反向代理。每个调用方单独发放高熵 Key，文件以只读方式注入。轮换时替换凭据文件并重启服务。使用 systemd credentials 或 sops-nix 运行时文件，避免将内容放进 Flake。

POSIX 上状态目录要求无组和其他用户权限，凭据及 SQLite 主文件使用 `0600`。Windows 默认使用 AppData，可在部署用户 ACL 中限制访问。Token 与应用配置分开，SQLite 包含入站内容及 Context Token，备份应按敏感数据处理。操作员的本地状态和系统服务状态应分离。日志使用有限的故障类别，关闭 HTTPX 请求日志与 API 访问日志。

服务不接受调用方提供任意收件人或上游地址。iLink 仅向受信任微信 HTTPS 域名发请求，LLM 仅连接管理员配置的 HTTPS 地址；两个客户端都禁用自动 HTTP 跳转。AI 应答只提取内容字段。Phase 1 和 2 没有工具执行路径。
