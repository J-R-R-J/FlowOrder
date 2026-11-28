# 代码绘图（plot_chart）

用一段受限的 Python 代码（matplotlib + numpy）生成图表图片。代码**在独立 Worker 进程中执行**，并受 AST 白名单、内置函数白名单、画布像素熔断、输出大小熔断和超时强杀保护。

## 1. 输入端口

| 端口 | 类型 | 说明 |
|---|---|---|
| `trigger` | any | 触发信号，只用于串起流程 |
| `code` | string | 绘图代码；非空时覆盖参数面板里的“绘图代码” |
| `image_format` | string | `png` / `jpg` / `svg`，覆盖同名参数 |
| `fig_params` | json | `{"dpi":150,"width":8,"height":6}`，覆盖同名参数 |

## 2. 输出端口

| 端口 | 说明 |
|---|---|
| `image_file` | 生成图片的绝对路径，固定位于数据目录的 `outputs/` 下 |
| `status` | 成功时为 `true`；失败不返回该端口，节点直接报错 |

## 3. 参数

| 参数 | 默认 | 说明 |
|---|---|---|
| 绘图代码 | 正弦/余弦示例 | 最长 50KB |
| 图片格式 | `png` | `png` / `jpg` / `svg` |
| 图表参数（JSON） | `{"dpi":150,"width":8,"height":6}` | 必须是 JSON 对象，字段必须是正数且 dpi 为整数 |
| 超时（秒） | 15 | 1～120；超时由 Worker 的 Job Object 强杀整棵进程树 |
| 最大像素数 | 50000000 | `round(width*height*dpi*dpi)` 超限时**不执行代码**直接报错 |
| 最大输出（MB） | 50 | 图片超限时删除文件并报错 |

## 4. 执行环境

引擎在代码执行前注入以下变量：

| 变量 | 说明 |
|---|---|
| `plt` | 已经 `matplotlib.use("Agg")` 的 `matplotlib.pyplot` |
| `np` | `numpy` |
| `FIG_PARAMS` | 规范化后的 `{"dpi": int, "width": float, "height": float}` |
| `OUTPUT_PATH` | 引擎生成的图片路径；**不要自己保存文件**，保存由引擎在代码执行完后完成 |

执行结束后引擎会：

1. 把当前 figure 的尺寸设为 `FIG_PARAMS.width × FIG_PARAMS.height`；
2. 调用 `plt.gcf().savefig(OUTPUT_PATH, dpi=FIG_PARAMS.dpi, format=图片格式)`；
3. 执行 `plt.close("all")` 清理缓存；
4. 校验文件存在且不超过大小上限。

## 5. 安全边界

- **只允许导入** `matplotlib`、`numpy`、`pandas`（pandas 允许在导入白名单里，但本机未安装，导入会得到“请先安装该依赖”的清晰错误）；`import os`、`subprocess`、`socket` 等直接报安全错误。
- **禁用内建**：`open`、`eval`、`exec`、`compile`、`__import__`、`globals`、`locals`、`vars`、`input`、`breakpoint`、`getattr`、`setattr`、`hasattr`、`delattr`。
- **拒绝双下划线**：任何以 `__` 开头的名称或属性（如 `__class__`、`__bases__`、`__subclasses__`）都会被拦截。
- **禁止写文件 API**：`savefig`、`imsave`、`print_figure`、`save`、`savetxt` 等属性会被拒绝；输出路径只能由引擎生成，请让引擎统一保存。
- Worker 通过 Job Object 限制内存/进程数/CPU 时间，超时强杀整棵进程树。

## 6. 示例

### 折线图

```python
import matplotlib.pyplot as plt
import numpy as np

x = np.linspace(0, 10, 100)
plt.plot(x, np.sin(x), label="sin(x)")
plt.plot(x, np.cos(x), label="cos(x)")
plt.title("三角函数")
plt.xlabel("x")
plt.ylabel("y")
plt.grid(True, alpha=0.3)
plt.legend()
```

### 柱状图

```python
plt.bar(["A", "B", "C", "D"], [3, 7, 2, 5], color=["#4e79a7", "#f28e2b", "#e15759", "#76b7b2"])
plt.title("示例柱状图")
plt.ylabel("数量")
```

### 多子图

```python
import numpy as np

x = np.linspace(0, 2 * np.pi, 200)
fig, axes = plt.subplots(2, 1, figsize=(FIG_PARAMS["width"], FIG_PARAMS["height"]))
axes[0].plot(x, np.sin(x))
axes[0].set_title("sin")
axes[1].plot(x, np.cos(x), color="orange")
axes[1].set_title("cos")
```

## 7. 已知限制

- 本节点是**进程沙箱**而不是完整 Python 安全沙箱：CPython 无法从语言层绝对隔离恶意代码，请只运行可信代码。
- 中文标签依赖系统字体（会自动尝试微软雅黑/黑体）；若系统缺少中文字体，文字可能显示为方框，但不影响出图。
- 不支持 `class` 定义（内置白名单里没有 `__build_class__`）；绘图代码通常用不到。
- 读取本地文件不是本节点的使用场景（`open` 被禁用）；请把数据直接写在代码里，或由上游节点整理后传入。
- 画布像素熔断保护的是 `fig_params` 声明的尺寸；代码里自行 `plt.figure(figsize=超大面积)` 仍可能撞到 Worker 的内存上限（进程被强杀，不影响主进程），请不要故意创建超大画布。
- `plt.show()` 不会弹出窗口（Agg 无头后端），保存由引擎负责。
