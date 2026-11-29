"""文档输出节点：把 Markdown/文本渲染成 PDF、DOCX 或 MD。

安全边界：md_content ≤ 500KB；图片只允许数据目录 outputs/uploads/inputs 下的普通文件（句柄读取 + magic +
像素上限，拒绝符号链接/重解析点、..、8.3 短名、UNC/设备路径）；公式用 mathtext 渲染并单条 3 秒熔断；
字体只按白名单 key 取 C:/Windows/Fonts；输出强制到 outputs/<uuid8>_<安全名>.<ext>；渲染在 Worker 子进程内完成。
"""

from __future__ import annotations
import io
import os
import re
import stat
import threading
import uuid
import zipfile
from concurrent.futures import Future, TimeoutError as FutureTimeoutError
from pathlib import Path
from typing import Any, Callable
from xml.sax.saxutils import escape as _xml_escape
from backend.audit import audit_context
from backend.node_base import BaseNode, PortSpec, register
MAX_CONTENT_BYTES = 500 * 1024
MAX_IMAGES_DEFAULT, MAX_IMAGES_LIMIT = 20, 100
MAX_IMAGE_BYTES, MAX_IMAGE_SIDE, MAX_IMAGE_PIXELS = 20 * 1024 * 1024, 8000, 40_000_000
FORMULA_TIMEOUT, WORKER_TIMEOUT = 3.0, 180.0
ALLOWED_IMAGE_ROOTS = ("outputs", "uploads", "inputs")
FORMAT_EXTENSIONS = {"PDF": "pdf", "DOCX": "docx", "MD": "md"}
CN_FONTS = {"msyh": ("msyh.ttc", "Microsoft YaHei"), "simhei": ("simhei.ttf", "SimHei"), "simsun": ("simsun.ttc", "SimSun")}
CN_BOLD_FONTS = {"msyh": "msyhbd.ttc", "simhei": "", "simsun": "simsunb.ttf"}
EN_FONTS = {"arial": ("arial.ttf", "Arial"), "times": ("times.ttf", "Times New Roman")}
WINDOWS_FONTS = Path("C:/Windows/Fonts")
ASSETS_FONTS = Path(__file__).resolve().parent / "assets" / "fonts"
FONT_SUFFIXES = (".ttf", ".ttc", ".otf")
FILE_ATTRIBUTE_REPARSE_POINT = 0x400
MAX_NAME_CHARS = 80
PAGE_WIDTH, PAGE_HEIGHT, PAGE_MARGIN = 595.28, 841.89, 64.0
CONTENT_WIDTH = PAGE_WIDTH - PAGE_MARGIN * 2
HEADING_SIZES = {1: 20.0, 2: 16.5, 3: 14.5, 4: 13.0, 5: 12.0, 6: 11.0}
_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._\-\u4e00-\u9fff]+")
_SHORT_NAME_RE = re.compile(r"~[0-9]")
_DEVICE_RE = re.compile(r"^(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?$", re.I)
_DRIVE_ABS_RE, _DRIVE_REL_RE = re.compile(r"^[A-Za-z]:/"), re.compile(r"^[A-Za-z]:[^/]")
_MATH_RE = re.compile(r"(?<!\\)\$\$(.+?)(?<!\\)\$\$|(?<!\\)\$(?!\$)(.+?)(?<!\\)\$", re.S)
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
_LIST_RE = re.compile(r"^\s*([-*+]|\d+[.)])\s+(.*)$")
_FENCE_RE = re.compile(r"^\s*(```|~~~)")
_HR_RE = re.compile(r"^\s{0,3}([-*_])(?:\s*\1){2,}\s*$")
_IMAGE_LINE_RE = re.compile(r"^\s*!\[([^\]]*)\]\(\s*([^)\s]+)(?:\s+\"[^\"]*\")?\s*\)\s*$")
_HTML_RE = re.compile(r"</?[A-Za-z][^>]*>")
_IMAGE_INLINE_RE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")
_LINK_RE = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_BOLD_RE = re.compile(r"(\*\*|__)(.+?)\1")
_ITALIC_RE = re.compile(r"(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)")
_STRIKE_RE = re.compile(r"~~(.+?)~~")
_CODE_RE = re.compile(r"`([^`]+)`")
_ESCAPE_RE = re.compile(r"\\([\\`*_{}\[\]()#+\-.!>~|])")
_UNIT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_./:%'+\-]*|\s+|.", re.S)
class DocOutputError(ValueError):"""参数/资源不满足文档输出安全边界。"""
def _data_root(context: Any) -> Path:
    paths = (getattr(context, "services", {}) or {}).get("paths")
    root = getattr(paths, "root", None)
    if root is None:
        raise DocOutputError("文档输出节点缺少数据目录（paths）")
    candidate = Path(root).expanduser()
    try:
        return candidate.resolve()
    except OSError:
        return candidate
def _decode_content(raw: Any) -> str:
    if raw is None: return ""
    if isinstance(raw, bytes):
        try: return raw.decode("utf-8")
        except UnicodeDecodeError as exc: raise DocOutputError("md_content 不是合法的 UTF-8 文本") from exc
    if isinstance(raw, str): return raw
    if isinstance(raw, (dict, list)): raise DocOutputError("md_content 必须是字符串，不能是对象或数组")
    return str(raw)

def _utf8_size(text: str) -> int:
    try: return len(text.encode("utf-8"))
    except UnicodeEncodeError as exc: raise DocOutputError("md_content 不是合法的 UTF-8 文本") from exc

def _content_text(inputs: dict[str, Any]) -> str:
    text = _decode_content(inputs.get("md_content"))
    size = _utf8_size(text)
    if size > MAX_CONTENT_BYTES:
        raise DocOutputError(f"md_content 超过 500KB 上限（当前 {size} 字节，上限 {MAX_CONTENT_BYTES} 字节）")
    return text

def _pick_format(inputs: dict[str, Any], params: dict[str, Any]) -> str:
    raw = inputs.get("output_format") or params.get("output_format") or "PDF"
    fmt = str(raw).strip().upper()
    if fmt not in FORMAT_EXTENSIONS:
        raise DocOutputError("output_format 只能是 PDF、DOCX 或 MD")
    return fmt
def _safe_stem(raw: Any, fallback: str) -> str:
    text = _SAFE_NAME_RE.sub("_", str(raw or "").strip().replace("\\", "/").split("/")[-1]).strip(" ._-")
    lowered = text.lower()
    for suffix in (".docx", ".pdf", ".md"):
        if lowered.endswith(suffix) and len(text) > len(suffix):
            text = text[: -len(suffix)].strip(" ._-"); break
    return text[:MAX_NAME_CHARS].strip(" ._-") or fallback

def _build_output_path(root: Path, requested: Any, configured: Any, fmt: str) -> Path:
    outputs = Path(root) / "outputs"
    if outputs.is_symlink(): raise DocOutputError("outputs 目录是符号链接，拒绝写入")
    outputs.mkdir(parents=True, exist_ok=True)
    try: outputs.resolve().relative_to(Path(root).resolve())
    except ValueError as exc: raise DocOutputError("outputs 目录越出数据目录，拒绝写入") from exc
    stem = _safe_stem(requested, "") or _safe_stem(configured, "document")
    for _ in range(16):
        target = outputs / f"{uuid.uuid4().hex[:8]}_{stem}.{FORMAT_EXTENSIONS[fmt]}"
        if not target.exists(): return target
    raise DocOutputError("无法生成唯一的输出文件名")

def _looks_like_reparse(path: Path) -> bool:
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT)
def _is_relative_to(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False
def _allowed_roots(root: Path) -> list[Path]:
    roots: list[Path] = []
    for name in ALLOWED_IMAGE_ROOTS:
        candidate = Path(root) / name
        if not _looks_like_reparse(candidate):
            roots.append(Path(os.path.realpath(candidate)))
    return roots
def _ensure_under(path: Path, roots: list[Path]) -> None:
    resolved = Path(os.path.realpath(path))
    if not any(_is_relative_to(resolved, root) for root in roots):
        raise DocOutputError("图片路径越界：只允许 outputs/、uploads/、inputs/ 下的文件")
def _reject_prefix_reason(text: str) -> str:
    if not text: return "图片路径为空"
    if "\x00" in text: return "图片路径包含 NUL 字符"
    normalized = text.replace("\\", "/")
    if normalized.startswith("//"): return "拒绝 UNC 或 Windows 设备路径"
    if _DRIVE_REL_RE.match(normalized): return "拒绝盘符相对路径"
    return ""

def _reject_part_reason(part: str) -> str:
    if part == "..": return "拒绝包含 .. 的越权路径"
    if ":" in part: return "拒绝备用数据流（ADS）路径"
    if _SHORT_NAME_RE.search(part): return "拒绝 Windows 8.3 短名路径"
    if _DEVICE_RE.match(part): return "拒绝 Windows 设备名路径"
    return ""

def _reject_image_reason(raw: str) -> str:
    text = str(raw or "").strip()
    reason = _reject_prefix_reason(text)
    if reason: return reason
    normalized = text.replace("\\", "/")
    body = normalized[2:] if _DRIVE_ABS_RE.match(normalized) else normalized
    if body.startswith("/"): return "拒绝磁盘根路径"
    parts = [part for part in body.split("/") if part not in ("", ".")]
    if not parts: return "图片路径为空"
    for part in parts:
        reason = _reject_part_reason(part)
        if reason: return reason
    return ""

def _reject_reparse_components(path: Path, root: Path) -> None:
    root_key = os.path.normcase(str(Path(os.path.realpath(root))))
    current = Path(os.path.abspath(str(path)))
    while True:
        if os.path.normcase(str(current)) == root_key:
            return
        if _looks_like_reparse(current):
            raise DocOutputError(f"图片路径经过符号链接/重解析点：{current.name}")
        parent = current.parent
        if parent == current:
            return
        current = parent
def resolve_image_path(root: Path, raw: Any, roots: list[Path]) -> Path:
    text = str(raw or "").strip()
    reason = _reject_image_reason(text)
    if reason:
        raise DocOutputError(f"图片路径不安全：{reason}")
    normalized = text.replace("\\", "/")
    candidate = Path(normalized) if _DRIVE_ABS_RE.match(normalized) else Path(root) / normalized
    resolved = Path(os.path.realpath(candidate))
    _ensure_under(resolved, roots)
    _reject_reparse_components(candidate, root)
    return resolved
def _open_image(path: Path) -> int:
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        return os.open(path, flags)
    except OSError as exc:
        raise DocOutputError(f"无法打开图片 {path.name}：{exc}") from exc
def _image_stat(fd: int, path: Path) -> os.stat_result:
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode): raise DocOutputError(f"图片 {path.name} 不是普通文件")
    if info.st_size <= 0: raise DocOutputError(f"图片 {path.name} 是空文件")
    if info.st_size > MAX_IMAGE_BYTES:
        raise DocOutputError(f"图片 {path.name} 超过 {MAX_IMAGE_BYTES // (1024 * 1024)}MB 上限")
    return info

def _read_fd_bytes(fd: int, path: Path) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = os.read(fd, 64 * 1024)
        if not chunk: break
        chunks.append(chunk); total += len(chunk)
        if total > MAX_IMAGE_BYTES: raise DocOutputError(f"图片 {path.name} 读取超过大小上限")
    return b"".join(chunks)

def _ensure_image_unchanged(path: Path, info: os.stat_result, data: bytes) -> None:
    try: current = os.lstat(path)
    except OSError as exc: raise DocOutputError(f"图片 {path.name} 在读取过程中消失") from exc
    identity = (current.st_dev, current.st_ino, current.st_size)
    if _looks_like_reparse(path) or identity != (info.st_dev, info.st_ino, info.st_size):
        raise DocOutputError(f"图片 {path.name} 在读取过程中被替换，已中止")
    if len(data) != info.st_size: raise DocOutputError(f"图片 {path.name} 读取不完整")

def _read_image_bytes(path: Path) -> bytes:
    if _looks_like_reparse(path): raise DocOutputError(f"图片 {path.name} 是符号链接/重解析点，已拒绝")
    fd = _open_image(path)
    try:
        info = _image_stat(fd, path)
        data = _read_fd_bytes(fd, path)
        _ensure_image_unchanged(path, info, data)
        return data
    finally: os.close(fd)

def _detect_image_format(data: bytes) -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "PNG"
    if data.startswith(b"\xff\xd8\xff"):
        return "JPEG"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "GIF"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "WEBP"
    raise DocOutputError("图片 magic number 不是 PNG/JPEG/GIF/WEBP")
def _flatten_picture(image):
    from PIL import Image
    if image.mode in {"RGBA", "LA", "P"}:
        rgba = image.convert("RGBA"); background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.getchannel("A")); return background
    return image.convert("RGB")
def _reject_picture_size(width: int, height: int) -> None:
    if width <= 0 or height <= 0: raise DocOutputError("图片尺寸无效")
    if width > MAX_IMAGE_SIDE or height > MAX_IMAGE_SIDE:
        raise DocOutputError(f"图片单边超过 {MAX_IMAGE_SIDE} 像素（{width}x{height}）")
    if width * height > MAX_IMAGE_PIXELS:
        raise DocOutputError(f"图片总像素超过 4000 万（{width}x{height}）")

def _load_picture(data: bytes):
    from PIL import Image
    detected = _detect_image_format(data)
    try:
        with Image.open(io.BytesIO(data)) as probe:
            if probe.format != detected: raise DocOutputError("图片内容与 magic number 不一致")
            _reject_picture_size(*probe.size)
            probe.verify()
        with Image.open(io.BytesIO(data)) as image:
            image.load()
            return _flatten_picture(image)
    except DocOutputError: raise
    except (OSError, ValueError, SyntaxError) as exc:
        raise DocOutputError(f"图片解码失败：{type(exc).__name__}: {exc}") from exc

def _max_images(params: dict[str, Any], warn: Callable[[str], None]) -> int:
    raw = params.get("max_images", MAX_IMAGES_DEFAULT)
    try: return max(0, min(int(raw), MAX_IMAGES_LIMIT))
    except (TypeError, ValueError):
        warn(f"max_images 不是整数（{raw!r}），使用默认值 {MAX_IMAGES_DEFAULT}"); return MAX_IMAGES_DEFAULT
def _image_targets(blocks: list["Block"]) -> list[str]:
    targets: list[str] = []
    for block in blocks:
        if block.kind == "image" and block.target and block.target not in targets:
            targets.append(block.target)
    return targets

def _load_images(root: Path, targets: list[str], params: dict[str, Any],
                 warn: Callable[[str], None]) -> dict[str, Any]:
    strict, roots, images = bool(params.get("safe_mode", True)), _allowed_roots(root), {}
    for raw in targets:
        try: images[raw] = _load_picture(_read_image_bytes(resolve_image_path(root, raw, roots)))
        except DocOutputError as exc:
            if strict: raise
            warn(f"安全模式已关闭，跳过图片 {raw}：{exc}")
    return images

def _prepare_images(blocks: list["Block"], root: Path, params: dict[str, Any],
                    warn: Callable[[str], None]) -> dict[str, Any]:
    targets = _image_targets(blocks)
    if not targets: return {}
    limit = _max_images(params, warn)
    if limit <= 0:
        warn("max_images=0，本次不渲染任何图片"); return {}
    images = _load_images(root, targets[:limit], params, warn)
    if len(targets) > limit: warn(f"图片数量 {len(targets)} 超过上限 {limit}，已忽略 {len(targets) - limit} 张")
    return images

def _prepare_matplotlib() -> None:
    try:
        import matplotlib
        from matplotlib import font_manager  # noqa: F401 - 预加载字体缓存，避免算进 3 秒超时
        from matplotlib import figure  # noqa: F401 - 预加载 Figure，避免首次渲染超时
        from matplotlib.backends import backend_agg  # noqa: F401 - 预加载 Agg 后端，避免首次渲染超时
        matplotlib.use("Agg")
    except Exception: return  # noqa: BLE001
def _snippet(text: str, limit: int = 80) -> str:
    compact = " ".join(str(text).split()); return compact if len(compact) <= limit else compact[: limit - 1] + "…"
def _guarded_call(call: Callable[[], Any], timeout: float) -> tuple[bool, str]:
    future: Future[Any] = Future()
    def _run() -> None:
        try: future.set_result(call())
        except BaseException as exc: future.set_exception(exc)  # noqa: BLE001
    def _drain(done: Future[Any]) -> None:
        try: done.exception()
        except BaseException: pass  # noqa: BLE001
    future.add_done_callback(_drain)
    threading.Thread(target=_run, daemon=True, name="doc-output-formula").start()
    try:
        future.result(timeout=timeout); return True, ""
    except FutureTimeoutError: return False, "timeout"
    except Exception as exc: return False, f"{type(exc).__name__}: {exc}"  # noqa: BLE001

class FormulaRenderer:
    def __init__(self, timeout: float | None = None, plain: bool = False) -> None:
        self.timeout = FORMULA_TIMEOUT if timeout is None else max(0.01, float(timeout))
        self.plain = bool(plain)
        self.warnings: list[str] = []
        self._cache: dict[str, bool] = {}
    @staticmethod
    def normalize(latex: str) -> str:
        return " ".join(str(latex or "").split())
    @staticmethod
    def _probe(latex: str) -> bool:
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        from matplotlib.figure import Figure
        figure = Figure(figsize=(3.0, 1.2), dpi=72)
        canvas = FigureCanvasAgg(figure)
        figure.text(0.02, 0.5, "$" + latex + "$", fontsize=11)
        canvas.draw()
        return True
    def usable(self, latex: str) -> bool:
        compact = self.normalize(latex)
        if not compact or self.plain:
            return False
        if compact not in self._cache:
            _prepare_matplotlib()
            ok, detail = _guarded_call(lambda: self._probe(compact), self.timeout)
            self._cache[compact] = ok
            if not ok:
                reason = (f"超过 {self.timeout:g} 秒" if detail == "timeout"
                          else f"无法渲染（{detail}）")
                self.warnings.append(f"公式{reason}，已保留 LaTeX 原文：{_snippet(compact)}")
        return self._cache[compact]
class Block:
    """普通类：Worker 以 exec 方式加载模块，dataclass 依赖 sys.modules。"""
    __slots__ = ("kind", "text", "level", "items", "ordered", "lines", "target")
    def __init__(self, kind: str, text: str = "", level: int = 0,
                 items: list[str] | None = None, ordered: bool = False,
                 lines: list[str] | None = None, target: str = "") -> None:
        self.kind, self.text, self.level = kind, text, level
        self.items, self.ordered = list(items or []), ordered
        self.lines, self.target = list(lines or []), target
def _is_cjk(char: str) -> bool:
    return bool(char) and ("\u4e00" <= char <= "\u9fff" or "\u3000" <= char <= "\u303f"
                           or "\uff00" <= char <= "\uffef")
def _join_pair(joined: str, text: str) -> str:
    if not joined: return text
    if joined.endswith("  "): return joined.rstrip() + "\n" + text.lstrip()
    if _is_cjk(joined[-1]) and _is_cjk(text[:1]): return joined + text
    return joined + " " + text.lstrip()

def _join_soft_lines(lines: list[str]) -> str:
    joined = ""
    for line in lines:
        joined = _join_pair(joined, line.rstrip())
    return joined

def _clean_inline(text: str) -> str:
    for pattern, repl in ((_HTML_RE, ""), (_IMAGE_INLINE_RE, r"\1"), (_LINK_RE, r"\1"),
                          (_BOLD_RE, r"\2"), (_ITALIC_RE, r"\1"), (_STRIKE_RE, r"\1"),
                          (_CODE_RE, r"\1"), (_ESCAPE_RE, r"\1")):
        text = pattern.sub(repl, text)
    return text
def _split_markdown_lines(markdown: str) -> list[str]:
    return str(markdown or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")

def _consume_fence(lines: list[str], start: int, fence: Any) -> tuple[Block, int]:
    code: list[str] = []
    index = start + 1
    while index < len(lines) and not lines[index].strip().startswith(fence.group(1)):
        code.append(lines[index]); index += 1
    return Block("code", lines=code), index + 1

class _BlockScanner:
    """把 Markdown 逐行状态机拆成每个 _scan_* 只识别一种块的类。

    每个 _scan_* 命中时自行推进 self.index 并返回 True；返回 False 表示交给下一个识别器。
    """
    def __init__(self, markdown: str) -> None:
        self.lines = _split_markdown_lines(markdown)
        self.blocks: list[Block] = []
        self.paragraph: list[str] = []
        self.index = 0

    def _flush(self) -> None:
        if self.paragraph:
            self.blocks.append(Block("paragraph", text=_join_soft_lines(self.paragraph)))
            self.paragraph.clear()

    def _scan_fence(self, line: str, stripped: str) -> bool:
        match = _FENCE_RE.match(line)
        if not match: return False
        self._flush()
        block, self.index = _consume_fence(self.lines, self.index, match)
        self.blocks.append(block)
        return True

    def _scan_heading(self, line: str, stripped: str) -> bool:
        match = _HEADING_RE.match(line)
        if not match: return False
        self._flush()
        self.blocks.append(Block("heading", text=match.group(2).strip(), level=len(match.group(1))))
        self.index += 1
        return True

    def _scan_image(self, line: str, stripped: str) -> bool:
        match = _IMAGE_LINE_RE.match(line)
        if not match: return False
        self._flush()
        self.blocks.append(Block("image", target=match.group(2), text=match.group(1)))
        self.index += 1
        return True

    def _scan_formula(self, line: str, stripped: str) -> bool:
        if not stripped.startswith("$$"): return False
        self._flush()
        self.blocks.append(Block("formula", text=self._consume_formula(stripped)))
        return True

    def _consume_formula(self, stripped: str) -> str:
        if stripped.endswith("$$") and len(stripped) > 4:
            self.index += 1
            return stripped[2:-2].strip()
        body: list[str] = []
        self.index += 1
        while self.index < len(self.lines) and not self.lines[self.index].strip().endswith("$$"):
            body.append(self.lines[self.index]); self.index += 1
        if self.index < len(self.lines):
            rest = self.lines[self.index].strip()[:-2].strip()
            if rest: body.append(rest)
            self.index += 1
        return "\n".join(body).strip()

    def _scan_hr(self, line: str, stripped: str) -> bool:
        if not _HR_RE.match(line): return False
        self._flush()
        self.blocks.append(Block("spacer"))
        self.index += 1
        return True

    def _scan_quote(self, line: str, stripped: str) -> bool:
        if not stripped.startswith(">"): return False
        self._flush()
        quote: list[str] = []
        while self.index < len(self.lines) and self.lines[self.index].strip().startswith(">"):
            quote.append(self.lines[self.index].strip()[1:].lstrip()); self.index += 1
        self.blocks.append(Block("quote", text=_join_soft_lines(quote)))
        return True

    def _scan_list(self, line: str, stripped: str) -> bool:
        match = _LIST_RE.match(line)
        if not match: return False
        self._flush()
        ordered = match.group(1)[0].isdigit()
        items = [match.group(2)]
        self.index += 1
        while self.index < len(self.lines):
            following = _LIST_RE.match(self.lines[self.index])
            if not following or following.group(1)[0].isdigit() != ordered: break
            items.append(following.group(2)); self.index += 1
        self.blocks.append(Block("list", items=items, ordered=ordered))
        return True

    def _consume(self, line: str) -> bool:
        stripped = line.strip()
        if not stripped:
            self._flush(); self.index += 1; return True
        for handler in (self._scan_fence, self._scan_heading, self._scan_image,
                        self._scan_formula, self._scan_hr, self._scan_quote, self._scan_list):
            if handler(line, stripped): return True
        return False

    def scan(self) -> list[Block]:
        while self.index < len(self.lines):
            line = self.lines[self.index]
            if not self._consume(line):
                self.paragraph.append(line); self.index += 1
        self._flush()
        return self.blocks

def parse_blocks(markdown: str) -> list[Block]:
    return _BlockScanner(markdown).scan()

def normalize_markdown(text: str) -> str:
    normalized = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    body = "\n".join(line.rstrip() for line in normalized.split("\n")).strip("\n")
    return body + "\n" if body else ""
def _split_units(text: str) -> list[str]:
    return [match.group(0) for match in _UNIT_RE.finditer(text.replace("$", "\uff04"))]
def _inline_pieces(text: str, formula: FormulaRenderer) -> list[str]:
    pieces: list[str] = []
    plain_start = 0
    for match in _MATH_RE.finditer(text):
        latex = match.group(1) if match.group(1) is not None else match.group(2)
        compact = FormulaRenderer.normalize(latex)
        if not compact or any(_is_cjk(char) for char in compact):
            continue
        if match.start() > plain_start:
            pieces.extend(_split_units(_clean_inline(text[plain_start: match.start()])))
        pieces.append("$" + compact + "$" if formula.usable(compact) else compact.replace("$", ""))
        plain_start = match.end()
    pieces.extend(_split_units(_clean_inline(text[plain_start:])))
    return pieces
def _measure(measure: Callable[[str], float], text: str) -> float:
    try:
        return float(measure(text))
    except Exception:  # noqa: BLE001
        return len(text) * 6.0
def _longest_prefix(text: str, max_width: float, measure: Callable[[str], float]) -> int:
    low, high, best = 1, len(text), 1
    while low <= high:
        middle = (low + high) // 2
        if _measure(measure, text[:middle]) <= max_width:
            best, low = middle, middle + 1
        else:
            high = middle - 1
    return best
def _break_long_piece(piece: str, max_width: float,
                     measure: Callable[[str], float]) -> tuple[list[str], str]:
    broken: list[str] = []
    while piece and _measure(measure, piece) > max_width:
        cut = _longest_prefix(piece, max_width, measure)
        broken.append(piece[:cut]); piece = piece[cut:]
    return broken, piece

def _emit_current(lines: list[str], current: str, keep_leading: bool) -> str:
    if not current: return current
    lines.append(current if keep_leading else current.rstrip())
    return ""

def _place_piece(current: str, piece: str, max_width: float, measure: Callable[[str], float],
                 keep_leading: bool, lines: list[str]) -> str:
    if piece == "\n" and not keep_leading:
        lines.append(current.rstrip()); return ""
    if current and _measure(measure, current + piece) <= max_width:
        return current + piece
    current = _emit_current(lines, current, keep_leading)
    if piece.isspace() and not keep_leading: return current
    broken, current = _break_long_piece(piece, max_width, measure)
    lines.extend(broken)
    return current

def _wrap_pieces(pieces: list[str], max_width: float, measure: Callable[[str], float],
                 keep_leading: bool = False) -> list[str]:
    lines: list[str] = []
    current = ""
    for piece in pieces:
        if piece: current = _place_piece(current, piece, max_width, measure, keep_leading, lines)
    if current or not lines: lines.append(current if keep_leading else current.rstrip())
    return lines

class FontNames:
    __slots__ = ("cn_key", "cn_name", "en_key", "en_name")
    def __init__(self, cn_key: str, cn_name: str, en_key: str, en_name: str) -> None:
        self.cn_key, self.cn_name, self.en_key, self.en_name = cn_key, cn_name, en_key, en_name
class PdfFonts:
    __slots__ = ("body", "bold", "code")
    def __init__(self, body: Any, bold: Any, code: Any) -> None:
        self.body, self.bold, self.code = body, bold, code
def _resolve_font_names(params: dict[str, Any], warn: Callable[[str], None]) -> FontNames:
    cn_key = str(params.get("cn_font") or "msyh").strip().lower()
    if cn_key not in CN_FONTS:
        warn(f"未知中文字体 {cn_key!r}，已降级为微软雅黑")
        cn_key = "msyh"
    en_key = str(params.get("en_font") or "arial").strip().lower()
    if en_key not in EN_FONTS:
        warn(f"未知英文字体 {en_key!r}，已降级为 Arial")
        en_key = "arial"
    return FontNames(cn_key, CN_FONTS[cn_key][1], en_key, EN_FONTS[en_key][1])
def _font_file(key: str) -> Path | None:
    table = CN_FONTS if key in CN_FONTS else EN_FONTS if key in EN_FONTS else None
    if table is None: return None
    for suffix in FONT_SUFFIXES:
        candidate = ASSETS_FONTS / f"{key}{suffix}"
        if candidate.is_file(): return candidate
    candidate = WINDOWS_FONTS / table[key][0]
    return candidate if candidate.is_file() else None
def _first_existing_cn_font() -> Path | None:
    for key in CN_FONTS:
        candidate = _font_file(key)
        if candidate is not None: return candidate
    return None

def _cn_font_path(names: FontNames, warn: Callable[[str], None]) -> Path | None:
    path = _font_file(names.cn_key)
    if path is None:
        warn(f"系统缺少中文字体 {names.cn_key}，已降级为 matplotlib 默认字体")
        return _first_existing_cn_font()
    return path

def _bold_font(cn_path: Path | None, cn_key: str, body: Any) -> Any:
    from matplotlib.font_manager import FontProperties
    bold_name = CN_BOLD_FONTS.get(cn_key, "")
    if not (cn_path is not None and bold_name):
        return body
    candidate = cn_path.with_name(bold_name)
    return FontProperties(fname=str(candidate)) if candidate.is_file() else body

def _load_pdf_fonts(names: FontNames, warn: Callable[[str], None]) -> PdfFonts:
    from matplotlib.font_manager import FontProperties
    cn_path = _cn_font_path(names, warn)
    en_path = _font_file(names.en_key)
    if en_path is None:
        warn(f"系统缺少英文字体 {names.en_key}，已降级为 matplotlib 默认字体")
    body = FontProperties(fname=str(cn_path)) if cn_path else FontProperties()
    code = FontProperties(fname=str(en_path)) if en_path else FontProperties(family="monospace")
    return PdfFonts(body, _bold_font(cn_path, names.cn_key, body), code)

class PdfRenderer:
    def __init__(self, target: Path, fonts: PdfFonts, formula: FormulaRenderer) -> None:
        self.target, self.fonts, self.formula = Path(target), fonts, formula
        self._fig = self._ax = self._pdf = self._mfig = None
        self._y = 0.0
    def _init_measure(self) -> None:
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        from matplotlib.figure import Figure
        self._mfig = Figure(figsize=(2.0, 2.0), dpi=72)
        self._measure_renderer = FigureCanvasAgg(self._mfig).get_renderer()
    def _width(self, text: str, prop: Any, size: float) -> float:
        if not text: return 0.0
        if self._mfig is None: return len(text) * size * 0.6
        artist = self._mfig.text(0.0, 0.0, text, fontproperties=prop, fontsize=size)
        try: return float(artist.get_window_extent(self._measure_renderer).width)
        except Exception: return len(text) * size * 0.6
        finally: artist.remove()
    def _new_page(self) -> None:
        from matplotlib.figure import Figure
        self._finish_page()
        figure = Figure(figsize=(PAGE_WIDTH / 72.0, PAGE_HEIGHT / 72.0))
        axes = figure.add_axes([0.0, 0.0, 1.0, 1.0])
        axes.set_xlim(0.0, PAGE_WIDTH); axes.set_ylim(0.0, PAGE_HEIGHT); axes.axis("off")
        self._fig, self._ax, self._y = figure, axes, PAGE_HEIGHT - PAGE_MARGIN
    def _finish_page(self) -> None:
        if self._fig is not None and self._pdf is not None: self._pdf.savefig(self._fig)
        self._fig = self._ax = None
    def _ensure(self, height: float) -> None:
        if self._fig is None or self._y - height < PAGE_MARGIN: self._new_page()
    def _text(self, x: float, text: str, prop: Any, size: float, color: str = "#222222") -> None:
        if text:
            self._ax.text(x, self._y - size * 1.1, text, fontproperties=prop, fontsize=size,
                          color=color, va="baseline", ha="left")
    def _advance(self, size: float) -> None: self._y -= size * 1.65
    def render(self, blocks: list[Block], images: dict[str, Any]) -> list[str]:
        from matplotlib.backends.backend_pdf import PdfPages
        self._init_measure()
        with PdfPages(str(self.target)) as pdf:
            self._pdf = pdf; self._new_page()
            for block in blocks: self._draw(block, images)
            self._finish_page()
        return list(self.formula.warnings)
    def _draw(self, block: Block, images: dict[str, Any]) -> None:
        if block.kind == "spacer": self._y -= 8.0; return
        if block.kind == "image": return self._image(block, images)
        handler = {"heading": self._heading, "paragraph": self._paragraph, "list": self._list,
                   "code": self._code, "quote": self._quote, "formula": self._formula}.get(block.kind)
        if handler is not None: handler(block)
    def _flow(self, text: str, size: float = 10.5, indent: float = 0.0, color: str = "#222222", prop: Any = None, prefix: str = "", before: float = 0.0, after: float = 0.3) -> None:
        prop = prop or self.fonts.body
        prefix_width = self._width(prefix, prop, size) if prefix else 0.0
        measure = lambda value: self._width(value, prop, size)  # noqa: E731
        lines = _wrap_pieces(_inline_pieces(text, self.formula), CONTENT_WIDTH - indent - prefix_width, measure)
        self._ensure(size * 1.7 + before); self._y -= before
        for index, line in enumerate(lines):
            self._ensure(size * 1.7)
            if index == 0 and prefix: self._text(PAGE_MARGIN + indent, prefix, prop, size, color)
            self._text(PAGE_MARGIN + indent + prefix_width, line, prop, size, color)
            self._advance(size)
        self._y -= size * after
    def _heading(self, block: Block) -> None:
        size = HEADING_SIZES.get(block.level, HEADING_SIZES[6])
        self._flow(block.text, size=size, color="#10233a", prop=self.fonts.bold,
                   before=size * 0.35, after=0.3)
    def _paragraph(self, block: Block) -> None: self._flow(block.text)
    def _quote(self, block: Block) -> None: self._flow(block.text, indent=18.0, color="#555555")
    def _list(self, block: Block) -> None:
        for number, item in enumerate(block.items, 1):
            self._flow(item, indent=22.0, after=0.15, prefix=f"{number}. " if block.ordered else "• ")
    def _code(self, block: Block) -> None:
        from matplotlib.patches import Rectangle
        size = 8.5
        for raw_line in block.lines or [""]:
            prop = self.fonts.body if any(_is_cjk(ch) for ch in raw_line) else self.fonts.code
            measure = lambda value: self._width(value, prop, size)  # noqa: E731
            for line in _wrap_pieces(list(raw_line), CONTENT_WIDTH - 8.0, measure, True):
                self._ensure(size * 1.75); bar = size * 1.6
                self._ax.add_patch(Rectangle((PAGE_MARGIN - 6.0, self._y - bar), CONTENT_WIDTH + 12.0, bar,
                                             facecolor="#f4f5f7", edgecolor="none", zorder=0))
                self._text(PAGE_MARGIN, line, prop, size, "#1f2328"); self._y -= bar
        self._y -= size * 0.6
    def _formula(self, block: Block) -> None:
        compact = FormulaRenderer.normalize(block.text)
        if not compact: return
        size = 12.0
        token = ("$" + compact + "$") if self.formula.usable(compact) else compact.replace("$", "")
        width = self._width(token, self.fonts.body, size)
        if width > CONTENT_WIDTH:
            size = max(7.0, size * CONTENT_WIDTH / width)
            width = self._width(token, self.fonts.body, size)
        self._ensure(size * 2.4)
        self._text(PAGE_MARGIN + max(0.0, (CONTENT_WIDTH - width) / 2.0), token, self.fonts.body, size, "#1a1a1a")
        self._y -= size * 2.0
    def _image(self, block: Block, images: dict[str, Any]) -> None:
        picture = images.get(block.target)
        if picture is None:
            return self._flow(f"[图片未嵌入：{_clean_inline(block.text) or block.target}]", color="#777777")
        max_height = PAGE_HEIGHT - PAGE_MARGIN * 2 - 16.0
        width_pt, height_pt = picture.width * 0.75, picture.height * 0.75
        scale = min(1.0, CONTENT_WIDTH / width_pt, max_height / height_pt)
        width_pt, height_pt = width_pt * scale, height_pt * scale
        self._ensure(height_pt + 12.0)
        x = PAGE_MARGIN + max(0.0, (CONTENT_WIDTH - width_pt) / 2.0)
        self._ax.imshow(picture, extent=(x, x + width_pt, self._y - height_pt, self._y), aspect="auto", zorder=1)
        self._y -= height_pt + 6.0
        caption = _clean_inline(block.text).strip()
        if caption:
            size = 9.0; self._ensure(size * 1.6)
            self._text(PAGE_MARGIN + max(0.0, (CONTENT_WIDTH - self._width(caption, self.fonts.body, size)) / 2.0),
                       caption, self.fonts.body, size, "#777777")
            self._y -= size * 1.6
        self._y -= 6.0

def render_pdf(target: Path, blocks: list[Block], images: dict[str, Any], names: FontNames, warn: Callable[[str], None], plain: bool = False) -> list[str]:
    formula = FormulaRenderer(plain=plain)
    if not plain: _prepare_matplotlib()
    return PdfRenderer(target, _load_pdf_fonts(names, warn), formula).render(blocks, images)
_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_WP_NS = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
_A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
_PIC_NS = "http://schemas.openxmlformats.org/drawingml/2006/picture"
EMU_PER_INCH, DOCX_MAX_IMAGE_INCHES = 914400, 6.0
def _xml_text(text: Any) -> str:
    cleaned = "".join(ch for ch in str(text or "") if ch in ("\t", "\n") or ord(ch) >= 0x20)
    return _xml_escape(cleaned, {'"': "&quot;"})
def _run(text: str) -> str:
    return f'<w:r><w:t xml:space="preserve">{_xml_text(text)}</w:t></w:r>'
def _paragraph(content: str, style: str | None = None, ppr: str = "") -> str:
    style_xml = f'<w:pStyle w:val="{style}"/>' if style else ""
    if not style_xml and not ppr:
        return f"<w:p>{content}</w:p>"
    return f"<w:p><w:pPr>{style_xml}{ppr}</w:pPr>{content}</w:p>"
def _docx_styles(names: FontNames) -> str:
    cn, en = _xml_text(names.cn_name), _xml_text(names.en_name)
    specs = [("Heading1", "heading 1", 36, 360, 160, 0), ("Heading2", "heading 2", 32, 300, 140, 1),
             ("Heading3", "heading 3", 28, 240, 120, 2), ("Heading4", "heading 4", 26, 220, 100, 3),
             ("Heading5", "heading 5", 24, 200, 80, 4), ("Heading6", "heading 6", 22, 180, 80, 5)]
    headings = "".join(
        f'<w:style w:type="paragraph" w:styleId="{s}"><w:name w:val="{n}"/><w:basedOn w:val="Normal"/>'
        f'<w:next w:val="Normal"/><w:qFormat/><w:pPr><w:keepNext/><w:spacing w:before="{b}" '
        f'w:after="{a}"/><w:outlineLvl w:val="{o}"/></w:pPr><w:rPr><w:b/><w:sz w:val="{z}"/>'
        f'<w:szCs w:val="{z}"/></w:rPr></w:style>'
        for s, n, z, b, a, o in specs)
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<w:styles xmlns:w="{_W_NS}"><w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="{en}" '
            f'w:hAnsi="{en}" w:eastAsia="{cn}" w:cs="{en}"/><w:sz w:val="21"/><w:szCs w:val="21"/>'
            '<w:lang w:val="en-US" w:eastAsia="zh-CN"/></w:rPr></w:rPrDefault><w:pPrDefault><w:pPr>'
            '<w:spacing w:after="120" w:line="300" w:lineRule="auto"/></w:pPr></w:pPrDefault></w:docDefaults>'
            '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/>'
            '<w:qFormat/></w:style>' + headings +
            '<w:style w:type="paragraph" w:styleId="CodeBlock"><w:name w:val="Code Block"/>'
            '<w:basedOn w:val="Normal"/><w:pPr><w:shd w:val="clear" w:color="auto" w:fill="F4F5F7"/>'
            '<w:spacing w:before="0" w:after="0"/><w:ind w:left="120"/></w:pPr><w:rPr>'
            '<w:rFonts w:ascii="Consolas" w:hAnsi="Consolas" w:cs="Consolas"/><w:sz w:val="19"/>'
            '<w:szCs w:val="19"/></w:rPr></w:style>'
            '<w:style w:type="paragraph" w:styleId="ListParagraph"><w:name w:val="List Paragraph"/>'
            '<w:basedOn w:val="Normal"/><w:pPr><w:ind w:left="420" w:hanging="220"/>'
            '<w:spacing w:after="60"/></w:pPr></w:style>'
            '<w:style w:type="paragraph" w:styleId="Quote"><w:name w:val="Quote"/>'
            '<w:basedOn w:val="Normal"/><w:pPr><w:ind w:left="420"/><w:spacing w:before="80" '
            'w:after="80"/></w:pPr><w:rPr><w:i/><w:color w:val="555555"/></w:rPr></w:style>'
            '<w:style w:type="paragraph" w:styleId="FormulaFallback"><w:name w:val="Formula Fallback"/>'
            '<w:basedOn w:val="Normal"/><w:pPr><w:jc w:val="center"/></w:pPr><w:rPr><w:i/>'
            f'<w:rFonts w:ascii="Cambria Math" w:hAnsi="Cambria Math" w:eastAsia="{cn}"/>'
            '<w:color w:val="444444"/></w:rPr></w:style></w:styles>')
def _docx_image_size(picture: Any) -> tuple[int, int]:
    width, height = int(picture.width / 96.0 * EMU_PER_INCH), int(picture.height / 96.0 * EMU_PER_INCH)
    max_width = int(DOCX_MAX_IMAGE_INCHES * EMU_PER_INCH)
    if width > max_width:
        height, width = max(1, int(height * max_width / width)), max_width
    return max(1, width), max(1, height)
class DocxBuilder:
    def __init__(self, names: FontNames) -> None:
        self.names = names
        self.paragraphs: list[str] = []
        self.media: list[tuple[str, bytes]] = []
        self.relationships: list[tuple[str, str, str]] = [("rId1", "http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles", "styles.xml")]
    def add_blocks(self, blocks: list[Block], images: dict[str, Any]) -> None:
        handlers = {"heading": self._heading, "paragraph": self._para, "list": self._list,
                    "code": self._code, "quote": self._quote, "formula": self._formula, "image": self._image}
        for block in blocks:
            if block.kind == "spacer": self.paragraphs.append("<w:p/>")
            elif handler := handlers.get(block.kind): handler(block, images)
    def _add(self, text: str, style: str | None = None, ppr: str = "") -> None:
        if text.strip(): self.paragraphs.append(_paragraph(_run(text), style, ppr))
    def _heading(self, block: Block, images: dict[str, Any]) -> None:
        self._add(_clean_inline(block.text), f"Heading{min(max(block.level, 1), 6)}")
    def _para(self, block: Block, images: dict[str, Any]) -> None: self._add(_clean_inline(block.text))
    def _list(self, block: Block, images: dict[str, Any]) -> None:
        for number, item in enumerate(block.items, 1):
            self._add((f"{number}. " if block.ordered else "• ") + _clean_inline(item), "ListParagraph")
    def _code(self, block: Block, images: dict[str, Any]) -> None:
        for line in block.lines or [""]: self.paragraphs.append(_paragraph(_run(line), "CodeBlock"))
    def _quote(self, block: Block, images: dict[str, Any]) -> None: self._add(_clean_inline(block.text), "Quote")
    def _formula(self, block: Block, images: dict[str, Any]) -> None:
        compact = FormulaRenderer.normalize(block.text)
        if compact: self.paragraphs.append(_paragraph(_run(compact), "FormulaFallback"))
    def _image(self, block: Block, images: dict[str, Any]) -> None:
        picture, caption = images.get(block.target), _clean_inline(block.text).strip()
        if picture is None:
            return self._add(f"[图片未嵌入：{caption or block.target}]")
        buffer, media_name = io.BytesIO(), f"image{len(self.media) + 1}.png"
        picture.save(buffer, format="PNG")
        self.media.append((media_name, buffer.getvalue()))
        rid = f"rId{len(self.relationships) + 1}"
        self.relationships.append((rid, "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image", f"media/{media_name}"))
        width, height = _docx_image_size(picture); drawing_id = len(self.media)
        drawing = (
            '<w:r><w:drawing><wp:inline distT="0" distB="0" distL="0" distR="0">'
            f'<wp:extent cx="{width}" cy="{height}"/><wp:docPr id="{drawing_id}" name="Picture {drawing_id}"/>'
            f'<a:graphic><a:graphicData uri="{_PIC_NS}"><pic:pic><pic:nvPicPr><pic:cNvPr id="{drawing_id}" '
            f'name="{media_name}"/><pic:cNvPicPr/></pic:nvPicPr><pic:blipFill><a:blip r:embed="{rid}"/>'
            '<a:stretch><a:fillRect/></a:stretch></pic:blipFill><pic:spPr><a:xfrm><a:off x="0" y="0"/>'
            f'<a:ext cx="{width}" cy="{height}"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom>'
            '</pic:spPr></pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r>')
        self.paragraphs.append(_paragraph(drawing, ppr='<w:jc w:val="center"/>'))
        if caption: self._add(caption, ppr='<w:jc w:val="center"/>')
    def _document_xml(self) -> str:
        body = "".join(self.paragraphs) or "<w:p/>"
        section = ('<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1134" w:right="1134" '
                   'w:bottom="1134" w:left="1134" w:header="708" w:footer="708" w:gutter="0"/></w:sectPr>')
        return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                f'<w:document xmlns:w="{_W_NS}" xmlns:r="{_R_NS}" xmlns:wp="{_WP_NS}" xmlns:a="{_A_NS}" '
                f'xmlns:pic="{_PIC_NS}"><w:body>{body}{section}</w:body></w:document>')
    def _relationships_xml(self) -> str:
        entries = "".join(f'<Relationship Id="{r}" Type="{k}" Target="{t}"/>'
                          for r, k, t in self.relationships)
        return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships '
                'xmlns="http://schemas.openxmlformats.org/package/2006/relationships">' + entries + "</Relationships>")
    @staticmethod
    def _content_types_xml() -> str:
        return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types '
                'xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                '<Default Extension="xml" ContentType="application/xml"/><Default Extension="png" ContentType="image/png"/>'
                '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
                '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/></Types>')

def write_docx(target: Path, blocks: list[Block], images: dict[str, Any], names: FontNames) -> None:
    builder = DocxBuilder(names)
    builder.add_blocks(blocks, images)
    package_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
                    'Target="word/document.xml"/></Relationships>')
    with zipfile.ZipFile(str(target), "w", zipfile.ZIP_DEFLATED) as package:
        package.writestr("[Content_Types].xml", builder._content_types_xml())
        package.writestr("_rels/.rels", package_rels)
        package.writestr("word/document.xml", builder._document_xml())
        package.writestr("word/_rels/document.xml.rels", builder._relationships_xml())
        package.writestr("word/styles.xml", _docx_styles(names))
        for media_name, data in builder.media:
            package.writestr(f"word/media/{media_name}", data)
def write_markdown(target: Path, text: str) -> None:
    target.write_bytes(normalize_markdown(text).encode("utf-8"))
@register
class DocOutputNode(BaseNode):
    type_name = "doc_output"
    display_name = "文档输出"
    description = ("把 Markdown/文本渲染成 PDF、DOCX 或 MD：图片经句柄级安全校验，"
                   "公式用 mathtext 渲染并带 3 秒熔断，输出强制落在 outputs 目录。")
    category = "文档"
    icon = "▤"
    input_ports = [PortSpec("trigger", "any", "触发"), PortSpec("md_content", "string", "Markdown 内容"),
                   PortSpec("output_format", "enum", "输出格式"), PortSpec("output_path", "string", "输出文件名")]
    output_ports = [PortSpec("file_path", "string", "文件路径"), PortSpec("status", "boolean", "状态")]
    params_schema = {"type": "object", "properties": {
        "cn_font": {"type": "string", "title": "中文字体", "enum": ["msyh", "simhei", "simsun"], "default": "msyh",
                    "description": "msyh=微软雅黑，simhei=黑体，simsun=宋体；只按白名单 key 取字体。"},
        "en_font": {"type": "string", "title": "英文字体", "enum": ["arial", "times"], "default": "arial",
                    "description": "arial=Arial，times=Times New Roman。"},
        "safe_mode": {"type": "boolean", "title": "安全模式", "default": True,
                      "description": "开启时公式以纯文本降级（不调用 mathtext），并让图片校验失败直接终止；关闭时才渲染公式（3 秒熔断）并跳过问题图片。"},
        "output_format": {"type": "string", "title": "默认输出格式", "enum": ["PDF", "DOCX", "MD"], "default": "PDF"},
        "output_name": {"type": "string", "title": "默认文件名", "default": "document"},
        "max_images": {"type": "integer", "title": "最多图片数", "default": MAX_IMAGES_DEFAULT, "minimum": 0,
                       "maximum": MAX_IMAGES_LIMIT}}}
    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        if os.environ.get("FLOWORDER_IN_WORKER") != "1":
            from backend.isolate import run_node_isolated
            root = getattr((getattr(context, "services", {}) or {}).get("paths"), "root", None)
            if root is None: raise RuntimeError("文档输出节点缺少数据目录（paths）")
            return run_node_isolated("doc_output", self.params, inputs, timeout=WORKER_TIMEOUT, data_dir=root)
        return self._perform(inputs, context)
    def _perform(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        root, text = _data_root(context), _content_text(inputs)
        fmt, warnings = _pick_format(inputs, self.params), []
        names = _resolve_font_names(self.params, warnings.append)
        target = _build_output_path(root, inputs.get("output_path"), self.params.get("output_name"), fmt)
        check = getattr(context, "check_cancelled", None)
        if callable(check): check()
        image_count = 0
        try:
            if fmt == "MD": write_markdown(target, text)
            else:
                blocks = parse_blocks(text)
                images = _prepare_images(blocks, root, self.params, warnings.append)
                image_count = len(images)
                if fmt == "DOCX": write_docx(target, blocks, images, names)
                else: warnings.extend(render_pdf(target, blocks, images, names, warnings.append,
                                                 plain=bool(self.params.get("safe_mode", True))))
        except BaseException:
            try: target.unlink(missing_ok=True)
            except OSError: pass
            raise
        for message in warnings: context.log("", message, "warning")
        size = target.stat().st_size
        audit_context(context, "node.doc_output", action="render", target=target.name,
                      detail={"format": fmt, "bytes": size, "images": image_count})
        context.log("", f"已生成 {fmt} 文档 {target.name}（{size} 字节）", "info")
        return {"file_path": str(target), "status": True}
