# 文档加载（document_loader）

把工作区内的 UTF-8 文本、Markdown、JSON 文件、`.enbx` 课件包，或直接填写的文本，转成统一的 `{text, metadata}` 文档，供切分/检索/模型节点使用。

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
| text | string | 文档正文（`.enbx` 为各页 `<Text>` 文本按页拼接） |
| metadata | dict | source/path/suffix/bytes；`.enbx` 额外含 `format=enbx`、`slides`、`images`、`image_count`；失败时含 `enbx_error` |
| images | array | `.enbx` 内提取出的图片绝对路径（其它格式为空数组） |

## `.enbx` 课件包

`.enbx` 是 ZIP 容器：读取 `Slides/Slide_*.xml` 里的 `<Text>` 元素，按页号自然排序后拼接；图片（PNG/JPEG/GIF/WEBP/BMP）提取到 `<数据目录>/outputs/enbx/`，文件名用内容名哈希，避免冲突。

- 单包上限 64MB；单个 XML ≤ 8MB；最多提取 50 张图片、单张 ≤ 20MB。
- 拒绝 `..`、绝对路径、盘符等 ZIP 路径穿越条目，不写出 `outputs/enbx/` 之外。
- **失败降级**：不是合法 ZIP、CRC 校验失败或 XML 解析失败时，节点不报错，返回空文本并在 `metadata.enbx_error` 写明原因、日志 warning；下游可继续运行。
- 没有单独的“enbx 处理器节点”：模板直接复用本节点。

## 安全与限制

- 文件读取使用句柄级校验（拒绝符号链接/重解析点、ADS、越界路径），根目录为 FlowOrder 数据目录。
- 普通文本单文件上限 2MiB，`.enbx` 上限 64MiB；仅接受 UTF-8（允许 BOM）。
- 不访问网络；路径为空且无文本时报错。

## 示例：学习工作流

模板 `study_workflow` 用本节点读取用户运行时传入的 `.enbx`，把 `text` 汇入提示词；图片理解结果与 `stu.md` 原文一起交给模型，最后输出 MD/DOCX/PDF。`stu.md` 不内置在模板里，由变量 `stu_path` 指向用户文件。
