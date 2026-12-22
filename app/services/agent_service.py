"""多工具 Agent 查询服务。

与 QueryService 平行：QueryService 走固定 12 节点流水线，AgentService 走
Function Calling 多轮决策循环。两者复用同一批仓储与客户端依赖，彼此独立，
保证现有 SQL 链路零改动、评测结果不受影响。

服务层职责：
1. 组装 DataAgentContext（execute_sql 工具内部调用 graph 需要）；
2. 提供 write_event 回调，把工具内部链路事件透传到外层 SSE；
3. 把 AgentLoop yield 的事件字典统一包装成 SSE 文本。
"""

import json
from typing import Any

from langchain_huggingface import HuggingFaceEndpointEmbeddings

from app.agent.agent_loop import AgentLoop
from app.agent.context import DataAgentContext
from app.repositories.es.value_es_repository import ValueESRepository
from app.repositories.mysql.dw.dw_mysql_repository import DWMySQLRepository
from app.repositories.mysql.meta.meta_mysql_repository import MetaMySQLRepository
from app.repositories.qdrant.column_qdrant_repository import ColumnQdrantRepository
from app.repositories.qdrant.metric_qdrant_repository import MetricQdrantRepository


class AgentService:
    """封装一次多工具 Agent 会话所需的编排逻辑"""

    def __init__(
        self,
        meta_mysql_repository: MetaMySQLRepository,
        embedding_client: HuggingFaceEndpointEmbeddings,
        dw_mysql_repository: DWMySQLRepository,
        column_qdrant_repository: ColumnQdrantRepository,
        metric_qdrant_repository: MetricQdrantRepository,
        value_es_repository: ValueESRepository,
    ):
        self.meta_mysql_repository = meta_mysql_repository
        self.dw_mysql_repository = dw_mysql_repository
        self.embedding_client = embedding_client
        self.column_qdrant_repository = column_qdrant_repository
        self.metric_qdrant_repository = metric_qdrant_repository
        self.value_es_repository = value_es_repository

    async def query(self, query: str, history: list[dict] | None = None):
        """执行多工具 Agent 循环，并逐段产出 SSE 消息"""

        context = DataAgentContext(
            column_qdrant_repository=self.column_qdrant_repository,
            embedding_client=self.embedding_client,
            metric_qdrant_repository=self.metric_qdrant_repository,
            value_es_repository=self.value_es_repository,
            meta_mysql_repository=self.meta_mysql_repository,
            dw_mysql_repository=self.dw_mysql_repository,
        )

        # 外层收集器：AgentLoop 内部事件先攒入队列，由本生成器统一顺序 yield，
        # 避免在 async generator 中跨协程 yield 造成的复杂性。
        pending: list[dict[str, Any]] = []

        async def write_event(event: dict) -> None:
            pending.append(event)

        try:
            loop = AgentLoop()
            async for event in loop.run(
                query=query, context=context, write_event=write_event, history=history
            ):
                # 先冲刷工具内部透传的事件（progress/insight/result），再输出本轮事件
                while pending:
                    inner = pending.pop(0)
                    yield self._sse(inner)
                yield self._sse(event)
            # 收尾：冲刷残余内部事件
            while pending:
                yield self._sse(pending.pop(0))
        except Exception as e:
            error = {"type": "error", "message": str(e)}
            yield self._sse(error)

    @staticmethod
    def _sse(event: dict) -> str:
        """把事件字典包装成 SSE 文本，中文原样保留，非 JSON 类型降级为字符串。"""
        return f"data: {json.dumps(event, ensure_ascii=False, default=str)}\n\n"
