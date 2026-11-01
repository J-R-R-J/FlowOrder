"""端口解析与可用性检测。"""

from __future__ import annotations

import socket


class PortError(RuntimeError):
    pass


def is_free(port: int) -> bool:
    if not 0 <= port <= 65535:
        return False
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def resolve_port(start: int, mode: str) -> int:
    """fixed：冲突报错；auto：从 start 起最多尝试 100 个端口。"""
    if start == 0:
        return 0
    if not 0 < start <= 65535:
        raise PortError(f"端口超出范围：{start}")
    if mode == "auto":
        for port in range(start, min(start + 100, 65536)):
            if is_free(port):
                return port
        raise PortError(f"从 {start} 开始找不到可用端口")
    if not is_free(start):
        raise PortError(
            f"端口 {start} 已被占用，请修改配置文件或使用 --port 指定其他端口"
        )
    return start
