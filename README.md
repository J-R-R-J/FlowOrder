# 流序 FlowOrder

一个**只在本机回环地址运行**的可视化工作流桌面工具：pywebview 开原生窗口，FastAPI 提供 REST/WebSocket，节点插件是代码，模板是 JSON 数据。

> 当前版本：`0.1.0`。程序目前不公开，接口与文件格式仍可能调整。

---

## 1. 快速开始

```powershell
cd J:\Agent_Workspace\流序FlowOrder
python -m pip install -r requirements.txt
python main.py
```

Windows 10/11 需要 **WebView2 Runtime**（Win10 1803+ 通常已内置；Edge 更新过一般就有）。如果系统没有 WebView2，程序会自动退回系统默认浏览器打开同一个回环地址。

常用启动参数：

| 参数 | 作用 |
|---|---|
| `--port 33928` | 覆盖端口 |
| `--auto-port` | 端口冲突时自动递增寻找 |
| `--no-window` | 只启动后端，不打开原生窗口 |
| `--browser` | 用系统浏览器打开 |
| `--dev` | 开发模式：监听插件目录并热重载 |
| `--data-dir D:\FlowOrderData` | 临时指定数据目录 |
| `--config path\config.json` | 指定配置文件 |
| `--version` | 显示版本 |

默认只绑定 `127.0.0.1`，局域网不可访问。端口优先级：
`--port` > `FLOWORDER_PORT` > 配置文件 > `33928`。

---

## 2. 功能

- 三栏画布：左侧节点库/模板库，中间 React Flow 风格自研画布，右侧属性/运行面板，底部结构化日志。
- 节点拖拽、连线、缩放、平移、小地图、自动布局、撤销/重做、框选外的基础编辑。
- 属性表单由节点 `params_schema` 自动生成，新增节点类型不需要改前端。
- 运行状态着色、节点输出查看、运行历史、取消运行、错误信息与实时日志。
- 节点插件目录扫描、`@register` 注册、依赖预检、用户插件覆盖内置插件、开发模式热重载。
- 模板 JSON 导入/导出/保存；未知节点类型显示占位并保留参数，不崩溃。
- **自定义数据目录**：设置中可输入路径或调用原生目录选择；“迁移并切换”会复制 config/templates/nodes，旧目录保留，重启生效。
- **自动清理 + 手动清理**：按保留天数清理运行产物、轮转日志、临时文件；模板与节点代码永不自动删除；设置中可查看占用并立即清理。
- 崩溃取证：`faulthandler` + `sys.excepthook` + `threading.excepthook`，日志轮转。

> 前端实现说明：原设计方案使用 React Flow。本机 npm 源当前不可达，为了保持**离线可运行、零构建、低内存**，前端改为原生 HTML/CSS/ES Modules 实现同样的画布交互；节点数据契约与后端 API 完全兼容，后续可无缝替换为 React Flow。

---

## 3. 目录

```text
流序FlowOrder/
├── main.py                  # 入口：数据目录 → 端口 → uvicorn → pywebview
├── requirements.txt
├── backend/
│   ├── app.py               # FastAPI、WebSocket、静态前端、生命周期
│   ├── config.py            # Pydantic 配置与数据路径
│   ├── port.py              # 端口解析
│   ├── crash.py             # 日志与崩溃取证
│   ├── node_base.py         # BaseNode / PortSpec / @register
│   ├── registry.py          # NodeRegistry
│   ├── loader.py            # 插件扫描、依赖预检、热重载
│   ├── watcher.py           # 开发模式轮询监听
│   ├── schema.py            # 模板校验、环检测、分层
│   ├── storage.py           # 数据目录指针、统计、迁移、清理
│   ├── templates_store.py   # 模板仓库
│   ├── executor/            # 执行引擎、上下文、状态、调度
│   ├── ws/manager.py        # 线程安全广播
│   └── routes/              # REST 路由
├── builtin_nodes/           # 内置节点插件
├── templates/               # 内置示例模板
├── frontend/                # 无构建前端
├── tests/                   # unittest 测试
└── floworder.spec           # PyInstaller onedir 打包配置
```

运行时数据（默认）：

```text
%APPDATA%\FlowOrder\
├── config.json
├── location.json           # 仅使用自定义目录时存在，记录数据目录指针
├── logs/                   # app.log、crash.log，轮转
├── runs/                   # 运行产物（按保留天数清理）
├── templates/              # 用户模板
└── nodes/                  # 用户节点插件
```

完整数据目录优先级：
`--data-dir` > `FLOWORDER_DATA_DIR` > `%APPDATA%\FlowOrder\location.json` 指针 > 默认 `%APPDATA%\FlowOrder`。

---

## 4. 数据存储与清理

在「设置 → 数据目录与清理」中：

- 查看当前数据目录与各分区占用；原生窗口可直接“选择/打开”目录。
- **迁移并切换**：复制 `config.json`、`templates/`、`nodes/` 到新目录并写指针；旧目录保留，需要用户自行删除。重启后生效。
- **自动清理**：启动时执行一次，之后后台每 6 小时检查；可关闭。
- **手动清理**：立即扫描并清理，返回文件数与释放字节。
- 清理范围：`runs/`、`logs/app.log.*`、`logs/crash.log.*`、`*.tmp`、`config.json.bad`。
- **不会清理**：`templates/*.json`、`nodes/**`、当前 `app.log`、当前 `crash.log`。
- `max_log_mb`：`crash.log` 超过上限时，在启动阶段（faulthandler 打开前）轮转为 `crash.log.1`。

---

## 5. 节点插件

目录结构：

```text
nodes/my_node/
├── manifest.json
├── main.py
└── requirements.txt   # 可选，仅说明；依赖需用户自行安装
```

`manifest.json`：

```json
{
  "id": "my_node",
  "name": "我的节点",
  "description": "做一件小事",
  "category": "工具",
  "icon": "◆",
  "version": "1.0.0",
  "entry": "main.py",
  "entry_class": "MyNode",
  "input_ports": [{"name": "input", "type": "any", "label": "输入"}],
  "output_ports": [{"name": "output", "type": "any", "label": "输出"}],
  "params_schema": {
    "type": "object",
    "properties": {
      "text": {"type": "string", "title": "文本", "default": ""}
    }
  },
  "requires": {"python": ">=3.10"}
}
```

`main.py`：

```python
from backend.node_base import BaseNode, PortSpec, register

@register
class MyNode(BaseNode):
    type_name = "my_node"
    display_name = "我的节点"
    description = "做一件小事"
    category = "工具"
    icon = "◆"
    input_ports = [PortSpec("input", "any", "输入")]
    output_ports = [PortSpec("output", "any", "输出")]

    def run(self, inputs, context):
        context.log("", "收到输入", "info")
        return {"output": self.params.get("text", "")}

    def on_close(self):
        pass
```

铁律：

- `self` 只保存 manifest 参数；**运行数据只放 `context`**，否则并发运行会互相覆盖。
- 依赖检查在加载前做；缺失时只禁用该插件。
- 用户节点目录中的同 id 插件会覆盖内置插件。
- 开发模式（`--dev` 或设置里开启）会轮询插件文件并热重载；运行中的实例继续用旧代码跑完。

参数插值：

- 节点参数中可用 `{{变量名}}` / `{{vars.变量名}}` 引用模板变量。
- `{{env.NAME}}` 或 `${ENV:NAME}` 从系统环境变量读取，适合放 API Key，**不要把 Key 写进模板**。

---

## 6. 模板格式

```json
{
  "schemaVersion": "1.0.0",
  "id": "hello_flow",
  "name": "你好，流序",
  "description": "最小闭环",
  "variables": {"greeting": "你好"},
  "nodes": [
    {"id": "start", "type": "start", "label": "开始", "params": {}, "x": 80, "y": 180},
    {"id": "log", "type": "log", "label": "打印", "params": {"message": "{{greeting}}"}, "x": 400, "y": 180},
    {"id": "end", "type": "end", "label": "结束", "params": {}, "x": 720, "y": 180}
  ],
  "edges": [
    {"id": "e1", "source": "start", "target": "log", "source_port": "trigger", "target_port": "input"}
  ]
}
```

- 只存节点类型名与参数，不嵌代码。
- 结构校验：ID 唯一、边引用存在、无环；未知类型在加载/运行前给出明确提示。
- 保存到用户模板目录；同 id 覆盖用户模板，内置模板不会被修改。

---

## 7. 内置节点

| id | 名称 | 说明 |
|---|---|---|
| `start` | 开始 | 流程入口，可携带启动数据 |
| `end` | 结束 | 收集上游结果 |
| `http_request` | HTTP 请求 | 标准库 urllib，支持 GET/POST/PUT/PATCH/DELETE/HEAD |
| `condition` | 条件判断 | truthy/equals/contains/regex/gt/lt，输出布尔结果 |
| `delay` | 等待 | 可取消的秒级等待 |
| `log` | 日志 | 写运行日志并透传输入 |

---

## 8. API 摘要

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/health` | 健康检查 |
| GET | `/api/meta` | 版本、数据目录、节点数 |
| GET | `/api/nodes` | 节点 manifest + 插件状态 |
| GET/POST | `/api/templates` | 列表/保存模板 |
| GET/DELETE | `/api/templates/{id}` | 读取/删除用户模板 |
| POST | `/api/runs` | 运行模板（`template_id` 或内联 `template`） |
| GET | `/api/runs` / `/api/runs/{id}` | 运行列表/详情 |
| POST | `/api/runs/{id}/cancel` | 取消运行 |
| GET | `/api/config` / POST | 配置读写（存储策略即时生效，端口等需重启） |
| GET | `/api/plugins` / POST `/api/plugins/reload` | 插件状态、全部重载 |
| GET | `/api/storage` | 数据目录统计 |
| POST | `/api/storage/cleanup` | 手动清理（`dry_run` 可选） |
| POST | `/api/storage/migrate` | 迁移数据目录（`path`、`copy`） |
| WS | `/ws` | 运行状态、节点状态、日志、插件事件 |

WebSocket 消息都带 `run_id`；前端按 `run_id` 隔离显示。

---

## 9. 测试

```powershell
python -m unittest discover -s tests -t . -v
```

覆盖：

- 模板结构、重复 id、环检测、分层。
- hello 流程成功执行、未知节点失败、失败策略与下游跳过。
- 数据清理（只清理目标，模板/节点保留）、迁移与指针解析。
- 真实 uvicorn 启动后的 health/nodes/templates/run/storage API。
- WebSocket hello（如果环境有 `websockets`）。

测试会在 `.testdata/` 下创建隔离目录，不会碰 `%APPDATA%` 的真实数据。

---

## 10. 打包（可选）

```powershell
python -m pip install pyinstaller
pyinstaller floworder.spec
```

- 使用 `onedir`，产物在 `dist/FlowOrder/`。
- `.spec` 已 `collect_all("webview")`，并收集 `frontend/`、`builtin_nodes/`、`templates/`。
- 目标机器需要 WebView2 Runtime；装在 Program Files 时，用户数据仍写 `%APPDATA%`。
- 使用 PyInstaller 窗口模式时无控制台，日志写入数据目录 `logs/app.log`。

---

## 11. 安全与边界

- 只监听 `127.0.0.1`；前端 API/WS 地址由 `window.location` 推导，没有端口注入。
- API Key 只从环境变量读取（`{{env.NAME}}`），不要写入模板或提交到版本库。
- 插件是本地 Python 代码，加载即执行；只加载可信插件。当前没有沙箱。
- 模板与用户节点不会被自动清理；迁移默认复制、旧目录保留。
- 运行历史、日志、广播队列都有上限；节点输出会截断，避免大响应撑爆内存。
- 本工具面向可信本机环境，不提供多用户/远程访问能力。
