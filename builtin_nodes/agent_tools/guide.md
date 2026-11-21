# Agent 工具（agent_tools）

在受控工作区内循环调用工具，直到模型给出最终答案。工具参数一律视为不可信输入：后端策略先校验 allowlist/路径/命令，再执行并写审计。

## 输入 / 输出

| 端口 | 类型 | 说明 |
| --- | --- | --- |
| input | any | 任务提示词，默认 `{{input}}` |
| text | string | 最终答案 |
| status | string | success / max_steps / budget_exceeded / awaiting_approval |
| steps | integer | 模型轮数 |
| transcript | array | 每次工具调用的名称、参数、是否成功 |
| usage | dict | 累计 Token |

## 关键参数

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| tools | `["read_file","glob","grep"]` | 允许的工具；`write_file/edit_file/run_command/subagent/skill` 需显式加入 |
| commands | `[]` | 允许执行的绝对路径命令列表；仍须一次性审批 |
| workflows | `[]` | 允许运行的已保存子流程模板 ID；未列出的 ID 一律拒绝 |
| workflow_timeout | 60 | 子流程超时（秒），超时后取消整个子流程 |
| workspace | `agent_workspace` | 工作区，必须位于 FlowOrder 数据目录内 |
| max_steps | 6 | 1–20 轮 |
| max_total_tokens | 20000 | 父 + 子 Agent 的 Token 预算 |
| max_cost_usd | 0 | 估算费用预算（USD），0 不限制；超过返回 `cost_exceeded` |
| native_tools | true | 优先用原生 function calling；厂商拒绝时自动降级 JSON 协议 |
| native_tools=false | — | 强制 JSON 工具协议（兼容不支持 tools 的模型） |
| approval_id | 空 | 已批准的命令审批 ID，可自动带入 `run_command` |

## 安全边界

- 只读工具默认可用；写入/命令/子 Agent 必须显式授权。
- 命令必须命中绝对路径白名单，并先创建审批；Agent 不能自行批准。
- `subagent` 只接受 `readonly` 模板，子 Agent 不继承任何工具、不能读写文件或执行命令。
- 工具结果回注前截断并清洗 system/角色标签；每次调用写 `agent.tool` 审计。
- 达到步数或 Token 预算立即停止并返回对应状态。
