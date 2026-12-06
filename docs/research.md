# 协议与选型

## 腾讯插件源码

核对了 Tencent/openclaw-weixin 的 `ffc7ae1686e84da944579af37f4fbef522183688`。该提交的 package.json 为 MIT，版本为 `3.0.0-beta-1`。这只是对照的客户端版本，腾讯协议文档未给出独立的服务端稳定协议版本。

- 自绑定通过 `POST get_bot_qrcode?bot_type=3` 获取二维码，使用 `GET get_qrcode_status` 轮询。手机要求 PIN 后，提交到下一次轮询的 `verify_code`。确认响应提供 Bot Token、Bot ID、账户 ID 和 API 源地址。重定向只允许在受信任的微信 HTTPS 域名内。其他所有者绑定有独立实名流程，本项目仅实现自绑定。[腾讯协议](https://github.com/Tencent/openclaw-weixin/blob/ffc7ae1686e84da944579af37f4fbef522183688/docs/protocol.md) · [登录源码](https://github.com/Tencent/openclaw-weixin/blob/ffc7ae1686e84da944579af37f4fbef522183688/src/auth/login-qr.ts)
- Bot Token 用于账号授权，Context Token 来自入站会话并用于后续发送。通过不透明的 `get_updates_buf` 恢复长轮询。腾讯源码将 `-14` 视为会话失效并暂停重试，本服务会持久化失效状态并等待操作员重新登录。源码和协议文档未给出 Bot Token 或 Context Token 的统一有效期限，也未承诺 7 天后主动推送仍可达。[请求源码](https://github.com/Tencent/openclaw-weixin/blob/ffc7ae1686e84da944579af37f4fbef522183688/src/api/api.ts)
- 当前腾讯协议包含图片、语音、视频和文件类型以及独立 CDN 上传与下载。多媒体和引用未接入本次文本路径。正在输入使用 `getconfig` 获取票据，再调用 `sendtyping`，发送失败不阻断文本回复。[数据类型](https://github.com/Tencent/openclaw-weixin/blob/ffc7ae1686e84da944579af37f4fbef522183688/src/api/types.ts)

## 现有实现与依赖决定

VeighNa 的 `c6e231caf32b7fc97e6459817fff66458cf7e7c4` 包含微信通知队列、扫码登录和过期处理。其通知引擎与交易应用生命周期绑定，适合作为比较对象。[VeighNa 引擎源码](https://github.com/vnpy/vnpy/blob/c6e231caf32b7fc97e6459817fff66458cf7e7c4/vnpy/trader/engine.py)

OpeniLink Hub 是 MIT 许可的独立消息平台，包含额外的 Webhook、插件和账户管理。OpeniLink Python SDK 的 `ccb3b46337acc0aad01d83329b4f298048ae1ac3` 仍标为开发中，采用同步 requests，扫码源码未按当前腾讯流程提交 PIN。因此使用现有 HTTPX 异步传输和 qrcode 渲染，仅维护本项目所需的少量协议端点。[OpeniLink Hub](https://github.com/openilink/openilink-hub) · [SDK 状态](https://ilink.help/docs/sdk) · [Python SDK 登录源码](https://github.com/openilink/openilink-sdk-python/blob/ccb3b46337acc0aad01d83329b4f298048ae1ac3/openilink/auth.py)

模型侧使用 OpenAI 兼容的 Chat Completions JSON 和 SSE。模型名由部署配置提供。只提取 `content`，可用时记录 `usage.total_tokens`。MCP SDK 延至 Phase 3 再引入。[DeepSeek API](https://api-docs.deepseek.com/) · [Chat Completions](https://api-docs.deepseek.com/api/create-chat-completion)

## 验证口径

自动化测试使用模拟 iLink 和模型服务。微信扫码成功、API 接受和手机客户端实际收到是三项独立证据。主动推送的各个闲置窗口需要单独记录，见[验收步骤](deployment.md)。
