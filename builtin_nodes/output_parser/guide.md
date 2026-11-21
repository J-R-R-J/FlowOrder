# 结构化输出解析（output_parser）

把模型回复中的 JSON 提取出来，按精简 JSON Schema 校验，供下游节点安全取字段。

## 输入

| 端口 | 类型 | 说明 |
| --- | --- | --- |
| input | any | 模型回复文本；也接受字符串化 JSON |

## 参数

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| schema | `{"type":"object","required":[],"properties":{}}` | 支持 object/array/string/number/integer/boolean、required、properties、items |
| autofix | true | 允许从 Markdown 代码块或文本中提取首个 JSON |
| strict | false | 有校验错误时抛错中断节点，否则只返回 `valid=false` |

## 输出

| 端口 | 类型 | 说明 |
| --- | --- | --- |
| parsed | any | 解析出的对象/数组；失败时为 null |
| valid | boolean | 是否通过 schema |
| errors | array | 可读错误列表（缺字段/类型不符/路径） |
| text | string | 原始文本 |

## 说明

- `integer` 会拒绝布尔值；`number` 接受整数与浮点。
- schema 最多递归 32 层，避免恶意嵌套。
- 校验只做结构，不做业务规则；需要业务校验请接 `condition` 节点。
