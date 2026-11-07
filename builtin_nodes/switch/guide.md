# 多级判断（if / elif / else）

按顺序检查一组条件，**只激活第一个命中的分支**，其余分支会被执行器自动跳过。适合做优先级分流、错误分类、按状态走不同流程。

> 先记住一句话：`cases` 是一个**从上往下匹配**的 JSON 数组；命中哪一条，就从对应的 `case_N` 端口继续。

## 1. 端口

| 端口 | 方向 | 说明 |
|---|---|---|
| `input` | 输入 | 要判断的数据；可以是文本、对象或数组 |
| `case_1` ~ `case_4` | 输出 | 第 1～4 条条件命中时激活对应端口 |
| `else` | 输出 | 四条都不命中时激活 |

## 2. 取值路径 `field`

`field` 用来决定「拿输入里的哪一部分去比较」。

| 写法 | 取到的值 |
|---|---|
| 留空 | 整个输入 |
| `text` | `input.text` |
| `order.priority` | `input.order.priority` |
| `items.0.name` | 数组第 0 项的 `name` |
| `data.items.2.status` | 任意深度的点路径 |

路径不存在时会得到空值，不会报错；可以用 `exists` / `not_exists` 专门判断字段是否存在。

## 3. 分支条件 `cases` 怎么写

`cases` 必须是 **JSON 数组**，数组里每一项是一个对象：

```json
[
  { "label": "高优先级", "operator": "equals", "value": "high" },
  { "label": "包含错误", "operator": "contains", "value": "error" },
  { "label": "非空", "operator": "truthy", "value": "" }
]
```

每个字段的含义：

| 字段 | 必填 | 说明 |
|---|---|---|
| `label` | 否 | 分支名称，写进日志和输出，方便调试 |
| `operator` | 否 | 判断方式，默认 `truthy`，见下表 |
| `value` | 否 | 比较目标；`truthy`、`falsy`、`exists` 等可以留空 |

规则：

1. **从上到下匹配**，第一条为真的条件立即生效，后面的条件不再检查。
2. 最多只读取 **4 条**；超过 4 条的部分会被忽略。
3. 一条都不命中时走 `else`。
4. JSON 里不能写注释，最后一项后面不能多逗号。

## 4. 支持的判断方式

| operator | 含义 | 示例 value |
|---|---|---|
| `truthy` | 值「有内容」：非空字符串、非 0、非 false、非 null | 留空 |
| `falsy` | 与 `truthy` 相反 | 留空 |
| `equals` | 等于；数字会按数字比较 | `"high"` / `200` |
| `not_equals` | 不等于 | `"done"` |
| `contains` | 字符串包含；数组表示「任意一项包含」 | `"error"` |
| `not_contains` | 不包含 | `"error"` |
| `starts_with` | 以某段文本开头 | `"ERR_"` |
| `ends_with` | 以某段文本结尾 | `".png"` |
| `regex` | 正则匹配（Python 语法） | `"^[A-Z]{2}\\d{4}$"` |
| `in` | 值在目标集合里；目标可写数组 | `["high","urgent"]` |
| `not_in` | 值不在目标集合里 | `["done","closed"]` |
| `exists` | 字段存在且不是 `null` | 留空 |
| `not_exists` | 字段不存在或为 `null` | 留空 |
| `gt` / `gte` | 大于 / 大于等于（数字） | `10` |
| `lt` / `lte` | 小于 / 小于等于（数字） | `10` |

字符串比较默认**不区分大小写**；需要区分时把「区分大小写」打开。

## 5. 完整例子

假设上游传来：

```json
{
  "order": {
    "priority": "high",
    "message": "error: payment timeout",
    "amount": 128
  }
}
```

取值路径填 `order.priority`，条件写：

```json
[
  { "label": "高优先级", "operator": "equals", "value": "high" },
  { "label": "错误消息", "operator": "contains", "value": "error" },
  { "label": "金额较大", "operator": "gt", "value": 100 },
  { "label": "兜底非空", "operator": "truthy", "value": "" }
]
```

执行结果：第一条就命中 `high`，所以只走 `case_1`；`case_2`、`case_3`、`case_4` 和 `else` 都不会执行。

如果想让「金额大于 100」优先，就把这一条放到数组第一项。

## 6. 输出

除了分支端口，节点还会输出：

| 字段 | 说明 |
|---|---|
| `branch` | 命中的 `label`；没命中时是 `否则` |
| `branch_index` | 1～4；没命中是 0 |
| `port` | `case_1`～`case_4` 或 `else` |
| `value` | 实际参与比较的值 |
| `matched` | 是否命中 |

## 7. 常见错误

- **用了中文引号**：JSON 必须用英文 `"`。
- **对象忘了大括号**：每一项都必须是 `{ ... }`。
- **把 `value` 写成 `"100"` 却用 `gt`**：`gt` 会转数字，通常没问题；但 `equals` 对数字和字符串的处理不同，注意类型。
- **条件顺序写反**：数组是从上到下匹配，越具体的条件越要放前面。
- **字段路径多写了 `input.`**：`field` 是相对输入内容的路径；上游如果是整个对象，直接写 `order.priority`。
- **超过 4 条**：第 5 条起不会生效；需要更多分支时，把 `case_4` 接到下一个多级判断节点继续分流。

## 8. 调试建议

运行后看日志里的「多级判断命中：…（路径 …）」，它会告诉你实际取了哪个路径、命中了哪个分支。如果总是走 `else`，先检查 `field` 和 `value` 的数据类型。

延伸阅读：[JSON 语法（中文）](https://www.json.org/json-zh.html)、[正则表达式在线测试](https://regex101.com/)。
