# 对话大模型（chat_llm）

通用 Chat Completion 节点，按 OpenAI 兼容格式对接已配置的厂商，适合把多轮消息、提示词模板或上游 Agent 输出交给模型。

## 输入

| 端口 | 类型 | 说明 |
| --- | --- | --- |
| messages | array | `[{role, content}]`；role 仅接受 system/user/assistant，最多 100 条 |
| input | any | 没有 messages 时作为用户提示词 |

## 参数

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| provider | 空 | 厂商 id；留空用设置页默认 |
| model | 空 | 模型名；留空用默认模型 |
| system_prompt | 空 | 系统提示词，支持 `{{input}}` |
| prompt | `{{input}}` | 用户提示词模板 |
| temperature | 0.7 | 0–2 |
| max_tokens | 1024 | 1–65536 |
| json_mode | false | 要求厂商返回 JSON 对象（不支持时自动降级） |

## 输出

| 端口 | 类型 | 说明 |
| --- | --- | --- |
| text | string | 回复正文 |
| usage | dict | prompt/completion/total tokens |
| finish_reason | string | stop/length 等 |
| model | string | 实际模型名 |

## 安全与限制

- API Key 只从 DPAPI 密钥库/环境变量读取，前端不落明文；日志不打印 Authorization。
- 消息内容长度截断到 100k 字符，条数上限 100；不自动执行模型输出。
- 需要 JSON 结构时配合 `output_parser` 校验，不要直接信任模型输出。
