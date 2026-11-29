"""DevSidecar（Python 重写）后端包。

当前仓库提供的 ``dev-sidecar-master`` 只包含 Vue 前端与文档，
``packages/core``、``packages/mitmproxy`` 是 0 字节占位文件，无法做
Node 后端依赖审查与逐模块移植。这里先落地不依赖 MITM 核心的部分：

- ``ca.py``：CA 复用/生成/安装/卸载；
- ``config.py``：core 配置层（setting.json 合并、增强模式解锁、服务分组、插件清单）；
- ``defaults.py`` / ``service_group.py``：内置默认配置与分组算法的实现细节。

其余模块（系统代理、hosts 映射、MITM、托盘）见 docs/devsidecar-port.md。
"""
