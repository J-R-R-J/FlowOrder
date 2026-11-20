"""创建可写临时目录。

Windows 上 ``tempfile.mkdtemp`` 以 0o700 创建目录；在受限令牌/AppContainer
环境中该 ACL 可能不包含运行进程的 SID，导致目录创建成功却无法写入。
节点沙箱与测试统一改用这里：以 0o777（继承父目录 ACL）创建随机目录，
创建后立刻做一次写入探测，失败则换一个名字重试。
"""

from __future__ import annotations

import os
import secrets
from pathlib import Path


def make_temp_dir(prefix: str = "floworder-", parent: str | Path | None = None) -> Path:
    if parent is not None:
        base = Path(parent)
    elif os.environ.get("FLOWORDER_TMPDIR"):
        base = Path(os.environ["FLOWORDER_TMPDIR"])
    else:
        # 默认落在工作区，避免在受限令牌/禁止写系统盘的环境里落到 %TEMP%。
        base = Path.cwd() / ".testdata" / "tmp"
    base.mkdir(parents=True, exist_ok=True)
    last_error: OSError | None = None
    for _ in range(24):
        target = base / f"{prefix}{secrets.token_hex(4)}"
        try:
            os.mkdir(target, 0o777)
        except FileExistsError:
            continue
        except OSError as exc:
            last_error = exc
            break
        probe = target / ".write-probe"
        try:
            probe.write_bytes(b"1")
            probe.unlink()
        except OSError as exc:
            last_error = exc
            continue
        return target
    raise OSError(f"无法创建可写临时目录：{last_error}")


def cleanup_temp_dir(path: Path) -> None:
    import shutil

    shutil.rmtree(path, ignore_errors=True)
