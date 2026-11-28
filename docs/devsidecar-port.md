# DevSidecar Python 后端移植：依赖审查与模块验收计划（P2-6）

时间：2026-11-29
输入：`提示词/dev-sidecar-master/`（Vue 前端 + 文档）、`提示词/dev-sidecar-master.zip`

## 1. 源码可用性（先于一切）

| 路径 | 状态 | 影响 |
| --- | --- | --- |
| `packages/gui/` | 完整（Vue 2/3 + Electron 构建脚本） | 前端产物可保留/复用 |
| `README.md`、`doc/`、`SECURITY.md` | 完整 | 行为与配置说明可读 |
| `packages/core` | **0 字节占位文件** | Node 后端核心缺失 |
| `packages/mitmproxy` | **0 字节占位文件** | MITM 代理核心缺失 |
| `.zip` 内 `packages/core`、`packages/mitmproxy` | **不存在** | 无法从压缩包补齐 |

结论：**无法按模块验收 Node 后端依赖清单，也无法忠实重写 MITM 核心**。
要满足“保留 Vue 前端产物，仅后端 Python 重写”，需要提供 `packages/core` 与
`packages/mitmproxy` 的真实源码（或可访问的仓库/子模块）。当前只落地了与
MITM 解耦、可独立验收的 CA 管理模块。

## 2. 已知依赖（来自 `packages/gui/package.json` 与 README）

| 依赖 | 用途 | Python 移植归属 |
| --- | --- | --- |
| `@blue-frontier/dev-sidecar`（workspace） | 后端核心（缺失） | 待源码 |
| `@blue-frontier/mitmproxy`（workspace） | MITM 代理（缺失） | 待源码 |
| `@starknt/sysproxy` + win32 原生包 | 系统代理设置 | 模块 B：`sysproxy`（ctypes/注册表） |
| `@starknt/shutdown-handler-napi` | 退出时恢复系统代理 | 模块 B 的生命周期钩子 |
| `electron-updater` | 自动更新 | 已由 P2-5 安全模式更新通道覆盖 |
| `adm-zip` | 规则包解压 | Python `zipfile` |
| `request` | 规则下载 | 复用 `backend.safe_http`（SSRF/大小/重定向限制） |
| `node-mitmproxy`（README 引用） | HTTPS MITM | 模块 D（缺口最大） |
| Electron / Vue 构建链 | 桌面壳与 UI | 保留前端产物；FlowOrder 用 pywebview/iframe 承载 |

## 3. 模块拆分与验收标准

| 模块 | 内容 | 验收 |
| --- | --- | --- |
| A. CA 管理（已实现） | 复用 `.crt`+`.key`，缺失用 openssl 生成；CurrentUser Root 显式确认安装/卸载 | `tests/test_devsidecar_ca.py`：8 项（复用/生成/失败/坏 PEM/确认/安装/卸载） |
| B. 系统代理 | 读写 WinINET 代理、PAC、恢复原值；与主程序生命周期绑定 | 单元测试 mock 注册表 + 真实 `netsh winhttp show proxy` 只读核对 |
| C. 规则与 hosts | `config.json` 规则、域名→目标、白名单/黑名单、规则包解压与校验 | 规则解析纯函数测试；非法包/越界拒绝 |
| D. MITM 代理 | CONNECT、按域名签发证书、透明转发、流量日志 | 本地 echo HTTPS 服务端到端；证书链可验证 |
| E. 加速包 | GitHub/NPM/Docker Hub 规则下发 | 静态规则加载 + 失败降级 |
| F. UI 承载 | 保留 Vue 产物；新标签页隔离（复用 P1-5 sandbox iframe/Shadow DOM 机制） | iframe sandbox、CSP、无全局污染 |
| G. 托盘/健康 | 端口健康检查、异常退出恢复 | 进程级集成测试 |

## 4. 当前已交付

- `backend/devsidecar/ca.py`：CA 复用/生成/安装/卸载，命令可注入，PEM 校验。
- `backend/devsidecar/__init__.py`：模块说明与缺口声明。
- `tests/test_devsidecar_ca.py`：8 个测试全绿。

## 5. 阻塞项（需要用户提供）

1. `packages/core` 与 `packages/mitmproxy` 的真实源码；
2. Node 后端的 `package.json`（依赖清单）与启动入口；
3. 如需验证真实加速：可用的 GitHub/NPM 规则样例与测试域名。

在拿到源码前，不继续猜测实现，避免做出与上游行为不一致的“伪重写”。
