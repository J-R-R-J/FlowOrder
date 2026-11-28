"""流序 FlowOrder 后端包。

一个只监听 127.0.0.1 的本地工作流服务：
FastAPI 提供 REST 与 WebSocket；启动时只静态扫描 manifest，插件模块在
首次执行对应节点时才导入；模板是纯 JSON 数据，执行器按每次运行独立的
上下文推进 DAG。
"""

__version__ = "0.7.0"
APP_NAME = "FlowOrder"
APP_TITLE = "流序 FlowOrder"
