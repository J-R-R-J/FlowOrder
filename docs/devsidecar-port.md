# DevSidecar Python 后端移植：依赖审查与模块验收计划（P2-6）

时间：2026-11-29
输入：`提示词/dev-sidecar-master/`（Vue 前端 + 文档）、`提示词/dev-sidecar-master.zip`

## 1. 源码可用性

早期提供的 `dev-sidecar-master` 中 `packages/core`、`packages/mitmproxy` 是 0 字节占位；
用户随后提供真实源码：`提示词/ds-core-8882b035d859d0f9769df8eeb5d18fdb0e59f85a/`
（`core/src` 156 个 JS，`mitmproxy/src` 同规模）。依赖已审查，见第 2 节。

已移植：`backend/devsidecar/config.py`（配置合并、`setting.json` 增强模式 `overwall===true`、
service groups、插件清单 needUnlock），20 个测试。MITM/系统代理/overwall 真实转发仍待移植。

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
- `backend/devsidecar/rules.py`：域名通配匹配、`Route`/`Rules`、`intercepts`/`whiteList`/
  `preSetIpList`/`dns.mapping`/`dns.providers`/`proxy.excludeIpList` 归一化，
  已启用插件（overwall targets、git noProxyUrls）规则合并，非法配置静默忽略。
- `backend/devsidecar/dns.py`：JSON DoH 解析器（A/AAAA、TTL 缓存、负缓存、容量上限、
  线程安全、注入 client/clock），`dns.mapping` 决定 provider 优先级，失败返回 `[]`。
- `backend/devsidecar/system_proxy.py`：WinINET（HKCU）代理快照/启用/关闭/恢复、
  环境变量代理快照/应用/恢复、`InternetSetOption` 刷新；非 Windows 无操作返回 False。
- `backend/devsidecar/forwarder.py`：asyncio 本地正向代理（绝对地址 HTTP/1.1 +
  CONNECT 隧道、block 403、直连/上游代理、Content-Length 与 chunked 透传、
  连接上限、空闲超时、优雅关闭）。
- `backend/devsidecar/service.py`：转发器线程生命周期、系统代理接管与恢复、
  增强模式解锁写入 `setting.json`（原子写）、线程安全 status/start/stop。
- `backend/routes/devsidecar.py`：`/api/devsidecar/{status,rules,enhanced,start,stop,system-proxy}`，
  系统代理变更强制 `confirm: true`，服务单例懒加载在 `ctx.devsidecar`。
- 前端设置页「增强模式（DevSidecar）」：解锁开关、启停、系统代理确认与状态行。
- 测试：`tests/test_devsidecar_{rules,dns,system_proxy,forwarder,service,routes}.py`，
  全部不联网、不改真实系统代理。

## 5. 仍未移植

- 真实 HTTPS MITM：转发器只做 `CONNECT` TCP 隧道，不解密 TLS，因此不上证书、
  不做 `sni` 改写 / 路径级 `requestReplace` / `abort` 细粒度规则 / 响应改写 /
  `script` 拦截器；`Route.sni` 只记录不生效，CA 模块未接入代理链路。
- DNS 仅 JSON DoH：没有 DoT/TCP/UDP/Local 解析，没有 ECH、NAT64、预设 IP 测速、
  IPv6 可用性探测与失败计数；`familyMapping` 未参与，A/AAAA 合并返回。
- 系统代理仅 Windows WinINET 部分值（ProxyEnable/ProxyServer/ProxyOverride/AutoConfigURL）；
  不管理 PAC 下载与自动更新、不写 `HKCU\Environment` 持久环境变量（env_* 只改传入映射）、
  不实现 Linux(gsettings)/macOS(networksetup) 分支，也没有退出钩子。
- 插件进程类行为未移植：NPM/PIP/Git 命令与环境变量注入、Xget 规则下载与 CF Access 令牌、
  FreeEye 网络检测、share（P2P）与托盘/开机自启/关停恢复。
- 远程配置（remote_config.json5 下载、版本选择、配置拉取对抗规则）与 PAC 规则下发未移植。
- 增强服务器（overwall `server` 的 path/password 反向代理协议）未实现：`proxy` 动作只把
  流量交给通用上游 HTTP 代理（`HttpForwarder(upstream=...)`），不做 DS 专有握手。
- `status().ca_installed` 只检查本地 PEM 材料是否存在，未查询 Windows 根证书存储。

## 6. 阻塞项

1. ~~`packages/core` 与 `packages/mitmproxy` 的真实源码~~：已由用户提供
   `提示词/ds-core-8882b035d859d0f9769df8eeb5d18fdb0e59f85a/`，本轮据此移植；
2. 真实 MITM/TLS 解密与 DS 专有反向代理协议仍未实现（见第 5 节），需要单独排期；
3. 如需验证真实加速：可用的 GitHub/NPM 规则样例与测试域名（当前规则来自上游默认配置的
   代表性子集，未内置完整规则大表）。

不在拿到更多上游配置样例前猜测完整规则大表，避免做出与上游行为不一致的“伪重写”。
