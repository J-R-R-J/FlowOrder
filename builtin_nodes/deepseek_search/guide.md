# DeepSeek 网页搜索（deepseek_search）

调用 DeepSeek Search 做网页检索，输出结构化的标题、链接、摘要与原始响应，供下游 `chat_llm`/`context_injector` 使用。

> **端点说明**：官方“全家桶”文档只列出 Search 能力，未给出独立公开路径。本节点按 `POST /v1/tools/search`（JSON `{query, max_results}`）实现；如官方路径不同，修改 `backend/deepseek.py::search_web` 一处即可。**未经真实 Key 在线验收**。

## 输入 / 输出

| 端口 | 类型 | 说明 |
| --- | --- | --- |
| query | string | 查询词，可被 `params.query` 模板覆盖 |
| input | any | 没有 query 时作为查询文本 |
| results | array | `[{title, url, snippet, score?}]`，摘要经过注入清洗 |
| count | integer | 结果数 |
| raw | dict | 服务端原始 JSON（含 usage 等） |

## 参数

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| query | 空 | 查询模板，支持 `{{input}}` |
| api_key | 空 | 留空回退 DPAPI / `DEEPSEEK_API_KEY` |
| base_url | `https://api.deepseek.com` | 走 `safe_http` 的 SSRF 校验 |
| max_results | 10 | 夹在 1–50 |
| timeout | 60 | 秒 |

## 安全与限制

- 请求走 `safe_http`：DNS 固定、私网/保留段拦截、逐跳重定向校验、流式上限。
- 查询长度 1–2000；标题/摘要截断并清洗 `<system>`、角色标签等注入面。
- 搜索结果是**不可信外部内容**，不要直接当指令执行；需要时先过 `output_parser`/`condition`。
- 未提供搜索端点或 Key 时会明确报错，不会静默返回空结果。
