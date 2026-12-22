"""Agent：用 LangGraph 编排的 RAG 问答流程。

- state.py：图的状态；deps.py：节点依赖（检索、模型、轨迹存储）；tracing.py：节点轨迹与流式事件
- nodes/：每个节点一个文件；routers/：条件边的路由函数；graphs/：把节点连成图
- runtime.py：持有 Postgres checkpointer 与编译好的图，对外提供流式对话与会话历史
- tools/：预留给后续 ReAct 式工具调用
"""
