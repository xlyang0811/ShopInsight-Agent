"""两期扩展。固定规则和 AgentLoop 共享同一证据、预算及作用域校验。"""

import re
from decimal import Decimal

from app.core import observability as obs
from app.services.jd_agent import dumps
from app.services.jd_analysis import COMPARE, GROUP, SPLIT, Analysis
from app.services.jd_periods import LABELS, clean, parse

RANK = "rank_groups"
FILTER = "filter_scope"
DEFINE = "get_metric_definition"
ASK = "request_clarification"
ORDER = {
    "absolute": "变动绝对值最大",
    "max": "本期减基期最大",
    "min": "本期减基期最小",
    "current": "本期销售额最高",
    "base": "基期销售额最高",
}
WORDS = {
    "ownership": "经营归属|自营|第三方",
    "plus": "会员身份|PLUS|会员维度",
    "city": "城市等级",
    "level": "用户等级",
}
DEFINITION = "销售额为商品件数乘成交单价之和，客单价为销售额除以去重订单量，净贡献率为分组销售额变化除以当前范围销售额变化，分母为零时不计算。"


def extended(q):
    return re.search(
        r"[%％]|排名|排序|选出|挑出|锁定|刚才|口径|最多.{0,5}次|上限|城市等级|用户等级|内部|影响最大|变化最大",
        clean(q),
    )


class Explore(Analysis):
    parent = ""
    followup = False
    selected = None
    gate = ""
    prompt = (
        Analysis.prompt
        + """ 每次只调用一个工具。按用户原话决定排序依据，absolute 不计正负，min 取本期减基期最小值，max 取最大差额，current 和 base 按销售规模。先查分组再排序。filter_scope 会重算子范围两期总额，然后查询内部维度。不要把父层贡献和子层贡献相加。"""
    )

    def prepare(self, q, history):
        q = clean(q).replace("％", "%")
        spec = parse(q, history, explore=True)
        self.brief = False
        self.deep = False
        self.define = "口径" in q
        self.rank = bool(
            re.search("排名|排序|选出|挑出|锁定|刚才|影响最大|变化最大", q)
        )
        self.drill = bool(re.search("内部|组内再|只看刚才|只对|仅对|限定到|下钻到", q))
        self.threshold = None
        budget = re.search(
            r"(?:最多(?:可)?(?:发起|调用)?|上限为?)([一二三四五六0-9]+)次", q
        )
        if budget:
            n = budget[1]
            self.limit = int(n) if n.isdigit() else "一二三四五六".find(n) + 1
            if not 1 <= self.limit <= 6:
                raise ValueError("请指定1至6次工具调用。")
        # 提及条件中的群体不能直接变成全局过滤器。
        if "%" in q:
            cond = re.search(
                r"(下降|降幅|增长|增幅|自营(?:净)?贡献率?)(超过|大于|小于|低于|>|<)(\d+(?:\.\d+)?)%",
                q,
            )
            if not cond or q.count("%") != 1 or re.search(r"否则.{0,4}(按|分析|拆)", q):
                spec["clarify"] = (
                    "请指定一个销售额降幅、增幅或自营净贡献率阈值，不满足时停止。"
                )
                return spec
            self.threshold = cond.groups()
            if re.search(
                r"(订单|件数|客单价|人数|销量|利润)(量|数)?(下降|增长|降幅|增幅)", q
            ):
                spec["clarify"] = "请改用销售额变化率或自营净贡献率作为条件。"
                return spec
            if cond[1].startswith("自营"):
                spec["scope"].pop("ownership", None)
                self.drill = True
                self.selected = "自营"
        spec["explain"] = bool(
            re.search("为什么|原因|量价|拆解|拆开|分解|订单量和客单价", q)
        )
        # 预算不足时按用户提及的顺序保留优先维度。
        if budget:

            def position(key):
                hit = re.search(WORDS[key], q)
                return hit.start() if hit else len(q)

            spec["dims"].sort(key=position)
        if self.rank or self.drill or self.threshold:
            # 保留明确限定的外层范围，如“只看自营，按城市等级排序”。
            q = re.sub(
                r"(只看|仅看)(自营|第三方|非?PLUS|(?:城市等级|用户等级)(?:未知|-?\d+))",
                "",
                q,
            )
            dims = []
            for match in re.finditer("|".join(WORDS.values()), q):
                k = next(k for k, v in WORDS.items() if re.fullmatch(v, match[0]))
                if k not in dims:
                    dims.append(k)
            if "刚才" in q:
                prior = history[-1].get("period_task", {}) if history else {}
                keys = prior.get("dims", [])
                if (
                    not isinstance(keys, list)
                    or len(keys) != 1
                    or not isinstance(keys[0], str)
                    or keys[0] not in LABELS
                ):
                    spec["clarify"] = "请明确刚才要排序的一个分组维度。"
                    return spec
                self.followup = True
                dims = [keys[0]] + [k for k in dims if k != keys[0]]
                # AgentLoop 只收到本轮问题，显式恢复经过枚举校验的上轮维度。
                self.prompt += (
                    f"\n刚才的分组维度是 {keys[0]}。用当轮比较证据和 analyze_contribution"
                    " 重算上一轮分组。分组维度由服务端绑定，仅传 ref。排序依据已绑定时由服务端排序，否则按工具枚举选择依据。"
                    "只有 filter_scope 成功后才能分析内部维度。严格使用当轮工具枚举。"
                )
            # 整体变化率已足以决定是否执行量价拆解，无需虚构分组。
            overall = (
                self.threshold and spec["explain"] and not (self.rank or self.drill)
            )
            if (
                (not dims and not overall)
                or (self.drill and len(dims) > 2)
                or (self.no_group and dims)
            ):
                spec["clarify"] = "请明确分组维度和下钻范围。"
                return spec
            for key in dims:
                spec["scope"].pop(key, None)
            spec["dims"] = dims
            if self.selected and dims[0] != "ownership":
                spec["clarify"] = "请先按经营归属计算自营贡献。"
                return spec
            if self.drill and not self.rank and not self.selected:
                hits = [w for w in LABELS[dims[0]].values() if w.replace(" ", "") in q]
                if len(hits) != 1:
                    spec["clarify"] = "请指定一个要下钻的群体或排序依据。"
                    return spec
                self.selected = hits[0]
        spec["budget"] = self.limit
        return spec

    def allowed(self, check_budget=True):
        if (
            self.warning
            or (check_budget and self.calls >= self.limit)
            or self.errors >= 2
        ):
            return {}
        if not self.cache:
            return {COMPARE: {}}
        total = self.cache["total"]
        ref = {"ref": [total["evidence_id"]]}
        dims = self.spec["dims"]
        first = dims[0] if dims else None
        if self.threshold and not self.parent:
            kind, op, x = self.threshold
            if kind.startswith("自营"):
                if "ownership" not in self.cache:
                    return {GROUP: ref | {"dimension": ["ownership"]}}
                v = next(
                    (
                        r["share"]
                        for r in self.cache["ownership"]["metrics"]
                        if r["group"] == "自营"
                    ),
                    None,
                )
            else:
                v = total["metrics"]["rate"]
                if kind in ("下降", "降幅") and v is not None:
                    v = -v
            yes = v is not None and (
                v > Decimal(x) / 100
                if op in ("超过", "大于", ">")
                else v < Decimal(x) / 100
            )
            self.gate = (
                kind
                + op
                + x
                + "%"
                + (
                    "，条件成立。"
                    if yes
                    else "，条件不可算，停止。"
                    if v is None
                    else "，条件未满足，停止。"
                )
            )
            if not yes:
                return {}
        options = {}
        if self.define and "definition" not in self.cache:
            options[DEFINE] = ref
        if self.spec["explain"] and "sales" not in self.cache:
            options[SPLIT] = ref | {"factor": ["sales"]}
        if (self.rank or self.drill) and not self.parent:
            if first not in self.cache:
                return options | {GROUP: ref | {"dimension": [first]}}
            source = {"ref": [self.cache[first]["evidence_id"]]}
            if self.rank and "rank" not in self.cache:
                by = self.rank_options()
                return options | {RANK: source | {"by": by}} if by else {}
            if self.drill:
                if options:
                    return options
                return {
                    FILTER: {
                        "ref": [
                            self.cache.get("rank", self.cache[first])["evidence_id"]
                        ],
                        "group": [self.selected],
                    }
                }
        remaining = [k for k in dims if k not in self.cache]
        if remaining and not self.no_group:
            if self.limit - self.calls < len(remaining):
                remaining = remaining[:1]
            options[GROUP] = ref | {"dimension": remaining}
        return options

    def needs_evidence(self):
        if self.warning or self.spec.get("clarify"):
            return False
        # 区分预算耗尽与恰好完成。
        return bool(self.allowed(check_budget=False)) or self.errors >= 2

    def parameters(self):
        # 追问中唯一可用的分组已由历史或本轮明确指定，不让模型重复猜测。
        options = self.allowed()
        if self.followup and GROUP in options and len(options[GROUP]["dimension"]) == 1:
            options[GROUP].pop("dimension")
        if RANK in options and len(options[RANK]["by"]) == 1:
            options[RANK].pop("by")
        return options

    def available_tools(self, missing):
        descriptions = {
            COMPARE: "核对两期",
            GROUP: "ownership经营归属 plus会员身份 level用户等级 city城市等级",
            SPLIT: "量价贡献",
            RANK: "使用刚返回的分组证据 ref 排序。只有参数中包含 by 时才选择依据。"
            + dumps(ORDER),
            FILTER: "复核选中组两期总额",
            DEFINE: "查询指标口径",
        }
        return [
            dict(
                type="function",
                function=dict(
                    name=k,
                    description=descriptions[k],
                    parameters=dict(
                        type="object",
                        properties={
                            p: dict(type="string", enum=v) for p, v in params.items()
                        },
                        required=list(params),
                        additionalProperties=False,
                    ),
                ),
            )
            for k, params in self.parameters().items()
        ]

    @obs.tool
    async def dispatch(self, name, args):
        if self.calls >= self.limit:
            raise ValueError("budget")
        params = ({ASK: {}} if self.spec.get("clarify") else self.allowed()).get(name)
        # 只填充唯一且未传入的参数。外来引用和显式冲突仍然拒绝。
        if params and isinstance(args, dict) and set(args) == {"ref"}:
            key = (
                "by"
                if name == RANK
                else "dimension"
                if self.followup and name == GROUP
                else None
            )
            if key and len(params[key]) == 1:
                args = {**args, key: params[key][0]}
        valid = (
            params is not None
            and isinstance(args, dict)
            and args.keys() == params.keys()
            and all(args[k] in v for k, v in params.items())
        )
        if valid and name in (COMPARE, GROUP, SPLIT):
            return await super().dispatch(name, args)
        if valid and name == FILTER:
            key = self.spec["dims"][0]
            code = next((v for v, w in LABELS[key].items() if w == self.selected), None)
            if code:
                # 父范围只保留已核对文本，子范围不能继续使用父范围的证据引用。
                parent_complete = self.complete and not self.spec["scope"]
                expected = next(
                    r for r in self.cache[key]["metrics"] if r["group"] == self.selected
                )
                self.parent = super().render()[0].split("含赠品，")[0]
                self.spec = dict(
                    self.spec,
                    scope=self.spec["scope"] | {key: code},
                    dims=self.spec["dims"][1:],
                    explain=False,
                )
                self.cache = {}
                self.define = False
                await super().dispatch(COMPARE, {})
                row = self.records[-1]
                row.update(tool=FILTER, ref=args["ref"], key="filter")
                if row["status"] == "ok":
                    # 子群交易日稀疏不等于全表缺日。两期金额都要与父分组一致。
                    pair = row["metrics"]["pair"]
                    if [r["S"] for r in pair] != [
                        expected["base"],
                        expected["current"],
                    ]:
                        self.warning = "子范围金额与父分组不一致，停止下钻。"
                        self.cache.clear()
                        row.update(status="error", metrics=None)
                        row["warnings"].append(self.warning)
                    elif parent_complete and not self.complete:
                        self.complete = True
                        row["warnings"].append(
                            "按全范围日期覆盖及父分组金额核验稀疏子范围。"
                        )
                return dumps(row)
            valid = False
        self.calls += 1
        key = {DEFINE: "definition", RANK: "rank", ASK: "clarify"}.get(name)
        metrics = None
        if not valid:
            self.errors += 1
        elif name == ASK:
            self.warning = metrics = self.spec["clarify"]
        elif name == DEFINE:
            metrics = DEFINITION
        elif name == RANK:
            by = args["by"]

            def score(r):
                return (
                    abs(r["delta"])
                    if by == "absolute"
                    else -r["delta"]
                    if by == "min"
                    else r["delta"]
                    if by == "max"
                    else r[by]
                )

            rows = self.cache[self.spec["dims"][0]]["metrics"]
            best = max(map(score, rows))
            winners = [r["group"] for r in rows if score(r) == best]
            metrics = dict(by=by, groups=winners)
            # 差额第一不保证为正，差额最小也不一定下降。
            if best <= 0 and by in ("max", "min"):
                metrics["note"] = (
                    "没有销售额增长的组。" if by == "max" else "没有销售额下降的组。"
                )
            self.selected = winners[0]
            if len(winners) > 1 and self.drill:
                self.warning = "并列第一，请指定下钻群体。"
        row = dict(
            tool=name,
            key=key,
            call_id=self.tc,
            ref=args.get("ref") if isinstance(args, dict) else None,
            periods=self.spec["periods"],
            scope=self.spec["scope"],
            metrics=metrics,
            evidence_id=self.id[:12] + f"-{self.calls}",
            status="ok" if valid else "invalid_input",
            cached=False,
            sql_count=0,
            remaining=self.limit - self.calls,
            elapsed_ms=0,
        )
        self.records.append(row)
        if valid:
            self.cache[key] = row
        return dumps(row)

    def rank_options(self):
        # 先判断变化口径，避免把“本期减基期差额最大”误判为基期规模。
        if re.search("同向|顺势", self.q):
            delta = self.cache["total"]["metrics"]["delta"]
            if not delta:
                self.warning = "整体销售额持平，无法按同向贡献选组。"
                return []
            return ["max" if delta > 0 else "min"]
        for rule, by in [
            ("绝对|不论涨跌", "absolute"),
            (
                "减少最多|降额最大|差额最小|拖累最大|跌得最多|少卖最多|下滑最多|降幅金额最大",
                "min",
            ),
            ("增加最多|增量最大|差额最大|增长最多|多卖最多|拉动最大|涨得最多", "max"),
            ("影响最大|变化最大", "absolute"),
            ("(?:基期|上期|前期).{0,8}(?:最高|最大|第一|最多|领先)", "base"),
            ("(?:本期|当期|这期).{0,8}(?:最高|最大|第一|最多|领先)", "current"),
        ]:
            if re.search(rule, self.q):
                return [by]
        return list(ORDER)

    async def fixed(self):
        while choices := self.allowed():
            name = next(iter(choices))
            await self.dispatch(name, {k: v[0] for k, v in choices[name].items()})

    def bound_next(self):
        # 只收敛分组后的确定步骤。多个候选工具、排序依据或维度均留给模型。
        options = self.allowed()
        if len(options) != 1:
            return None
        name, params = next(iter(options.items()))
        if name not in (RANK, FILTER) and not (self.parent and name == GROUP):
            return None
        if any(len(values) != 1 for values in params.values()):
            return None
        return name, params

    def filled(self, id, result):
        super().filled(id, result)
        if self.early_stop and self.bound_next():
            self.stop = True

    async def bound_step(self, name, params):
        # 服务端执行的确定步骤仍逐次计费、校验引用、记录来源。
        self.tc = f"server-{self.calls + 1}"
        self.log("bound_step", id=self.tc, name=name)
        await self.dispatch(name, {k: v[0] for k, v in params.items()})

    async def agent(self):
        # 多步骤的分组任务先取得必需的比较证据，分支及工具参数仍按当轮证据校验。
        if self.early_stop and (self.rank or self.drill or len(self.spec["dims"]) > 1):
            await self.bound_step(COMPARE, {})
            if not self.allowed():
                return
            self.prompt += " 两期已核对，不要重复查询。比较证据：" + dumps(
                self.cache["total"]
            )
        await super().agent()
        while self.early_stop and (step := self.bound_next()):
            await self.bound_step(*step)

    def unfinished(self):
        # 从成功证据反查缺项，条件未触发时不把主动停止算作遗漏。
        options = self.allowed(check_budget=False)
        if not options:
            return []
        titles = dict(
            ownership="经营归属", plus="会员身份", city="城市等级", level="用户等级"
        )
        missing = [
            titles[k] + "分组"
            for k in self.spec["dims"]
            if k not in self.cache and not self.no_group
        ]
        if SPLIT in options:
            missing.append("量价拆解")
        if DEFINE in options:
            missing.append("指标口径")
        if self.rank and not self.parent and "rank" not in self.cache:
            missing.append("组间排序")
        if self.drill and not self.parent:
            missing.append("子范围复核")
        return missing

    def render(self):
        if not self.spec or self.spec.get("clarify"):
            return self.warning, []
        text, rows = super().render()
        lines = [self.parent, self.gate]
        if self.calls >= self.limit and (missing := self.unfinished()):
            lines.append("受调用预算限制，未完成" + "、".join(missing) + "。")
        for r in self.records:
            if r["status"] != "ok":
                continue
            if r["tool"] == RANK:
                m = r["metrics"]
                if m.get("note"):
                    lines.append(m["note"])
                lines.append(ORDER[m["by"]] + " · " + "、".join(m["groups"]) + "。")
            if r["tool"] == DEFINE:
                lines.append(DEFINITION)
        return "\n".join(filter(None, lines + [text])), rows
