# 结构化生成（structured_generator）

让模型直接产出符合 JSON Schema 的结构；校验失败时把错误回注给模型重试，输出解析结果、有效性、错误与用量。

## 输入 / 输出

| 端口 | 类型 | 说明 |
| --- | --- | --- |
| input | any | 提示词输入，模板用 `{{input}}` |
| parsed | any | 解析出的对象/数组；失败为最后一次结果或 null |
| valid | boolean | 是否通过 Schema |
| errors | array | 最后一次校验错误（字段缺失/类型不符） |
| usage | dict | 最后一次调用用量 |
| text | string | 最后一次模型原文 |

## 参数

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| provider / model | 空 | 留空用设置页默认 |
| system_prompt | 只输出 JSON | 系统提示词 |
| prompt | `{{input}}` | 用户提示词模板 |
| schema | 空对象 Schema | 精简 JSON Schema（object/array/required/properties/items） |
| max_retries | 1 | 校验失败后的追加尝试次数，总尝试最多 3 |
| temperature | 0.2 | 0–2 |
| max_tokens | 1024 | 1–65536 |

## 说明

- 每次失败会把 `errors` 前 8 条回注给模型，再请求一次；不会无限重试。
- `valid=false` 时不抛错，由 `condition` 决定是否拦截；需要强制失败可接 `output_parser(strict=true)`。
- Schema 只做结构校验；业务规则请另接条件节点。
