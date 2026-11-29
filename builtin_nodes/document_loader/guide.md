# 文档加载（document_loader）

把工作区内的文本文件或常见文档包转成统一的 `{text, metadata}`，并提取包内图片。**不是 enbx 专用**：支持 docx/pptx/xlsx/enbx/epub/zip，未知扩展按 UTF-8 文本处理。

## 输入 / 参数

| 端口 | 类型 | 说明 |
| --- | --- | --- |
| path | string | 文件路径；相对路径按数据目录解析 |
| input | any | 文本或路径 |

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| path | 空 | 文件路径（相对数据目录或绝对） |
| text | 空 | 直接文本，优先于文件 |
| max_chars | 0 | 输出截断长度，0 不截断 |

## 输出

| 端口 | 类型 | 说明 |
| --- | --- | --- |
| documents | array | 单个 `{text, metadata}` |
| count | integer | 固定 1 |
| text | string | 提取出的正文 |
| metadata | dict | `format`、`entries`、`images`、`image_count`；截断时 `truncated`，失败时 `extract_error` |
| images | array | 包内图片的绝对路径 |

## 支持的包格式

| 扩展 | 文本来源 | 图片目录 |
| --- | --- | --- |
| `.docx` | `word/document.xml` 的 `w:t` | `outputs/extracted/` |
| `.pptx` | `ppt/slides/slide*.xml` 的 `a:t` | `outputs/extracted/` |
| `.xlsx` | `xl/sharedStrings.xml` 与 `xl/worksheets/*.xml` 的 `t` | `outputs/extracted/` |
| `.enbx` | `Slides/Slide*.xml` 的 `Text` | `outputs/enbx/` |
| `.epub` | `.xhtml/.html` | `outputs/extracted/` |
| `.zip` | 任意 `.xml/.xhtml/.html/.txt/.md` | `outputs/extracted/` |

普通 `.txt/.md/.json/.yaml/.csv` 等按 UTF-8 文本读取。

## 安全与降级

- 句柄级路径校验，拒绝符号链接/重解析点、越界路径；文本 2MB，包 64MB，单 XML 8MB，图片最多 50 张、单张 20MB。
- ZIP 路径穿越（`..`、绝对路径、盘符）一律跳过；图片只写 `outputs/` 下。
- 坏包/坏 XML 不报错：返回空文本并写 `metadata.extract_error`，日志 warning，下游可继续。
- 不访问网络。

## 示例：学习工作流

`study_workflow` 模板把 `.enbx` 当素材读取（文本 + 图片）；`stu.md` 不作为素材，而是作为 **system 技能**接到 `chat_llm` 的 `system` 端口。
