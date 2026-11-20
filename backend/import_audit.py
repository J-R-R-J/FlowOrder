"""静态导入审计：拦截插件模块顶层的重型导入。

安全规范要求插件扫描阶段不得加载重型依赖（pandas / torch / ...），
否则节点数量一多启动就会被拖慢。这里用 AST 只分析源码，不执行插件。
函数内部的导入视为按需加载，允许通过。
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

# 顶层导入会明显拖慢导入/占用内存的库；按小写比较顶层包名。
HEAVY_MODULES = frozenset(
    {
        "aiohttp",
        "anthropic",
        "cv2",
        "duckdb",
        "fastapi",
        "gensim",
        "httpx",
        "matplotlib",
        "numba",
        "numpy",
        "openai",
        "pandas",
        "PIL",
        "playwright",
        "pyarrow",
        "requests",
        "scipy",
        "selenium",
        "sklearn",
        "speech_recognition",
        "tensorflow",
        "torch",
        "transformers",
        "uvicorn",
        "uvloop",
        "websockets",
    }
)

# 这些是运行时必需、且本身很轻的模块，不应当被误报。
ALLOWED = frozenset({"backend", "json", "os", "sys", "typing"})


@dataclass(frozen=True)
class ImportIssue:
    module: str
    line: int
    scope: str

    def to_dict(self) -> dict[str, object]:
        return {"module": self.module, "line": self.line, "scope": self.scope}


def _root_module(name: str) -> str:
    return str(name or "").split(".", 1)[0]


def _scan_body(body: Iterable[ast.stmt], *, scope: str) -> list[ImportIssue]:
    issues: list[ImportIssue] = []
    for node in body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = _root_module(alias.name)
                if root in HEAVY_MODULES:
                    issues.append(ImportIssue(root, node.lineno, scope))
        elif isinstance(node, ast.ImportFrom):
            root = _root_module(node.module or "")
            if root and root in HEAVY_MODULES:
                issues.append(ImportIssue(root, node.lineno, scope))
        elif isinstance(node, ast.ClassDef):
            issues.extend(_scan_body(node.body, scope=f"class {node.name}"))
    return issues


def audit_source(text: str) -> list[ImportIssue]:
    """返回模块顶层（含类体）的重型导入；函数/条件块内的导入不算。"""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    return _scan_body(tree.body, scope="module")


def audit_file(path: Path) -> list[ImportIssue]:
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    return audit_source(text)


def audit_tree(root: Path) -> list[dict[str, object]]:
    """审计目录下所有 .py（跳过 lib/ 第三方依赖目录）。"""
    issues: list[dict[str, object]] = []
    base = Path(root)
    for path in sorted(base.rglob("*.py")):
        relative = path.relative_to(base)
        if any(part in {"lib", "__pycache__", ".venv"} for part in relative.parts):
            continue
        for issue in audit_file(path):
            item = issue.to_dict()
            item["file"] = str(relative).replace("\\", "/")
            issues.append(item)
    return issues
