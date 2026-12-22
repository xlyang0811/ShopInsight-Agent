"""
SQL 执行节点

负责执行最终 SQL，并记录查询结果。
它是当前 SQL 闭环的结束节点，执行完成后流程进入 END。

在这一节点额外推送一条 insight 事件：链路走到这里时 State 已经完整，
把 SQL、关键词、三路召回和过滤后的表结构一并交给前端，让 12 节点的
技术深度对用户可见——这是"能力产品化"的关键一步，且不改动任何节点逻辑。
"""

from dataclasses import asdict, is_dataclass
from typing import Any

from langgraph.runtime import Runtime

from app.agent.context import DataAgentContext
from app.agent.state import DataAgentState
from app.core import observability as obs
from app.core.log import logger


def _plain(value: Any) -> Any:
    """把 State 中的 dataclass / TypedDict 递归规范化为可 JSON 序列化的结构。

    检索结果里的 ColumnInfo / MetricInfo / ValueInfo 是 dataclass，
    SSE 的 json.dumps(default=str) 会把它们压成不可读的字符串。
    这里先转成 dict，前端才能按字段渲染"口语→真实取值"这类召回依据。
    """
    if is_dataclass(value) and not isinstance(value, type):
        return asdict(value)
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    return value


async def run_sql(state: DataAgentState, runtime: Runtime[DataAgentContext]):
    """执行 SQL 并产出最终问数结果"""

    writer = runtime.stream_writer
    step = "执行SQL"
    writer({"type": "progress", "step": step, "status": "running"})

    try:
        # 这里拿到的可能是 generate_sql 直接通过校验的 SQL，也可能是 correct_sql 覆盖后的 SQL
        sql = state["sql"]
        dw_mysql_repository = runtime.context["dw_mysql_repository"]

        # 真实数据库访问统一封装在仓储层，节点只负责从状态取 SQL 并触发执行
        with obs.span("sql", "执行查询", sql=obs.redact(sql)) as node:
            result = await dw_mysql_repository.run(sql)
            if node and isinstance(result, list):
                node["data"]["rows"] = len(result)
        logger.info(f"SQL执行结果：{result}")
        writer({"type": "progress", "step": step, "status": "success"})

        # 链路跑通后把最有价值的中间态推给前端：
        # SQL 本体、抽取关键词、三路召回、过滤后表结构、校验错误残留。
        # 这些数据原本只留在 State 里，是"技术很深但用户看不见"的断裂带。
        writer(
            {
                "type": "insight",
                "sql": sql,
                "keywords": _plain(state.get("keywords") or []),
                "columns": _plain(state.get("retrieved_column_infos") or []),
                "metrics": _plain(state.get("retrieved_metric_infos") or []),
                "values": _plain(state.get("retrieved_value_infos") or []),
                "tables": [
                    {
                        "name": table.get("name"),
                        "role": table.get("role"),
                        "description": table.get("description"),
                    }
                    for table in (state.get("table_infos") or [])
                ],
                "validate_error": state.get("error"),
            }
        )
        writer({"type": "result", "data": result})

    except Exception as e:
        logger.error(f"{step} failed: {e}")
        writer({"type": "progress", "step": step, "status": "error"})
        raise
