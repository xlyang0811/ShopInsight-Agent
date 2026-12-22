"""京东专用子图。每次工具执行使用独立只读快照，计划只能引用已发布字段。"""

import re
from decimal import Decimal
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from sqlalchemy import text

from app.core import observability as obs
from app.scripts.jd import jd_rag as rag
from app.services import jd_query as old

DIMS = {**old.DIMS, "会员身份": old.U + ".plus"}
# 派生指标仅引用现有指标依赖，不改变阶段 3 已发布的向量索引。
EXTRA = {
    "购买频次": ("订单数", "成交用户数"),
    "件单量": ("销量", "订单数"),
    "件均价": ("商品成交额", "销量"),
}
BASE = {
    "商品成交额": "SUM(f.line_amount)",
    "销量": "SUM(f.quantity)",
    "订单数": "COUNT(DISTINCT f.order_ID)",
    "成交用户数": "COUNT(DISTINCT f.user_ID)",
}
EXPR = {
    **old.METRICS,
    **{k: f"ROUND({BASE[a]}/NULLIF({BASE[b]},0),4)" for k, (a, b) in EXTRA.items()},
}
UNITS = {
    "商品成交额": "元",
    "客单价": "元/单",
    "件均价": "元/件",
    "购买频次": "单/人",
    "件单量": "件/单",
    "销量": "件",
    "订单数": "单",
    "成交用户数": "人",
    "成交商品数": "种",
}
SCOPE = "京东数据仅覆盖 2018 年 3 月单个匿名品类，无法回答该问题。"
ASK = "请明确 2018 年 3 月内的日期、指标及分组条件。"


class State(TypedDict, total=False):
    request_id: str
    tool_call_id: str
    question: str
    session: object
    batch: str
    version: str
    ctx: dict
    window: tuple
    plan: old.Plan
    expected: old.Plan
    source: str
    corrections: int
    sql: str
    params: dict
    rows: list
    result: list
    status: str
    reason: str
    truncated: bool


def normalize(q):
    q = re.sub(r"\s+", "", q).replace("–", "至").replace("—", "至")
    q = re.sub(r"(\d+)(?:至|到|-)(\d+)日", r"\1日至\2日", q)
    return (
        q.replace("各卖了多少", "各销售额")
        .replace("及", "和")
        .replace("?", "？")
        .removesuffix("。")
        .replace("多少订单", "订单数")
        .replace("多少买家", "购买人数")
        .replace("总销售额", "销售额")
    )


async def snapshot(session):
    await session.execute(text("START TRANSACTION READ ONLY"))
    batch = (
        await session.execute(text("SELECT * FROM shopkeeper_jd.jd_publish"))
    ).one()[1]
    return batch, rag.published_repos(batch)


async def retrieve(s):
    batch, stores = await snapshot(s["session"])
    if batch != s["batch"]:
        raise RuntimeError("snapshot changed")
    q = normalize(s["question"])
    if rag.boundary(q) == "unsupported":
        return dict(status="unsupported", reason=SCOPE)
    try:
        a, b = old.date_window(q)
        if not 1 <= a <= b <= 31:
            raise ValueError
    except ValueError:
        return dict(status="clarify", reason=ASK)
    search = q
    for k, pair in EXTRA.items():
        search = search.replace(k, "、".join(pair))
    ctx = (await rag.retrieve(search, stores))["result"]
    if ctx["status"] != "ok" or not ctx["metrics"]:
        return dict(status="clarify", reason=ASK)
    return dict(
        ctx=ctx, window=(a, b), version=rag.knowledge_prefix(batch) + "-v5", status="ok"
    )


async def plan(s):
    q = normalize(s["question"])
    ctx = s["ctx"]
    # 分组不等于过滤。两类同时出现时保留未知归属。
    group = None
    if re.search("自营(?:和|与|、)第三方", q):
        group = "交易归属"
        ctx["values"].pop(DIMS[group], None)
        ctx["columns"][DIMS[group]] = "订单归属，1 自营，2 第三方"
        q = re.sub("自营(?:和|与|、)第三方", "交易类型", q)
    elif re.search("按PLUS身份|按会员身份", q, re.I):
        group = "会员身份"
        ctx["columns"][DIMS[group]] = "2018-02-28 PLUS 档案快照"
        ctx["tables"] = sorted(set(ctx["tables"]) | {old.U})
        q = re.sub("按(?:PLUS|会员)身份(?:拆分)?", "", q, flags=re.I)
    a, b = s["window"]
    try:
        derived = [k for k in EXTRA if k in q]
        if derived:
            # 用已验证的基础指标检查剩余条件，拒绝遗漏的过滤词。
            for k in derived:
                x, y = EXTRA[k]
                if not {x, y} <= ctx["metrics"].keys():
                    raise ValueError
                q = q.replace(k, "、".join((x, y)))
        q = (
            q.replace("自营商品的", "自营的")
            .replace("查3月", "3月")
            .replace("查询3月", "3月")
        )
        expected = old.local_plan(q, ctx).model_copy(update={"start": a, "end": b})
        if derived:
            original = normalize(s["question"])
            names = derived.copy()
            for k in expected.metrics:
                if any(w in original for w in [k, *rag.MET[k]["alias"]]):
                    names.append(k)
            names.sort(
                key=lambda k: min(
                    original.index(w)
                    for w in [k, *rag.MET.get(k, {}).get("alias", [])]
                    if w in original
                )
            )
            expected.metrics = names
            ctx["metrics"] = {k: EXPR[k] for k in names}
        if group == "会员身份":
            expected.groups.append(group)
        if group and group not in expected.groups:
            raise ValueError
        if expected.top > 100:
            raise ValueError
    except ValueError:
        # 仅对原版规则未覆盖的普通措辞尝试模型，禁止模型放宽未知筛选。
        if (
            group
            or derived
            or not re.fullmatch(
                r"[请问帮我看一下查统计显示给出京东年月日号至到的总共多少销售额订单数客单价销量买家人、和是有为？0-9]+",
                q,
            )
        ):
            return dict(status="clarify", reason=ASK)
        try:
            candidate, source = await old.resolve(q, ctx)
            plain = re.sub("请问|帮我|看一下|显示|给出|京东|总共|为", "", q)
            expected = old.local_plan(plain, ctx).model_copy(
                update={"start": a, "end": b}
            )
            return dict(plan=candidate, expected=expected, source=source, corrections=0)
        except ValueError:
            return dict(status="clarify", reason=ASK)
    # 明确语法已能无损解析时避免重复调用大模型。外层仍须真实工具决策。
    return dict(plan=expected, expected=expected, source="本地规则", corrections=0)


def validate(s):
    try:
        if s["plan"] != s["expected"]:
            raise ValueError
        params = {}
        sql = old.compile_query(
            s["plan"], s["ctx"], dimensions=DIMS, expressions=EXPR, params=params
        )
        return dict(sql=sql, params=params, status="ok")
    except ValueError, KeyError:
        return dict(status="clarify" if s["corrections"] else "repair", reason=ASK)


def repair(s):
    return dict(plan=s["expected"], corrections=1, source="本地规则校正")


async def execute(s):
    session = s["session"]
    await session.execute(text("EXPLAIN " + s["sql"]), s["params"])
    with obs.span("sql", "京东查询", sql=s["sql"], params=s["params"]) as node:
        rows = (await session.execute(text(s["sql"]), s["params"])).mappings().all()
        if node:
            node["data"]["rows"] = len(rows)
    return dict(rows=[dict(row) for row in rows])


def verify(s):
    p = s["plan"]
    rows = s["rows"]
    if not rows or all(all(r.get(m) is None for m in p.metrics) for r in rows):
        return dict(status="empty", reason="没有匹配记录。")
    if len(rows) > 101 or len({tuple(r.get(g) for g in p.groups) for r in rows}) != len(
        rows
    ):
        raise ValueError("invalid grouping")
    for r in rows:
        if list(r) != p.groups + p.metrics or any(
            m not in UNITS or (r[m] is not None and not Decimal(str(r[m])).is_finite())
            for m in p.metrics
        ):
            raise ValueError("invalid result")
    return dict(
        status="verified",
        result=[
            {k: float(v) if isinstance(v, Decimal) else v for k, v in r.items()}
            for r in rows[:100]
        ],
        truncated=len(rows) > 100,
    )


builder = StateGraph(State)
for name, fn in [
    ("retrieve", retrieve),
    ("make_plan", plan),
    ("validate", validate),
    ("repair", repair),
    ("execute", execute),
    ("verify", verify),
]:
    builder.add_node(name, obs.graph_node(fn))
builder.add_edge(START, "retrieve")
builder.add_conditional_edges(
    "retrieve", lambda s: "make_plan" if s["status"] == "ok" else END
)
builder.add_conditional_edges(
    "make_plan", lambda s: "validate" if s["status"] == "ok" else END
)
builder.add_conditional_edges(
    "validate", lambda s: {"ok": "execute", "repair": "repair"}.get(s["status"], END)
)
builder.add_edge("repair", "validate")
builder.add_edge("execute", "verify")
builder.add_edge("verify", END)
graph = builder.compile()
