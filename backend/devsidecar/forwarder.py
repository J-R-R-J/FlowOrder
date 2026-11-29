"""DevSidecar 本地转发器：asyncio 实现的 HTTP/1.1 正向代理（不做 TLS 解密）。

对齐的 Node 源码（只读参考 ``提示词/ds-core-.../mitmproxy/src/lib/proxy``）：

- 上游是 MITM 代理：``CONNECT`` 之后按域名签发证书并逐跳解析 HTTP；Python 端没有
  TLS 解密能力，因此这里**只做透传**：``CONNECT host:443`` 建立 TCP 隧道，
  HTTPS 内容对转发器不可见（见 docs 的「仍未移植」）；
- 路由决策复用 :class:`backend.devsidecar.rules.Rules`：``block`` 直接 403，
  ``proxy`` 经上游代理（增强模式），其余直连（``resolver`` 返回的 IP 优先，解析失败用域名）；
- 语义取舍：每个请求/隧道只用一次，转发时向目标发送 ``Connection: close``，
  响应以 EOF 结束；请求体支持 ``Content-Length`` 与 ``Transfer-Encoding: chunked`` 原样透传。

关键实现点：

- ``on_log(level, message)`` 可选回调，用于把连接错误/启动信息交给上层日志；
- 全局连接上限用 ``asyncio.Semaphore``，排队超时直接 503；
- 双向隧道用两个 pump 任务，读到 EOF 时向对端 ``write_eof``（半关闭），空闲超时结束，
  避免大文件传输被单方向结束误杀；
- ``stop()`` 关闭监听、取消所有连接任务并等待其退出，不留悬挂任务与 socket。
"""

from __future__ import annotations

import asyncio
import urllib.parse
from dataclasses import dataclass
from typing import Callable

from .rules import Route, Rules

__all__ = ["HttpForwarder"]

CHUNK_SIZE = 64 * 1024
MAX_HEAD_BYTES = 64 * 1024
HOP_BY_HOP = frozenset(
    {
        "connection",
        "proxy-connection",
        "proxy-authorization",
        "proxy-authenticate",
        "keep-alive",
        "upgrade",
    }
)
STATUS_TEXT = {
    400: "Bad Request",
    403: "Forbidden",
    502: "Bad Gateway",
    503: "Service Unavailable",
    504: "Gateway Timeout",
}
BLOCK_BODY = (
    "DevSidecar 403: 请求被拦截规则禁止访问。\n"
    "This request is blocked by a DevSidecar intercept rule."
)

LogFn = Callable[[str, str], None]


@dataclass(frozen=True)
class _Request:
    """解析后的代理请求（CONNECT 或绝对地址形式的 HTTP 请求）。"""

    kind: str
    method: str
    target: str
    host: str
    port: int
    path: str
    version: str
    headers: tuple[tuple[str, str], ...]


# ---------------------------------------------------------------------------
# 请求解析
# ---------------------------------------------------------------------------


def _head_lines(head: bytes) -> list[str]:
    """把请求头拆成非空行（保留原始顺序）。"""
    return [line for line in head.decode("latin-1").split("\r\n") if line]


def _request_line(lines: list[str]) -> tuple[str, str, str]:
    """解析 "METHOD TARGET VERSION" 请求行。"""
    parts = lines[0].split()
    if len(parts) != 3:
        raise ValueError("请求行格式错误")
    return parts[0].upper(), parts[1], parts[2]


def _headers(lines: list[str]) -> tuple[tuple[str, str], ...]:
    """解析 header 行；没有冒号的坏行忽略。"""
    result: list[tuple[str, str]] = []
    for line in lines[1:]:
        name, sep, value = line.partition(":")
        if sep:
            result.append((name.strip(), value.strip()))
    return tuple(result)


def _split_authority(value: str, default_port: int) -> tuple[str, int]:
    """解析 ``host:port`` / ``[v6]:port``；缺端口时用默认端口。"""
    text = value.strip()
    if text.startswith("["):
        host, _, rest = text[1:].partition("]")
        port = rest.lstrip(":")
        return host, int(port) if port.isdigit() else default_port
    host, _sep, port = text.rpartition(":")
    if host and port.isdigit():
        return host, int(port)
    return text, default_port


def _absolute_request(
    method: str, target: str, version: str, headers: tuple[tuple[str, str], ...]
) -> _Request:
    """解析绝对地址形式（``GET http://host/path HTTP/1.1``）。"""
    parsed = urllib.parse.urlsplit(target)
    if parsed.scheme != "http" or not parsed.hostname:
        raise ValueError("仅支持 http:// 绝对地址")
    port = int(parsed.port or 80)
    path = urllib.parse.urlunsplit(("", "", parsed.path or "/", parsed.query, ""))
    return _Request("http", method, target, parsed.hostname, port, path, version, headers)


def _parse_request(head: bytes) -> _Request:
    """解析代理请求头；格式不支持时抛 ValueError。"""
    lines = _head_lines(head)
    if not lines:
        raise ValueError("空请求")
    method, target, version = _request_line(lines)
    if not version.startswith("HTTP/"):
        raise ValueError("不支持的协议版本")
    headers = _headers(lines)
    if method == "CONNECT":
        host, port = _split_authority(target, 443)
        return _Request("connect", method, target, host, port, "", version, headers)
    return _absolute_request(method, target, version, headers)


def _header_value(headers: tuple[tuple[str, str], ...], name: str) -> str | None:
    """按大小写不敏感取某个请求头的值。"""
    wanted = name.lower()
    for key, value in headers:
        if key.lower() == wanted:
            return value
    return None


def _body_mode(headers: tuple[tuple[str, str], ...]) -> tuple[str, int]:
    """判断请求体传输方式：``("chunked"|"length"|"none", 长度)``。"""
    encoding = (_header_value(headers, "transfer-encoding") or "").lower()
    if "chunked" in encoding:
        return "chunked", 0
    raw = (_header_value(headers, "content-length") or "").strip()
    if raw.isdigit():
        return "length", int(raw)
    return "none", 0


def _chunk_size(line: bytes) -> int:
    """解析 chunked 的分块长度（十六进制，忽略分号后的扩展）。"""
    text = line.split(b";", 1)[0].strip()
    try:
        return int(text, 16)
    except ValueError as exc:
        raise ConnectionError("分块请求体长度非法") from exc


def _build_head(request: _Request, *, absolute: bool) -> bytes:
    """重建发往目标/上游的请求头：去掉逐跳头并强制 ``Connection: close``。"""
    target = request.target if absolute else request.path
    lines = [f"{request.method} {target} {request.version}"]
    lines.extend(
        f"{name}: {value}"
        for name, value in request.headers
        if name.lower() not in HOP_BY_HOP
    )
    lines.append("Connection: close")
    return ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1")


def _status_code(head: bytes) -> int:
    """从响应头里取状态码；解析不出返回 0。"""
    line = head.split(b"\r\n", 1)[0].decode("latin-1")
    parts = line.split()
    if len(parts) < 2:
        return 0
    try:
        return int(parts[1])
    except ValueError:
        return 0


def _parse_upstream(value: object) -> tuple[str, int] | None:
    """把 ``upstream`` 归一化成 ``(host, port)``；未配置返回 None。"""
    if value is None:
        return None
    if isinstance(value, (tuple, list)) and len(value) == 2:
        try:
            return str(value[0]), int(value[1])
        except (TypeError, ValueError):
            return None
    if isinstance(value, str):
        return _split_authority(value, 8080)
    return None


# ---------------------------------------------------------------------------
# 底层读写工具
# ---------------------------------------------------------------------------


def _close_writer(writer: asyncio.StreamWriter) -> None:
    """关闭写端；已经关闭/已断开的 socket 静默忽略。"""
    try:
        writer.close()
    except (OSError, RuntimeError):
        return


def _eof(writer: asyncio.StreamWriter) -> None:
    """向对端写 FIN（半关闭）；不支持的传输静默忽略。"""
    try:
        writer.write_eof()
    except (OSError, RuntimeError):
        return


async def _read_chunk(reader: asyncio.StreamReader, timeout: float) -> bytes | None:
    """读一块数据；空闲超时或断链返回 None（调用方据此结束 relay）。"""
    try:
        return await asyncio.wait_for(reader.read(CHUNK_SIZE), timeout)
    except (TimeoutError, OSError):
        return None


async def _read_head(reader: asyncio.StreamReader, timeout: float) -> bytes | None:
    """读请求头；连接提前关闭返回 None，头部超限抛 ValueError。"""
    try:
        return await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout)
    except asyncio.IncompleteReadError:
        return None
    except asyncio.LimitOverrunError as exc:
        raise ValueError("请求头过大") from exc
    except (TimeoutError, OSError):
        return None


async def _read_line(reader: asyncio.StreamReader, timeout: float) -> bytes:
    """读一行（含 CRLF），用于 chunked 编码。"""
    try:
        return await asyncio.wait_for(reader.readuntil(b"\r\n"), timeout)
    except (TimeoutError, OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError) as exc:
        raise ConnectionError("分块请求体不完整") from exc


async def _send_raw(writer: asyncio.StreamWriter, data: bytes) -> None:
    """写一段数据并 flush。"""
    writer.write(data)
    await writer.drain()


async def _send_error(writer: asyncio.StreamWriter, status: int, message: str) -> None:
    """返回一个纯文本错误响应并关闭连接。"""
    body = message.encode("utf-8")
    reason = STATUS_TEXT.get(status, "Error")
    head = (
        f"HTTP/1.1 {status} {reason}\r\n"
        "Content-Type: text/plain; charset=utf-8\r\n"
        f"Content-Length: {len(body)}\r\n"
        "Connection: close\r\n\r\n"
    )
    try:
        await _send_raw(writer, head.encode("latin-1") + body)
    except (OSError, RuntimeError):
        return
    finally:
        _close_writer(writer)


async def _copy_exact(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter, count: int, timeout: float
) -> None:
    """原样拷贝 count 字节请求体（不越过请求体边界）。"""
    remaining = count
    while remaining > 0:
        try:
            chunk = await asyncio.wait_for(reader.read(min(CHUNK_SIZE, remaining)), timeout)
        except (TimeoutError, OSError) as exc:
            raise ConnectionError("读取请求体超时") from exc
        if not chunk:
            raise ConnectionError("请求体不完整")
        await _send_raw(writer, chunk)
        remaining -= len(chunk)


async def _copy_chunked(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter, timeout: float
) -> None:
    """原样透传 chunked 请求体（含终止块与 trailer）。"""
    while True:
        line = await _read_line(reader, timeout)
        await _send_raw(writer, line)
        size = _chunk_size(line)
        if size == 0:
            break
        await _copy_exact(reader, writer, size + 2, timeout)
    while await _copy_trailer(reader, writer, timeout):
        continue


async def _copy_trailer(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter, timeout: float
) -> bool:
    """透传 chunked trailer，直到空行；返回是否还应继续。"""
    line = await _read_line(reader, timeout)
    await _send_raw(writer, line)
    return line not in (b"\r\n", b"\n")


async def _pump_request_body(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    headers: tuple[tuple[str, str], ...],
    timeout: float,
) -> None:
    """按请求头判断并透传请求体。"""
    mode, count = _body_mode(headers)
    if mode == "length":
        await _copy_exact(reader, writer, count, timeout)
    elif mode == "chunked":
        await _copy_chunked(reader, writer, timeout)
    else:
        return


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, timeout: float) -> None:
    """单向转发直到 EOF/空闲超时，并在结束时向对端写 FIN（背压由 drain 保证）。"""
    while True:
        chunk = await _read_chunk(reader, timeout)
        if not chunk:
            break
        try:
            await _send_raw(writer, chunk)
        except (OSError, RuntimeError):
            break
    _eof(writer)


async def _relay(
    a_reader: asyncio.StreamReader,
    a_writer: asyncio.StreamWriter,
    b_reader: asyncio.StreamReader,
    b_writer: asyncio.StreamWriter,
    timeout: float,
) -> None:
    """双向转发：两个 pump 都结束后返回（一侧 EOF 只半关闭另一侧）。"""
    await asyncio.gather(
        _pipe(a_reader, b_writer, timeout),
        _pipe(b_reader, a_writer, timeout),
        return_exceptions=True,
    )


# ---------------------------------------------------------------------------
# 转发器
# ---------------------------------------------------------------------------


class HttpForwarder:
    """本地 HTTP 正向代理：按规则直连/拦截/经上游代理，支持 CONNECT 隧道。"""

    def __init__(
        self,
        rules: Rules,
        resolver: object | None,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
        upstream: object | None = None,
        timeout: float = 15.0,
        max_connections: int = 64,
        on_log: LogFn | None = None,
    ) -> None:
        self.rules = rules
        self.resolver = resolver
        self.host = host
        self.requested_port = int(port)
        self.upstream = _parse_upstream(upstream)
        self.timeout = max(0.1, float(timeout))
        self.max_connections = max(1, int(max_connections))
        self._on_log = on_log
        self._server: asyncio.AbstractServer | None = None
        self._port = 0
        self._connections: set[asyncio.Task] = set()
        self._closing = False
        self._slots = asyncio.Semaphore(self.max_connections)

    @property
    def port(self) -> int:
        """监听端口；start() 之前为 0。"""
        return self._port

    def _log(self, level: str, message: str) -> None:
        """把日志交给可选回调；回调自身异常不影响转发。"""
        if self._on_log is None:
            return
        try:
            self._on_log(level, message)
        except (OSError, RuntimeError):
            return

    # ---- 生命周期 ----

    async def start(self) -> None:
        """开始监听（port=0 时由系统分配端口，读取 :attr:`port`）。"""
        self._closing = False
        self._server = await asyncio.start_server(
            self._on_client,
            self.host,
            self.requested_port,
            limit=MAX_HEAD_BYTES,
        )
        self._port = int(self._server.sockets[0].getsockname()[1])
        self._log("info", f"DevSidecar 转发器已启动：{self.host}:{self._port}")

    async def stop(self) -> None:
        """关闭监听并取消所有连接任务（幂等）。"""
        self._closing = True
        server, self._server = self._server, None
        if server is not None:
            server.close()
            try:
                await server.wait_closed()
            except (OSError, RuntimeError):
                pass
        tasks = list(self._connections)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._connections.clear()
        self._port = 0
        self._log("info", "DevSidecar 转发器已停止")

    # ---- 连接处理 ----

    async def _on_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """每个客户端连接的入口：登记任务、统一异常与关闭。"""
        task = asyncio.current_task()
        if task is not None:
            self._connections.add(task)
        try:
            await self._serve_client(reader, writer)
        except (ConnectionError, OSError, ValueError, TimeoutError) as exc:
            self._log("debug", f"连接异常：{exc}")
        finally:
            if task is not None:
                self._connections.discard(task)
            _close_writer(writer)

    async def _serve_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """在全局连接上限内处理一个客户端连接。"""
        if not await self._acquire_slot():
            await _send_error(writer, 503, "DevSidecar 503: 连接数超过上限，请稍后重试。")
            return
        try:
            await self._serve(reader, writer)
        finally:
            self._slots.release()

    async def _acquire_slot(self) -> bool:
        """排队等待连接名额；超过空闲超时返回 False（由调用方回 503）。"""
        try:
            await asyncio.wait_for(self._slots.acquire(), self.timeout)
        except TimeoutError:
            return False
        return True

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """读取并分发一个代理请求。"""
        head = await _read_head(reader, self.timeout)
        if head is None:
            return
        try:
            request = _parse_request(head)
        except ValueError as exc:
            await _send_error(writer, 400, f"DevSidecar 400: 请求格式不支持（{exc}）")
            return
        route = self.rules.route_for(request.host)
        if route.action == "block":
            await _send_error(writer, 403, BLOCK_BODY)
            return
        if request.kind == "connect":
            await self._handle_connect(request, reader, writer, route)
        else:
            await self._handle_http(request, reader, writer, route)

    # ---- CONNECT 隧道 ----

    async def _handle_connect(
        self,
        request: _Request,
        client_reader: asyncio.StreamReader,
        client_writer: asyncio.StreamWriter,
        route: Route,
    ) -> None:
        """CONNECT：建立到目标（或经上游）的 TCP 隧道后双向转发。"""
        try:
            remote_reader, remote_writer = await self._open_tunnel(request, route)
        except (ConnectionError, OSError, TimeoutError) as exc:
            await _send_error(client_writer, 502, f"DevSidecar 502: 无法连接目标（{exc}）。")
            return
        await _send_raw(client_writer, b"HTTP/1.1 200 Connection Established\r\n\r\n")
        try:
            await _relay(client_reader, client_writer, remote_reader, remote_writer, self.timeout)
        finally:
            _close_writer(remote_writer)
            _close_writer(client_writer)

    async def _open_tunnel(self, request: _Request, route: Route) -> tuple:
        """建到目标的隧道；需要时先与上游代理完成 CONNECT 握手。"""
        if self._use_upstream(route):
            return await self._tunnel_via_upstream(request.host, request.port)
        return await self._open(self._direct_target(route, request.host), request.port)

    async def _tunnel_via_upstream(self, host: str, port: int) -> tuple:
        """经上游 HTTP 代理建立 CONNECT 隧道。"""
        upstream_host, upstream_port = self.upstream
        reader, writer = await self._open(upstream_host, upstream_port)
        authority = f"{host}:{port}"
        head = (
            f"CONNECT {authority} HTTP/1.1\r\nHost: {authority}\r\n\r\n"
        ).encode("latin-1")
        try:
            await _send_raw(writer, head)
            response = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), self.timeout)
            status = _status_code(response)
        except (ConnectionError, OSError, TimeoutError, asyncio.IncompleteReadError) as exc:
            _close_writer(writer)
            raise ConnectionError(f"上游代理 CONNECT 失败（{exc}）") from exc
        if status != 200:
            _close_writer(writer)
            raise ConnectionError(f"上游代理返回 {status}")
        return reader, writer

    # ---- 普通 HTTP 转发 ----

    async def _handle_http(
        self,
        request: _Request,
        client_reader: asyncio.StreamReader,
        client_writer: asyncio.StreamWriter,
        route: Route,
    ) -> None:
        """绝对地址形式的 HTTP 请求：建连、重写请求头、透传请求体与响应。"""
        try:
            remote_reader, remote_writer = await self._open_http(route, request)
        except (ConnectionError, OSError, TimeoutError) as exc:
            await _send_error(client_writer, 502, f"DevSidecar 502: 无法连接目标（{exc}）。")
            return
        try:
            await _send_raw(remote_writer, _build_head(request, absolute=self._use_upstream(route)))
            await _pump_request_body(client_reader, remote_writer, request.headers, self.timeout)
            await _pipe(remote_reader, client_writer, self.timeout)
        finally:
            _close_writer(remote_writer)
            _close_writer(client_writer)

    async def _open_http(self, route: Route, request: _Request) -> tuple:
        """按路由打开到目标（或上游代理）的连接。"""
        if self._use_upstream(route):
            return await self._open(self.upstream[0], self.upstream[1])
        return await self._open(self._direct_target(route, request.host), request.port)

    # ---- 路由与建连 ----

    def _use_upstream(self, route: Route) -> bool:
        """是否需要经上游代理：规则要求代理且配置了 upstream。"""
        return route.action == "proxy" and self.upstream is not None

    def _direct_target(self, route: Route, host: str) -> str:
        """直连目标：预设 IP > resolver 解析结果 > 域名本身。"""
        if route.preset_ips:
            return route.preset_ips[0]
        resolved = self.resolver.resolve(host) if self.resolver is not None else []
        if resolved:
            return resolved[0]
        return host

    async def _open(self, host: str, port: int) -> tuple:
        """建立 TCP 连接（带超时），返回 ``(reader, writer)``。"""
        try:
            return await asyncio.wait_for(
                asyncio.open_connection(host, int(port), limit=MAX_HEAD_BYTES),
                self.timeout,
            )
        except (OSError, TimeoutError, ValueError) as exc:
            raise ConnectionError(f"连接 {host}:{port} 失败（{exc}）") from exc
