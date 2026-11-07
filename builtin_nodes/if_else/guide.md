# 条件分支（True / False）

只回答一个问题：**条件成立吗？** 成立走 `true`，不成立走 `false`。适合做一道开关、一次校验或「满足条件才继续」的门槛。

## 1. 端口

| 端口 | 方向 | 说明 |
|---|---|---|
| `input` | 输入 | 要判断的数据 |
| `true` | 输出 | 条件成立时激活 |
| `false` | 输出 | 条件不成立时激活 |

两个输出只会激活一个，另一个分支自动跳过。

## 2. 两种写法

### 写法 A：单条件（最常用）

只填下面三个参数，`conditions` 保持 `[]`：

| 参数 | 说明 |
|---|---|
| 取值路径 `field` | 从输入里取哪一项；留空表示整个输入 |
| 单条件判断方式 `operator` | `truthy`、`equals`、`contains`… |
| 单条件比较值 `value` | 和什么比较 |

例子：判断 `status` 是否等于 `"ready"`：

```text
field:    status
operator: equals
value:    ready
```

### 写法 B：条件组（多条件组合）

`conditions` 是一个 JSON 数组，每项写成 `{field, operator, value}`：

```json
[
  { "field": "order.amount", "operator": "gt", "value": 100 },
  { "field": "order.status", "operator": "equals", "value": "paid" },
  { "field": "order.remark", "operator": "contains", "value": "加急" }
]
```

`组合方式` 决定怎么合并：

| logic | 含义 |
|---|---|
| `all` | **全部**条件都成立才走 `true`（AND） |
| `any` | **任意一个**条件成立就走 `true`（OR） |

注意：只要 `conditions` 里有内容，节点就只使用条件组；下面的「单条件」三个参数会被忽略。

## 3. 取值路径

`field` 支持点路径和数组下标：

| 输入结构 | 写法 |
|---|---|
| `{"status":"ready"}` | `status` |
| `{"order":{"amount":128}}` | `order.amount` |
| `{"items":[{"name":"A"}]}` | `items.0.name` |
| 整个输入 | 留空 |

路径不存在时得到 `null`，可以用 `exists` / `not_exists` 判断。

## 4. 判断方式

| operator | 含义 | value 示例 |
|---|---|---|
| `truthy` | 有内容（非空、非 0、非 false） | 留空 |
| `falsy` | 空 / 0 / false | 留空 |
| `equals` / `not_equals` | 等于 / 不等于 | `"paid"`、`200` |
| `contains` / `not_contains` | 包含 / 不包含 | `"error"` |
| `starts_with` / `ends_with` | 开头 / 结尾 | `"ERR_"` |
| `regex` | 正则匹配 | `"^A\\d{3}$"` |
| `in` / `not_in` | 在 / 不在集合中 | `["high","urgent"]` |
| `exists` / `not_exists` | 字段存在 / 不存在 | 留空 |
| `gt` / `gte` / `lt` / `lte` | 大于 / 大于等于 / 小于 / 小于等于 | `100` |

字符串默认不区分大小写；打开「区分大小写」后按原样比较。

## 5. 完整例子

输入：

```json
{
  "order": {
    "amount": 128,
    "status": "paid",
    "remark": "加急发货"
  }
}
```

条件组：

```json
[
  { "field": "order.amount", "operator": "gt", "value": 100 },
  { "field": "order.status", "operator": "equals", "value": "paid" }
]
```

- `logic = all` → 两条都成立，走 `true`。
- `logic = any` → 至少一条成立，也走 `true`。
- 如果 `amount` 改成 `80` 且 `logic = all` → 走 `false`。

## 6. 输出

| 字段 | 说明 |
|---|---|
| `result` | 布尔结果 |
| `branch` / `port` | `true` 或 `false` |
| `value` | 只有一个条件时是该条件取到的值；多条件时是整个输入 |
| `conditions` | 每个条件的实际取值与匹配结果，适合排查 |

## 7. 常见错误

- **conditions 不是数组**：最外层必须是 `[ ... ]`。
- **field 写成绝对路径**：这里不写 `input.`，直接写输入对象内部的路径。
- **多条件却忘了选 logic**：默认 `all`，任意一条不满足就会走 `false`。
- **把 `in` 的 value 写成字符串**：想表达集合时用数组，例如 `["a","b"]`。
- **正则里的反斜杠**：在 JSON 中要写双反斜杠，例如 `\\d`。

## 8. 选哪个节点？

- 只有「成立 / 不成立」两种结果 → 用本节点。
- 有三种以上固定分支、需要按顺序匹配 → 用「多级判断」节点。

延伸阅读：[JSON 语法（中文）](https://www.json.org/json-zh.html)。
