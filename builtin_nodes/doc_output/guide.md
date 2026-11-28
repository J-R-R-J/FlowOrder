# 文档输出

把上游传来的 Markdown / 纯文本渲染成 **PDF**、**DOCX** 或 **MD**，用于生成报告、通知、交付文档。

渲染在独立的 Worker 子进程中完成，图片、公式、字体和输出路径都经过安全边界校验；上游内容只能决定“写什么”，不能决定“写到哪”。

## 1. 输入与输出

### 输入端口

| 端口 | 类型 | 说明 |
|---|---|---|
| `trigger` | Any | 触发信号，可用于控制执行顺序 |
| `md_content` | String | 要渲染的 Markdown/文本，UTF-8 编码后不超过 **500KB** |
| `output_format` | Enum | `PDF` / `DOCX` / `MD`；留空时使用参数里的默认格式 |
| `output_path` | String | 期望的文件名；会被强制改写为 `outputs/<uuid8>_<安全名>.<ext>` |

### 输出端口

| 端口 | 类型 | 说明 |
|---|---|---|
| `file_path` | String | 生成文件在数据目录中的绝对路径 |
| `status` | Boolean | 渲染成功时为 `true`；失败会直接抛出错误，由执行器标记节点失败 |

```text
上游 Markdown ──► 文档输出 ──► outputs/3f2a9c11_季度报告.pdf
```

## 2. 参数

| 参数 | 默认值 | 说明 |
|---|---|---|
| 中文字体 `cn_font` | `msyh` | `msyh`=微软雅黑，`simhei`=黑体，`simsun`=宋体 |
| 英文字体 `en_font` | `arial` | `arial`=Arial，`times`=Times New Roman |
| 安全模式 `safe_mode` | `true` | 开启时公式以纯文本（LaTeX 原文）降级、不调用 mathtext，且图片校验失败直接终止；关闭时才渲染公式（单条 3 秒熔断）并跳过问题图片 |
| 默认格式 `output_format` | `PDF` | 输入端口 `output_format` 为空时使用 |
| 默认文件名 `output_name` | `document` | `output_path` 为空时使用 |
| 最多图片数 `max_images` | `20` | 0 表示不渲染图片；最大 100 |

字体只按**白名单 key** 查找固定文件：先查节点自带的 `builtin_nodes/doc_output/assets/fonts/<key>.ttf|.ttc|.otf`，再查 `C:/Windows/Fonts/`。传入绝对路径或未知 key 不会加载任何自定义字体，只会降级默认字体并记 warning。中英文混排的正文以中文字体为主（中文字体自带拉丁字形），英文字体用于代码块等纯英文内容。

## 3. 支持的 Markdown

- 标题：`#` ~ `######`
- 段落、**粗体**、*斜体*、`行内代码`、链接（只保留链接文字）
- 无序列表 `-` / `*` / `+`，有序列表 `1.` / `1)`
- 围栏代码块（``` 或 ~~~），保留缩进
- 引用 `>`
- 图片：`![说明](uploads/图片.png)`
- 公式：行内 `$...$`，块级 `$$...$$`

表格、HTML 等暂不做样式化，会作为普通文本输出。

## 4. 图片怎么放

图片只允许放在数据目录的这三个子目录里：

```text
<数据目录>/
├── outputs/     ← 节点生成的文件
├── uploads/     ← 用户上传的文件
└── inputs/      ← 输入素材
```

Markdown 里用相对路径或数据目录内的绝对路径引用：

```markdown
![拓扑图](uploads/topology.png)
![流程图](outputs/7a1b2c3d_flow.png)
```

以下写法会被**直接拒绝**（安全模式下节点失败）：

- `../` 越权路径、数据目录外的绝对路径
- 符号链接 / Windows 重解析点
- Windows 8.3 短名，如 `ABCDEF~1.PNG`
- UNC 或设备路径，如 `\\server\share\x.png`、`\\.\C:\x.png`
- 备用数据流（ADS），如 `uploads/a.png:stream`
- magic number 与内容不符、无法解码的伪图片
- 单边超过 8000 像素，或总像素超过 4000 万的图片
- 大于 20MB 的图片文件

图片通过 `os.open` + `os.fstat` + `os.read` 句柄读取，并在读取前后复核文件身份，降低 TOCTOU 风险。

## 5. 公式

公式默认按 `safe_mode=true` **以纯文本（LaTeX 原文）输出**，不调用 mathtext，避免恶意公式耗尽 CPU；把安全模式关掉（`safe_mode=false`）才会用 matplotlib 的 mathtext 引擎渲染，**不需要安装 LaTeX**。

- 支持 mathtext 的常用子集：上下标、分式、根号、求和、积分、希腊字母等；
- `\displaystyle`、`\begin{cases}` 等完整 LaTeX 宏不在 mathtext 支持范围内，会降级为原文；
- `safe_mode=false` 时每条公式单独熔断 **3 秒**：超时或解析异常时保留 LaTeX 原文，并写一条 warning 日志，不会中断整篇文档；
- DOCX 中的公式按文本降级输出 LaTeX 原文。

```markdown
质能方程 $E=mc^2$，积分示例：

$$
\int_0^1 x^2 \, dx = \frac{1}{3}
$$
```

## 6. 输出文件

- 文件固定写到 `<数据目录>/outputs/`，无法通过 `output_path` 写到其他位置；
- 文件名格式：`<8 位 uuid>_<安全名>.<pdf|docx|md>`，每次运行都不会覆盖旧文件；
- 安全名只保留字母、数字、`.`、`_`、`-` 和中文，其他字符替换为 `_`；
- `output_path` 里的目录分隔符会被压平，只取最后一段作为文件名。

## 7. 完整例子

### 生成周报 PDF

输入：

```json
{
  "md_content": "# 本周进展\n\n- 完成登录改造\n- 修复导出乱码\n\n![架构图](uploads/arch.png)",
  "output_format": "PDF",
  "output_path": "周报.pdf"
}
```

输出：

```json
{
  "file_path": "C:/Users/you/AppData/Roaming/FlowOrder/outputs/9c1e4f7a_周报.pdf",
  "status": true
}
```

### 归档为 DOCX

`output_format` 填 `DOCX` 即可。DOCX 由 `zipfile` 手写 OOXML 包生成，包含 `[Content_Types].xml`、`word/document.xml`、`word/styles.xml`、图片关系等必需部件，不依赖 python-docx。

### 只保存 Markdown

`output_format` 填 `MD` 时，节点只做换行规范化（统一为 LF、去掉行尾空格、保证结尾换行）并以 UTF-8 落盘，不解析图片和公式。

## 8. 常见错误

- **`md_content` 超过 500KB**：拆分文档，或先在上游用「文本处理」截断/分段。
- **图片路径不安全**：把图片上传到 `uploads/`，并使用 `uploads/文件名` 引用；不要用 `../`。
- **图片 magic number 不受支持**：只支持 PNG / JPEG / GIF / WEBP，可用图片工具转成 PNG。
- **公式变成原文**：默认 `safe_mode=true` 就会输出 LaTeX 原文；需要排版公式时关闭安全模式，若仍降级为原文则说明超出 mathtext 支持范围或渲染超时。
- **字体 warning**：系统缺少对应字体文件时自动降级，不影响输出；可在 Windows 字体目录确认 `msyh.ttc` / `simhei.ttf` / `simsun.ttc` 是否存在。
- **渲染超时**：Worker 默认超时 180 秒；超大文档请拆分。

## 9. 安全提示

- 节点不访问网络，不会下载远程图片；Markdown 中的 `http(s)://` 图片不会嵌入。
- 输出目录由引擎指定，节点代码中没有用户可控的写盘路径。
- 公式和图片都只作为内容处理，不会被当作代码执行。
- 关闭 `safe_mode` 会让公式走 mathtext、并让问题图片被跳过；路径、magic、像素、500KB、输出目录等安全边界始终生效。
- 节点依赖已在 manifest 的 `requires.modules` 中声明（`matplotlib`、`PIL`）；缺依赖时加载器会直接禁用节点并提示。
