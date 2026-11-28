"""CA 证书管理：优先复用 .crt+.key，缺失时用 openssl 生成。

只在显式确认后把 CA 加入「当前用户 → 受信任的根证书颁发机构」；
卸载同理。所有外部命令通过可注入 runner 执行，便于测试。
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

Runner = Callable[[list[str]], tuple[int, str, str]]

CERT_NAME = "floworder-devsidecar.crt"
KEY_NAME = "floworder-devsidecar.key"
DEFAULT_SUBJECT = "/CN=FlowOrder DevSidecar CA/O=FlowOrder"
DEFAULT_DAYS = 3650


class CaError(RuntimeError):
    """CA 操作失败。"""


@dataclass(frozen=True)
class CertificateAuthority:
    cert: Path
    key: Path
    created: bool

    def public(self) -> dict[str, object]:
        return {"cert": str(self.cert), "key": str(self.key), "created": self.created}


def _default_runner(command: list[str]) -> tuple[int, str, str]:
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise CaError(f"无法执行 {command[0]}：{exc}") from exc
    return completed.returncode, completed.stdout, completed.stderr


class DevSidecarCA:
    def __init__(self, folder: Path, *, runner: Runner | None = None) -> None:
        self.folder = Path(folder).expanduser().resolve()
        self._runner = runner or _default_runner

    @property
    def cert_path(self) -> Path:
        return self.folder / CERT_NAME

    @property
    def key_path(self) -> Path:
        return self.folder / KEY_NAME

    def exists(self) -> bool:
        return self.cert_path.is_file() and self.key_path.is_file()

    def load(self) -> CertificateAuthority:
        if not self.exists():
            raise CaError("CA 证书或私钥不存在")
        cert = self.cert_path.read_bytes()
        key = self.key_path.read_bytes()
        if b"BEGIN CERTIFICATE" not in cert:
            raise CaError("CA 证书不是 PEM 格式")
        if b"PRIVATE KEY" not in key:
            raise CaError("CA 私钥不是 PEM 格式")
        return CertificateAuthority(cert=self.cert_path, key=self.key_path, created=False)

    def ensure(self) -> CertificateAuthority:
        try:
            return self.load()
        except CaError:
            return self.generate()

    def generate(self, *, subject: str = DEFAULT_SUBJECT, days: int = DEFAULT_DAYS) -> CertificateAuthority:
        self.folder.mkdir(parents=True, exist_ok=True)
        command = [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-keyout",
            str(self.key_path),
            "-out",
            str(self.cert_path),
            "-days",
            str(int(days)),
            "-subj",
            subject,
            "-addext",
            "basicConstraints=critical,CA:TRUE",
        ]
        code, _out, err = self._runner(command)
        if code != 0 or not self.exists():
            raise CaError(f"生成 CA 失败（openssl 退出码 {code}）：{err[:500]}")
        return CertificateAuthority(cert=self.cert_path, key=self.key_path, created=True)

    def install_current_user(self, *, confirm: bool = False) -> dict[str, object]:
        if not confirm:
            raise CaError('把 CA 加入当前用户根证书需要显式确认：confirm=true')
        self.ensure()
        code, _out, err = self._runner(
            ["certutil", "-user", "-addstore", "Root", str(self.cert_path)]
        )
        if code != 0:
            raise CaError(f"安装 CA 失败（certutil 退出码 {code}）：{err[:500]}")
        return {"ok": True, "installed": True, "cert": str(self.cert_path)}

    def uninstall_current_user(self) -> dict[str, object]:
        if not self.exists():
            return {"ok": True, "removed": False, "reason": "CA 文件不存在"}
        code, _out, err = self._runner(
            ["certutil", "-user", "-delstore", "Root", str(self.cert_path)]
        )
        if code != 0:
            raise CaError(f"卸载 CA 失败（certutil 退出码 {code}）：{err[:500]}")
        return {"ok": True, "removed": True, "cert": str(self.cert_path)}


__all__ = ["CaError", "CertificateAuthority", "DevSidecarCA"]
