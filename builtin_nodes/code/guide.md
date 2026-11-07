# 代码 / 脚本

执行 Python、PowerShell 或 CMD，弥补可视化节点覆盖不到的逻辑。脚本以**当前用户权限**在本机运行，请只运行可信代码。

## 1. 输入与输出约定

脚本会收到一个输入 JSON 文件，内容就是节点拿到的全部输入：

```json
{
  "input": { "text": "上游内容" },
  "files": [],
  "history": []
}
```

### Python

- 变量 `data`：输入字典；
- 设置全局变量 `result`，或定义 `main(data)` 并返回结果；
- 结果必须是可 JSON 序列化的对象。

```python
result = {
    "text": data.get("input", {}).get("text", "").upper(),
    "count": 1,
}
```

### PowerShell

- `$FlowInput`：输入对象；
- 设置 `$FlowOutput`，或让最后一段输出被自动捕获；
- 仅 Windows。

```powershell
$FlowOutput = @{
  text = "收到 $($FlowInput.input.text)"
  ok = $true
}
```

### CMD

- `%FLOWORDER_INPUT_FILE%`：输入 JSON 文件路径；
- `%FLOWORDER_OUTPUT_FILE%`：输出 JSON 文件路径；
- 需要自己写输出文件；仅 Windows。

```bat
echo {"text":"hello from cmd"} > "%FLOWORDER_OUTPUT_FILE%"
```

## 2. 参数

| 参数 | 说明 |
|---|---|
| 脚本语言 | `python` / `powershell` / `cmd` |
| 脚本内容 | 你的代码；会被包进一个临时脚本 |
| 超时（秒） | 1～120；超时会中止脚本 |

脚本在数据目录的 `tmp/` 下运行，结束后临时目录会自动删除。

## 3. 输出

| 端口 | 说明 |
|---|---|
| `json` | 解析后的 JSON 对象/数组；没有则为 `null` |
| `text` | 适合展示的文本；对象会转 JSON，优先取 `text`/`content`/`message`/`result` |
| `stdout` | 标准输出最后 8000 字 |
| `exit_code` | 进程退出码 |

如果脚本退出码非 0，节点会失败，并在错误里带上 stderr 的最后 3000 字。

## 4. 完整例子

### 批量清洗数组

输入：

```json
{ "input": { "items": [" A ", "B", "", "C"] } }
```

Python：

```python
items = data.get("input", {}).get("items", [])
cleaned = [item.strip() for item in items if str(item).strip()]
result = {"items": cleaned, "count": len(cleaned)}
```

输出 `json` 是 `{"items": ["A","B","C"], "count": 3}`，`text` 是同样的 JSON 文本。

### 调用本机命令

```python
import subprocess
completed = subprocess.run(["whoami"], capture_output=True, text=True, encoding="utf-8")
result = {"text": completed.stdout.strip(), "exit_code": completed.returncode}
```

## 5. 常见错误

- **结果不是 JSON 可序列化**：不要返回 `datetime`、`Path`、自定义对象；先转字符串。
- **PowerShell 中文乱码**：脚本开头设置 UTF-8，或使用 `ConvertTo-Json`。
- **CMD 没写输出文件**：只 `echo` 到屏幕不会产生 `json`；写到 `%FLOWORDER_OUTPUT_FILE%`。
- **超时**：脚本超过设置时间会被中止；长任务请拆分或用「开启进程」。
- **路径问题**：工作目录是临时目录，读文件请用绝对路径。

## 6. 安全提示

- 脚本可以读写文件、启动进程、访问网络；不要直接执行上游传来的代码。
- 不要把 API Key 硬编码在脚本里；用环境变量或密钥库。
