"""代码绘图节点（plot_chart）：在独立 Worker 中用受限 Python 代码生成图表。

安全边界（自上而下逐层拦截）：
1. AST 白名单：只允许 ``import matplotlib / numpy / pandas``（pandas 允许但本机
   未安装，导入时给出清晰错误）；其他模块直接抛 ``SecurityViolation``。
2. 名称黑名单：``open/eval/exec/compile/__import__/globals/locals/vars/input/
   breakpoint`` 以及 ``getattr/setattr/hasattr/delattr`` 在 AST 阶段被拒绝。
3. 拒绝一切以 ``__`` 开头的名称/属性访问，堵死
   ``().__class__.__bases__[0].__subclasses__()`` 这类逃逸。
4. 执行环境使用 ``{"__builtins__": {...}}`` 白名单，只暴露安全的 builtins；
   ``import`` 走受控的 ``_safe_import``，只能加载白名单顶层模块。
5. 强制 ``matplotlib.use("Agg")`` 无头渲染，保存后 ``plt.close("all")``。
6. 像素熔断：``round(width*height*dpi*dpi) > max_pixels`` 时不执行用户代码。
7. 输出路径由引擎生成并限定在 ``outputs/`` 下；代码无法指定路径（``savefig``
   属性也被禁止）。超过 ``max_output_mb`` 删除文件并报错。
8. 超时由 Worker 层的 Job Object 强杀，本模块不实现信号逻辑。
"""

from __future__ import annotations

import ast
import builtins
import json
import math
import os
import uuid
from pathlib import Path
from types import CodeType
from typing import Any

from backend.node_base import BaseNode, PortSpec, register

MAX_CODE_BYTES = 50 * 1024
DEFAULT_TIMEOUT = 15
MAX_TIMEOUT = 120
DEFAULT_MAX_PIXELS = 50_000_000
DEFAULT_MAX_OUTPUT_MB = 50.0
MAX_OUTPUT_MB = 500.0
MAX_DPI = 1200
MAX_INCHES = 200
ALLOWED_IMPORTS = frozenset({"matplotlib", "numpy", "pandas"})
FORBIDDEN_NAMES = frozenset(
    {
        "open",
        "eval",
        "exec",
        "compile",
        "__import__",
        "globals",
        "locals",
        "vars",
        "input",
        "breakpoint",
        "getattr",
        "setattr",
        "hasattr",
        "delattr",
        "memoryview",
        "exit",
        "quit",
        "__builtins__",
        "__loader__",
        "__spec__",
    }
)
# 任何能自行写文件的 API 都禁止：输出路径只能由引擎生成。
FORBIDDEN_ATTRS = frozenset(
    {
        "savefig",
        "imsave",
        "print_figure",
        "print_png",
        "print_svg",
        "print_jpg",
        "print_jpeg",
        "save",
        "savez",
        "savez_compressed",
        "savetxt",
    }
)
DEFAULT_FIG_PARAMS = {"dpi": 150, "width": 8, "height": 6}
IMAGE_FORMATS = {"png": "png", "jpg": "jpg", "jpeg": "jpg", "svg": "svg"}
DEFAULT_CODE = """import matplotlib.pyplot as plt
import numpy as np

x = np.linspace(0, 2 * np.pi, 200)
plt.figure(figsize=(FIG_PARAMS["width"], FIG_PARAMS["height"]))
plt.plot(x, np.sin(x), label="sin(x)")
plt.plot(x, np.cos(x), label="cos(x)")
plt.title("示例图表")
plt.xlabel("x")
plt.ylabel("y")
plt.grid(True, alpha=0.3)
plt.legend()
"""


class SecurityViolation(RuntimeError):
    """用户代码触碰安全边界（违规导入、禁用内建、dunder 访问等）。"""


def _safe_import(
    name: str,
    globalns: dict[str, Any] | None = None,
    localns: dict[str, Any] | None = None,
    fromlist: tuple[str, ...] = (),
    level: int = 0,
) -> Any:
    """受控的 ``__import__``：只允许白名单顶层模块。"""
    if level:
        raise SecurityViolation("安全限制：不允许相对导入")
    top = str(name or "").split(".")[0]
    if top not in ALLOWED_IMPORTS:
        raise SecurityViolation(
            f"安全限制：禁止导入 {name}；只允许 matplotlib、numpy、pandas"
        )
    try:
        return builtins.__import__(name, globalns, localns, fromlist, 0)
    except ImportError as exc:
        raise ImportError(f"导入 {name} 失败：{exc}；请先安装该依赖") from exc


SAFE_BUILTINS: dict[str, Any] = {
    "__import__": _safe_import,
    "print": print,
    "len": len,
    "range": range,
    "enumerate": enumerate,
    "zip": zip,
    "list": list,
    "dict": dict,
    "set": set,
    "tuple": tuple,
    "frozenset": frozenset,
    "float": float,
    "int": int,
    "str": str,
    "bool": bool,
    "complex": complex,
    "min": min,
    "max": max,
    "abs": abs,
    "sum": sum,
    "sorted": sorted,
    "round": round,
    "any": any,
    "all": all,
    "repr": repr,
    "isinstance": isinstance,
    "issubclass": issubclass,
    "map": map,
    "filter": filter,
    "divmod": divmod,
    "pow": pow,
    "chr": chr,
    "ord": ord,
    "format": format,
    "slice": slice,
    "iter": iter,
    "next": next,
    "Exception": Exception,
    "ValueError": ValueError,
    "TypeError": TypeError,
    "KeyError": KeyError,
    "IndexError": IndexError,
    "ZeroDivisionError": ZeroDivisionError,
    "ArithmeticError": ArithmeticError,
    "RuntimeError": RuntimeError,
    "AttributeError": AttributeError,
    "StopIteration": StopIteration,
}


# ---- 参数校验 ---------------------------------------------------------


def _number(raw: Any, name: str) -> float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ValueError(f"fig_params.{name} 必须是数字")
    value = float(raw)
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"fig_params.{name} 必须是大于 0 的有限数字")
    return value


def _fig_data(raw: Any) -> Any:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return {}
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except ValueError as exc:
            raise ValueError(f"fig_params 不是合法 JSON：{exc}") from exc
    return raw


def _fig_numbers(data: Any) -> tuple[float, float, float]:
    if not isinstance(data, dict):
        raise ValueError("fig_params 必须是 JSON 对象，例如 {\"dpi\":150,\"width\":8,\"height\":6}")
    merged = {**DEFAULT_FIG_PARAMS, **data}
    return (
        _number(merged.get("dpi"), "dpi"),
        _number(merged.get("width"), "width"),
        _number(merged.get("height"), "height"),
    )


def _validated_fig(dpi: float, width: float, height: float) -> dict[str, float]:
    if dpi > MAX_DPI:
        raise ValueError(f"fig_params.dpi 不能超过 {MAX_DPI}")
    if width > MAX_INCHES or height > MAX_INCHES:
        raise ValueError(f"fig_params.width/height 不能超过 {MAX_INCHES} 英寸")
    if dpi != int(dpi):
        raise ValueError("fig_params.dpi 必须是整数")
    return {"dpi": int(dpi), "width": width, "height": height}


def parse_fig_params(raw: Any) -> dict[str, float]:
    """把 fig_params（JSON 字符串或 dict）规范化为 dpi/width/height。"""
    return _validated_fig(*_fig_numbers(_fig_data(raw)))


def pixel_count(fig_params: dict[str, float]) -> int:
    """按 render 尺寸计算画布总像素数。"""
    return int(
        round(
            float(fig_params["width"])
            * float(fig_params["height"])
            * float(fig_params["dpi"])
            * float(fig_params["dpi"])
        )
    )


def check_pixel_budget(fig_params: dict[str, float], max_pixels: int) -> int:
    pixels = pixel_count(fig_params)
    if pixels > max_pixels:
        raise ValueError(
            f"画布像素数 {pixels:,} 超过上限 {max_pixels:,}"
            "（请降低 fig_params 的 width/height/dpi）"
        )
    return pixels


def _int_param(raw: Any, default: int, title: str, low: int = 1, high: int = 10**9) -> int:
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{title} 必须是整数") from exc
    return max(low, min(value, high))


def _float_param(raw: Any, default: float, title: str) -> float:
    if raw is None or raw == "":
        return default
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ValueError(f"{title} 必须是数字")
    value = float(raw)
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"{title} 必须是大于 0 的数字")
    return min(value, MAX_OUTPUT_MB)


def timeout_seconds(raw: Any) -> int:
    return _int_param(raw, DEFAULT_TIMEOUT, "超时时间", 1, MAX_TIMEOUT)


def _image_format(raw: Any) -> str:
    text = str(raw or "png").strip().lower()
    image_format = IMAGE_FORMATS.get(text)
    if image_format is None:
        raise ValueError(f"不支持的图片格式 {text}；只支持 png、jpg、svg")
    return image_format


def _input_value(inputs: dict[str, Any], params: dict[str, Any], key: str, default: Any) -> Any:
    value = inputs.get(key)
    if value is None or (isinstance(value, str) and not value.strip()):
        value = params.get(key, default)
    return default if value is None else value


def _code_text(inputs: dict[str, Any], params: dict[str, Any]) -> str:
    raw = _input_value(inputs, params, "code", "")
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("绘图代码为空，请填写使用 matplotlib 的 Python 代码")
    if len(raw.encode("utf-8")) > MAX_CODE_BYTES:
        raise ValueError(f"绘图代码超过 {MAX_CODE_BYTES // 1024} KB 上限")
    return raw


# ---- AST 安全检查 -----------------------------------------------------


def _check_module(module: str) -> None:
    top = str(module or "").split(".")[0]
    if top not in ALLOWED_IMPORTS:
        raise SecurityViolation(
            f"安全限制：禁止导入 {module or '?'}；只允许 matplotlib、numpy、pandas"
        )


def _check_name(name: str) -> None:
    if name in FORBIDDEN_NAMES:
        raise SecurityViolation(f"安全限制：禁止使用 {name}")
    if name.startswith("__"):
        raise SecurityViolation(f"安全限制：禁止访问双下划线名称 {name}")


class _SecurityVisitor(ast.NodeVisitor):
    """在编译前遍历 AST，拦截逃逸写法。"""

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            _check_module(alias.name)
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.level:
            raise SecurityViolation("安全限制：不允许相对导入")
        _check_module(node.module or "")
        self.generic_visit(node)

    def visit_Name(self, node: ast.Name) -> None:
        _check_name(node.id)
        self.generic_visit(node)

    def visit_arg(self, node: ast.arg) -> None:
        _check_name(node.arg)
        self.generic_visit(node)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if node.attr in FORBIDDEN_ATTRS:
            raise SecurityViolation(
                f"安全限制：禁止调用 {node.attr}（输出路径由引擎固定为 outputs/）"
            )
        if node.attr.startswith("__"):
            raise SecurityViolation(f"安全限制：禁止访问双下划线属性 {node.attr}")
        self.generic_visit(node)


def validate_code(code: str) -> CodeType:
    """语法检查 + AST 安全检查，返回可执行 code 对象。"""
    if len(code.encode("utf-8")) > MAX_CODE_BYTES:
        raise ValueError(f"绘图代码超过 {MAX_CODE_BYTES // 1024} KB 上限")
    try:
        tree = ast.parse(code, filename="<plot_chart>", mode="exec")
    except SyntaxError as exc:
        raise ValueError(f"代码语法错误（第 {exc.lineno} 行）：{exc.msg}") from exc
    _SecurityVisitor().visit(tree)
    return compile(tree, "<plot_chart>", "exec")


# ---- 渲染与输出 -------------------------------------------------------


def _load_matplotlib() -> tuple[Any, Any]:
    """延迟导入 matplotlib：主进程不加载，Worker 内强制 Agg。"""
    try:
        import matplotlib

        matplotlib.use("Agg", force=True)
        matplotlib.rcParams["font.sans-serif"] = [
            "Microsoft YaHei",
            "SimHei",
            "DejaVu Sans",
        ]
        matplotlib.rcParams["axes.unicode_minus"] = False
        import matplotlib.pyplot as plt
        import numpy as np
    except ImportError as exc:
        raise RuntimeError(
            f"绘图依赖缺失：{exc}；请安装 matplotlib 与 numpy 后重试"
        ) from exc
    return plt, np


def _exec_user_code(
    compiled: CodeType,
    output_path: Path,
    fig_params: dict[str, float],
    plt: Any,
    np: Any,
) -> None:
    scope: dict[str, Any] = {
        "__builtins__": SAFE_BUILTINS,
        "OUTPUT_PATH": str(output_path),
        "FIG_PARAMS": dict(fig_params),
        "plt": plt,
        "np": np,
    }
    exec(compiled, scope, scope)  # noqa: S102 - 已经过 AST/白名单双重校验


def _save_figure(plt: Any, output_path: Path, fig_params: dict[str, float], image_format: str) -> None:
    figure = plt.gcf()
    figure.set_size_inches(float(fig_params["width"]), float(fig_params["height"]))
    figure.savefig(
        str(output_path),
        dpi=int(fig_params["dpi"]),
        format=image_format,
    )


def _data_root(context: Any) -> Path:
    services = getattr(context, "services", {}) or {}
    paths = services.get("paths")
    root = getattr(paths, "root", None) if paths is not None else None
    if not root:
        raise RuntimeError("绘图节点缺少运行服务（paths），无法确定 outputs 目录")
    return Path(root)


def make_output_path(root: Path, image_format: str) -> Path:
    """引擎生成输出路径：固定落在数据目录的 outputs/ 下。"""
    outputs = (Path(root).resolve() / "outputs").resolve()
    outputs.mkdir(parents=True, exist_ok=True)
    target = (outputs / f"plot-{uuid.uuid4().hex}.{image_format}").resolve()
    try:
        target.relative_to(outputs)
    except ValueError as exc:
        raise RuntimeError("生成的输出路径越界，已拒绝写入") from exc
    return target


def check_output_size(path: Path, max_output_mb: float) -> int:
    """校验生成文件存在且不超过大小上限；超限删除文件。"""
    if not path.is_file():
        raise RuntimeError("绘图代码执行完成但没有生成图片文件")
    size = path.stat().st_size
    if size <= 0:
        path.unlink(missing_ok=True)
        raise RuntimeError("生成的图片为空，已删除")
    if size > max_output_mb * 1024 * 1024:
        path.unlink(missing_ok=True)
        raise RuntimeError(
            f"图片大小 {size:,} 字节超过 {max_output_mb:g} MB 上限，已删除"
        )
    return size


# ---- 节点 -------------------------------------------------------------


@register
class PlotChartNode(BaseNode):
    type_name = "plot_chart"
    display_name = "代码绘图"
    description = (
        "用受限的 matplotlib 代码生成图表。用户代码在独立 Worker 进程中执行，"
        "经过 AST 白名单、内置函数白名单、画布像素与输出大小熔断。"
    )
    category = "文档"
    icon = "📈"
    input_ports = [
        PortSpec("trigger", "any", "触发"),
        PortSpec("code", "string", "代码"),
        PortSpec("image_format", "string", "图片格式"),
        PortSpec("fig_params", "json", "图表参数"),
    ]
    output_ports = [
        PortSpec("image_file", "string", "图片路径"),
        PortSpec("status", "boolean", "状态"),
    ]
    params_schema = {
        "type": "object",
        "properties": {
            "code": {
                "type": "string",
                "title": "绘图代码",
                "format": "textarea",
                "description": "可使用 plt、np、FIG_PARAMS、OUTPUT_PATH；只能 import matplotlib/numpy。",
                "default": DEFAULT_CODE,
            },
            "image_format": {
                "type": "string",
                "title": "图片格式",
                "enum": ["png", "jpg", "svg"],
                "default": "png",
            },
            "fig_params": {
                "type": "string",
                "title": "图表参数（JSON）",
                "default": json.dumps(DEFAULT_FIG_PARAMS, ensure_ascii=False, separators=(",", ":")),
            },
            "timeout": {
                "type": "integer",
                "title": "超时（秒）",
                "default": DEFAULT_TIMEOUT,
                "minimum": 1,
                "maximum": MAX_TIMEOUT,
            },
            "max_pixels": {
                "type": "integer",
                "title": "最大像素数",
                "default": DEFAULT_MAX_PIXELS,
                "minimum": 1,
            },
            "max_output_mb": {
                "type": "number",
                "title": "最大输出（MB）",
                "default": DEFAULT_MAX_OUTPUT_MB,
                "minimum": 0.001,
            },
        },
    }

    def run(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        if os.environ.get("FLOWORDER_IN_WORKER") != "1":
            from backend.isolate import run_node_isolated

            services = getattr(context, "services", {}) or {}
            paths = services.get("paths")
            timeout = timeout_seconds(self.params.get("timeout"))
            return run_node_isolated(
                "plot_chart",
                self.params,
                inputs,
                timeout=timeout + 10,
                data_dir=getattr(paths, "root", None),
            )
        return self._perform(inputs, context)

    def _perform(self, inputs: dict[str, Any], context: Any) -> dict[str, Any]:
        code = _code_text(inputs, self.params)
        image_format = _image_format(
            _input_value(inputs, self.params, "image_format", "png")
        )
        fig_params = parse_fig_params(
            _input_value(inputs, self.params, "fig_params", "")
        )
        max_pixels = _int_param(
            self.params.get("max_pixels"), DEFAULT_MAX_PIXELS, "最大像素数"
        )
        check_pixel_budget(fig_params, max_pixels)
        max_output_mb = _float_param(
            self.params.get("max_output_mb"), DEFAULT_MAX_OUTPUT_MB, "最大输出（MB）"
        )
        compiled = validate_code(code)
        root = _data_root(context)
        output_path = make_output_path(root, image_format)
        plt, np = _load_matplotlib()
        try:
            _exec_user_code(compiled, output_path, fig_params, plt, np)
            _save_figure(plt, output_path, fig_params, image_format)
        except BaseException:
            output_path.unlink(missing_ok=True)
            raise
        finally:
            try:
                plt.close("all")
            except Exception:  # noqa: BLE001 - 清理失败不能掩盖原始错误
                pass
        size = check_output_size(output_path, max_output_mb)
        context.log(
            "",
            f"已生成图表 {output_path.name}（{size:,} 字节，{pixel_count(fig_params):,} 像素）",
            "info",
        )
        return {"image_file": str(output_path), "status": True}
