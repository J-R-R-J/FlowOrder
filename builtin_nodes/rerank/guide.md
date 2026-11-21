# 检索重排序（rerank）

对候选文档做本地词面重排，适合没有云端 Rerank 额度时先做一轮降噪；需要语义精排时再换成云端 Rerank。

## 输入

| 端口 | 类型 | 说明 |
| --- | --- | --- |
| query | string | 查询词；留空时读取 params.query 或 input 文本 |
| documents | array | `[{text, metadata?}]` 或字符串数组 |

## 参数

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| query | 空 | 查询词，优先于端口 |
| top_k | 5 | 保留前 K 条；0 表示全部 |
| phrase_bonus | 0.5 | 查询整句出现在文档中时的加分 |

## 输出

| 端口 | 类型 | 说明 |
| --- | --- | --- |
| ranked_documents | array | 原文档 + `score` + `metadata.source_index` |
| scores | array | 与文档一一对应的分数 |
| count | integer | 返回条数 |

## 评分

- 英文/数字按词、中文按单字切分，取查询词覆盖率（交集/查询词数）。
- 查询整句出现在文档中时加 `phrase_bonus`。
- 分数相同按原始顺序稳定排序。
- 纯本地计算，不调用模型，不产生费用。
