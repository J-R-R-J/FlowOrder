"""SSRF 安全的 HTTP 客户端（Win10 优先，无第三方依赖）。

与 urllib 的关键差别：
- 先解析、校验并固定目标 IP，再连接该 IP（TLS 仍用原主机名做 SNI/证书校验），
  因此 DNS Rebinding 无法在校验后把连接引向内网；
- 每一跳重定向重新校验，只允许 http/https；
- 不信任 Content-Length，按块读取并在超过上限时截断；
- 连接/读取/总超时分离（剩余时间不足时自动收紧 socket 超时）。
"""

from __future__ import annotations

import http.client
import ipaddress
import json
import socket
import ssl
import time
import urllib.parse
from dataclasses import dataclass, field
from typing import Any, Mapping

DEFAULT_MAX_BYTES = 10 * 1024 * 1024
MAX_REDIRECTS = 5
REDIRECT_STATUSES = {301, 302, 303, 307, 308}
BLOCKED_HOSTNAMES = {"localhost", "metadata.google.internal", "metadata", "instance-data"}
# ipaddress 的 is_private 不覆盖 RFC 6598 共享地址、文档网段等，显式补齐。
BLOCKED_NETWORKS = tuple(
    ipaddress.ip_network(item)
    for item in (
        "0.0.0.0/8",
        "100.64.0.0/10",
        "192.0.0.0/24",
        "192.0.2.0/24",
        "198.18.0.0/15",
        "198.51.100.0/24",
        "203.0.113.0/24",
        "240.0.0.0/4",
        "255.255.255.255/32",
        "2001:db8::/32",
    )
)


class SsrfError(RuntimeError):
    """目标地址被沙箱拒绝。"""


@dataclass
class HttpResponse:
    status: int
    reason: str
    headers: dict[str, str]
    body: bytes
    url: str
    truncated: bool = False
    redirects: list[str] = field(default_factory=list)

    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")

    def json(self) -> Any:
        text = self.text().strip()
        if not text:
            return None
        try:
            return json.loads(text)
        except ValueError:
            return None


def _blocked(ip: Any) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return _blocked(ip.ipv4_mapped)
    if any(ip in network for network in BLOCKED_NETWORKS if network.version == ip.version):
        return True
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def resolve_public(host: str, port: int) -> list[tuple[int, tuple]]:
    """解析主机并拒绝任何内网/保留地址；返回可连接的 sockaddr 列表。"""
    name = str(host or "").strip().rstrip(".").lower()
    if not name:
        raise SsrfError("URL 缺少主机名")
    if name in BLOCKED_HOSTNAMES or name.endswith(".localhost"):
        raise SsrfError(f"拒绝访问本机/元数据地址：{host}")
    try:
        infos = socket.getaddrinfo(name, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise SsrfError(f"域名解析失败：{host}（{exc}）") from exc
    allowed: list[tuple[int, tuple]] = []
    for family, _type, _proto, _canon, sockaddr in infos:
        address = sockaddr[0]
        try:
            ip = ipaddress.ip_address(str(address).split("%", 1)[0])
        except ValueError:
            continue
        if _blocked(ip):
            raise SsrfError(f"拒绝访问内网/保留地址：{host} → {address}")
        allowed.append((family, sockaddr))
    if not allowed:
        raise SsrfError(f"域名没有可用地址：{host}")
    return allowed


class _PinnedConnection(http.client.HTTPConnection):
    """使用已连接（并校验收紧）的 socket，禁止 http.client 再解析 DNS。"""

    def __init__(self, host: str, port: int, sock: socket.socket, timeout: float) -> None:
        super().__init__(host, port, timeout=timeout)
        self._pinned_socket = sock

    def connect(self) -> None:  # noqa: D401 - 覆盖父类
        self.sock = self._pinned_socket


def _connect(host: str, port: int, timeout: float, *, tls: bool) -> socket.socket:
    candidates = resolve_public(host, port)
    last_error: OSError | None = None
    for family, sockaddr in candidates:
        raw = socket.socket(family, socket.SOCK_STREAM)
        raw.settimeout(max(0.5, timeout))
        try:
            raw.connect(sockaddr)
        except OSError as exc:
            last_error = exc
            raw.close()
            continue
        if not tls:
            return raw
        context = ssl.create_default_context()
        try:
            wrapped = context.wrap_socket(raw, server_hostname=host)
        except (ssl.SSLError, OSError):
            raw.close()
            raise
        return wrapped
    raise SsrfError(f"无法连接 {host}:{port}（{last_error}）")


def _clean_headers(headers: Mapping[str, Any] | None) -> dict[str, str]:
    result: dict[str, str] = {}
    for key, value in (headers or {}).items():
        name = str(key)
        text = str(value)
        if not name or any(ch in name for ch in "\r\n:") or "\r" in text or "\n" in text:
            raise ValueError("请求头包含非法字符（防 CRLF 注入）")
        result[name] = text
    return result


def _read_body(
    response: http.client.HTTPResponse,
    sock: socket.socket,
    limit: int,
    deadline: float,
) -> tuple[bytes, bool]:
    chunks: list[bytes] = []
    total = 0
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("读取响应超过总超时")
        if response.isclosed():
            break
        try:
            sock.settimeout(max(0.1, min(remaining, 30.0)))
        except OSError:
            break
        chunk = response.read(min(65536, limit + 1 - total))
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
        if total > limit:
            return b"".join(chunks)[:limit], True
    return b"".join(chunks), False


@dataclass(frozen=True)
class _Target:
    url: str
    scheme: str
    host: str
    port: int
    request_path: str
    host_header: str


def _parse_target(url: str) -> _Target:
    parsed = urllib.parse.urlsplit(str(url))
    if parsed.scheme not in {"http", "https"}:
        raise SsrfError(f"仅允许 http/https：{parsed.scheme or '(无协议)'}")
    if parsed.username or parsed.password:
        raise SsrfError("URL 不允许携带用户名/密码")
    host = parsed.hostname or ""
    if not host:
        raise SsrfError("URL 缺少主机名")
    port = int(parsed.port or (443 if parsed.scheme == "https" else 80))
    path = urllib.parse.urlunsplit(("", "", parsed.path or "/", parsed.query, ""))
    return _Target(
        url=str(url),
        scheme=parsed.scheme,
        host=host,
        port=port,
        request_path=path,
        host_header=parsed.netloc.rsplit("@", 1)[-1],
    )


def _write_request(
    conn: http.client.HTTPConnection,
    target: _Target,
    method: str,
    headers: dict[str, str],
    body: bytes | None,
) -> None:
    conn.putrequest(method, target.request_path, skip_host=True, skip_accept_encoding=True)
    conn.putheader("Host", target.host_header)
    conn.putheader("Connection", "close")
    if body is not None and not any(key.lower() == "content-length" for key in headers):
        conn.putheader("Content-Length", str(len(body)))
    for key, value in headers.items():
        conn.putheader(key, value)
    conn.endheaders()
    if body:
        conn.send(body)


def _send_once(
    target: _Target,
    method: str,
    headers: dict[str, str],
    body: bytes | None,
    deadline: float,
    max_bytes: int,
) -> tuple[int, str, dict[str, str], bytes, bool]:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("请求超过总超时")
    sock = _connect(target.host, target.port, remaining, tls=target.scheme == "https")
    conn = _PinnedConnection(target.host, target.port, sock, timeout=max(1.0, remaining))
    try:
        _write_request(conn, target, method, headers, body)
        response = conn.getresponse()
        raw, truncated = _read_body(response, sock, max_bytes, deadline)
        response_headers: dict[str, str] = {}
        for key, value in response.getheaders():
            response_headers[key] = (
                f"{response_headers[key]}, {value}" if key in response_headers else value
            )
        return int(response.status), str(response.reason or ""), response_headers, raw, truncated
    finally:
        conn.close()


def _redirect_target(
    status: int,
    response_headers: dict[str, str],
    target: _Target,
    method: str,
    headers: dict[str, str],
    body: bytes | None,
    hop: int,
    redirect_limit: int,
) -> tuple[str, str, dict[str, str], bytes | None] | None:
    location = response_headers.get("Location") or response_headers.get("location")
    if status not in REDIRECT_STATUSES or not location or hop >= redirect_limit:
        return None
    next_url = urllib.parse.urljoin(target.url, location)
    parts = urllib.parse.urlsplit(next_url)
    if parts.scheme not in {"http", "https"}:
        raise SsrfError(f"重定向到不允许的协议：{parts.scheme}")
    # 跨主机重定向时丢弃凭据，避免把 Key 送给第三方。
    if parts.hostname != target.host:
        headers.pop("Authorization", None)
        headers.pop("Cookie", None)
    if status == 303 or (status in {301, 302} and method == "POST"):
        method = "GET"
        body = None
        headers.pop("Content-Type", None)
        headers.pop("Content-Length", None)
    return next_url, method, headers, body


def request(
    url: str,
    *,
    method: str = "GET",
    headers: Mapping[str, Any] | None = None,
    body: bytes | str | None = None,
    timeout: float = 20.0,
    max_bytes: int = DEFAULT_MAX_BYTES,
    max_redirects: int = MAX_REDIRECTS,
) -> HttpResponse:
    """发起一次受控 HTTP(S) 请求；失败抛 SsrfError/TimeoutError/OSError。"""
    if isinstance(body, str):
        body = body.encode("utf-8")
    if body is not None and len(body) > max_bytes:
        raise ValueError(f"请求体超过 {max_bytes // 1024 // 1024} MB 上限")
    deadline = time.monotonic() + max(1.0, float(timeout))
    current = str(url)
    method = str(method or "GET").upper()
    clean_headers = _clean_headers(headers)
    redirect_limit = max(0, int(max_redirects))
    redirects: list[str] = []

    for hop in range(redirect_limit + 1):
        target = _parse_target(current)
        status, reason, response_headers, raw, truncated = _send_once(
            target, method, clean_headers, body, deadline, max_bytes
        )
        response = HttpResponse(
            status=status,
            reason=reason,
            headers=response_headers,
            body=raw,
            url=current,
            truncated=truncated,
            redirects=list(redirects),
        )
        next_hop = _redirect_target(
            status,
            response_headers,
            target,
            method,
            clean_headers,
            body,
            hop,
            redirect_limit,
        )
        if next_hop is None:
            return response
        current, method, clean_headers, body = next_hop
        redirects.append(current)
    raise SsrfError("重定向次数过多")
