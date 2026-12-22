"""固定与模型策略共用同一个请求内证据账本。"""

import asyncio
import os
import re
import time
from decimal import Decimal as D

from sqlalchemy import text

from app.core import observability as obs
from app.services.jd_agent import AgentLoop, Tools, dumps, old, rag, snapshot
from app.services.jd_periods import (
    FACTORS,
    LABELS,
    aggregate,
    analyze_contribution,
    compare_periods,
    decompose_sales,
    parse,
)

COMPARE = "compare_periods"
SPLIT = "decompose_sales"
GROUP = "analyze_contribution"
NAMES = {
    COMPARE: "两期核对",
    SPLIT: "因素拆解",
    GROUP: "群体贡献",
    "rank_groups": "组间排序",
    "filter_scope": "范围复核",
    "get_metric_definition": "指标定义",
    "request_clarification": "追问",
}


def number(n):
    return f"{n:+,.2f}" if n is not None else "不可算"


def pct(n):
    return f"{n:+.2%}" if n is not None else "基数为零，不计算比例"


def scope_name(scope):
    return " · ".join(LABELS[k][v] for k, v in scope.items()) or "整体"


class Analysis(Tools):
    limit = 6
    require_comparison = True
    prompt = """你是经营分析助手。时间和范围已由服务端锁定。先核对用户前提，基于实际工具证据选择下一动作，信息足够即结束。解释变化要量化订单量和客单价的作用，按需深入明显的因素，优先查用户点名的群体。仅验证方向时不多查。语义为 S成交额 O订单 B买家 Q件数 A客单价。不要推断因果或伪造数值。最后用简短中文概括证据。"""

    def __init__(self, q, strategy):
        super().__init__(q)
        self.strategy = strategy
        self.spec = {}
        self.sql = []
        self.records = []
        self.tc = None
        self.batch = None
        self.errors = 0
        self.last_invalid_round = None
        self.warning = ""
        self.complete = False
        self.models = 0
        self.no_group = any(
            x in self.q for x in ("不做群体分组", "不分组", "无需分组", "不要分组")
        )
        self.brief = (
            any(w in self.q for w in ("只报", "仅报", "只给出", "仅给出"))
            and "金额" in self.q
            and "贡献" not in self.q
            and "率" not in self.q
        )
        self.deep = "下钻" in self.q or "深挖" in self.q

    def begin(self, tc, n):
        self.tc = tc.id
        self.log("call", id=tc.id, name=tc.function.name, round=n)

    def decision(self, response, n):
        self.models += 1
        super().decision(response, n)

    def filled(self, id, result):
        self.log("filled", id=id)

    def needs_evidence(self):
        if self.warning:
            return False
        if not self.cache:
            return True
        if self.spec["explain"] and "sales" not in self.cache:
            return True
        if self.deep and not ({"orders", "aov"} & self.cache.keys()):
            return True
        return any(k not in self.cache for k in self.spec["dims"])

    def available_tools(self, missing):
        def tool(name, desc, key=None, values=None):
            prop = {} if not key else {key: dict(type="string", enum=values)}
            if key:
                prop["ref"] = dict(
                    type="string", enum=[self.cache["total"]["evidence_id"]]
                )
            return dict(
                type="function",
                function=dict(
                    name=name,
                    description=desc,
                    parameters=dict(
                        type="object",
                        properties=prop,
                        required=list(prop),
                        additionalProperties=False,
                    ),
                ),
            )

        if not self.cache:
            return [
                tool(
                    COMPARE,
                    "查询本次指定两期的成交额、订单、人数、件数与客单价。无参数。",
                )
            ]
        options = []
        factors = [k for k in FACTORS if k not in self.cache]
        dims = [
            k
            for k in LABELS
            if k not in self.spec["scope"]
            and k not in self.cache
            and (k in ("ownership", "plus") or k in self.spec["dims"])
        ]
        # orders、aov 的单位不是元。必须先拥有 sales 才能解释下层贡献。
        if "sales" not in self.cache:
            factors = ["sales"]
        if missing:
            factors = (
                ["sales"] if self.spec["explain"] and "sales" not in self.cache else []
            )
            if (
                self.deep
                and "sales" in self.cache
                and not ({"orders", "aov"} & self.cache.keys())
            ):
                factors = ["orders", "aov"]
            dims = [d for d in dims if d in self.spec["dims"]]
        if self.no_group:
            dims = []
        if factors:
            options.append(
                tool(
                    SPLIT,
                    "仅用 sales 一次同时计算订单量和客单价对销售额的两项贡献。"
                    if factors == ["sales"]
                    else "orders 拆订单，aov 拆客单价。",
                    "factor",
                    factors,
                )
            )
        if dims:
            options.append(
                tool(
                    GROUP,
                    "ownership 看自营与第三方，plus 看会员身份，city 城市等级，level 用户等级。",
                    "dimension",
                    dims,
                )
            )
        return options

    @obs.tool
    async def dispatch(self, name, args):
        if self.calls >= self.limit or self.errors >= 2:
            raise ValueError("budget")
        self.calls += 1
        started = time.monotonic()
        before = len(self.sql)
        status = "ok"
        key = None
        metrics = None
        warnings = []
        hit = False
        ref = self.cache.get("total", {}).get("evidence_id")
        if name == COMPARE and args == {}:
            key = "total"
        elif name in (SPLIT, GROUP) and ref and isinstance(args, dict):
            field = "factor" if name == SPLIT else "dimension"
            value = args.get(field)
            if (
                isinstance(value, str)
                and args == {field: value, "ref": ref}
                and value in (FACTORS if name == SPLIT else LABELS)
                and not (name == GROUP and self.no_group)
                and value not in self.spec["scope"]
                and (value not in ("orders", "aov") or "sales" in self.cache)
            ):
                key = value
        try:
            if not key:
                status = "invalid_input"
                # 一轮模型可能同时发出多个错误参数，收到错误回填后才算有过修正机会。
                if self.strategy != "agent" or self.last_invalid_round != self.models:
                    self.errors += 1
                    self.last_invalid_round = self.models
                warnings.append("请检查本轮引用、枚举及已限定的范围。")
            elif key in self.cache:
                hit = True
                metrics = self.cache[key]["metrics"]
                warnings = self.cache[key]["warnings"]
            elif key == "total":
                metrics = await compare_periods(self)
                if not metrics:
                    self.warning = "有周期没有匹配记录，不能按零销售额处理。"
                elif metrics["rate"] is None:
                    warnings.append("基期为零，不计算变化率。")
            elif name == SPLIT:
                metrics = decompose_sales(self.cache["total"]["metrics"]["pair"], key)
                if not metrics:
                    warnings.append("分母为零，跳过该层。")
            else:
                groups = {}
                for row in await aggregate(self, key):
                    label = LABELS[key].get(str(row["grp"]), "未知")
                    values = groups.setdefault(label, [None, None])
                    i = row["period_id"]
                    values[i] = (values[i] or D(0)) + D(str(row["S"]))
                for values in groups.values():
                    for i, v in enumerate(values):
                        if v is None:
                            if not self.complete:
                                raise ArithmeticError
                            values[i] = D(0)
                metrics = analyze_contribution(
                    self.cache["total"]["metrics"]["pair"], groups
                )
            if metrics is None and status == "ok":
                status = "no_data"
        except Exception as exc:
            status = "error"
            self.warning = "计算或对账失败，未完成部分不作结论。"
            warnings.append(type(exc).__name__)
        reply = dict(
            status=status,
            evidence_id=self.cache[key]["evidence_id"]
            if hit
            else self.id[:12] + f"-{self.calls}",
            periods=self.spec["periods"],
            scope=self.spec["scope"],
            metrics=metrics,
            warnings=warnings,
            elapsed_ms=round((time.monotonic() - started) * 1000),
        )
        if status == "ok":
            self.cache[key] = reply
        if self.warning:
            reply["warnings"].append(self.warning)
        self.records.append(
            dict(
                tool=name,
                call_id=self.tc,
                key=key,
                ref=ref if name != COMPARE else None,
                cached=hit,
                sql_count=len(self.sql) - before,
                remaining=self.limit - self.calls,
                **reply,
            )
        )
        return dumps(reply)

    async def fixed(self):
        await self.dispatch(COMPARE, {})
        if self.warning:
            return
        ref = self.cache["total"]["evidence_id"]
        dims = self.spec["dims"].copy()
        if self.spec["explain"]:
            await self.dispatch(SPLIT, dict(factor="sales", ref=ref))
            if "sales" in self.cache:
                left, right = map(abs, self.cache["sales"]["metrics"]["items"].values())
                for k, needed in [("orders", left >= right), ("aov", right >= left)]:
                    if needed:
                        await self.dispatch(SPLIT, dict(factor=k, ref=ref))
            if not dims:
                dims = [k for k in LABELS if k not in self.spec["scope"]][:1]
        for k in [] if self.no_group else dims:
            if not self.warning:
                await self.dispatch(GROUP, dict(dimension=k, ref=ref))

    async def agent(self):
        loop = AgentLoop()
        loop.client = loop.client.with_options(timeout=28, max_retries=0)
        self.prompt += "\n任务条件：" + dumps(self.spec)
        if self.deep:
            self.prompt += "下钻时根据sales证据中两项贡献的绝对值选择。订单量对应orders，客单价对应aov。不要同时选择两项，除非贡献相等。"
        try:
            async for e in loop.run(self.q, self, None):
                if e["type"] == "error":
                    self.warning = "模型调用失败，仅展示已核对信息。"
                if e["type"] == "tool_result" and (
                    self.warning
                    or self.calls >= self.limit
                    or self.errors >= 2
                    or not self.available_tools(False)
                    # 明确要求的证据齐备时结束，开放解释题仍允许继续探索。
                    or (
                        self.early_stop
                        and not self.needs_evidence()
                        and (
                            not self.spec["explain"]
                            or self.no_group
                            or self.spec["dims"]
                        )
                    )
                ):
                    # 原循环在完成当前工具的消息回填后停止。
                    self.stop = True

        finally:
            await loop.client.close()

    def render(self):
        if "total" not in self.cache:
            return self.warning or "未取得有效比较证据，请重试。", []
        m = self.cache["total"]["metrics"]
        a, b = m["pair"]
        delta = m["delta"]
        lines = [
            f"{scope_name(self.spec['scope'])} · 销售额{'增长' if delta > 0 else '下降' if delta < 0 else '持平'} {abs(delta):,.2f} 元（{pct(m['rate'])}），订单量变化 {int(b['O'] - a['O']):+,} 单。"
        ]
        if self.brief:
            direction = "增长" if delta > 0 else "下降" if delta < 0 else "持平"
            return f"销售额{direction} {abs(delta):,.2f} 元。", [
                {"变化金额（元）": str(delta)}
            ]
        if delta >= 0 and any(
            w in self.q for w in ("销售额也下降", "销售额下降", "少卖", "下跌", "掉了")
        ):
            lines.insert(0, "销售额实际没有下降。")
        if delta <= 0 and any(w in self.q for w in ("销售额增长", "多卖", "上涨")):
            lines.insert(0, "销售额实际没有增长。")
        rows = []
        for title, (left, right), x in zip(
            ["基期", "本期"], self.spec["periods"], [a, b]
        ):
            rows.append(
                {
                    "周期": f"{title} 3月{left}–{right}日",
                    "销售额（元）": f"{x['S']:,.2f}",
                    "订单量": int(x["O"]),
                    "购买人数": int(x["B"]),
                    "含赠品件数": int(x["Q"]),
                    "客单价（元）": f"{x['A']:,.2f}"
                    if x["A"] is not None
                    else "不可算",
                }
            )
        for k in FACTORS:
            if k in self.cache:
                part = self.cache[k]["metrics"]
                items = part["items"]
                lines.append(
                    "、".join(
                        f"{label}贡献 {number(v)} {part['unit']}"
                        for label, v in items.items()
                    )
                    + (
                        "，两项相互抵消。"
                        if min(items.values()) < 0 < max(items.values())
                        else "。"
                    )
                )
                if (
                    k == "sales"
                    and "贡献" in self.q
                    and re.search(
                        r"谁|哪(?:一)?(?:项|个|种|方)|孰大|贡献(?:的)?绝对值更大|主因",
                        self.q,
                    )
                ):
                    order, price = map(abs, items.values())
                    lines.append(
                        "两项贡献相等。"
                        if order == price
                        else ("订单量" if order > price else "客单价")
                        + "贡献更大（按绝对金额）。"
                    )
        compare_rates = any(
            w in self.q for w in ("降幅", "增幅", "组内变化率", "组内环比")
        )
        for k in LABELS:
            if k in self.cache:
                for i, item in enumerate(self.cache[k]["metrics"]):
                    label = (
                        "主要贡献"
                        if i == 0 and item["direction"] == "同向"
                        else item["direction"]
                    )
                    share = (
                        f"，净贡献率 {item['share']:.2%}"
                        if item["share"] is not None
                        else ""
                    )
                    if compare_rates:
                        share += "，组内变化率 " + pct(item["growth"])
                    lines.append(
                        f"{label} · {item['group']} {number(item['delta'])} 元{share}。"
                    )
                if compare_rates and "降幅" in self.q:
                    # 只比较有正基数、确实下降的群体。并列时保留所有组。
                    falling = [
                        x
                        for x in self.cache[k]["metrics"]
                        if x["base"] > 0 and x["delta"] < 0
                    ]
                    if falling:

                        def leaders(field):
                            lowest = min(x[field] for x in falling)
                            return "、".join(
                                x["group"] for x in falling if x[field] == lowest
                            )

                        lines.append(
                            f"{leaders('delta')}减少金额更大，{leaders('growth')}降幅更大。"
                        )
        if "广告" in self.q:
            lines.append("数据未提供广告投入，不能判断销售变化是否由广告预算造成。")
        if "plus" in self.cache or "plus" in self.spec["scope"]:
            lines.append("PLUS 为2月28日档案快照，不同维度不可相加。")
        lines.append("含赠品，未扣退款。贡献为算术分摊，不能证明因果。")
        if any(x["status"] == "no_data" for x in self.records):
            lines.append("存在零分母，相应拆解已跳过。")
        if self.calls >= self.limit and self.needs_evidence():
            lines.append(f"已达{self.limit}次工具调用上限。")
        if self.warning or self.needs_evidence():
            lines.append(self.warning or "部分要求缺少证据，未完成全部分析。")
        return "\n".join(lines), rows


async def stream_analysis(q, history, strategy=None):
    strategy = strategy or os.getenv("JD_ANALYSIS_STRATEGY", "agent")
    from app.services.jd_explore import Explore, extended

    t = (Explore if extended(q) else Analysis)(q, strategy)

    def send(**kw):
        return old.AgentService._sse(dict(request_id=t.id, **kw))

    yield send(type="progress", step="核对两期及贡献", status="running")
    try:
        with obs.span("plan", "解析周期、范围与任务条件") as node:
            t.spec = (
                t.prepare(q, history) if isinstance(t, Explore) else parse(q, history)
            )
            if node:
                node["data"]["plan"] = t.spec
        t.route("clarify" if t.spec.get("clarify") else "analysis", "periods")
    except (TypeError, ValueError, KeyError) as exc:
        t.route(
            "unsupported"
            if str(exc).startswith(("当前分析只支持", "当前数据未提供"))
            or rag.boundary(q) == "unsupported"
            else "clarify",
            "periods",
        )
        t.warning = (
            str(exc)
            if isinstance(exc, ValueError)
            and str(exc).startswith(("请", "当前", "仅", "范围"))
            else "请重新明确两个日期范围。"
        )
    else:
        try:
            async with (
                asyncio.timeout(95),
                old.dw_mysql_client_manager.session_factory() as session,
            ):
                t.session = session
                t.batch, _ = await snapshot(session)
                if isinstance(t, Explore) and t.spec.get("clarify"):
                    await t.dispatch("request_clarification", {})
                elif strategy == "fixed":
                    await t.fixed()
                elif strategy == "agent":
                    await t.agent()
                else:
                    raise ValueError
        except Exception as exc:
            t.warning = f"分析中止（{type(exc).__name__}），仅展示已验证部分。"
    with obs.span("verify", "核验证据与生成回答"):
        answer, rows = t.render()
    trace = dict(
        task_id=t.id,
        strategy=strategy,
        batch=t.batch,
        spec=t.spec,
        model=t.model if strategy == "agent" and t.models else None,
        status="invalid_input"
        if not t.spec or t.spec.get("clarify")
        else "no_data"
        if not rows and any(x["status"] == "no_data" for x in t.records)
        else "error"
        if not rows
        else "partial"
        if t.warning or t.needs_evidence()
        else "ok",
        model_calls=t.models,
        model_attempts=t.models + sum(e["event"] == "model_error" for e in t.events),
        tool_count=t.calls,
        metadata_reads=int(t.batch is not None),
        sql_count=len(t.sql),
        sql=t.sql,
        events=t.events,
        tools=t.records,
        answer=answer,
        elapsed_ms=round(1000 * (time.monotonic() - t.start)),
    )
    obs.update(
        status=trace["status"],
        strategy=strategy,
        batch=t.batch,
        plan=t.spec,
        warning=t.warning,
        gate=getattr(t, "gate", ""),
    )
    yield send(
        type="progress",
        step="核对两期及贡献",
        status="success" if trace["status"] == "ok" else "error",
    )
    if rows:
        sql = ";\n".join(
            str(
                text(x["sql"])
                .bindparams(**x["params"])
                .compile(compile_kwargs={"literal_binds": True})
            )
            for x in t.sql
        )
        names = {
            "total": "成交额与量价",
            "sales": "订单量与客单价",
            "orders": "购买人数与频次",
            "aov": "件单量与件均价",
            "ownership": "经营归属",
            "plus": "会员身份",
            "level": "用户等级",
            "city": "城市等级",
            "rank": "金额排序",
            "filter": "限定群体",
            "definition": "指标口径",
        }
        steps = [
            f"{NAMES.get(x['tool'], '工具')} · {names.get(x['key'], '参数校验')} · {'复用' if x['cached'] else '已核对' if x['status'] == 'ok' else x['status']} · {x['elapsed_ms']} ms · {x['evidence_id']}"
            for x in t.records
        ]
        yield send(
            type="insight",
            sql=sql,
            keywords=[],
            columns=[],
            metrics=[],
            tables=[],
            values=[],
            analysis=steps,
            # 各层贡献使用该步的原始范围。只发布已核对的展示字段，保留简答模式。
            result_scope=scope_name(t.spec["scope"]),
            contributions=[
                {
                    "scope": scope_name(r["scope"]),
                    "dimension": names[r["key"]],
                    "groups": [
                        {
                            "label": item["group"],
                            "amount": number(item["delta"]),
                            "share": pct(item["share"])
                            if item["share"] is not None
                            else "—",
                        }
                        for item in r["metrics"]
                    ],
                }
                for r in t.records
                if not t.brief
                and r["tool"] == GROUP
                and r["status"] == "ok"
                and not r["cached"]
            ],
            period_task=t.spec,
        )
        if not t.brief:
            yield send(type="result", data=rows)
    yield send(type="answer", content=answer)
