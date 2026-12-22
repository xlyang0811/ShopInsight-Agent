"""单区间分段诊断。模型选择下钻工具，数值只从当前快照的证据生成。"""

import asyncio
import re
from decimal import Decimal as D
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from app.core import observability as obs
from app.services.jd_agent import dumps, schema
from app.services.jd_analysis import GROUP, SPLIT, Analysis
from app.services.jd_periods import RANGE, clean, ratio

UP = r"(?:上升|上涨|增长|回升|升|涨|增|高)"
DOWN = r"(?:下降|下跌|下滑|回落|降低|降|跌|减|低)"
SHAPES = {
    "先升后降": f"先{UP}再?后?{DOWN}|冲高回落|倒V",
    "先降后升": f"先{DOWN}再?后?{UP}|触底反弹|(?<!倒)V型",
}
PHASE = "|".join(SHAPES.values()) + "|分段|阶段|拐点|反弹|回升|回落|涨跌|走势|分解趋势"
GROUPS = {
    "ownership": "经营归属",
    "plus": "会员身份",
    "level": "用户等级",
    "city": "城市等级",
}
DRIVERS = {"orders": "订单量", "aov": "客单价"}


def contextualize(question, history):
    """只接受上一轮的日期和白名单筛选，追问重新查数。"""
    q = clean(question)
    if (
        not history
        or re.search(RANGE + "|月|同比|环比|上周|昨天|今天", q)
        or not re.search(
            PHASE + "|继续|下钻|拆解|贡献|只看|换成|为什么|主因|按.+看|呢", q
        )
    ):
        return question
    last = history[-1].get("window_task")
    if not isinstance(last, dict) or not isinstance(last.get("scope"), dict):
        return question
    a, b = last.get("start"), last.get("end")
    if not (type(a) is int and type(b) is int and 1 <= a < b <= 31):
        return question
    scope = last["scope"]
    prefix = ""
    if not re.search("整体|取消|全部", q):
        if not re.search("自营|第三方|经营归属", q):
            prefix += {"1": "自营", "2": "第三方"}.get(str(scope.get("ownership")), "")
        if not re.search("PLUS|会员", q):
            prefix += {"1": "PLUS", "0": "非PLUS"}.get(str(scope.get("plus")), "")
    return f"3月{a}日至{b}日{prefix}销售额分段分析，{question}"


def turning_points(values):
    # 选离首末值区间最远的峰或谷，即两段反向变化中较弱一段的金额最大。
    lo, hi = sorted((values[0], values[-1]))
    depth = [max(lo - v, v - hi) for v in values]
    i = depth.index(max(depth))
    last = len(values) - 1
    if max(depth) > 0:
        return ("先升后降" if values[i] > hi else "先降后升"), [0, i, last]
    if hi == lo:
        return "持平", [0, last]
    return ("净上升" if values[-1] > values[0] else "净下降"), [0, last]


class State(TypedDict, total=False):
    task: Analysis
    rows: list
    points: list
    lines: list
    steps: list
    status: str


@obs.graph_node
def verify_shape(state):
    task = state["task"]
    rows = state["rows"]
    values = [D(str(r["S"])) for r in rows]
    shape, points = turning_points(values)
    days = [int(rows[i]["grp"]) for i in points]
    path = " → ".join(f"3月{day}日 {values[i]:,.2f} 元" for day, i in zip(days, points))
    proposed = [k for k, p in SHAPES.items() if re.search(p, task.q.upper())]
    verdict = ""
    if len(values) == 2 and proposed:
        verdict = "两天仅能比较一次，无法验证先后转折。"
    elif len(proposed) == 1:
        verdict = f"“{proposed[0]}”与主走势" + (
            "一致。" if proposed[0] == shape else "不符。"
        )
    lines = [verdict + f"按首末日及主要拐点判断，销售额{shape}。", path + "。"]
    if len(points) == 3:
        lines.append("取超出首末日金额范围最多的峰或谷分段，段内可能有反向波动。")
    elif shape != "持平":
        lines.append("没有高于两端或低于两端的拐点，仅比较首末日。")
    brief = re.search(
        "只看走势|仅看趋势|只判断|只看趋势|只验证|不(?:用|要|需)(?:拆解|归因|分析原因)",
        task.q,
    )
    if proposed and not re.search(
        "贡献|指标|原因|拆解|下钻|分析|为何|为什么|驱动|影响|复盘|造成|归因|解释|拉动|带动|主因|诊断",
        task.q,
    ):
        brief = True
    return dict(
        points=points,
        lines=lines,
        steps=["核验主走势 · " + shape],
        status="done" if brief or shape == "持平" else "split",
    )


@obs.graph_node
async def split_phases(state):
    task = state["task"]
    rows = state["rows"]
    lines, steps = state["lines"].copy(), state["steps"].copy()
    leaders = []
    for start, end in zip(state["points"], state["points"][1:]):
        pair = []
        days = []
        for row in (rows[start], rows[end]):
            days.append(int(row["grp"]))
            r = {k: D(str(row[k])) for k in "SOBQ"}
            r["A"] = ratio(r["S"], r["O"])
            pair.append(r)
        a, b = days
        title = f"3月{a}→{b}日"
        # 端点就是已查到的日聚合，不重新查询，也不把共享的拐点算两次。
        leg = Analysis(task.q, "agent")
        leg.session = task.session
        leg.complete = True
        leg.spec = dict(periods=[[a, a], [b, b]], scope=task.spec["scope"])
        ref = f"{task.id[:10]}-{a}-{b}"
        leg.cache["total"] = dict(evidence_id=ref, metrics={"pair": pair}, warnings=[])
        leg.tc = "server-" + ref
        with obs.span(
            "tool", SPLIT, origin="server", scope=title, ref=ref, key="sales"
        ) as node:
            await leg.dispatch(SPLIT, dict(factor="sales", ref=ref))
            if node:
                node["status"] = leg.records[-1]["status"]
                node["data"]["evidence_id"] = leg.records[-1]["evidence_id"]
        if "sales" not in leg.cache:
            raise ArithmeticError
        metrics = leg.cache["sales"]["metrics"]
        items = metrics["items"]
        drivers = [
            k
            for k, name in DRIVERS.items()
            if abs(items[name]) == max(map(abs, items.values()))
        ]
        leader = DRIVERS[drivers[0]] if len(drivers) == 1 else "两项贡献绝对值相同"
        leaders.append(leader)
        task.legs[title] = (leg, drivers)
        task.spec["sales"][title] = {k: f"{v:+.2f}" for k, v in items.items()}
        lines.append(
            f"{title}，销售额变化 {metrics['delta']:+,.2f} 元。"
            + "，".join(f"{k}贡献 {v:+,.2f} 元" for k, v in items.items())
            + "。"
        )
        steps.append(title + " · 订单量与客单价贡献已对账")
    if (
        len(leaders) == 2
        and leaders[0] == leaders[1]
        and leaders[0] in DRIVERS.values()
    ):
        lines.append(f"两个阶段均以{leaders[0]}变化为主。")
    else:
        lines.append(
            "按贡献绝对值比较，"
            + "，".join(f"{k}：{v}" for k, v in zip(task.legs, leaders))
            + "。"
        )
    return dict(lines=lines, steps=steps, status="done" if task.brief else "explore")


class TrendAgent(Analysis):
    """批量工具只接受枚举，自动绑定各段证据；不允许模型重写日期或 SQL。"""

    limit = 4
    prompt = """你是销售诊断员。sales 是每段中订单量、客单价对销售额的贡献（元）。根据问题与证据选择工具，收到结果后决定继续还是结束。
优先满足用户指定的拆解。一般先选 dominant 逐段拆主因；如需解释群体差异再选 group_sales。不要无关查询。required 列出了必须获取的证据。禁止生成分析文案，系统会自动渲染答案。证据足够后只回复 OK，绝不复述数字。"""

    def __init__(self, q, session, scope):
        super().__init__(q, "agent")
        self.session = session
        self.legs = {}
        self.notes = []
        self.actions = []
        self.deep = False
        self.brief = bool(
            re.search("不下钻|无需下钻|只拆一层|只看一级|只看订单量和客单价", q)
        )
        dims = [
            k
            for k, p in {
                "ownership": "经营归属|自营.*第三方|第三方.*自营",
                "plus": "会员身份|按会员|PLUS.*非PLUS|非PLUS.*PLUS",
                "city": "城市",
                "level": "用户等级",
            }.items()
            if re.search(p, q) and k not in scope
        ]
        if self.no_group and dims:
            raise ValueError("请确认需要按指定群体拆解，还是只看指标贡献。")
        # 只要求具体指标时取齐后即停；开放诊断允许模型读取回填证据再决定。
        open_ended = bool(
            re.search(
                "复盘|诊断|深入|为什么|造成|原因|探索|进一步|自行|自由分析",
                q,
            )
        )
        self.spec = dict(scope=scope, sales={}, dims=dims, explain=open_ended)
        self.required = set(dims)
        if re.search("购买人数|买家|频次|拆订单量|下钻订单量", q):
            self.required.add("orders")
        if re.search("件单量|件均价|拆客单价|下钻客单价", q):
            self.required.add("aov")
        if (not self.required and not open_ended) or re.search(
            "主因下钻|深挖主因|下钻主因|主要指标|指标贡献", q
        ):
            self.required.add("dominant")
        if len(self.required) > self.limit:
            raise ValueError("请减少同时指定的拆解维度。")
        self.spec["required"] = sorted(self.required)
        self.options = {"dominant", "orders", "aov"}
        if not self.no_group:
            self.options.update(set(GROUPS) - scope.keys())

    def needs_evidence(self):
        return not self.cache or bool(self.required - self.cache.keys())

    def available_tools(self, missing):
        left = self.required - self.cache.keys() or self.options - self.cache.keys()
        options = (
            left
            if missing or len(left) >= self.limit - self.calls
            else self.options - self.cache.keys()
        )
        result = []
        for name, desc, keys in [
            (
                "drill_driver",
                "dominant 按各段最大贡献拆解；orders 拆人数与频次；aov 拆件单量与件均价。",
                {"dominant", "orders", "aov"},
            ),
            (
                "group_sales",
                "按经营归属 ownership、会员 plus、城市等级 city 或用户等级 level 查各段销售额贡献。",
                set(GROUPS),
            ),
        ]:
            if choices := sorted(options & keys):
                result.append(schema(name, desc, choices))
        return result

    async def dispatch(self, name, args):
        # Graph 节点内显式记录工具来源，避免将降级补查标为模型决策。
        origin = "server" if str(self.tc).startswith("server-") else "model"
        with obs.span(
            "tool",
            name,
            origin=origin,
            arguments=dumps(args),
            round=self.models,
            call_id=self.tc,
            scope=self.spec["scope"],
            ref=[leg.cache["total"]["evidence_id"] for leg, _ in self.legs.values()],
        ) as node:
            before = self.errors
            result = await self._run_tool(name, args)
            if node:
                node["data"].update(
                    result=result[:650], remaining=self.limit - self.calls
                )
                if self.errors != before or self.warning and "unavailable" in result:
                    node["status"] = "error"
            return result

    async def _run_tool(self, name, args):
        self.calls += 1
        key = args.get("intent") if isinstance(args, dict) else None
        expected = (
            "group_sales" if isinstance(key, str) and key in GROUPS else "drill_driver"
        )
        if (
            not isinstance(key, str)
            or args != {"intent": key}
            or name != expected
            or key not in self.options
            or key in self.cache
            or self.calls > self.limit
            or (
                self.required - self.cache.keys()
                and len(self.required - self.cache.keys()) > self.limit - self.calls
                and key not in self.required
            )
        ):
            self.errors += 1
            return dumps(
                dict(
                    status="invalid_input",
                    remaining=sorted(self.required - self.cache.keys()),
                )
            )
        results = []
        for title, (leg, drivers) in self.legs.items():
            ref = leg.cache["total"]["evidence_id"]
            leg.tc = self.tc
            for k in drivers if key == "dominant" else [key]:
                # 同一因素在同一阶段只执行一次。
                if k in leg.cache:
                    continue
                group = k in GROUPS
                await leg.dispatch(
                    GROUP if group else SPLIT,
                    dict(dimension=k, ref=ref) if group else dict(factor=k, ref=ref),
                )
                if k not in leg.cache:
                    self.warning = "有下钻结果未通过核验，仅展示已核实的部分。"
                    return dumps(dict(status="unavailable"))
                data = leg.cache[k]["metrics"]
                if group:
                    detail = "、".join(
                        f"{x['group']} {x['delta']:+,.2f} 元" for x in data
                    )
                    results.append(f"{title}按{GROUPS[k]}拆解销售额变化：{detail}。")
                else:
                    detail = "、".join(
                        f"{item}贡献 {v:+,.2f} {data['unit']}"
                        for item, v in data["items"].items()
                    )
                    strongest = max(
                        data["items"], key=lambda item: abs(data["items"][item])
                    )
                    impact = (
                        f"其中{strongest}影响更大。"
                        if len(set(map(abs, data["items"].values()))) > 1
                        else ""
                    )
                    results.append(f"{title}拆解{DRIVERS[k]}变化：{detail}。" + impact)
        # 主因已覆盖两段同一因素时，无须再次调用该因素。
        for factor in DRIVERS:
            if all(factor in leg.cache for leg, _ in self.legs.values()):
                self.cache[factor] = results
        if all(
            all(k in leg.cache for k in drivers) for leg, drivers in self.legs.values()
        ):
            self.cache["dominant"] = results
        self.notes.extend(results)
        self.cache[key] = results
        self.actions.append(GROUPS.get(key, DRIVERS.get(key, "逐段下钻主因")))
        return dumps(
            dict(
                status="ok",
                results=results,
                remaining=sorted(self.required - self.cache.keys()),
            )
        )


@obs.graph_node
async def explore(state):
    task = state["task"]
    # 超时只中止模型决策；必要证据由同一批受约束的工具补齐。
    try:
        async with asyncio.timeout(18):
            await task.agent()
    except TimeoutError:
        task.warning = "模型决策超时。"
    steps = state["steps"].copy()
    if task.actions:
        steps.append("Agent 选择 · " + "、".join(task.actions))
    if task.needs_evidence():
        before = len(task.actions)
        for k in sorted(task.required - task.cache.keys() or {"dominant"}):
            if task.calls >= task.limit or any(
                leg.warning for leg, _ in task.legs.values()
            ):
                break
            task.tc = "server-" + k
            await task.dispatch(
                "group_sales" if k in GROUPS else "drill_driver", {"intent": k}
            )
        steps.append(
            "规则补查 · " + ("、".join(task.actions[before:]) or "未取得补充证据")
        )
    lines = state["lines"] + task.notes
    if task.warning or task.needs_evidence():
        obs.update(status="partial")
        lines.append("模型探索未完整执行，仅展示已核验的结果。")
    if task.needs_evidence():
        lines.append(
            "未完成："
            + "、".join(
                GROUPS.get(k, DRIVERS.get(k, "主因下钻"))
                for k in sorted(task.required - task.cache.keys() or {"dominant"})
            )
            + "。"
        )
    return dict(lines=lines, steps=steps, status="done")


graph = StateGraph(State)
graph.add_node("verify", verify_shape)
graph.add_node("split", split_phases)
graph.add_node("explore", explore)
graph.add_edge(START, "verify")
graph.add_conditional_edges(
    "verify", lambda s: s["status"], {"done": END, "split": "split"}
)
graph.add_conditional_edges(
    "split", lambda s: s["status"], {"done": END, "explore": "explore"}
)
graph.add_edge("explore", END)
trend_graph = graph.compile()
