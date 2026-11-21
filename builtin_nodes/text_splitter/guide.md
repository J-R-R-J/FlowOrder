# 文本切分（text_splitter）

把长文本、`document_loader` 输出的文档数组切成可检索片段，供 Embedding、向量库或上下文注入使用。

## 输入

| 端口 | 类型 | 说明 |
| --- | --- | --- |
| input | any | 字符串或带 `text` 字段的对象；没有 documents 时使用 |
| documents | array | `[{text, metadata}]`，逐篇切分并保留元数据 |

## 参数

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| text | 空 | 填了则优先使用，支持 `{{input}}` 模板 |
| chunk_size | 800 | 单段最大字符数，1–100000 |
| overlap | 80 | 相邻段重叠字符数，自动夹在 `0..chunk_size-1` |
| separator | 两个换行 | 拼接 `text` 输出时使用 |

## 输出

| 端口 | 类型 | 说明 |
| --- | --- | --- |
| chunks | array | `[{id, text, metadata}]`，metadata 含 document_index/chunk_index |
| count | integer | 片段总数 |
| text | string | 所有片段用 separator 拼接 |

## 行为与限制

- 优先在 `\n\n`、`\n`、`。`、`. ` 处断开，断点必须落在该段后半程，否则按硬长度切。
- 空文档会被忽略；没有输入时输出空数组与 `count=0`。
- 纯本地计算，不访问网络。
