# 流序 FlowOrder

一个**只在本机回环地址运行**的 Agent 工作流桌面工具：pywebview 开原生窗口，FastAPI 提供 REST/WebSocket，节点插件是代码，模板是 JSON 数据。

> 当前版本：`0.6.0`。在 0.5 基础上做了启动性能与安全基线重构：节点库改为**真视口虚拟滚动**（只挂载可视区附近的卡片，动态测量高度、保留键盘导航）；启动时只静态扫描 `manifest.json`，插件在**首次执行**时才导入，并对顶层重型依赖做 AST 审计；`code` 节点在 Windows **Job Object** 中运行（挂起启动后入 Job、内存/进程数/CPU 限制、超时与 1MB 输出截断、环境变量白名单）；`http_request` / `network_check` 使用固定解析 IP 的 SSRF 安全客户端（IPv4/IPv6/元数据/保留段拦截、逐跳重定向校验、10MB 流式上限、总超时）。

---

## 1. 快速开始

```powershell
cd J:\Agent_Workspace\流序FlowOrder
python -m pip install -r requirements.txt
python main.py
```

Windows 10/11 需要 **WebView2 Runtime**（Win10 1803+ 通常已内置；Edge 更新过一般就有）。没有 WebView2 时会退回系统浏览器打开同一个回环地址。

常用启动参数：

| 参数 | 作用 |
|---|---|
| `--port 33928` | 本次启动覆盖端口 |
| `--auto-port` | 端口冲突时自动递增寻找 |
| `--no-window` | 只启动后端，不打开原生窗口 |
| `--browser` | 用系统浏览器打开 |
| `--dev` | 开发模式：监听插件目录并热重载 |
| `--data-dir D:\FlowOrderData` | 本次启动临时指定数据目录 |
| `--config path\config.json` | 指定配置文件 |
| `--version` | 显示版本 |

默认只绑定 `127.0.0.1`，局域网不可访问。端口优先级：
`--port` > `FLOWORDER_PORT` > 配置文件 > `33928`。

---

## 2. 界面（0.3 多页面）

顶部导航分为：

- **节点**：全局节点库，支持按名称/描述/ID 搜索、按分类筛选；卡片上的「加入画布」把节点放进当前画布，左下角「节点库」里的节点也可以直接拖入画布。每张卡片都有「使用指南」，由 `guide.md` 渲染，含端口、参数、JSON 写法和示例。
- **工作流**：三栏画布（节点库 / 画布 / 属性与运行检查器）+ 实时日志。节点库默认展开全部分类，标题栏提供“展开全部 / 收起全部 / 重载插件 / 折叠节点库”；底部快捷栏覆盖全部节点分类，超出宽度可横向滚动，点击会展开并跳转到对应分类。左侧“模板”标签内也有搜索框。左右两栏都可以折叠成侧边窄条，把空间让给画布。
- **模板**：模板卡片库，支持搜索、内置/我的筛选、导入、导出、新建。
- **运行**：跨模板的运行历史表，支持停止、查看详情。
- **设置**：模型密钥、API 余额、本地 Ollama、网络代理、自动化触发、数据与存储、运行/端口/外观、关于。

画布按 `DESIGN.md` 的深色控制台语言重构：近黑画布、Binance Yellow `#FCD535` 作为唯一主强调色、绿色/红色只表示运行状态、细边框、低圆角、无紫色渐变。节点卡片使用 `248×168`，描述两行截断，并在卡片上直接显示最多 3 个关键参数（标签 + 截断值），改完参数后无需再点开检查器确认；端口标签默认隐藏、悬停/选中才出现，并且始终放在节点外侧，避免文字与端口标签重叠；适应画布最大缩放到 100%，避免小流程被放大到 200% 后发虚。默认窗口 `1400×800`，在 125% DPI 下也能给画布留出足够宽度。

---

## 3. 节点

当前内置 **36 个节点**，全部是 `builtin_nodes/<id>/manifest.json` + `main.py` 的独立插件；也可以按同样结构在数据目录 `nodes/` 下添加用户节点。插件可带 `guide.md`（Markdown 使用指南）、`card.html/css/js`（自定义节点卡片）、`assets/`（图片/字体/数据）、`scripts/`（.bat/.ps1/.psl）和 `lib/`（Python 依赖或 DLL），格式见 [PLUGIN.md](PLUGIN.md)。插件运行时可以用 `self.plugin_file("scripts", "run.ps1")` 定位自带文件；卡片里的相对图片路径会自动改写，JS 可用 `context.asset()`。

### 3.1 AI 与文件

| id | 名称 | 说明 |
|---|---|---|
| `agent_model` | 模型调用 | DeepSeek / Kimi / 通义千问 / GLM / 火山引擎 / OpenAI 兼容接口；支持系统提示词、温度、最大 Token、思考强度、JSON 输出、逐项批处理、`history` 对话历史端口、`files` 附件端口（文本内联、图片多模态） |
| `intent` | 意图识别 / 问题分类 | 用 LLM 把输入匹配到预设意图，输出 `result` 对象（含 `classificationId`、`intent`、`reason`）与 `case_1`…`case_4` / `else` 分支端口 |
| `prompt_template` | 提示词模板 | 用 `{{input.x}}`、`{{item}}` 组装角色与用户提示词，输出 `text` / `messages` |
| `smart_route` | 智能路由 | 用本地 Ollama 轻量模型判断复杂度，在候选模型间分发；本地故障自动改用规则，候选失败按兜底链降级 |
| `agent_memory` | 会话记忆 | 把多轮消息持久化到数据目录 `memory/`，支持 read / append / append_exchange / replace / clear；`append_exchange` 在模型成功后一次性写入用户与助手两条消息 |
| `file_upload` | 文件上传 | 从 `uploads/` 或绝对路径读取文件，输出 `file` 文件引用、文本、Base64、元信息；属性面板可直接上传（默认上限 25MB），图片显示缩略图，普通文件显示默认应用图标/名称，点击文件卡用系统默认程序打开 |
| `reply` | 直接回复 | 把文本/JSON 推送到运行界面（toast + 日志），可作为分支终点 |
| `file_output` | 文件输出 | 写入 `outputs/`，支持 text / json / base64、追加；生成可下载相对路径 |

模型节点默认值来自「设置 → 模型与密钥」；每个节点可单独覆盖提供商、模型和思考强度。温度和最大输出 Token 在 UI 与后端双重限制为非负（温度 0–2，Token ≥1）。大批量任务可以用 `loop` 产出 `items`，再打开模型节点的「批量模式（逐项调用）」。

内置模板 **「AI 对话（上下文）」** 把 `agent_memory`、`knowledge_search`、`prompt_template`、`agent_model` 与 `reply` 串成一条多轮对话链：先读取历史消息，检索本地知识并组装提示词，把历史接到模型的 `history` 端口；模型成功后，才用 `agent_memory` 的 `append_exchange` 一次性写入“用户 + 助手”两条消息。模型失败时不会留下半轮对话。模板不包含密钥；未配置 API Key 时会在模型节点给出明确配置提示，知识库为空也能正常回答。

附件规则：文件节点的 `file` 输出连到模型的 `files` 输入。文本 / 代码 / JSON 会内联到用户消息；图片会按 OpenAI 兼容的 `image_url` 多模态内容发送；其他二进制只附带文件名、MIME 与大小，不会把整个文件硬塞进上下文。DeepSeek 等纯文本模型不保证支持图片，接口会返回明确错误。

图片工作流：`file_upload` 上传图片后，属性面板会显示缩略图，点击进入灯箱，可滚轮/按钮缩放、拖动平移、双击在 100% 与 200% 间切换，Esc 关闭；节点运行输出和设置页的最近文件也会为 `uploads/`、`outputs/` 下的图片生成缩略图。预览走内联 `/api/files/preview`，下载仍走 `/api/files/download`。超过 50MB 的图片不生成缩略图，改为默认应用图标；文件不存在、没有默认程序或图标读取失败时都有降级 UI，不会崩溃。普通文件的图标和默认应用名通过 `/api/files/info` 从注册表/Shell 读取，点击文件卡或「打开」调用系统默认程序。

### 3.2 逻辑

| id | 名称 | 说明 |
|---|---|---|
| `condition` | 条件判断 | truthy / equals / contains / regex / gt / lt |
| `switch` | 多级判断 | 类似 `if / elif / else`，最多 4 个分支 + else；只激活命中的出边，其余分支自动 `skipped` |
| `loop` | 循环 / 遍历 | 解析数组，逐项提取、模板化或分块，输出 `items` / `text` / `count` |
| `filter` | 过滤 / 去重 | 按字段条件筛选，支持去重与数量上限 |
| `if_else` | 条件分支（True / False） | 支持单条件或条件组、AND / OR；只激活 `true` 或 `false` 物理端口，可直接在画布上看出走向 |
| `merge` | 合并 | 汇总多路上游，array / object / last 三种模式 |
| `json_extract` | 字段提取 | 按点路径从 JSON / 上游对象取值 |

`switch` 的分支端口是 `case_1`…`case_4`、`else`；从对应端口拉线即可。引擎会按节点输出的 `_active_ports` 只激活命中的边，未命中的下游标记为跳过。`if_else` 使用 `true` / `false` 两个物理端口；分支汇合到同一节点时，引擎只要求至少一条命中分支成功，不会被跳过的兄弟分支拖累。

### 3.3 数据、代码与状态

| id | 名称 | 说明 |
|---|---|---|
| `text` | 文本处理 | trim / upper / lower / replace / regex_replace / regex_extract / split / join / substring / strip_html / length / json_pretty；输出 `text` / `items` / `count` / `json` |
| `funnel` | 漏斗 | 纵向条目列表，底部 `+` 增加条目；每个条目左侧有独立的「数据 / 字段」输入端口，字段配置覆盖上游、空值不输出；`data` 与 `fields` 从两个独立端口输出，另有 `count` |
| `broadcast_send` | 发送广播 | 只有输入端口、没有输出端口；把数据或 `true` 发到具名频道，支持顺延时长、动态时长路径、数组拆包；发送端无冷却 |
| `broadcast_receive` | 接收广播 | 没有输入端口；绑定一个广播名称并触发下游，接收端独立冷却、冷却期数据包直接丢弃；支持 collect / first 两种接收方式 |
| `detector` | 侦测器 | 一对一侦测指定节点（ID 或名称），可等待目标结束，输出 `working` / `status` / `detail`；输入端口只允许接一根线，属性面板提供目标下拉框 |
| `code` | 代码 / 脚本 | 执行 Python、PowerShell 或 CMD。Python 使用 `data` 或 `main(data)`；PowerShell（`powershell` / `ps1` / `psl`）使用 `$FlowInput` / `$FlowOutput`；CMD 可用 `%FLOWORDER_INPUT_FILE%` / `%FLOWORDER_OUTPUT_FILE%`。脚本以当前用户权限在本机运行 |
| `flow_state` | 流程状态 | 本次运行内共享键值状态，set / get / delete / list / clear；解决非相邻节点之间的数据传递 |
| `delay` | 等待 | 预设秒数 + 动态 `wait_time` 输入；支持秒/毫秒、非法值回退，以及最大等待阈值截断 |
| `start_process` | 开启进程 | 仅接受绝对路径，支持参数与工作目录；可等待退出并返回 PID |
| `stop_process` | 结束进程 | 按 PID / 进程名 / 绝对路径结束；支持优雅关闭（WM_CLOSE）与强制结束进程树，内置系统进程黑名单和 ACCESS_DENIED 报错 |

Python 代码节点返回的 `result` 或 `main(data)` 返回值会被序列化为 `json`；PowerShell/CMD 的输出文件或标准输出会尝试解析为 JSON。代码节点有独立超时，默认 30 秒，最大 120 秒。

**漏斗语义**：漏斗卡片是纵向条目列表，底部 `+` 增加条目（最多 8 条）；每个条目对应左侧一对端口 `entryN_data` / `entryN_fields`。数据端口接收原始数据（列表会按条展开），字段端口接收上游字段；条目里手动填写的字段覆盖上游同名字段，`None` 与空字符串不输出，`false` / `0` 会保留。关闭“继承上游字段”后只使用条目配置。顶部 `trigger` 端口只接一根线，明确收到 `false` 触发时漏斗输出空。输出 `data` 与 `fields` 是两个对齐的数组。`mode` 记录并发/顺序意图，漏斗本身只负责汇总，下游仍是一次运行；需要逐条处理时接 `loop`。旧模板的共享 `data` / `fields` 端口会以「旧版」端口保留，旧的 `{"field":"temperature","value":0.7}` 条目写法也仍然兼容。

**广播语义**：广播只在同一次运行内存在。发送端发完即结束，没有冷却；接收端在首次接收瞬间按数据包里的 `duration` 进入独立冷却，冷却期内到达的包直接丢弃、不排队。一个接收端只绑定一个名称，多个接收端可监听同名广播。执行器会为接收端预留额外线程，并在所有发送端结束后关闭频道，避免等待死锁。由于 DAG 节点每次运行只执行一次，接收端默认用 `collect` 收集本次窗口内的包并通过 `packets` 输出；需要“收到第一个就往下走”时改用 `first`。单频道最多保留 1000 个数据包。

### 3.4 知识库与数据库

| id | 名称 | 说明 |
|---|---|---|
| `knowledge_search` | 知识库检索 | 在数据目录 `knowledge/` 下按 collection 做本地关键词检索，输出 `result` 片段数组、拼接 `text`、`count`、`query`；无需向量库 |
| `knowledge_write` | 知识库写入 | 把文本与元数据写入 `knowledge/<collection>/`，返回文档 `id`、`path`、`bytes` |
| `sqlite` | SQLite 数据库 | 对数据目录 `databases/` 下的库执行 query / execute，支持 JSON 参数、只读打开，返回行、列、影响行数与最后插入 ID |

知识库是轻量本地词法检索，不是向量语义检索；写入的文件不会被“清理数据存储”删除。

### 3.5 触发与网络

| id | 名称 | 说明 |
|---|---|---|
| `schedule_trigger` | 定时触发 | 间隔 / 每天 / 每周；自动启动保存后的用户模板 |
| `process_trigger` | 进程触发 | 检测进程启动、退出或持续运行 |
| `window_trigger` | 窗口触发 | 检测前台窗口标题出现、持续存在或消失 |
| `http_request` | HTTP 请求 | GET/POST/PUT/PATCH/DELETE/HEAD，遵循全局代理 |
| `network_check` | 网络检测 | HTTP 状态、TCP 端口、DNS 解析，遵循全局代理 |

触发节点在画布上可见、可手动运行；后台轮询器只扫描 **用户模板**，内置模板不会被自动触发。同一模板正在运行时不会叠加启动。触发器状态写入数据目录 `triggers.json`，重启后延续上次状态。

### 3.6 暂未内置的节点

- 图像 / 视频生成：不同厂商的接口与计费差异较大，当前可通过 `http_request` 或 `code` 节点接入具体 API；
- 人工审批 / Human-in-the-Loop：需要运行暂停、恢复与前端表单，当前执行器尚未实现“等待中”状态；
- 真正的子图并行批处理：现有 `loop` 负责数组拆分、模型节点负责逐项批处理，复杂并行可用 `code` 节点实现；
- 广播的“多次重复触发下游”：当前 DAG 每次运行每个节点只执行一次，接收端把发送窗口内的包聚合到 `packets`，下游执行一次；需要逐包处理时可在下游接 `loop` 遍历 `packets`。发送端的 `duration` 用于接收端独立冷却，不会让发送节点长时间驻留。

### 3.7 基础

| id | 名称 | 说明 |
|---|---|---|
| `start` | 开始 | 流程入口；可设置启动数据 `payload`，并用 `variables` JSON 声明默认变量 |
| `end` | 结束 | 收集上游结果；可选 `outputs` JSON 声明多个最终输出变量 |
| `reply` | 直接回复 | 把文本/JSON 推送到运行界面（toast + 日志），可作为分支终点 |

---

## 4. 模型与密钥安全

在「设置 → 模型与密钥」中配置：

- 提供商：DeepSeek、Kimi（月之暗面）、通义千问（阿里云百炼）、GLM（智谱）、火山引擎（方舟）、OpenAI、本地 Ollama。
- 每个提供商可保存、测试、清除密钥；“获取可用模型”会调用该厂商的 `/models` 接口列出模型，并可一键填入默认模型。
- 设置页的 **API 余额** 卡片对每个已绑定密钥的提供商**异步**读取余额：DeepSeek、Kimi 已接入公开 Billing 接口；其余厂商没有公开余额接口时显示“不支持余额查询”，失败时显示“获取失败”并可单行重试，不会阻塞设置页。
- **本地模型（Ollama）**：配置服务地址（默认 `http://127.0.0.1:11434`）、本地路由模型和探测超时；无需 API Key。智能路由节点先做健康检查，本地不可用时自动改用规则路由，候选模型失败时按兜底链继续。
- “测试连通”和“获取可用模型”都支持直接使用输入框中**尚未保存**的 Key；留空时才读取已保存密钥/环境变量。
- **API Key 不写入 `config.json`、模板或日志**。
- 保存时使用 **Windows DPAPI（当前用户）** 加密写入数据目录 `secrets.bin`；同时注入当前进程的环境变量，节点通过环境变量/密钥库读取。
- 界面只显示掩码和来源；不会回传明文。
- 也支持使用外部环境变量（优先按提供商的第一个变量名读取）：
  - `DEEPSEEK_API_KEY`
  - `MOONSHOT_API_KEY` / `KIMI_API_KEY`
  - `DASHSCOPE_API_KEY` / `QWEN_API_KEY`
  - `ZHIPUAI_API_KEY` / `GLM_API_KEY`
  - `ARK_API_KEY` / `VOLCENGINE_API_KEY`
  - `OPENAI_API_KEY`

厂商差异由 `backend/providers.py` 自动适配：

- DeepSeek `deepseek-reasoner` 自动移除 `temperature`、`response_format` 等不兼容参数；
- Qwen3 使用 `enable_thinking`；
- GLM / 火山引擎使用 `thinking.type`；
- OpenAI 使用 `reasoning_effort`；
- 遇到厂商 400 “未知/不支持的参数” 时，自动降级并重试一次；
- 统一解析 `content` / `reasoning_content` / `usage`。

非 Windows 平台没有 DPAPI 时，密钥库会拒绝落盘，需使用外部环境变量。

---

## 5. 网络与代理

「设置 → 网络与代理」支持：

- 跟随系统/环境变量；
- 直连（显式禁用代理）；
- 手动 HTTP/HTTPS 代理；
- 代理用户名、DPAPI 加密的代理密码、绕过列表、请求超时；
- 一键测试当前代理出口。

模型请求、HTTP 节点、网络检测共用同一套代理。代理密码不进入 `config.json`。

---

## 6. 端口与数据目录

### 端口

- 设置页可修改服务端口和端口模式（固定 / 自动递增）。
- 保存后写入 `config.json`，**当前进程继续使用旧端口**；关闭应用并重新运行 `main.py` 后生效。设置页会显示“当前运行端口”和“保存后需重启”的提示。
- 命令行 `--port` / `--auto-port` 只覆盖本次启动，不写回文件。

### 数据目录

默认：

```text
C:\Users\<用户名>\AppData\Roaming\FlowOrder
```

目录内容：

```text
config.json
secrets.bin          # DPAPI 加密的密钥库
location.json        # 仅自定义目录时存在，固定位置的指针
logs/                # app.log、crash.log，轮转
runs/                # 运行产物
templates/           # 用户模板
nodes/               # 用户节点插件
plugin_libs/         # 用户插件的第三方依赖（pip --target；插件也可自带 lib/）
uploads/             # 文件上传
outputs/             # 文件输出
memory/              # 会话记忆
knowledge/           # 本地知识库 collection
databases/           # SQLite 数据库
tmp/                 # 代码节点临时目录
triggers.json        # 触发器状态
```

优先级：
`--data-dir` > `FLOWORDER_DATA_DIR` > `%APPDATA%\FlowOrder\location.json` 指针 > 默认目录。

设置页支持：

- 查看当前/默认目录、各分区占用、磁盘可用；
- 选择目录、打开目录；
- **迁移并切换**（复制 config/templates/nodes，旧目录保留，重启生效）；
- **恢复默认目录**；
- **清理数据存储**按钮：清理 `runs/`、轮转日志、`tmp/`、`config.json.bad`；模板、节点、知识库、数据库、当前日志不会被自动删除；
- 自动清理开关、保留天数、`crash.log` 上限、单文件上传上限。

---

## 7. 模板格式与“节点内容会不会保存”

**会。** 模板保存时，每个节点的 `params` 会完整写入模板 JSON；例如模型节点的提供商、模型名、系统提示词、提示词模板、温度、思考强度，文件节点的路径，循环节点的数组 JSON，都会保存。运行时产生的 `node_outputs`、日志、运行结果**不会**写进模板，只保存在本次运行记录里。

API Key 不属于节点参数：节点只保存 `provider` 和 `model`，密钥由密钥库/环境变量提供。

```json
{
  "schemaVersion": "1.0.0",
  "id": "hello_flow",
  "name": "你好，流序",
  "variables": {"greeting": "你好"},
  "nodes": [
    {
      "id": "log",
      "type": "log",
      "label": "打印",
      "params": {"message": "{{greeting}}"},
      "x": 400,
      "y": 180
    }
  ],
  "edges": []
}
```

参数插值：

- `{{变量名}}` / `{{vars.变量名}}` 引用模板变量；
- `{{env.NAME}}` 或 `${ENV:NAME}` 从系统环境变量读取；
- AI/文件/循环节点额外支持 `{{input.x}}`、`{{item.x}}`、`{{input.text}}`。

---

## 8. API 摘要

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/health` | 健康检查 |
| GET | `/api/meta` | 版本、数据目录、当前/已配置端口 |
| GET | `/api/nodes` | 节点 manifest + 插件状态 + 运行时/ABI/依赖目录 |
| GET | `/api/nodes/{id}/card` | 插件自定义卡片的 html/css/js 与高度 |
| GET | `/api/nodes/{id}/card/{asset}` | 单个卡片资源（含 `card.js` 相对 import） |
| GET | `/api/nodes/{id}/asset/{path}` | 插件目录内任意资源（图片/脚本/DLL，64MB 上限，禁越界） |
| GET/POST | `/api/templates` | 列表/保存模板 |
| GET/DELETE | `/api/templates/{id}` | 读取/删除用户模板 |
| POST | `/api/runs` | 运行模板（`template_id` 或内联 `template`） |
| GET | `/api/runs` / `/api/runs/{id}` | 运行列表/详情 |
| POST | `/api/runs/{id}/cancel` | 取消运行 |
| GET/POST | `/api/config` | 配置读写（端口等重启生效） |
| GET | `/api/providers` | 提供商与密钥状态（只返回掩码） |
| POST/DELETE | `/api/providers/{id}/secret` | 加密保存/清除密钥 |
| POST | `/api/providers/{id}/test` | 连通性测试（可带临时 `api_key`） |
| POST | `/api/providers/{id}/models` | 获取可用模型（可带临时 `api_key`；不支持时回退内置建议） |
| GET | `/api/providers/{id}/balance` | 异步查询厂商余额（无公开接口时返回 supported=false） |
| GET | `/api/network` | 代理状态 |
| POST/DELETE | `/api/network/secret` | 加密保存/清除代理密码 |
| POST | `/api/network/test` | 代理出口测试 |
| POST | `/api/files/upload` | Base64 JSON 上传（无需 multipart） |
| GET | `/api/files/info` | 文件存在性、大小、MIME、默认应用、图标地址 |
| GET | `/api/files/icon` | 默认应用/文件类型图标 PNG |
| POST | `/api/files/open` | 用系统默认程序打开文件 |
| POST | `/api/open-url` | 只允许 http/https 链接交给系统浏览器 |
| GET | `/api/files` / `/api/files/download` | 最近文件/受限下载 |
| GET | `/api/automation` | 触发器状态 |
| POST | `/api/automation/check` | 立即检查一次 |
| GET/POST | `/api/storage` / `/cleanup` / `/migrate` | 统计/清理/迁移 |
| WS | `/ws` | 运行状态、节点状态、日志、触发器事件、`direct_reply` 直接回复 |

---

## 9. 测试

```powershell
cd J:\Agent_Workspace\流序FlowOrder
$env:PYTHONPATH='J:\Agent_Workspace\流序FlowOrder'
python -m unittest discover -s tests -t . -v
```

0.6 覆盖 **91 项**：原有 schema/engine/storage/API，加上 DPAPI 密钥往返与明文检查、厂商 payload 适配与负值钳制、模型列表解析、分支汇合、if/else 与意图路由、文本处理、Python/PowerShell/CMD 代码节点、流程状态、知识库写入/检索、SQLite CRUD、直接回复、循环、文件输入输出与文件引用、图片内联预览与默认应用图标、会话记忆、模型历史/附件消息、漏斗逐条目端口与字段覆盖、一对一侦测与单线约束、广播收发与无发送端跳过、动态等待与阈值截断、进程启动/结束与黑名单、智能路由健康检查/规则降级/候选兜底、插件自带 `lib/` 与 ABI 校验、运行失败全链路 API 用例、触发时间计算、代理密码脱敏，以及 0.6 新增的静态扫描不执行插件代码、顶层重型导入告警、Job Object 超时/输出上限/环境变量清理、SSRF 与 CRLF 拦截。测试在 `.testdata/` 下创建隔离目录，不碰真实 `%APPDATA%` 数据。

---

## 10. 打包（可选）

```powershell
python -m pip install pyinstaller
pyinstaller floworder.spec
```

- `onedir`，产物在 `dist/FlowOrder/`。
- `.spec` 已收集 `webview`、`frontend/`、`builtin_nodes/`、`templates/`。
- 目标机器需要 WebView2 Runtime，但**不需要安装 Python**：包内保留 Python 3.13 解释器，用户 `.py` 插件仍可热加载。
- 注意：`code` 节点的 **Python 模式**会启动独立解释器；如果目标机器没有 Python，可把 Windows embeddable Python 放到 `FlowOrder.exe` 同级的 `runtime/` 目录（或系统 PATH）。这不影响插件节点加载，插件自带 `lib/` 仍由主进程直接导入。
- 第三方依赖有三种无 Python 方案（详见 [PLUGIN.md](PLUGIN.md#3-打包后没有-python-的依赖预案)）：
  1. 插件自带 `lib/`，作者在开发机用 `pip install --target nodes/<id>/lib` 打包依赖；
  2. 把依赖预装进数据目录 `plugin_libs/` 后随安装包/部署脚本分发；
  3. ABI 不匹配时由插件调用外部 Python 子进程，FlowOrder 只传 JSON。
- `manifest.json` 的 `requires.python` / `requires.abi` / `requires.platform` / `requires.modules` 会在加载前检查；不满足时只禁用该插件，并在「节点」页顶部和 `/api/nodes` 的 `failures` 里给出原因。

---

## 11. 安全与边界

- 只监听 `127.0.0.1`；没有多用户/远程访问。
- 模型密钥使用 Windows DPAPI 加密落盘 + 进程环境变量注入；不写入模板/配置/日志。
- 代理密码同样加密；网络测试不会回显密码。
- 文件下载接口只允许 `uploads/`、`outputs/` 下的路径，阻止 `..` 越界。
- 插件是本地 Python 代码，首次执行时导入并注册；启动扫描不会执行插件代码，但**运行时仍拥有主进程权限**，只加载可信插件。顶层重型导入会被 AST 审计并在 `/api/nodes` 的 `audit` 字段与日志里告警；`tools/audit_imports.py` 可用于 CI 门禁。
- 触发器和节点可以执行 HTTP、文件读写、进程检测；默认只对本机用户开放，请勿把端口暴露到局域网。
- 运行历史、日志、广播队列有上限；节点输出会截断，避免大响应撑爆内存。
