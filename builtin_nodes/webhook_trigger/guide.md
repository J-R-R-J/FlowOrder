# Webhook 触发（webhook_trigger）

让外部系统通过 HTTP POST 启动流程，例如 GitHub/GitLab Webhook、表单、Zapier 或自建服务。

## 使用

1. 在画布加入本节点，填写随机 `secret`（至少 16 个字符，避免被猜中）。
2. 保存模板并保持 FlowOrder 运行。
3. 外部系统 POST 到：

```text
http://127.0.0.1:33928/api/webhooks/<secret>
Content-Type: application/json

{"event": "push", "repository": "..."}
```

4. 请求 JSON 会作为变量 `payload` 传入本节点；本次运行可用 `variables` 过滤。

## 参数 / 输出

| 参数 | 说明 |
| --- | --- |
| enabled | 关闭后该 secret 不再触发 |
| secret | URL 路径密钥；仅精确匹配 |

输出 `trigger`（时间/是否手动）与 `payload`（请求 JSON）。

## 安全与限制

- 只监听 `127.0.0.1`，默认不对外网开放；需要公网时请用自己的反向代理并加 TLS/限流。
- secret 会出现在模板 JSON 中；请使用长随机值，不要复用其他密码。
- 请求体上限 1MB；只接受 JSON 对象；错误 secret 返回 404，不泄露模板信息。
- 同一 secret 出现在多个模板时会启动第一个匹配的模板；建议保持唯一。
