# 窗口聚焦 使用指南

## 用途
按“标题包含 + 进程路径白名单”找到一个窗口，生成聚焦计划，或在显式关闭 dry-run 后调用 Windows `SetForegroundWindow` 把它切到前台。

本节点**只做窗口聚焦**：不发送任何键盘/鼠标事件（不调用 `SendInput`、`keybd_event`、`mouse_event`）。

## 输入端口
| 端口 | 类型 | 说明 |
| --- | --- | --- |
| input | any | 触发信号；不参与查找 |

## 输出端口
| 端口 | 类型 | 说明 |
| --- | --- | --- |
| window | dict | 标题、PID、句柄、矩形、会话 ID、进程路径 |
| plan | dict | 校验后的计划；dry-run 时含 `dry_run: true` |
| status | boolean | 找到窗口并完成计划/执行为 true；找不到为 false |

## 参数
| 参数 | 默认 | 说明 |
| --- | --- | --- |
| title | 空 | 窗口标题需要包含的文本，必填 |
| process | 空 | 允许的进程路径或可执行文件名，逗号分隔；例如 `notepad.exe` 或 `C:/Windows/System32/notepad.exe` |
| enabled | false | 显式启用窗口控制；关闭时直接拒绝 |
| dry_run | true | 只生成计划，不真正切前台 |

## 安全边界
1. **默认关闭 + 默认 dry-run**：只有 `enabled=true` 且 `dry_run=false` 才会调用 `SetForegroundWindow`。
2. **双白名单**：标题必须包含 `title`，进程路径必须命中 `process` 列表（空列表一律拒绝）。
3. **仅当前会话**：目标窗口的会话 ID 必须等于当前进程会话；跨会话窗口直接拒绝。
4. **急停**：全局热键默认 `Ctrl+Alt+Shift+F12`（配置项 `desktop.estop_hotkey`），触发后所有桌面操作立即拒绝，直到重置。
5. **审计**：真实聚焦会写 `desktop.focus` 审计记录（标题、PID、句柄、进程路径、会话、结果）。
6. **失败即报错**：`SetForegroundWindow` 被系统拒绝时抛错，不会退化成键鼠注入或反复重试。

## 常见问题
- **提示“窗口进程不在允许列表”**：把目标进程加入 `process`，例如 `notepad.exe`；只写标题不够。
- **提示“只允许当前会话窗口”**：目标窗口来自另一个登录会话（如多用户/服务会话），本节点不支持。
- **提示“系统拒绝 SetForegroundWindow”**：Windows 前台锁定策略导致，稍后重试或先手动点击目标窗口。
- 想先看看会聚焦哪个窗口：保持 `dry_run=true`，读取 `plan`/`window` 输出。
