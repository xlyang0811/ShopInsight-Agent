"""每个请求独享一个工具适配器。只把已校验的汇总行提供给模型。"""

import asyncio
import json
import os
import re
import time
import uuid
from decimal import Decimal

from app.agent.agent_loop import AgentLoop, app_config
from app.agent.jd_graph import (
    ASK,
    EXTRA,
    SCOPE,
    UNITS,
    graph,
    normalize,
    old,
    rag,
    snapshot,
)
from app.core import observability as obs
from app.core.context import request_id_ctx_var



def dumps(x):
    return json.dumps(x, ensure_ascii=False, default=str)


def schema(name, description, choices):
    return dict(
        type="function",
        function=dict(
            name=name,
            description=description,
            parameters=dict(
                type="object",
                properties={"intent": dict(type="string", enum=choices)},
                required=["intent"],
                additionalProperties=False,
            ),
        ),
    )


def higher(rows):
    amounts = {str(r["交易归属"]): Decimal(str(r["商品成交额"])) for r in rows}
    return amounts["1"] > amounts["2"]


def render(s):
    plan = s["plan"]
    title = f"2018年3月{plan.start}日至{plan.end}日"
    rows = s["result"]
    labels = {
        "交易归属": {"1": "自营", "2": "第三方"},
        "会员身份": {"1": "PLUS", "0": "非 PLUS"},
    }
    lines = []
    for row in rows[:5]:
        parts = []
        for k, v in row.items():
            if k in plan.groups:
                parts.append(
                    labels.get(k, {}).get(str(v), str(v) if v is not None else "未知")
                )
            elif v is None:
                parts.append(k + "无有效分母或没有匹配数据")
            else:
                n = f"{v:,.2f}" if UNITS[k].startswith("元") else f"{v:,}"
                parts.append(f"{k} {n} {UNITS[k]}")
        lines.append("，".join(parts))
    if len(rows) > 5:
        lines.append("其余见表格。")
    if s["truncated"]:
        lines.append("仅展示前100行。")
    if (
        plan.groups == ["交易归属"]
        and "商品成交额" in plan.metrics
        and not plan.top
        and not s["truncated"]
    ):
        total = sum(Decimal(str(r["商品成交额"])) for r in rows)
        lines.append(f"合计 {total:,.2f} 元")
    if "会员身份" in plan.groups:
        lines.append("会员身份取自 2018-02-28 档案快照。")
    if set(plan.metrics) & {"商品成交额", "销量", "件均价", "件单量", "客单价"}:
        lines.append("含赠品，未扣退款。")
    return title + "，" + "\n".join(lines)


class Tools:
    # 评测器仅在隔离进程中关闭提前收敛，以复现优化前的循环。
    early_stop = True
    prompt = """你是京东2018年3月单品类问数助手。企业用户、一线城市、自营商品、第三方、赠品均为合法筛选条件。支持按PLUS会员身份、用户等级、城市等级、品牌、SKU、商品类型、交易归属、赠品分组或查数，数据源由工具提供。所有统计一律调用execute_sql(main)，未指定日期默认全月，卖了多少默认成交额。口径题只用get_metric，维度定义用get_schema。上周无参照、最好、客均需澄清。拒绝越界。工具自动绑定原问题，不要写SQL。条件查询必须先单独调用main，阅读返回的交易归属1自营和2第三方金额，仅条件成立才下一轮调用followup，否则停止。工具有结果后简短回答，不重复。"""

    def __init__(self, q):
        self.tool_adapter = self
        default_model = app_config.llm.model_name
        self.model = os.getenv("JD_FC_MODEL", default_model)
        self.q = normalize(q)
        self.id = uuid.uuid4().hex
        self.start = time.monotonic()
        self.events = []
        self.cache = {}
        self.calls = 0
        self.results = []
        self.note = ""
        self.definition = bool(re.search("怎么算|如何计算|定义|口径|什么意思", q))
        self.bound = (
            SCOPE
            if rag.boundary(self.q) == "unsupported"
            else ASK
            if rag.boundary(self.q) or "上周" in self.q
            else ""
        )
        self.conditional = re.fullmatch(
            r"查?(3月\d+日?至\d+日)自营(?:和|与)第三方的?销售额[，,]若自营更高[，,]再查该周自营订单量[。？]?",
            self.q,
        )
        self.schemas = [
            schema(
                "execute_sql",
                "查询原问题。main 为首次，followup 为满足条件后的自营订单量",
                ["main", "followup"] if self.conditional else ["main"],
            ),
            schema("get_metric", "原问题指标公式与边界", ["metric"]),
            schema("get_schema", "京东维度含义", ["schema"]),
        ]

    def route(self, intent, source):
        # 首次决策单独记录，避免后续工具纠错覆盖首轮判断。
        if not any(e["event"] == "route" for e in self.events):
            obs.update(intent=intent, route=source, request_id=self.id)
            self.log(
                "route",
                intent=intent,
                source=source,
                http_id=str(request_id_ctx_var.get()),
                task_id=self.id,
            )

    def log(self, event, **kw):
        self.events.append(
            dict(event=event, ms=round(1000 * (time.monotonic() - self.start)), **kw)
        )

    def available_tools(self, missing):
        if not missing:
            return self.schemas
        # 首轮自主决策。缺证据的补救轮只提供能产生所需证据的工具。
        name = "get_metric" if self.definition else "execute_sql"
        return [s for s in self.schemas if s["function"]["name"] == name]

    def needs_evidence(self):
        # 模型可以选择任意合法工具；只在缺乏证据时提醒一次。
        if self.bound or self.results:
            return False
        if self.definition:
            return "metric" not in self.cache
        return not ("schema" in self.cache and re.search("维度|字段|含义", self.q))

    def decision(self, response, n):
        self.log("model", round=n, tokens=getattr(response.usage, "total_tokens", None))

    def begin(self, tc, n):
        self.calls += 1
        self.tc = tc.id
        self.round = n
        self.route(
            {
                "execute_sql": "query",
                "get_metric": "knowledge",
                "get_schema": "knowledge",
            }.get(tc.function.name, "unknown"),
            "model",
        )
        if not tc.id or self.calls > 4:
            raise ValueError("tool budget")
        self.log("call", id=tc.id, name=tc.function.name, round=n)

    def filled(self, id, result):
        self.log("filled", id=id, result=result)
        # 普通查数及口径由已验证的证据直接渲染。条件补查仍由模型判断。
        if (
            self.early_stop
            and not self.conditional
            and (
                self.results
                or self.bound
                or (self.definition and "metric" in self.cache)
            )
        ):
            self.stop = True

    @obs.tool
    async def dispatch(self, name, args):
        intent = args.get("intent") if isinstance(args, dict) else None
        if (
            not isinstance(intent, str)
            or args != {"intent": intent}
            or (name, intent)
            not in {
                ("execute_sql", "main"),
                ("execute_sql", "followup"),
                ("get_metric", "metric"),
                ("get_schema", "schema"),
            }
        ):
            return "参数不合法，请按定义重试"
        self.log("intent", id=self.tc, intent=intent)
        if self.bound:
            return self.bound
        if intent in self.cache:
            self.log("cached", id=self.tc)
            return self.cache[intent]
        if intent == "schema":
            self.note = "交易归属取订单 type，1 自营，2 第三方。PLUS 为用户档案快照，按 user_ID 左连接，未知单列。"
            self.cache[intent] = self.note
            return self.note
        if intent == "metric":
            ctx = (await rag.retrieve(self.q, self.stores))["result"]
            defs = [f"{k}：{v}，单位{UNITS[k]}" for k, v in ctx["metrics"].items()]
            defs.extend(
                f"{k}：{a}/{b}，单位{UNITS[k]}"
                for k, (a, b) in EXTRA.items()
                if k in self.q
            )
            self.note = (
                (
                    "\n".join(defs)
                    + "。含赠品，未扣退款。来源 "
                    + rag.knowledge_prefix(self.batch)
                )
                if defs
                else ASK
            )
            if not self.definition:
                self.note += (
                    " 以上仅为公式，尚未查到该时间窗的数值，请调用 execute_sql(main)。"
                )
            self.cache[intent] = self.note
            return self.note
        if self.definition:
            return "请使用 get_metric"
        q = self.q
        if intent == "followup":
            if (
                not self.conditional
                or not self.results
                or self.round <= self.first_round
                or not higher(self.results[0]["result"])
            ):
                return "当前证据不允许补查"
            q = self.conditional[1] + "自营订单量"
        elif self.conditional:
            q = self.conditional[1] + "自营和第三方的销售额"
        if self.results and intent == "main":
            raise ValueError
        async with old.dw_mysql_client_manager.session_factory() as session:
            state = dict(
                request_id=self.id,
                tool_call_id=self.tc,
                question=q,
                session=session,
                batch=self.batch,
            )
            async for e in graph.astream_events(state, version="v2"):
                if e["name"] in graph.nodes and e["event"] in (
                    "on_chain_start",
                    "on_chain_end",
                ):
                    self.log(e["event"], node=e["name"], id=self.tc)
                if not e["parent_ids"] and e["event"] == "on_chain_end":
                    out = e["data"]["output"]
        if out["status"] != "verified":
            self.log("stop", status=out["status"], reason=out["reason"])
            self.bound = out["reason"]
            return self.bound
        self.results.append(out)
        if intent == "main":
            self.first_round = self.round
        p = out["plan"]
        self.log(
            "verified",
            id=self.tc,
            sql=out["sql"],
            params=out["params"],
            rows=out["result"],
            source=out["source"],
            columns=list(out["ctx"]["columns"]),
            corrections=out["corrections"],
        )
        result = dumps(
            dict(
                ref=self.tc,
                rows=out["result"][:10],
                units={m: UNITS[m] for m in p.metrics},
                limit="取前10行，含赠品，未扣退款；1自营，2第三方",
            )
        )
        self.cache[intent] = result
        return result


async def stream_agent(question):
    t = Tools(question)
    loop = AgentLoop()
    # 外层沿用 guarded_fc_create 的重试，避免 SDK 嵌套重试耗尽整个请求。
    loop.client = loop.client.with_options(timeout=28, max_retries=0)

    def send(**kw):
        return old.AgentService._sse(dict(request_id=t.id, **kw))

    try:
        yield send(type="progress", step="京东 Agent 选择工具", status="running")
        async with asyncio.timeout(95):
            async with old.dw_mysql_client_manager.session_factory() as session:
                t.batch, t.stores = await snapshot(session)
            obs.update(batch=t.batch, strategy="agent")
            t.log(
                "start",
                dataset="jd",
                batch=t.batch,
                knowledge=rag.knowledge_prefix(t.batch),
                model=t.model,
            )
            # 把默认时间作为服务端上下文，图中始终以用户原文校验。
            if (
                not re.search(r"年|月|日|号|周|昨天|今天|最近|\d{4}[-/]", t.q)
                and not t.definition
                and not t.bound
            ):
                t.prompt += "本次查询日期已经确定为2018年3月全月，无需追问。"
            if t.early_stop:
                # 有明确业务请求时首次调用工具，仍由模型从完整工具集中选择。
                t.require_first_tool = True
                t.prompt += "数值和排名请求直接调用 execute_sql，无需先查口径。单独询问指标含义才用 get_metric。"
            if t.bound:
                t.route("unsupported" if t.bound == SCOPE else "clarify", "boundary")
                if t.early_stop:
                    t.log("answer", answer=t.bound)
                    yield send(
                        type="progress", step="京东 Agent 选择工具", status="success"
                    )
                    yield send(type="answer", content=t.bound)
                    return
            async for e in loop.run(question, t, None):
                if e["type"] == "error":
                    if any(x.get("kind") == "RateLimitError" for x in t.events):
                        raise RuntimeError("模型服务并发已满，请稍后重试")
                    raise RuntimeError("模型决策失败")
                if e["type"] == "tool_call":
                    yield send(
                        type="progress", step="京东 " + e["name"], status="running"
                    )
                if e["type"] == "answer":
                    t.log(
                        "summary",
                        strategy="证据渲染",
                        matched=bool(
                            t.results and render(t.results[0]) == e["content"]
                        ),
                    )
        answer = t.bound or (
            t.note if (t.definition or "schema" in t.cache) and t.note else ASK
        )
        if t.results:
            if t.conditional and higher(t.results[0]["result"]) and len(t.results) != 2:
                raise ValueError("missing followup")
            answer = "\n\n".join(map(render, t.results))
            for s in t.results:
                p = s["plan"]
                sql = str(
                    old.text(s["sql"])
                    .bindparams(**s["params"])
                    .compile(compile_kwargs={"literal_binds": True})
                )
                yield send(
                    type="insight",
                    sql=sql,
                    plan_source=s["source"],
                    keywords=p.metrics + p.groups,
                    columns=[
                        dict(id=k, description=v)
                        for k, v in s["ctx"]["columns"].items()
                    ],
                    metrics=[
                        rag.MET.get(m, dict(name=m, description=old.METRICS.get(m, m)))
                        for m in p.metrics
                    ],
                    tables=[dict(name=k) for k in s["ctx"]["tables"]],
                    values=[
                        dict(column_id=k, value=v)
                        for k, vs in s["ctx"]["values"].items()
                        for v in vs
                    ],
                )
                yield send(type="result", data=s["result"])
        t.log("answer", answer=answer)
        yield send(type="progress", step="京东 Agent 选择工具", status="success")
        yield send(type="answer", content=answer)
    except Exception as exc:
        t.log("failure", error=type(exc).__name__)
        label = (
            "模型服务并发已满"
            if any(x.get("kind") == "RateLimitError" for x in t.events)
            else type(exc).__name__
        )
        yield send(
            type="error",
            message=f"京东 Agent 未完成（{label}），未回退旧服务。",
        )
    finally:
        await loop.client.close()
