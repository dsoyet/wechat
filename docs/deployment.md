# 部署与真实验收

## 目录

普通用户使用平台配置和数据目录。Linux 配置位于 `$XDG_CONFIG_HOME/wechat-service`，数据位于 `$XDG_DATA_HOME/wechat-service`；Windows 使用 AppData。SQLite、绑定与队列存放于数据目录。程序目前没有独立缓存文件。systemd 使用 `/etc/wechat-service`、`/var/lib/wechat-service`、`/run/wechat-service` 和 journald。

## NixOS

将本 Flake 加为基础设施的 input，导入 `inputs.wechat.nixosModules.default`。启用 `services.wechat-service.enable`，按需要设置 `configFile`、`listenAddress` 和 `port`。将 `credentialFiles` 的值设为运行时秘密文件路径。示例 TOML 的相对 Key 名称由 systemd 的 `CREDENTIALS_DIRECTORY` 解析，其他场景以 TOML 文件目录为基准。配置文件本身只写密钥路径。

初次在 SSH 环境认证时，先用 NixOS 模块创建专用账号和目录，再执行：

```sh
sudo systemctl stop wechat-service
sudo -u wechat-service env WECHAT_SERVICE_DATA_DIR=/var/lib/wechat-service wechat-service --config /etc/wechat-service/config.toml login
sudo systemctl start wechat-service
curl --fail http://127.0.0.1:8765/readyz
```

扫码或 PIN 不成功时，先确认终端时钟、出站 HTTPS 和二维码状态。若遇到 Bot Token 失效，服务保留队列并等待同一账号重新登录。账号变更时，旧账号的队列仍留在原有账号范围。升级前备份受保护的状态目录。NixOS 可回滚系统代次，期间不得并行运行同一 Bot。

## 人工验证

1. 手机绑定后发送 `/status`，记录手机实际收到回复的时间。
2. 使用有通知权限的 API Key 提交通知，记录返回 ID、API 状态及手机接收情况。
3. 启用 `[ai]`，以真实模型完成普通消息、第二轮上下文、`/usage` 和 `/reset`。重启服务后核对会话与绑定恢复。
4. 让最后一条入站消息作为空闲起点。运行 `wechat-service audit start`，持久化调度 1、6、12、24、48、72、168 小时后的推送。期间保持 ClawBot 空闲，各检查点由手机人工确认。用 `audit status` 对照 API 结果，用 `audit observe ID received` 或 `audit observe ID not_received` 记录真实手机观察。有新入站消息时，后续旧检查点会标记失去空闲条件。
5. 分开记录重启、断网恢复、Bot Token 失效、Context Token 被拒和用户再次发消息后的结果。没有文档保证的平台有效期保持未验证。

真实扫码、模型密钥及七天窗口需要人工参与。不要把一次 API 接受写成手机已送达。
