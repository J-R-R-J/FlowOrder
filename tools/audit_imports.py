"""CI 门禁：拒绝插件顶层重型导入。

用法（项目根目录）：python tools/audit_imports.py [目录...]
默认审计 builtin_nodes 与用户节点目录（若存在），发现问题退出码 1。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.import_audit import audit_tree  # noqa: E402


def main(argv: list[str]) -> int:
    roots = [Path(item) for item in argv[1:]] or [ROOT / "builtin_nodes"]
    problems: list[dict[str, object]] = []
    for root in roots:
        if root.is_dir():
            problems.extend(audit_tree(root))
    if not problems:
        print(f"导入审计通过：{len(roots)} 个目录")
        return 0
    for item in problems:
        print(
            f"{item['file']}:{item['line']} 顶层导入了 {item['module']}"
            f"（{item['scope']}），请移入 run() 或按需加载"
        )
    print(f"导入审计失败：{len(problems)} 处")
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
