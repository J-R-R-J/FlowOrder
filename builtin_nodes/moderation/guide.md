# 内容审核（moderation）

本地敏感词与 PII 检查，不发网络请求、不产生费用；适合在模型调用前做一道低成本闸门，或对输出做脱敏。

## 输入

| 端口 | 类型 | 说明 |
| --- | --- | --- |
| input | any | 待检查文本 |

## 参数

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| blocklist | `[]` | 敏感词 JSON 数组，大小写不敏感的子串匹配 |
| mask_pii | true | 脱敏邮箱、手机号、18 位证件号、16–19 位银行卡 |
| max_chars | 100000 | 只检查前 N 个字符 |

## 输出

| 端口 | 类型 | 说明 |
| --- | --- | --- |
| flagged | boolean | 命中敏感词或 PII 时为 true |
| categories | dict | `{blocked: [词], pii: {类型: 次数}}` |
| scores | dict | `{blocked: n, pii: n}` |
| text | string | 已脱敏文本（`[email]`/`[phone]` 等占位） |

## 说明

- 词表用于提示与分流，不等同于合规审核；高风险内容仍需人工/云端审核。
- 脱敏只覆盖常见格式，可能漏掉变形写法；不要把 `flagged=false` 当作安全证明。
- `condition` 节点可根据 `flagged` 走拦截分支。
