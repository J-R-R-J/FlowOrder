# 文档加载（document_loader）

把工作区内的 UTF-8 文本、Markdown、JSON 文件，或直接填写的文本，转成统一的 `{text, metadata}` 文档，供切分/检索节点使用。

## 输入

| 端口 | 类型 | 说明 |
| --- | --- | --- |
| path | string | 文件路径；相对路径按 FlowOrder 数据目录解析 |
| input | any | 文本或路径；`params.text` 为空时读取 |

## 参数

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| path | 空 | 文件路径，相对数据目录或绝对路径 |
| text | 空 | 直接文本，优先于文件 |
| max_chars | 0 | 输出截断长度，0 不截断 |

## 输出

| 端口 | 类型 | 说明 |
| --- | --- | --- |
| documents | array | 单个 `{text, metadata}` |
| count | integer | 固定为 1 |
| text | string | 文档正文 |
| metadata | dict | source/path/suffix/bytes，截断时带 `truncated` |

## 安全与限制

- 文件读取使用句柄级校验（拒绝符号链接/重解析点、ADS、越界路径），根目录为 FlowOrder 数据目录。
- 单文件上限 2MiB，仅接受 UTF-8（允许 BOM）。
- 不访问网络；路径为空且无文本时报错。
