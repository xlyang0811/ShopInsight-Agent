"""京东单区间经营分析。明确双期任务仍交给 jd_periods。"""

import re
import uuid
from datetime import date, timedelta
from decimal import Decimal as D
from statistics import median

from sqlalchemy import text

from app.agent.jd_graph import old, rag, snapshot
from app.core import observability as obs
from app.services.jd_periods import (
    RANGE,
    analyze_contribution,
    clean,
    decompose_sales,
    ratio,
)
from app.services.jd_trend import PHASE, TrendAgent, trend_graph

MODES = {
    "trend": ("分段趋势归因", PHASE),
    "repeat": ("区间重复购买", r"复购|重复购买|购买频次分布"),
    "top": ("商品集中度", r"集中度|头部商品|(?:TOP|前)\d+.{0,6}(?:占比|占了|占多少)"),
    "weekday": ("周末与工作日", r"周末|工作日|双休日"),
    "week": ("自然周趋势", r"自然周|每周|按周|周度趋势"),
    "mix": (
        "销售结构",
        r"销售结构|销售额结构|成交额结构|销售额占比|成交额占比|占销售额|占总销售",
    ),
    "outlier": ("异常日期筛查", r"异常|异动"),
    "daily": (
        "区间波动",
        r"波动|趋势|走势|降幅|上涨|拐点|跌幅|涨幅|变化|下滑|下降|增长|下跌|涨得|跌得|增幅|哪(一)?天|为什么|为何|复盘",
    ),
}
DIMS = {
    "归属": ("f.type", {"1": "自营", "2": "第三方"}),
    "会员": ("u.plus", {"0": "非 PLUS", "1": "PLUS"}),
    "城市": ("u.city_level", {}),
    "用户等级": ("u.user_level", {}),
}


def mode_for(question, history):
    q = clean(question)
    windows = list(re.finditer(RANGE, q))
    # 不抢占已有追问、双期比较与普通排名查询。
    if len(windows) > 1 or re.search("同比|环比|上周|上月|另一周期|基期|本期", q):
        return None
    if not windows and history and history[-1].get("period_task") and "月" not in q:
        return None
    if (
        re.search(PHASE, q)
        or (
            re.search("销售额|成交额", q)
            and re.search("驱动|拉动|带动|归因|贡献指标|指标贡献|下钻主因|诊断", q)
        )
    ) and not re.search(
        "自然周|每周|按周|周末|工作日|复购|集中度|异常|异动|单日|哪一天|哪天|最大|最明显",
        q,
    ):
        return "trend"
    for key, (_, pattern) in MODES.items():
        if key != "trend" and re.search(pattern, q):
            if key in ("daily", "outlier") and not re.search(
                "销售|成交额|卖|波动|异常|趋势|复盘", q
            ):
                return None
            if (
                key == "daily"
                and re.search(
                    "原因|为什么|为何|造成|贡献|拆解|下钻|归因|驱动|复盘|影响|主因", q
                )
                and not re.search("哪天|哪一天|最大|最小|最明显|单日|最剧烈", q)
            ):
                return "trend"
            return key
    return None


def plan(question, mode):
    q = clean(question)
    if (
        re.search(r"(?<!\d)(?!2018)\d{4}年|(?<!\d)(?!0?3月)\d{1,2}月", q)
        or rag.boundary(q) == "unsupported"
        or re.search("去年|今年|昨天|今天|最近|上个月|留存|新客|老客|转化|促销效果", q)
    ):
        raise ValueError(
            "当前仅支持 2018 年 3 月的交易指标，无法验证跨月表现或外部原因。"
        )
    match = re.search(RANGE, q)
    if match:
        a, b = map(int, (match[1], match[2] or match[1]))
    elif re.search("3月|全月|本月|整月", q) and not re.search(
        r"月初|月中|月底|旬|第.周|月\d", q
    ):
        a, b = 1, 31
    else:
        raise ValueError(
            "请给出 3 月内的日期范围，例如“3月1日至8日销售额波动分析”或“3月全月复购率”。"
        )
    if not 1 <= a <= b <= 31:
        raise ValueError("请使用 2018 年 3 月 1 至 31 日内的有效闭区间。")
    if mode == "trend" and re.search(
        "所有拐点|逐个拐点|全部拐点|每一次波动|每一段涨跌|所有波段", q
    ):
        raise ValueError(
            "当前支持按主要峰谷划分至多两个阶段。可以缩短日期范围查看局部变化。"
        )
    if mode in ("daily", "outlier", "trend") and a == b:
        raise ValueError("分析波动至少需要两天，请提供一个连续区间。")
    if re.search(
        r"品牌|城市等级\d|用户等级\d|第一季度|小时|时段|SKU[编号]|客单价占比", q
    ):
        raise ValueError(
            "当前区间分析不支持该细分条件。可查询整体、自营、第三方或 PLUS 人群，商品集中度按 SKU 统计。"
        )
    if (
        mode in ("daily", "trend", "week", "weekday", "outlier", "mix", "top")
        and re.search("订单量|订单数|销量|客单价|购买人数|用户数", q)
        and not re.search("销售额|成交额|指标贡献", q)
    ):
        raise ValueError(
            "此模式以销售额为主指标。可改问“3月每天的订单量”或“3月销售额波动原因”。"
        )
    if mode == "trend" and re.search(
        "消费能力|普通会员|一线城市|二线城市|三线城市|[一二三四五]级城市|(?:如果|若).*(?:则|就|超过|大于|小于|高于|低于|%|才)|否则",
        q,
    ):
        raise ValueError(
            "分段归因暂不支持此筛选或条件分支，可按经营归属、会员身份、城市等级或用户等级拆解。"
        )
    if mode not in ("mix", "trend") and re.search(
        "城市|用户等级|消费能力|普通会员|非PLUS.*PLUS|PLUS.*非PLUS", q
    ):
        raise ValueError(
            "当前模式支持整体或单独筛选自营、第三方、PLUS、非 PLUS。分组占比可问“3月各城市等级销售额占比”。"
        )
    if mode == "mix" and (
        sum(bool(re.search(key, q)) for key in ("会员|PLUS", "城市", "用户等级")) > 1
        or re.search("消费能力|SKU|商品占比", q)
    ):
        raise ValueError(
            "销售结构请指定经营归属、PLUS 身份、城市等级或用户等级中的一个维度。"
        )
    scope = {}
    if mode != "mix":
        if ("自营" in q) != ("第三方" in q):
            scope["ownership"] = "1" if "自营" in q else "2"
        if "PLUS" in q and "PLUS" not in q.replace("非PLUS", ""):
            scope["plus"] = "0"
        elif "PLUS" in q and "非PLUS" not in q:
            scope["plus"] = "1"
        if re.search(
            "自营.*第三方|第三方.*自营|非PLUS.*PLUS|PLUS.*非PLUS", q
        ) and mode not in ("daily", "outlier", "trend"):
            raise ValueError("请分别指定一个群体，或改问“3月自营与第三方销售额占比”。")
    if (
        mode == "mix"
        and re.search("自营|第三方|经营归属", q)
        and re.search("会员|PLUS|城市|用户等级", q)
    ):
        raise ValueError("请一次选择一个结构维度，例如经营归属或会员身份。")
    dim = next((k for k in DIMS if k in q), "会员" if "PLUS" in q else "归属")
    n = re.search(r"(?:TOP|前)(\d+)", q)
    limit = int(n[1]) if n else 10
    if not 1 <= limit <= 100:
        raise ValueError("商品集中度支持 Top 1 至 Top 100。")
    return a, b, scope, dim, limit


def money(value):
    return f"{value:,.2f}"


def percent(value, total):
    return f"{value / total:.2%}" if total else "不可计算"


def daily_analysis(rows, mode, q):
    days = [int(r["grp"]) for r in rows]
    sales = [D(str(r["S"])) for r in rows]
    delta = [v - u for u, v in zip(sales, sales[1:])]
    table = [
        {
            "日期": f"03/{day:02d}",
            "销售额（元）": float(sales[i]),
            "订单量": int(r["O"]),
            "较前日（元）": float(delta[i - 1]) if i else None,
        }
        for i, (day, r) in enumerate(zip(days, rows))
    ]
    lines = [
        f"首末日销售额 {money(sales[0])} → {money(sales[-1])} 元，变化 {money(sales[-1] - sales[0])} 元。",
        f"峰值 3月{days[sales.index(max(sales))]}日 {money(max(sales))} 元，低点 3月{days[sales.index(min(sales))]}日 {money(min(sales))} 元。",
    ]
    if mode == "trend":
        return [], table, None
    # 异常定义为相邻日差额偏离中位数，短样本不打异常标签。
    if mode == "outlier":
        center = median(delta)
        mad = median(abs(v - center) for v in delta)
        if len(delta) < 7 or not mad:
            lines.append("至少需要 7 个日差额且绝对中位差非零，当前不判定异常。")
        else:
            abnormal = [
                f"3月{days[i + 1]}日"
                for i, v in enumerate(delta)
                if abs(v - center) > D("3.5") * D("1.4826") * mad
            ]
            lines.append(
                "日差额偏离中位数超过 3.5 × 1.4826 × MAD 的候选异常日："
                + ("、".join(abnormal) or "无")
                + "。仅作短期筛查。"
            )
    decline = bool(re.search("下跌|下降|下滑|跌幅|跌得|降幅", q))
    growth = bool(re.search("上涨|增长|涨幅|涨得|增幅", q))
    rate = bool(re.search("幅|增长率|百分比", q))
    candidates = [
        (i, v / sales[i] if rate else v)
        for i, v in enumerate(delta)
        if not rate or sales[i] > 0
    ]
    if decline != growth:
        candidates = [(i, v) for i, v in candidates if (v < 0 if decline else v > 0)]
    if not candidates:
        return lines + ["未找到符合条件的相邻日期。"], table, None
    i, _ = max(candidates, key=lambda x: abs(x[1]))
    if not delta[i]:
        return lines + ["各日成交额持平。"], table, None
    pair = []
    for row in rows[i : i + 2]:
        r = {k: D(str(row[k])) for k in "SOBQ"}
        r["A"] = ratio(r["S"], r["O"])
        pair.append(r)
    split = decompose_sales(pair, "sales")["items"]
    label = (
        "下降"
        if decline and not growth
        else "增长"
        if growth and not decline
        else "变动"
    )
    lines.append(
        f"相邻日{label}{'幅度' if rate else '金额'}最大：3月{days[i]}日 → {days[i + 1]}日，变化 {money(delta[i])} 元（{percent(delta[i], sales[i])}）。"
    )
    lines.append(
        "该日差额拆解："
        + "，".join(f"{k}贡献 {v:+,.2f} 元" for k, v in split.items())
        + "。"
    )
    first, second = split
    if abs(split[first]) != abs(split[second]):
        lines.append(
            f"其中{max(split, key=lambda k: abs(split[k]))}对当日变动的影响更大。"
        )
    # 最大变动只说明一段，补充该日之后到期末的净变化。
    if i + 2 < len(days):
        change = sales[-1] - sales[i + 1]
        verb = "净回升" if change > 0 and delta[i] < 0 else "净变化"
        lines.append(
            f"从3月{days[i + 1]}日到{days[-1]}日，销售额{verb} {change:+,.2f} 元。"
        )
    return lines, table, (days[i], pair)


def summarize(mode, rows, limit):
    if mode == "repeat":
        buyers = sum(int(r["buyers"]) for r in rows)
        repeat = sum(int(r["buyers"]) for r in rows if int(r["grp"]) >= 2)
        return [
            f"{buyers:,} 名买家中 {repeat:,} 人有至少两个不同订单，区间复购率 {percent(repeat, buyers)}。同日多单计入，不能推断跨月留存。"
        ], [
            {
                "区间订单数": "3 单及以上" if r["grp"] == 3 else f"{r['grp']} 单",
                "人数": int(r["buyers"]),
                "销售额（元）": float(r["S"]),
            }
            for r in rows
        ]
    total = sum(r["S"] for r in rows)
    if mode == "top":
        n = min(limit, len(rows))
        return [
            f"共 {len(rows):,} 个成交 SKU，前 {n} 个销售额占比 {percent(sum(r['S'] for r in rows[:n]), total)}。按成交额降序，同额按匿名编号排序。"
        ], [
            {
                "SKU": r["grp"],
                "销售额（元）": float(r["S"]),
                "占比": percent(r["S"], total),
            }
            for r in rows[:n]
        ]
    if mode == "mix":
        return [
            "、".join(f"{r['grp']}占 {percent(r['S'], total)}" for r in rows) + "。"
        ], [
            {
                "类别": r["grp"],
                "销售额（元）": float(r["S"]),
                "成交额占比": percent(r["S"], total),
            }
            for r in rows
        ]
    grouped = {}
    for row in rows:
        day = date(2018, 3, int(row["grp"]))
        key = (
            ("周末" if day.weekday() >= 5 else "工作日")
            if mode == "weekday"
            else day.day - day.weekday()
        )
        grouped.setdefault(key, []).append(row["S"])
    table = []
    for k, values in grouped.items():
        if mode == "week" and len(values) != 7:
            continue
        table.append(
            {
                "时间": k if mode == "weekday" else f"3月{k}–{k + 6}日",
                "天数": len(values),
                "日均成交额（元）": round(float(sum(values) / len(values)), 2),
                "销售额（元）": float(sum(values)),
            }
        )
    if not table:
        raise ValueError("该区间没有完整的周一至周日，请扩大日期范围。")
    note = (
        "按周一至周五和周六日划分，未调整法定调休。"
        if mode == "weekday"
        else "只统计完整自然周，排除两端不足一周的日期。"
    )
    if len(table) < 2:
        return [note + "只有一组可用，无法比较。"], table
    high = max(table, key=lambda x: x["日均成交额（元）"])
    return [
        note + f"{high['时间']} 日均最高，为 {money(high['日均成交额（元）'])} 元。",
        "，".join(f"{r['时间']} 日均 {money(r['日均成交额（元）'])} 元" for r in table)
        + "。",
    ], table


async def stream_window(question, mode):
    rid = uuid.uuid4().hex
    label = MODES[mode][0]

    def send(**kw):
        return old.AgentService._sse(dict(request_id=rid, **kw))

    obs.update(strategy="window", intent=mode)
    yield send(type="progress", step=label, status="running")
    try:
        a, b, scope, dim, limit = plan(question, mode)
        params = {
            "start": date(2018, 3, a),
            "end": date(2018, 3, b) + timedelta(days=1),
            **scope,
        }
        join = (
            " LEFT JOIN shopkeeper_jd.v_dim_user u ON u.user_ID=f.user_ID"
            if "plus" in scope or (mode == "mix" and dim != "归属")
            else ""
        )
        where = "f.order_date>=:start AND f.order_date<:end"
        if "ownership" in scope:
            where += " AND f.type=:ownership"
        if "plus" in scope:
            where += " AND u.plus=:plus"
        amount = "SUM(CAST(f.line_amount AS DECIMAL(24,4)))"
        source = " FROM shopkeeper_jd.v_fact_order_item f" + join + " WHERE " + where
        # 只接受预定义分组表达式。用户输入的日期与筛选值全部绑定。
        key = {"top": "f.sku_ID", "mix": DIMS[dim][0]}.get(mode, "DAY(f.order_date)")
        sql = (
            f"SELECT /*+ MAX_EXECUTION_TIME(15000) */ {key} grp,{amount} S, COUNT(DISTINCT f.order_ID) O,COUNT(DISTINCT f.user_ID) B,SUM(f.quantity) Q"
            + source
            + " GROUP BY 1 ORDER BY "
            + ("S DESC,grp" if mode in ("top", "mix") else "grp")
        )
        if mode == "repeat":
            sql = (
                f"SELECT /*+ MAX_EXECUTION_TIME(15000) */ LEAST(n,3) grp,COUNT(*) buyers,SUM(s) S FROM (SELECT f.user_ID, COUNT(DISTINCT f.order_ID) n,{amount} s"
                + source
                + " GROUP BY f.user_ID) t GROUP BY 1 ORDER BY 1"
            )
        statements = []
        steps = []
        async with old.dw_mysql_client_manager.session_factory() as session:
            batch, _ = await snapshot(session)
            obs.update(batch=batch, plan=dict(mode=mode, start=a, end=b, scope=scope))

            async def fetch(name, statement, args):
                with obs.span("tool", name, origin="server"):
                    with obs.span("sql", name, sql=statement, params=args) as node:
                        result = (
                            (await session.execute(text(statement), args))
                            .mappings()
                            .all()
                        )
                        if node:
                            node["data"]["rows"] = len(result)
                    statements.append(
                        str(
                            text(statement)
                            .bindparams(**args)
                            .compile(compile_kwargs={"literal_binds": True})
                        )
                    )
                    steps.append(name + " · 已查询 · " + str(len(result)) + " 行")
                    return [dict(r) for r in result]

            rows = await fetch(label, sql, params)
            if not rows:
                raise ValueError("所选范围没有交易数据。")
            if mode == "mix":
                for r in rows:
                    val = str(r["grp"])
                    r["grp"] = DIMS[dim][1].get(
                        val,
                        "未知"
                        if val in ("None", "-99") or dim in ("归属", "会员")
                        else dim + val,
                    )
            if mode not in ("mix", "top", "repeat") and len(rows) != b - a + 1:
                raise ValueError("此范围存在缺少交易记录的日期，无法连续比较。")
            if mode in ("daily", "outlier", "trend"):
                lines, table, event = daily_analysis(rows, mode, clean(question))
                if mode == "trend":
                    obs.update(strategy="agent", route="LangGraph + AgentLoop")
                    task = TrendAgent(clean(question), session, scope)
                    yield send(
                        type="progress", step="核验走势与阶段贡献", status="running"
                    )
                    result = await trend_graph.ainvoke(dict(task=task, rows=rows))
                    lines = result["lines"]
                    steps.extend(result["steps"])
                    for leg, _ in task.legs.values():
                        for stmt in leg.sql:
                            statements.append(
                                str(
                                    text(stmt["sql"])
                                    .bindparams(**stmt["params"])
                                    .compile(compile_kwargs={"literal_binds": True})
                                )
                            )
                    yield send(
                        type="progress", step="核验走势与阶段贡献", status="success"
                    )
                if event and "ownership" not in scope:
                    day, pair = event
                    args = dict(
                        params,
                        start=date(2018, 3, day),
                        end=date(2018, 3, day) + timedelta(days=2),
                    )
                    parts = await fetch(
                        "关键日经营归属",
                        f"SELECT /*+ MAX_EXECUTION_TIME(15000) */ DAY(f.order_date) d,f.type grp,{amount} S"
                        + source
                        + " GROUP BY 1,2",
                        args,
                    )
                    groups = {}
                    for part in parts:
                        k = DIMS["归属"][1].get(str(part["grp"]), "未知")
                        groups.setdefault(k, [D(0), D(0)])[part["d"] - day] += part["S"]
                    items = analyze_contribution(pair, groups)
                    lines.append(
                        "按经营归属拆解："
                        + "，".join(
                            f"{x['group']} {x['delta']:+,.2f} 元" for x in items
                        )
                        + "。"
                    )
                lines.append(
                    (
                        "各阶段按端点日比较，"
                        if mode == "trend"
                        else "拆解针对选中的相邻两日，"
                    )
                    + "各层贡献不能重复相加。数据无法确认促销、流量等因果关系。"
                )
            else:
                lines, table = summarize(mode, rows, limit)
        suffix = " · ".join(
            DIMS["归属" if k == "ownership" else "会员"][1][v] for k, v in scope.items()
        )
        answer = (
            " · ".join(filter(None, [f"3月{a}–{b}日", label, suffix]))
            + "\n"
            + "\n".join(lines)
            + "\n成交额含赠品，未扣退款。"
        )
        yield send(type="progress", step=label, status="success")
        yield send(
            type="insight",
            analysis=steps,
            window_mode=label,
            window_task=dict(start=a, end=b, scope=scope)
            if mode in ("daily", "trend", "outlier")
            else None,
            sql=";\n".join(statements),
            keywords=[],
            columns=[],
            metrics=[],
            tables=[],
            values=[],
        )
        yield send(type="result", data=table)
        yield send(type="answer", content=answer)
    except ValueError as exc:
        obs.update(intent="clarify")
        yield send(type="progress", step=label, status="error")
        yield send(type="answer", content=str(exc))
    except Exception:
        yield send(
            type="error",
            message="区间查询未通过执行或数据核验，请检查数据服务与查询条件。",
        )
