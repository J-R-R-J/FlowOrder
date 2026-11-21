"""第三方 SaaS 连接器描述（阶段三扩展）。

这里只定义固定的 API 基址、鉴权头和常用路径；真正的请求仍由节点通过
`backend.safe_http.request` 发出（DNS 固定、私网拦截、逐跳校验）。
OAuth 授权流程尚未实现：用户需要先在自己的 OAuth 应用里取得 access token，
再填入节点；刷新 token 目前需手动更新。
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Integration:
    id: str
    name: str
    base_url: str
    auth_header: str
    auth_prefix: str = "Bearer "
    extra_headers: tuple[tuple[str, str], ...] = field(default_factory=tuple)
    docs: str = ""


INTEGRATIONS: dict[str, Integration] = {
    "github": Integration(
        id="github",
        name="GitHub",
        base_url="https://api.github.com",
        auth_header="Authorization",
        docs="REST v3；token 需要 repo/read:org 等 scope",
    ),
    "gitlab": Integration(
        id="gitlab",
        name="GitLab",
        base_url="https://gitlab.com/api/v4",
        auth_header="PRIVATE-TOKEN",
        auth_prefix="",
        docs="REST v4；自建 GitLab 可覆盖 base_url",
    ),
    "notion": Integration(
        id="notion",
        name="Notion",
        base_url="https://api.notion.com/v1",
        auth_header="Authorization",
        extra_headers=(("Notion-Version", "2022-06-28"),),
        docs="REST；需要 integrations 页面创建 token 并把页面分享给 integration",
    ),
    "google": Integration(
        id="google",
        name="Google Workspace",
        base_url="https://www.googleapis.com",
        auth_header="Authorization",
        docs="Drive/Gmail/Calendar 等 REST API；需要 OAuth access token 与对应 scope",
    ),
    "microsoft": Integration(
        id="microsoft",
        name="Microsoft 365",
        base_url="https://graph.microsoft.com/v1.0",
        auth_header="Authorization",
        docs="Microsoft Graph；需要 OAuth access token 与对应 scope",
    ),
}


def get_integration(integration_id: str) -> Integration:
    item = INTEGRATIONS.get(str(integration_id or "").strip().lower())
    if item is None:
        raise ValueError(f"不支持的第三方服务：{integration_id}")
    return item


def _validate(method: str, path: str) -> tuple[str, str]:
    verb = str(method or "GET").upper()
    if verb not in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
        raise ValueError(f"不支持的 HTTP 方法：{method}")
    clean = str(path or "").strip()
    bad = ".." in clean or chr(13) in clean or chr(10) in clean
    if not clean.startswith("/") or bad:
        raise ValueError("path 必须以 / 开头且不能包含 .. 或换行")
    return verb, clean


def _headers(item: "Integration", token: str) -> dict[str, str]:
    if not token.strip():
        raise ValueError("缺少 access token")
    headers = {
        "Accept": "application/json",
        "User-Agent": "FlowOrder/0.6 (+local)",
        item.auth_header: f"{item.auth_prefix}{token.strip()}",
    }
    for key, value in item.extra_headers:
        headers[key] = value
    return headers


def build_request(
    integration_id: str,
    *,
    method: str,
    path: str,
    token: str,
    base_url: str = "",
) -> tuple[str, dict[str, str]]:
    """返回 (url, headers)；路径做最基本的越界/换行校验。"""
    item = get_integration(integration_id)
    _verb, clean = _validate(method, path)
    base = str(base_url or "").strip().rstrip("/") or item.base_url
    return base + clean, _headers(item, token)
