"""两期任务参数和只读计算。工具只接受服务端解析的时间、范围和枚举。"""

import re
from datetime import date, timedelta
from decimal import Decimal as D

from sqlalchemy import text

from app.core import observability as obs

LABELS = {
    "ownership": {"1": "自营", "2": "第三方"},
    "plus": {"1": "PLUS", "0": "非 PLUS"},
}
COL = {
    "ownership": "f.type",
    "plus": "u.plus",
    "city": "COALESCE(u.city_level, -99)",
    "level": "u.user_level",
}
LABELS["city"] = {str(v): f"城市等级{v}" for v in range(1, 6)} | {"-99": "城市等级未知"}
LABELS["level"] = {str(v): f"用户等级{v}" for v in (-1, 0, 1, 2, 3, 4, 10)}
FACTORS = {
    "sales": ("订单量", "客单价", "元"),
    "orders": ("购买人数", "购买频次", "单"),
    "aov": ("件单量", "含赠品件均价", "元/单"),
}
RANGE = r"(?:(?:2018年)?3月)?(\d{1,2})(?:日|号)?(?:[至到—–~\-](?:3月)?(\d{1,2})[日号]?|[日号])"
FOLLOW = r"^(?:那|再|改为|换成|只看|仅看|进一步|按(?:会员身份|经营归属|PLUS)呢|自营呢|第三方呢|非?PLUS呢|继续|拆解|下钻)"
SWAP = r"(?:基期和本期|本期和基期|两期)(?:互换|对调|交换)|(?:互换|对调|交换)(?:基期和本期|本期和基期|两期)"
SAME = r"(?:同一(?:个)?|相同的?|原来的?)(?:维度|分组)"
# 只撤销明确指定的筛选，保留历史周期。新筛选由下方常规解析继续处理。
FILTER_KEYS = {
    "经营归属": "ownership",
    "自营": "ownership",
    "第三方": "ownership",
    "会员身份": "plus",
    "PLUS": "plus",
    "城市等级": "city",
    "用户等级": "level",
}
RESET = r"(?<!不)(?:取消|去掉|撤销|清除|解除)(?:之前|原先|原来|上轮|所有|全部)?的?(经营归属|自营|第三方|会员身份|PLUS|城市等级|用户等级)?的?(?:筛选|限制|过滤)(?:条件)?|(?:所有|全部)交易|全范围"
INTENT = r"为什么|为何|贡献|拆解|波动|变化|变了|少卖|多卖|下降|增长|下跌|跌了|掉了|复盘|对比|相比|环比|抵消|比.*(?:少|多|高|低|销售|成交)"


def clean(q):
    q = re.sub(r"\s+", "", q).upper()
    return re.sub(r"2018[-/]0?3[-/](\d{1,2})", r"3月\1日", q)


def is_analysis(q, history):
    q = clean(q)
    return bool(
        re.search(INTENT, q)
        or re.search(SWAP + "|" + SAME, q)
        or (history and re.search(RESET, q))
        or len(re.findall(RANGE, q)) >= 2
        or (
            re.search(FOLLOW, q)
            and (history or "呢" in q)
            and not re.search(r"\d+[月日号]", q)
        )
    )


def parse(q, history, explore=False):
    q = clean(q)
    windows = list(re.finditer(RANGE, q))
    dates = [m.groups() for m in windows]
    missing_metric = re.search(
        "采购成本|库存成本|运费|退款金额|退款额|广告支出|广告费", q
    )
    # 保留销售变化本身可回答的部分，不把广告归因追问当成广告费查询。
    attribution = re.search(
        r"销售额.*(?:是否|是不是|会不会).{0,6}(?:由于|因为|由|与).*广告", q
    )
    if missing_metric and not (attribution and missing_metric[0].startswith("广告")):
        raise ValueError(f"当前数据未提供{missing_metric[0]}，无法计算该指标的变化。")
    # 排序依据不明确时在任何业务查询之前澄清。
    if re.search("最好|最佳|排名|选出|挑出|排序", q) and (
        re.search("没确定|未确定|未指定|还没定|没想好|规模还是差额|差额还是规模", q)
        or (
            re.search("最好|最佳", q)
            and not re.search(
                "绝对|同向|差额最大|增量最大|销售额最高|本期规模|基期规模", q
            )
        )
    ):
        raise ValueError(
            "请明确选组依据，按本期销售额、基期销售额、变化差额还是变动绝对值排序？"
        )
    # 缺少费用凭证时不能用成交额代替净额。仅询问广告归因时仍可分析销售变化。
    if re.search(
        "净销售额|利润|毛利|(?:扣除|减去|扣减).*(?:广告|成本|运费|费用)|广告(?:成本|投入)(?:金额|变化|是多少)",
        q,
    ):
        missing = "广告支出" if "广告" in q else "成本和费用"
        raise ValueError(f"当前数据未提供{missing}，无法计算所要求的金额及其变化。")
    if re.search(
        r"(?<!\d)(?!0?3月)\d{1,2}月|\d{4}[-/]|(?!2018)\d{4}年|上周|本周|昨天|今天|上月|去年|最近|季度",
        q,
    ):
        raise ValueError("仅覆盖2018年3月，请明确基期和本期的起止日期。")
    if re.search(
        "品牌|SKU|城市(?!等级)|排除|不含|剔除|净额|退款|店铺|品类|地区|企业用户|赠品",
        q,
    ):
        raise ValueError(
            "当前分析只支持经营归属和 PLUS 档案范围，含赠品，未扣退款。请调整分析范围。"
        )
    # 仅扩展策略可以校验条件及切换范围。
    if not explore and re.search(r"(若|如果|当).*(超过|大于|低于|小于|[<>]).*[%％]", q):
        raise ValueError(
            "当前不支持两期分析中的阈值条件，请先核对整体变化，再指定需要分析的范围。"
        )
    scope = {}
    previous = None
    swap = re.search(SWAP, q)
    same = re.search(SAME, q)
    resets = list(re.finditer(RESET, q))
    if history and (re.search(FOLLOW, q) or swap or same or resets):
        previous = history[-1].get("period_task")
    if previous and not isinstance(previous, dict):
        raise ValueError("请重新指定两个周期。")
    explicit_dates = bool(dates)
    if previous:
        if not dates:
            dates = previous.get("periods") or []
            if swap:
                dates = dates[::-1]
        scope = dict(previous.get("scope") or {})
        for reset in resets:
            if reset[1]:
                scope.pop(FILTER_KEYS[reset[1]], None)
            else:
                scope.clear()
        q = re.sub(RESET, "", q)
    if len(dates) != 2:
        raise ValueError(
            "请补充另一个等长且不重叠的比较周期。"
            if len(dates) == 1
            else "请明确2018年3月内基期和本期的起止日期。"
        )
    periods = [(int(a), int(b or a)) for a, b in dates]
    if explicit_dates:
        # “本期比基期”与“从基期到本期”的语序相反。
        between = q[windows[0].end() : windows[1].start()]
        if between in ("比", "较", "相对", "较之"):
            periods.reverse()
        elif re.search(
            r"(?<!对)比(?!较|例|率)|较之|相对|本期.*基期", q
        ) and not re.search("与.*相比|和.*相比|相比于|相比，|相比,|基期.*本期", q):
            periods.reverse()
        elif not re.search("基期|本期|从", q):
            periods.sort()
    (a, b), (c, d) = periods
    if not (
        1 <= a <= b <= 31 and 1 <= c <= d <= 31 and (b < c or d < a) and b - a == d - c
    ):
        raise ValueError("请提供2018年3月内等长、互不重叠的两个周期。")
    dims = []
    for k, labels in LABELS.items():
        if k in ("city", "level"):
            title = "城市等级" if k == "city" else "用户等级"
            if title in q:
                match = re.search(title + r"(未知|-?\d+)", q)
                if match:
                    scope[k] = next(
                        (v for v, w in labels.items() if w == match[0]), "invalid"
                    )
                else:
                    scope.pop(k, None)
                    dims.append(k)
            continue
        words = q if k == "ownership" else q.replace("非PLUS", "非会员")
        hits = [
            v for v, w in labels.items() if (w if w != "非 PLUS" else "非会员") in words
        ]
        explicit = re.search(
            "归属|经营类型"
            if k == "ownership"
            else "会员身份|会员维度|哪类会员|哪种会员|各类会员",
            q,
        )
        if (
            len(hits) == 2
            or explicit
            or (
                hits
                and re.search("按|分组|贡献占比|贡献了|贡献多少", q)
                and not re.search("只看|仅看", q)
            )
        ):
            scope.pop(k, None)
            dims.append(k)
        elif hits:
            scope[k] = hits[0]
    # 明确指定的新维度优先。单数指代不能从多个维度中任选一个。
    if not dims and (same or (swap and previous)):
        prior = (previous or {}).get("dims")
        if (
            not isinstance(prior, list)
            or (same and len(prior) != 1)
            or any(
                not isinstance(k, str) or k not in LABELS or k in scope for k in prior
            )
        ):
            raise ValueError("请明确要沿用的分组维度。")
        dims = prior.copy()
    if any(k not in LABELS or v not in LABELS[k] for k, v in scope.items()):
        raise ValueError("范围无效，请重新指定。")
    explain = bool(
        re.search("原因|为什么|为何|拆解|拆开|分析|复盘|进一步|下钻|深挖|解释", q)
        # 明确同时比较量和价的贡献，也需要销售额分解。
        or all(w in q for w in ("订单", "客单价", "贡献"))
        or (previous and not (same or swap or resets))
    )
    return dict(periods=periods, scope=scope, dims=dims, explain=explain)


def ratio(n, d):
    return n / d if d else None


def decompose_sales(pair, factor):
    def factors(r):
        s, o, b, q = [r[k] for k in "SOBQ"]
        return {
            "sales": (o, r["A"], s),
            "orders": (b, ratio(o, b), o),
            "aov": (ratio(q, o), ratio(s, q), r["A"]),
        }[factor]

    (x, z, y), (u, v, w) = map(factors, pair)
    if None in (x, z, y, u, v, w):
        return None
    left = (u - x) * (z + v) / 2
    right = (v - z) * (x + u) / 2
    if abs(left + right - (w - y)) > D("1e-12"):
        raise ArithmeticError
    a, b, unit = FACTORS[factor]
    return {"unit": unit, "items": {a: left, b: right}, "delta": w - y}


def analyze_contribution(pair, groups):
    # 两期数据完整时才允许补缺组。保留未知类别。
    for i in range(2):
        if sum(x[i] for x in groups.values()) != pair[i]["S"]:
            raise ArithmeticError
    delta = pair[1]["S"] - pair[0]["S"]
    items = []
    for name, (a, b) in groups.items():
        d = b - a
        items.append(
            dict(
                group=name,
                base=a,
                current=b,
                delta=d,
                share=ratio(d, delta),
                growth=ratio(d, a),  # 组内变化率与净贡献率分母不同
                direction="同向"
                if d * delta > 0
                else "抵消"
                if d * delta < 0
                else "独立变化",
            )
        )
    return sorted(items, key=lambda x: (x["direction"] != "同向", -abs(x["delta"])))


async def aggregate(task, dim=None):
    params = {}
    clauses = []
    for i, (a, b) in enumerate(task.spec["periods"]):
        params[f"a{i}"] = date(2018, 3, a)
        params[f"b{i}"] = date(2018, 3, b) + timedelta(days=1)
        clauses.append(f"(f.order_date>=:a{i} AND f.order_date<:b{i})")
    scope = task.spec["scope"]
    join = (
        " LEFT JOIN shopkeeper_jd.v_dim_user u ON f.user_ID=u.user_ID"
        if (set(scope) | {dim}) & {"plus", "level", "city"}
        else ""
    )
    filters = ""
    for k, v in scope.items():
        params[k] = v
        filters += f" AND {COL[k]}=:{k}"
    group = COL[dim] if dim else "'all'"
    # 视图底层价格为浮点数。逐行按源金额精度转定点，避免分组累加漂移。
    sql = f"""SELECT /*+ MAX_EXECUTION_TIME(15000) */ CASE WHEN {clauses[0]} THEN 0 ELSE 1 END AS period_id,
    {group} AS grp,SUM(CAST(f.line_amount AS DECIMAL(24,4))) AS S,
    COUNT(DISTINCT f.order_ID) AS O,COUNT(DISTINCT f.user_ID) AS B,SUM(f.quantity) AS Q,
    COUNT(DISTINCT f.order_date) AS covered
    FROM shopkeeper_jd.v_fact_order_item f{join}
    WHERE ({clauses[0]} OR {clauses[1]}){filters} GROUP BY 1,2 ORDER BY 1,2"""
    task.sql.append(dict(sql=sql, params=params))
    with obs.span("sql", "两期聚合", sql=sql, params=params) as node:
        rows = (await task.session.execute(text(sql), params)).mappings().all()
        if node:
            node["data"]["rows"] = len(rows)
        return rows


async def compare_periods(task):
    rows = await aggregate(task)
    if len(rows) != 2:
        return None
    pair = []
    for r in rows:
        item = {k: D(str(r[k])) for k in "SOBQ"}
        item["A"] = ratio(item["S"], item["O"])
        pair.append(item)
    a, b = task.spec["periods"][0]
    task.complete = all(r["covered"] == b - a + 1 for r in rows)
    delta = pair[1]["S"] - pair[0]["S"]
    return dict(pair=pair, delta=delta, rate=ratio(delta, pair[0]["S"]))
