"""
问数查询接口路由

负责定义前端访问的 `/api/query` 接口，把 HTTP 请求交给 QueryService，
并把问数智能体执行过程以 SSE 形式持续返回给客户端。
路由层只处理请求体、依赖声明和响应类型，不直接创建 Repository 或执行图节点。
"""

import os
from typing import Annotated, Literal

from fastapi import APIRouter, Depends

from app.api.dependencies import get_agent_service, get_query_service
from app.api.schemas.query_schema import QuerySchema
from app.core import observability as obs
from app.services.agent_service import AgentService
from app.services.query_service import QueryService

# 当前模块只维护查询相关接口，避免后续所有 API 都挤在 main.py 中
query_router = APIRouter()


@query_router.post("/api/query")
async def query_handler(
    # 请求体参数：FastAPI 会把前端 JSON 自动解析成 QuerySchema
    query: QuerySchema,
    # 服务依赖：FastAPI 会调用 get_query_service，递归组装它所需的仓储和客户端
    query_service: Annotated[QueryService, Depends(get_query_service)],
):
    """接收用户自然语言问题，并流式返回 LangGraph 工作流输出"""

    return obs.response(
        # query.query 是用户问题字符串，query.history 是多轮追问上下文；
        # QueryService.query 返回异步生成器供响应逐段消费
        query_service.query(query.query, history=query.history),
        query,
        "demo",
    )


@query_router.post("/api/agent-query")
async def agent_query_handler(
    query: QuerySchema,
    agent_service: Annotated[AgentService, Depends(get_agent_service)],
):
    """多工具 Agent 接口（兼容别名，供评测脚本与旧调用方使用）

    与 /api/query 并行存在：前者是固定流水线，本接口是 Function Calling 多轮 Agent。
    """

    return obs.response(
        agent_service.query(query.query, history=query.history),
        query,
        "demo",
    )


@query_router.post("/api/ask")
async def ask_handler(
    query: QuerySchema,
    agent_service: Annotated[AgentService, Depends(get_agent_service)],
    dataset: Literal["demo", "jd"] = "demo",
):
    """统一问数入口：前端唯一调用接口。

    AgentLoop 的 function calling 本身就是意图路由器：
    - 纯数据查询 -> execute_sql（内部走完整 12 节点流水线，结果与原 /api/query 一致）
    - 概念/口径 -> get_metric
    - 组合问题 -> 多工具串联
    - 越界问题 -> 不调工具，直接拒答

    因此无需额外的规则路由层，模型自主决策完成分流。/api/query 与 /api/agent-query
    保留作为评测基线与兼容接口，前端不再暴露模式选择。
    """

    if dataset == "jd":
        if os.getenv("JD_QUERY_MODE", "agent") == "agent":
            from app.services.jd_analysis import stream_analysis
            from app.services.jd_periods import is_analysis
            from app.services.jd_trend import contextualize
            from app.services.jd_window import mode_for, stream_window

            question = contextualize(query.query, query.history)
            mode = mode_for(question, query.history)
            if mode:
                return obs.response(stream_window(question, mode), query, dataset)
            if is_analysis(query.query, query.history):
                return obs.response(
                    stream_analysis(query.query, query.history), query, dataset
                )
            from app.services.jd_agent import stream_agent

            return obs.response(stream_agent(query.query), query, dataset)
        from app.services.jd_query import stream_jd

        return obs.response(stream_jd(query.query), query, dataset)

    return obs.response(
        agent_service.query(query.query, history=query.history),
        query,
        "demo",
    )

