"""本地知识库：按 collection 存放 JSON / Markdown / 文本，做轻量关键词检索。

不依赖向量库或第三方包，适合本地 Agent 工作流的 RAG 起步。
"""

from __future__ import annotations

import json
import math
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from .config import AppPaths
from .files import resolve_under
from .safe_path import SafePathError, read_bytes

_SAFE_COLLECTION = re.compile(r"[^A-Za-z0-9_\-\u4e00-\u9fff]+")
_MAX_FILE_BYTES = 2 * 1024 * 1024
_MAX_FILES = 300
_TERM_RE = re.compile(r"[A-Za-z0-9_]{2,}|[\u4e00-\u9fff]{2,}")


def knowledge_root(paths: AppPaths) -> Path:
    root = paths.root / "knowledge"
    root.mkdir(parents=True, exist_ok=True)
    return root


def safe_collection(value: str) -> str:
    text = str(value or "default").strip() or "default"
    cleaned = _SAFE_COLLECTION.sub("_", text).strip(" ._")
    return cleaned[:80] or "default"


def _collection_dir(paths: AppPaths, collection: str, *, create: bool = False) -> Path:
    root = knowledge_root(paths)
    name = safe_collection(collection)
    target = resolve_under(root, name)
    if create:
        target.mkdir(parents=True, exist_ok=True)
    return target


def _read_document(path: Path) -> dict[str, Any] | None:
    try:
        raw = read_bytes(path, max_bytes=_MAX_FILE_BYTES)
        text = raw.decode("utf-8-sig", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
        if path.suffix.lower() == ".json":
            data = json.loads(text)
            if isinstance(data, dict):
                content = str(data.get("content") or data.get("text") or "").strip()
                if not content:
                    return None
                return {
                    "title": str(data.get("title") or path.stem),
                    "content": content,
                    "metadata": data.get("metadata") if isinstance(data.get("metadata"), dict) else {},
                }
            if isinstance(data, str):
                return {"title": path.stem, "content": data, "metadata": {}}
            return None
        text = text.strip()
        if not text:
            return None
        title = path.stem
        first = text.splitlines()[0].strip()
        if first.startswith("#"):
            title = first.lstrip("#").strip() or title
        return {"title": title, "content": text, "metadata": {}}
    except (OSError, ValueError, SafePathError):
        return None


def _iter_documents(paths: AppPaths, collection: str) -> Iterable[tuple[Path, dict[str, Any]]]:
    root = knowledge_root(paths)
    if collection and collection not in {"*", "all", "全部"}:
        roots = [_collection_dir(paths, collection)]
    else:
        roots = [child for child in root.iterdir() if child.is_dir()] if root.exists() else []
    count = 0
    for base in roots:
        if not base.exists():
            continue
        for path in sorted(base.rglob("*")):
            if count >= _MAX_FILES:
                return
            if not path.is_file() or path.name.startswith("."):
                continue
            if path.suffix.lower() not in {".json", ".md", ".markdown", ".txt"}:
                continue
            document = _read_document(path)
            if document:
                count += 1
                yield path, document


def _chunks(text: str, size: int = 500) -> list[str]:
    text = text.strip()
    if not text:
        return []
    paragraphs = [part.strip() for part in re.split(r"\n\s*\n", text) if part.strip()]
    chunks: list[str] = []
    for paragraph in paragraphs:
        if len(paragraph) <= size:
            chunks.append(paragraph)
            continue
        for start in range(0, len(paragraph), size):
            piece = paragraph[start : start + size].strip()
            if piece:
                chunks.append(piece)
    return chunks or [text[:size]]


def _terms(query: str) -> list[str]:
    text = query.strip().lower()
    terms = set(_TERM_RE.findall(text))
    # 中文长串再补充 2 字滑窗，避免只能命中整段。
    for run in re.findall(r"[\u4e00-\u9fff]{3,}", text):
        terms.update(run[index : index + 2] for index in range(len(run) - 1))
    return [term for term in terms if term]


def _score(chunk: str, query: str, terms: list[str]) -> float:
    lowered = chunk.lower()
    score = 0.0
    if query and query in lowered:
        score += 6.0 * lowered.count(query)
    for term in terms:
        count = lowered.count(term)
        if count:
            score += count * (1.0 + min(len(term), 8) / 8.0)
    return score / math.sqrt(max(1, len(lowered) / 300.0))


def write_document(
    paths: AppPaths,
    *,
    collection: str,
    title: str,
    content: str,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    content = str(content or "").strip()
    if not content:
        raise ValueError("知识内容为空")
    if len(content.encode("utf-8")) > _MAX_FILE_BYTES:
        raise ValueError("知识内容超过 2 MB")
    target_dir = _collection_dir(paths, collection, create=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    slug = re.sub(r"[^A-Za-z0-9_\-\u4e00-\u9fff]+", "-", str(title or "note")).strip("-")[:40]
    doc_id = f"{stamp}-{slug or 'note'}-{uuid.uuid4().hex[:6]}"
    target = target_dir / f"{doc_id}.json"
    payload = {
        "id": doc_id,
        "title": str(title or "未命名文档").strip() or "未命名文档",
        "content": content,
        "metadata": metadata if isinstance(metadata, dict) else {},
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return {
        "id": doc_id,
        "title": payload["title"],
        "collection": safe_collection(collection),
        "path": str(target.relative_to(paths.root)).replace("\\", "/"),
        "bytes": target.stat().st_size,
    }


def search_documents(
    paths: AppPaths,
    *,
    collection: str,
    query: str,
    top_k: int = 5,
    min_score: float = 0.0,
    max_chars: int = 1200,
) -> list[dict[str, Any]]:
    query = str(query or "").strip()
    if not query:
        return []
    terms = _terms(query)
    lowered_query = query.lower()
    scored: list[dict[str, Any]] = []
    for path, document in _iter_documents(paths, collection):
        relative = str(path.relative_to(paths.root)).replace("\\", "/")
        for chunk in _chunks(document["content"]):
            score = _score(chunk, lowered_query, terms)
            if score <= min_score:
                continue
            scored.append(
                {
                    "content": chunk[: max(100, max_chars)],
                    "title": document["title"],
                    "source": relative,
                    "score": round(score, 4),
                    "metadata": document.get("metadata", {}),
                }
            )
    scored.sort(key=lambda item: item["score"], reverse=True)
    return scored[: max(1, min(int(top_k), 20))]
