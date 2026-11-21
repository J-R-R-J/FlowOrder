# 上下文注入（context_injector）

把 `document_loader`/`rerank`/知识库返回的文档整理成一段上下文，按模板拼进一条 system/user 消息，可直接交给 `chat_llm` 或 Agent。

## 输入

| 端口 | 类型 | 说明 |
| --- | --- | --- |
| documents | array | `[{text, metadata?}]` 或字符串数组；空文档忽略 |
| input | any | 用户问题，模板里用 `{{input}}` |

## 参数

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| template | 参考资料 + 问题 | 支持 `{{context}}`、`{{input}}` 与上游字段 |
| role | user | 生成消息的角色：user / system |
| max_chars | 20000 | 上下文截断长度；0 不限制（上限 1,000,000） |
| dedupe | true | 按正文前 500 字符（忽略大小写）去重 |

## 输出

| 端口 | 类型 | 说明 |
| --- | --- | --- |
| messages | array | 一条 `{role, content}`，可直接接模型节点 |
| context_text | string | 去重/截断后的上下文，多篇用 `---` 分隔 |
| count | integer | 实际注入的文档数 |

## 说明

- 上下文超限时追加 `…（已截断）`，不会静默丢字段。
- 纯本地处理，不调用模型；模板为空渲染结果为空时报错。
