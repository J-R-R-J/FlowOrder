"""DevSidecar（Python 重写）后端包。

当前仓库提供的 ``dev-sidecar-master`` 只包含 Vue 前端与文档，
``packages/core``、``packages/mitmproxy`` 是 0 字节占位文件，无法做
Node 后端依赖审查与逐模块移植。这里先落地不依赖 MITM 核心的 CA 管理，
其余模块（系统代理、hosts 映射、MITM、托盘）见 docs/devsidecar-port.md。
"""
