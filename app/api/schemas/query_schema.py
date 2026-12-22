"""
问数接口请求体定义

集中声明 API 层输入输出的数据结构，让路由函数只处理业务流程，
字段校验和 OpenAPI 文档生成交给 Pydantic 与 FastAPI 完成。
"""

from typing import Any

from pydantic import BaseModel, Field


class QuerySchema(BaseModel):
    """`/api/query` 请求体，承载用户输入的自然语言问题"""

    # 前端请求体中的 query 字段，例如 {"query": "统计华北地区销售额"}
    query: str
    session_id: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9_-]{1,80}$")
    # 多轮追问上下文：最近若干轮问答，每项含 query/sql/summary。
    # 字段设为可选，保证旧客户端只传 query 时完全兼容。
    history: list[dict[str, Any]] = Field(default_factory=list)
