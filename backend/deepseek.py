"""DeepSeek 官方工具 API 客户端（阶段四）。

所有请求都走 `safe_http.request`：仅 http/https、DNS 固定、逐跳重定向校验、
流式大小限制。API Key 只从节点参数/DPAPI 密钥库/环境变量读取，不写日志。
"""

from __future__ import annotations

import json
import mimetypes
import secrets
from pathlib import Path
from typing import Any

from .providers import get_provider, resolve_api_key
from .safe_http import SsrfError, resolve_public
from .safe_http import request as safe_request
from .secrets import SecretStore

DEFAULT_BASE = "https://api.deepseek.com"
MAX_JSON_BYTES = 20 * 1024 * 1024
MAX_AUDIO_BYTES = 50 * 1024 * 1024
MAX_TEXT_CHARS = 10_000


class DeepSeekError(RuntimeError):
    pass


def api_key(store: SecretStore, explicit: str = "") -> str:
    key = str(explicit or "").strip() or resolve_api_key(get_provider("deepseek"), store)
    if not key:
        raise DeepSeekError("DeepSeek API Key 未配置（节点参数 / 设置页 / DEEPSEEK_API_KEY）")
    return key


def _base(base_url: str = "") -> str:
    return (str(base_url or "").strip() or DEFAULT_BASE).rstrip("/")


def _headers(key: str, content_type: str = "application/json") -> dict[str, str]:
    return {
        "Authorization": f"Bearer {key}",
        "Content-Type": content_type,
        "Accept": "application/json",
        "User-Agent": "FlowOrder/0.6 (+local)",
    }


def _check_url(url: str) -> None:
    host = ""
    try:
        from urllib.parse import urlsplit

        parsed = urlsplit(url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise DeepSeekError("URL 必须是 http/https 且包含主机名")
        host = parsed.hostname
        resolve_public(host, parsed.port or (443 if parsed.scheme == "https" else 80))
    except SsrfError as exc:
        raise DeepSeekError(f"URL 被安全沙箱拒绝：{exc}") from exc


def _decode(response, label: str) -> bytes:
    if response.status >= 400:
        text = response.text()[:1000]
        raise DeepSeekError(f"{label} 失败（HTTP {response.status}）：{text}")
    return response.body


def post_json(
    path: str,
    payload: dict[str, Any],
    *,
    key: str,
    base_url: str = "",
    timeout: float = 60.0,
    max_bytes: int = MAX_JSON_BYTES,
) -> dict[str, Any]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    response = safe_request(
        _base(base_url) + path,
        method="POST",
        headers=_headers(key),
        body=body,
        timeout=timeout,
        max_bytes=max_bytes,
    )
    raw = _decode(response, path)
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise DeepSeekError(f"{path} 返回的不是 JSON") from exc
    if not isinstance(data, dict):
        raise DeepSeekError(f"{path} 返回格式异常")
    return data


def post_multipart(
    path: str,
    fields: dict[str, str],
    *,
    key: str,
    filename: str,
    content: bytes,
    base_url: str = "",
    timeout: float = 120.0,
    max_bytes: int = MAX_JSON_BYTES,
    mime: str = "",
) -> dict[str, Any]:
    boundary = "----FlowOrder" + secrets.token_hex(12)
    chunks: list[bytes] = []
    for name, value in fields.items():
        chunks.append(
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
                f"{value}\r\n"
            ).encode("utf-8")
        )
    media = mime or mimetypes.guess_type(filename)[0] or "application/octet-stream"
    chunks.append(
        (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="{Path(filename).name}"\r\n'
            f"Content-Type: {media}\r\n\r\n"
        ).encode("utf-8")
    )
    chunks.append(content)
    chunks.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))
    body = b"".join(chunks)
    response = safe_request(
        _base(base_url) + path,
        method="POST",
        headers=_headers(key, f"multipart/form-data; boundary={boundary}"),
        body=body,
        timeout=timeout,
        max_bytes=max_bytes,
    )
    raw = _decode(response, path)
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise DeepSeekError(f"{path} 返回的不是 JSON") from exc
    if not isinstance(data, dict):
        raise DeepSeekError(f"{path} 返回格式异常")
    return data


def fetch_url(url: str, *, key: str, base_url: str = "", timeout: float = 60.0) -> dict[str, Any]:
    _check_url(url)
    return post_json("/v1/tools/fetch", {"url": url}, key=key, base_url=base_url, timeout=timeout)


def search_web(
    query: str,
    *,
    key: str,
    base_url: str = "",
    max_results: int = 10,
    timeout: float = 60.0,
) -> dict[str, Any]:
    """DeepSeek 搜索端点；官方文档未给出独立路径时按 /v1/tools/search 调用。"""
    return post_json(
        "/v1/tools/search",
        {"query": query, "max_results": max(1, min(50, int(max_results)))},
        key=key,
        base_url=base_url,
        timeout=timeout,
    )


def model_chat(
    prompt: str,
    *,
    key: str,
    model: str = "deepseek-chat",
    base_url: str = "",
    temperature: float = 0.7,
    max_tokens: int = 2048,
    timeout: float = 60.0,
    tools: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": False,
    }
    if tools:
        payload["tools"] = tools
    return post_json("/v1/chat/completions", payload, key=key, base_url=base_url, timeout=timeout)


def speech_to_text(
    path: Path,
    *,
    key: str,
    base_url: str = "",
    language: str = "",
    timeout: float = 120.0,
    max_seconds: float = 3600.0,
) -> dict[str, Any]:
    from .media import audio_duration_seconds
    from .safe_path import read_bytes

    raw = read_bytes(path, max_bytes=100 * 1024 * 1024)
    duration = audio_duration_seconds(raw)
    if duration is not None and duration > max_seconds:
        raise DeepSeekError(
            f"音频时长 {duration:.0f}s 超过上限 {max_seconds:.0f}s"
        )
    return post_multipart(
        "/v1/tools/asr",
        {"language": language} if language else {},
        key=key,
        filename=path.name,
        content=raw,
        base_url=base_url,
        timeout=timeout,
    )


def text_to_speech(
    text: str,
    *,
    key: str,
    base_url: str = "",
    voice: str = "stella",
    fmt: str = "mp3",
    timeout: float = 120.0,
) -> bytes:
    if len(text) > MAX_TEXT_CHARS:
        raise DeepSeekError(f"TTS 文本超过 {MAX_TEXT_CHARS} 字符上限")
    response = safe_request(
        _base(base_url) + "/v1/tools/tts",
        method="POST",
        headers=_headers(key),
        body=json.dumps({"text": text, "voice": voice, "format": fmt}).encode("utf-8"),
        timeout=timeout,
        max_bytes=MAX_AUDIO_BYTES,
    )
    return _decode(response, "TTS")


def ocr_file(
    path: Path,
    *,
    key: str,
    base_url: str = "",
    purpose: str = "text_recognition",
    timeout: float = 180.0,
    max_pages: int = 1000,
) -> dict[str, Any]:
    from .media import pdf_page_count
    from .safe_path import read_bytes
    from .upload_guard import detect

    raw = read_bytes(path, max_bytes=100 * 1024 * 1024)
    pages = pdf_page_count(raw)
    if pages is not None and pages > max_pages:
        raise DeepSeekError(f"PDF 页数 {pages} 超过上限 {max_pages}")
    detected = detect(raw)
    if raw.startswith(b"MZ") or raw.startswith(b"\x7fELF"):
        raise DeepSeekError("拒绝上传可执行文件")
    if detected is not None and detected[0] not in {
        "application/pdf",
        "image/png",
        "image/jpeg",
        "image/gif",
    }:
        if purpose == "text_recognition" and detected[0] not in {
            "application/zip",
            "application/msword",
        }:
            raise DeepSeekError(f"OCR 不支持的文件类型：{detected[0]}")
    return post_multipart(
        "/v1/tools/ocr",
        {"purpose": purpose},
        key=key,
        filename=path.name,
        content=raw,
        base_url=base_url,
        timeout=timeout,
    )
