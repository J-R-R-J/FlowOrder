"""流序 FlowOrder 后端包。

一个只监听 127.0.0.1 的本地工作流服务：
FastAPI 提供 REST 与 WebSocket，节点插件在启动时被发现并注册，
模板是纯 JSON 数据，执行器按每次运行独立的上下文推进 DAG。
"""

__version__ = "0.2.0"
APP_NAME = "FlowOrder"
APP_TITLE = "流序 FlowOrder"
