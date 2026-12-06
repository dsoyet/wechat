# 通知 API

| 方法 | 路径 | 权限 |
| --- | --- | --- |
| GET | `/healthz` | 公开进程检查 |
| GET | `/readyz` | 公开微信连接检查 |
| GET | `/api/v1/status` | `status` |
| POST | `/api/v1/notifications` | `submit` |
| GET | `/api/v1/notifications/{id}` | `read`，仅限本客户端 |

使用 `Authorization: Bearer <key>`。服务从 Key 绑定身份。`source` 可省略，填写时必须和配置中的客户端名一致。请求体最大 64 KiB，正文最多 16000 个字符。每个客户端共享单独的每分钟限额。

```json
{"source":"ops","level":"warning","title":"示例","message":"例行检查","idempotency_key":"example-event"}
```

同一客户端提交同一幂等键和内容返回相同 ID。内容不同时返回 `409`。通知状态为 `queued`、`accepted`、`failed` 或 `unknown`。`accepted` 表示上游已接受，`delivery: unconfirmed` 表示服务没有手机送达回执。连接阶段尚未发送的错误可重试，读取超时、HTTP 5xx 或发送中断属于不确定结果。CLI 只会重试确定失败的分段。认证密钥、微信用户 ID 和历史内容不会通过接口返回。OpenAPI 位于 `/openapi.json`。
