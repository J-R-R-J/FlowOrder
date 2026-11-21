# SaaS 请求（saas_request）

用 access token 调用常见 SaaS 的 REST API，适合把工作流接到团队已有的 GitHub/GitLab/Notion/Google Workspace/Microsoft 365。

## 支持的服务

| 服务 | Base URL | 鉴权 |
| --- | --- | --- |
| GitHub | `https://api.github.com` | `Authorization: Bearer <token>` |
| GitLab | `https://gitlab.com/api/v4` | `PRIVATE-TOKEN: <token>` |
| Notion | `https://api.notion.com/v1` | Bearer + `Notion-Version: 2022-06-28` |
| Google Workspace | `https://www.googleapis.com` | Bearer access token |
| Microsoft 365 | `https://graph.microsoft.com/v1.0` | Bearer access token |

> **OAuth 说明**：节点接收的是已经取得的 access token；OAuth 授权页、refresh token 自动续期尚未实现。Google/Microsoft 需要先在自有 OAuth 应用里授权并取得 token；Notion 需要把目标页面分享给 integration。

## 参数

| 参数 | 说明 |
| --- | --- |
| integration | 服务枚举 |
| method | GET/POST/PUT/PATCH/DELETE |
| path | 以 `/` 开头，不能含 `..` 或换行 |
| token | 留空时依次读 DPAPI `saas_<service>`、`FLOWORDER_<SERVICE>_TOKEN` |
| base_url | 自建 GitLab/代理网关时覆盖默认基址 |
| query | JSON 对象，自动 URL 编码 |
| body | JSON（对象/数组/字符串），非空时 `Content-Type: application/json` |
| timeout | 秒 |

## 输出

`status`（HTTP 状态）、`data`（JSON 或 null）、`text`（响应文本，截断 200k）、`url`。

## 安全

- 请求走 `safe_http`：只允许 http/https、DNS 固定、私网/保留段拦截、逐跳重定向校验、10MB 上限。
- token 不写日志；响应文本截断后再交给下游。
- 这是通用 REST 入口，不是官方 SDK；分页、限流、重试需要在上游/下游节点组合处理。
