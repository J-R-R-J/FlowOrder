"""模板仓库：内置示例（只读）+ 用户模板（可写）。

模板是 JSON 数据，不做热加载——每次列表/读取都重新扫描目录，
天然拿到最新文件。
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from .schema import validate_template
from .util import (
    atomic_write_json,
    is_valid_id,
    make_template_id,
    new_id,
    now_iso,
    read_json,
)

log = logging.getLogger("floworder.templates")
MAX_TEMPLATE_BYTES = 2 * 1024 * 1024


class TemplateStore:
    def __init__(self, builtin_dir: Path, user_dir: Path) -> None:
        self.builtin_dir = Path(builtin_dir)
        self.user_dir = Path(user_dir)
        self.errors: list[dict[str, str]] = []

    # ---- 扫描 -----------------------------------------------------
    def _files(self) -> dict[str, tuple[Path, str]]:
        result: dict[str, tuple[Path, str]] = {}
        for directory, source in (
            (self.builtin_dir, "builtin"),
            (self.user_dir, "user"),
        ):
            if not directory.exists():
                continue
            for path in sorted(directory.glob("*.json")):
                result[path.stem] = (path, source)
        return result

    def list(self) -> list[dict[str, Any]]:
        self.errors = []
        items: list[dict[str, Any]] = []
        for stem, (path, source) in self._files().items():
            try:
                if path.stat().st_size > MAX_TEMPLATE_BYTES:
                    raise ValueError("文件超过 2MB")
                raw = read_json(path)
                template, errors, _warnings = validate_template(raw)
                if template is None:
                    raise ValueError("；".join(errors))
                template_id = str(template.get("id") or stem)
                if not is_valid_id(template_id):
                    template_id = stem
                items.append(
                    {
                        "id": template_id,
                        "name": template.get("name", template_id),
                        "description": template.get("description", ""),
                        "node_count": len(template.get("nodes", [])),
                        "edge_count": len(template.get("edges", [])),
                        "updated_at": now_iso(),
                        "mtime": path.stat().st_mtime,
                        "source": source,
                        "path": str(path),
                    }
                )
            except (OSError, ValueError) as exc:
                self.errors.append({"file": str(path), "error": str(exc)})
                log.warning("模板读取失败 %s：%s", path, exc)
        items.sort(key=lambda item: (item["source"] != "user", -item["mtime"]))
        return items

    def get(self, template_id: str) -> dict[str, Any] | None:
        if not is_valid_id(template_id):
            return None
        item = self._files().get(template_id)
        if item is None:
            return None
        path, source = item
        if path.stat().st_size > MAX_TEMPLATE_BYTES:
            raise ValueError("模板文件超过 2MB")
        template, errors, _warnings = validate_template(read_json(path))
        if template is None:
            raise ValueError("；".join(errors))
        template["id"] = template_id
        template["_source"] = source
        template["_path"] = str(path)
        return template

    # ---- 写入 -----------------------------------------------------
    def save(self, data: dict[str, Any]) -> dict[str, Any]:
        template, errors, _warnings = validate_template(data)
        if template is None:
            raise ValueError("；".join(errors or ["模板校验失败"]))
        template_id = template.get("id")
        if not isinstance(template_id, str) or not is_valid_id(template_id):
            template_id = make_template_id(str(template.get("name") or ""))
            if not is_valid_id(template_id):
                template_id = f"tpl-{new_id()[:8]}"
        template["id"] = template_id
        self.user_dir.mkdir(parents=True, exist_ok=True)
        target = self.user_dir / f"{template_id}.json"
        atomic_write_json(target, template)
        log.info("已保存模板 %s -> %s", template_id, target)
        return {
            "id": template_id,
            "name": template.get("name"),
            "updated_at": now_iso(),
            "path": str(target),
            "source": "user",
        }

    def delete(self, template_id: str) -> bool:
        if not is_valid_id(template_id):
            return False
        target = self.user_dir / f"{template_id}.json"
        if not target.exists():
            return False
        target.unlink()
        return True
