# 图像理解（vision_to_text）

把本地图片转成 `data:` URL 交给多模态模型，按提示词输出描述、OCR 或问答结果。

## 输入 / 输出

| 端口 | 类型 | 说明 |
| --- | --- | --- |
| image | any | 图片绝对/相对路径，或 `{path}` 对象 |
| input | any | 提示词；`params.prompt` 为空时使用 |
| text | string | 模型输出 |
| model | string | 实际模型 |
| usage | dict | Token 用量 |

## 参数

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| provider / model | 空 | 留空用设置页默认 |
| image | 空 | 图片路径；相对路径按 FlowOrder 数据目录解析 |
| prompt | 描述图片 | 提示词模板，支持 `{{input}}` |
| system_prompt | 空 | 系统提示词 |
| max_mb | 10 | 图片大小上限，1–50MB |

## 安全与限制

- 文件读取走 `safe_path`：句柄级校验、拒绝重解析点/ADS/越界路径。
- 仅接受 PNG/JPEG/GIF/WEBP 魔数；其他格式直接拒绝，不做“按扩展名猜测”。
- 图片转 base64 后随请求发送；超过上限在读取前拒绝。
- 模型输出视为不可信文本，需要结构化时接 `output_parser`。
