"""Agent 工具集：把平台已有能力包装成 function calling 可调用的工具。

三个工具全部复用项目既有资产，不引入新算法或新数据：
1. execute_sql   —— 包装现有 12 节点 LangGraph 问数流水线（黑盒调用，链路一行不改）
2. get_metric    —— 从 meta_config.yaml 读取指标口径（GMV/AOV 定义与依赖字段）
3. get_schema    —— 从 meta_config.yaml 读取表/字段/别名，用于消歧

设计要点：
- TOOL_SCHEMAS 是符合 OpenAI function calling 规范的工具签名；
- 工具执行函数都返回纯文本，作为 tool message 回灌给模型，保证多轮推理可追溯；
- execute_sql 接收 stream_writer 回调，把内部 12 节点的 progress/insight/result
  事件透传给外层 SSE，让"工具调用"对用户完全可见，而非黑盒。
"""

import json
from pathlib import Path
from typing import Any, Awaitable, Callable

import yaml

from app.agent.context import DataAgentContext
from app.agent.graph import graph
from app.agent.state import DataAgentState
from app.core.log import logger

# 以文件位置定位项目根目录，与 meta_router 保持一致，避免依赖进程 cwd
_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_META_CONFIG_PATH = _PROJECT_ROOT / "conf" / "meta_config.yaml"

# SSE 事件写出回调：接收一个可 JSON 序列化的 dict（统一为异步，便于透传内部链路事件）
Writer = Callable[[dict[str, Any]], Awaitable[None]]


# ---------------------------------------------------------------------------
# 工具签名（OpenAI function calling schema）
# ---------------------------------------------------------------------------
TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "get_metric",
            "description": (
                "查询平台指标的定义口径。当用户询问某个指标是什么、怎么算、"
                "含义、口径时必须先调用本工具，基于返回的真实定义作答，不得凭记忆回答。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "指标名称或别名，例如 GMV、成交总额、销售额、订单金额、收入、AOV、平均订单金额",
                    }
                },
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_schema",
            "description": (
                "查询平台有哪些表和字段，以及字段的别名与真实含义。"
                "当用户提到的业务词需要确认对应字段、或询问某张表有哪些字段时调用。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "keyword": {
                        "type": "string",
                        "description": "要查询的表名、字段名或业务词，例如 销售额、品类、会员等级",
                    }
                },
                "required": ["keyword"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "execute_sql",
            "description": (
                "执行自然语言问数查询，返回数据表结果。当用户需要具体数据、统计、"
                "排名、汇总时调用。question 应写清完整问题；若前面已取得指标口径，"
                "请把口径一并写进 question。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "question": {
                        "type": "string",
                        "description": "要查询的自然语言问题，可包含已确认的指标口径",
                    }
                },
                "required": ["question"],
            },
        },
    },
]

# 工具名集合，用于校验模型返回的工具调用是否合法
TOOL_NAMES = {schema["function"]["name"] for schema in TOOL_SCHEMAS}


# ---------------------------------------------------------------------------
# 元数据读取（供 get_metric / get_schema 复用）
# ---------------------------------------------------------------------------
def _load_meta() -> dict[str, Any]:
    """读取 meta_config.yaml，返回原始字典。"""
    return yaml.safe_load(_META_CONFIG_PATH.read_text(encoding="utf-8")) or {}


def _metric_note(metric: dict[str, Any]) -> str | None:
    """检测指标口径矛盾：描述强调金额却依赖数量型字段。与 meta_router 规则一致。"""
    description = str(metric.get("description") or "")
    columns = " ".join(str(c) for c in (metric.get("relevant_columns") or [])).lower()
    if ("金额" in description or "value" in description.lower()) and (
        "quantity" in columns or "count" in columns
    ):
        return "注意：该指标描述为金额口径，但依赖字段是数量型；疑似配置矛盾，回答时需提示用户。"
    return None


def _match_metric(raw: dict[str, Any], name: str) -> list[dict[str, Any]]:
    """按名称/别名匹配指标，返回命中列表。"""
    key = name.strip().lower()
    hits: list[dict[str, Any]] = []
    for metric in raw.get("metrics") or []:
        candidates = [str(metric.get("name") or "")] + [
            str(a) for a in (metric.get("alias") or [])
        ]
        if any(key == c.lower() or key in c.lower() or c.lower() in key for c in candidates if c):
            hits.append(metric)
    return hits


def _match_schema(raw: dict[str, Any], keyword: str) -> list[str]:
    """按关键词匹配表/字段，返回人类可读的描述行。"""
    key = keyword.strip().lower()
    lines: list[str] = []
    for table in raw.get("tables") or []:
        table_name = str(table.get("name") or "")
        table_desc = str(table.get("description") or "")
        if key and (key in table_name.lower() or key in table_desc.lower()):
            lines.append(f"表 {table_name}：{table_desc}")
        for column in table.get("columns") or []:
            col_name = str(column.get("name") or "")
            col_desc = str(column.get("description") or "")
            aliases = [str(a) for a in (column.get("alias") or [])]
            if key and (
                key in col_name.lower()
                or key in col_desc.lower()
                or any(key in a.lower() for a in aliases)
            ):
                alias_text = "/".join(aliases) if aliases else "无"
                lines.append(
                    f"字段 {table_name}.{col_name}：{col_desc}；别名：{alias_text}"
                )
    return lines


# ---------------------------------------------------------------------------
# 工具执行函数
# ---------------------------------------------------------------------------
def run_get_metric(arguments: dict[str, Any]) -> str:
    """get_metric 工具实现：返回指标真实口径。"""
    name = str(arguments.get("name") or "")
    try:
        raw = _load_meta()
    except Exception as exc:
        return f"读取指标字典失败：{exc}"
    hits = _match_metric(raw, name)
    if not hits:
        return f"未找到与“{name}”匹配的指标。平台当前指标：GMV、AOV。"
    parts: list[str] = []
    for metric in hits:
        parts.append(
            f"指标 {metric.get('name')}：{metric.get('description')}；"
            f"依赖字段：{', '.join(str(c) for c in (metric.get('relevant_columns') or []))}；"
            f"别名：{'/'.join(str(a) for a in (metric.get('alias') or []))}"
        )
        note = _metric_note(metric)
        if note:
            parts.append(note)
    return "\n".join(parts)


def run_get_schema(arguments: dict[str, Any]) -> str:
    """get_schema 工具实现：返回匹配的表/字段说明。"""
    keyword = str(arguments.get("keyword") or "")
    try:
        raw = _load_meta()
    except Exception as exc:
        return f"读取数据字典失败：{exc}"
    lines = _match_schema(raw, keyword)
    if not lines:
        return f"未找到与“{keyword}”匹配的表或字段。"
    return "\n".join(lines[:12])  # 限制条数，避免 tool message 过长挤占上下文


async def run_execute_sql(
    arguments: dict[str, Any],
    context: DataAgentContext,
    writer: Writer,
    history: list[dict] | None = None,
) -> str:
    """execute_sql 工具实现：黑盒调用现有 12 节点流水线并透传事件。

    返回的摘要作为 tool message 给模型继续推理；内部 progress/insight/result
    事件通过 writer 推给前端，保证工具链可观测。
    """
    question = str(arguments.get("question") or "")
    state = DataAgentState(query=question, history=(history or [])[-5:])
    result_data: Any = None
    sql: str | None = None

    try:
        async for chunk in graph.astream(
            input=state, context=context, stream_mode="custom"
        ):
            # 透传内部链路事件给前端（progress / insight / result）
            await writer(chunk)
            if not isinstance(chunk, dict):
                continue
            if chunk.get("type") == "result":
                result_data = chunk.get("data")
            if chunk.get("type") == "insight":
                sql = chunk.get("sql")
    except Exception as exc:
        logger.error(f"execute_sql 工具执行失败: {exc}")
        return f"数据查询失败：{exc}"

    if result_data is None:
        return "数据查询未返回有效结果。"

    # 摘要必须包含真实数据明细，否则模型拿不到数值会回答"无法给出准确结果"。
    # 结果通常是小表（聚合 1 行 / TopN 若干行），全部纳入 tool message；
    # 极端大表只取前 20 行并提示，避免挤占上下文。
    if isinstance(result_data, list):
        row_count = len(result_data)
        shown = result_data[:20]
        detail = json.dumps(shown, ensure_ascii=False, default=str)
        if row_count > 20:
            detail += f"（共 {row_count} 行，此处仅展示前 20 行）"
    else:
        row_count = 1
        detail = json.dumps(result_data, ensure_ascii=False, default=str)

    sql_text = f"，SQL：{sql}" if sql else ""
    return (
        f"查询成功，返回 {row_count} 行结果{sql_text}。"
        f"数据明细：{detail}。请基于以上真实数值组织回答，不得编造。"
    )
