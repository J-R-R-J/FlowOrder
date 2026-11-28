# 独立安全模式

入口：`FlowOrder.exe --safe-mode`（源码：`python main.py --safe-mode`）

- 与主程序通过 `<数据目录>\safe_mode.lock` / `app.lock` 双向互斥：主程序运行中不能进安全模式；安全模式运行中不能启动主程序。
- 页面：`http://127.0.0.1:<端口>/safe-mode.html`
- 所有动作写 `<数据目录>\logs\safe-mode.log`（JSONL）。

## 能力

| 动作 | 说明 |
| --- | --- |
| 改端口 | 写回 `config.json` 的 `server.port`，下次启动生效 |
| 重启 | 释放安全模式锁后重新启动主程序（需要打包后的启动器） |
| 退出 | 只关闭安全模式，不动主程序 |
| 临时禁用插件 | 对每个已启用第三方插件写 `enabled:false`，不删除插件文件 |
| 清缓存 | 先备份为 `backups/safe-mode-<时间>.zip`，再删 `cache/`、`tmp/`、`logs/`；不碰 `templates/`、`knowledge/`、`databases/`；上限 2GB |
| 检查更新 | GitHub Release：新版本 / 无安装包提示 / 资产地址与 SHA256 |
| 下载更新 | 只允许 https；固定下载到 `%USERPROFILE%\Downloads`；哈希不匹配丢弃临时文件、不覆盖旧安装包 |

## 注意

- 清理必须二次确认（请求体 `{"confirm": true}`）。
- 更新下载的 SHA256 由 Release 资产提供；没有哈希时只做下载，不宣称校验通过。
- 主程序锁在正常退出时释放；异常退出留下的锁会在下次启动时按 PID 存活判断清理。
