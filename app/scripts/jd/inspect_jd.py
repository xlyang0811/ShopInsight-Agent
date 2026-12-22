"""阶段1 inspect：只读解析三表，生成 manifest、字段字典、质量报告、独立基准值。

不写业务数据库。所有金额用 Decimal，绝不复用导入脚本的计算逻辑（路径A）。
运行：python -m app.scripts.jd.inspect_jd
"""
from __future__ import annotations

import csv
import json
from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from app.scripts.jd.jd_common import (
    BASE, RAW, RUNS, SOURCES, FILE_FOR_KIND, FIELD_DEFS,
    sha256_file, iter_rows, dec, write_json,
)

RUN_ID = (RUNS / ".current_run").read_text(encoding="utf-8").strip()
OUT = RUNS / RUN_ID

# 两周对比窗口（左闭右开）
PREV_START, PREV_END = "2018-03-12", "2018-03-19"
CUR_START, CUR_END = "2018-03-19", "2018-03-26"
FULL_START, FULL_END = "2018-03-01", "2018-04-01"


def profile_table(kind: str):
    """全量扫描单表，返回逐列统计 + 业务聚合基准。"""
    path = RAW / FILE_FOR_KIND[kind]
    defs = FIELD_DEFS[kind]
    ncol = len(defs)
    header_seen = None
    row_count = 0
    empty = [0] * ncol
    distinct = [set() for _ in range(ncol)]
    minval = [None] * ncol
    maxval = [None] * ncol
    decimal_places = [0] * ncol
    enum_counter = [Counter() for _ in range(ncol)]  # 仅低基数列保留全量枚举
    bad_rows = []

    # 业务聚合（仅 order 表有意义）
    orders, users, skus = set(), set(), set()
    daily = defaultdict(lambda: {"rows": 0, "orders": set(), "qty": 0,
                                 "gift_qty": 0, "amount": Decimal("0")})
    period = {
        "prev": {"rows": 0, "orders": set(), "users": set(), "qty": 0,
                 "gift_qty": 0, "amount": Decimal("0")},
        "cur": {"rows": 0, "orders": set(), "users": set(), "qty": 0,
                "gift_qty": 0, "amount": Decimal("0")},
        "full": {"rows": 0, "orders": set(), "users": set(), "skus": set(),
                 "qty": 0, "gift_qty": 0, "amount": Decimal("0")},
    }
    sku_delta = defaultdict(lambda: Decimal("0"))
    discount_mismatch = 0
    gift_price_nonzero = 0
    date_parse_fail = 0
    qty_parse_fail = 0
    amt_parse_fail = 0

    gen = iter_rows(path)
    header = next(gen)
    header_seen = header
    if header != [d[0] for d in defs]:
        raise ValueError(f"{kind} 表头与字段定义不一致: {header}")

    idx = {d[0]: i for i, d in enumerate(defs)}
    for row in gen:
        row_count += 1
        if len(row) != ncol:
            bad_rows.append({"line": row_count + 1, "reason": f"列数{len(row)}!={ncol}"})
            continue
        for i, v in enumerate(row):
            v = v.strip()
            if v == "":
                empty[i] += 1
            # distinct 全量（3表主键基数均可控）
            distinct[i].add(v)
            # 低基数枚举（<=40）持续计数，高基数列短暂计数后清空以省内存
            if len(enum_counter[i]) <= 40:
                enum_counter[i][v] += 1
            # min/max 按字符串（仅作参考）
            if v != "":
                if minval[i] is None or v < minval[i]:
                    minval[i] = v
                if maxval[i] is None or v > maxval[i]:
                    maxval[i] = v
            # 小数位
            if defs[i][3] == "decimal" and v != "" and "." in v:
                dp = len(v.split(".", 1)[1])
                if dp > decimal_places[i]:
                    decimal_places[i] = dp

        if kind != "order":
            continue

        # ---- 订单业务聚合（路径A独立基准）----
        o = row[idx["order_ID"]].strip()
        u = row[idx["user_ID"]].strip()
        s = row[idx["sku_ID"]].strip()
        d = row[idx["order_date"]].strip()
        q_raw = row[idx["quantity"]].strip()
        fp = dec(row[idx["final_unit_price"]])
        op = dec(row[idx["original_unit_price"]])
        gift = row[idx["gift_item"]].strip()
        orders.add(o); users.add(u); skus.add(s)

        try:
            qty = int(q_raw)
        except ValueError:
            qty_parse_fail += 1
            qty = 0
        amount = Decimal(qty) * fp

        # 折扣守恒：original - final == 四项折扣之和
        disc_sum = sum(dec(row[idx[c]]) for c in [
            "direct_discount_per_unit", "quantity_discount_per_unit",
            "bundle_discount_per_unit", "coupon_discount_per_unit"])
        if op - fp != disc_sum:
            discount_mismatch += 1
        if gift == "1" and fp != 0:
            gift_price_nonzero += 1

        # 日期
        if len(d) == 10 and d[4] == "-" and d[7] == "-":
            pass
        else:
            date_parse_fail += 1

        day = daily[d]
        day["rows"] += 1
        day["orders"].add(o)
        day["qty"] += qty
        day["gift_qty"] += qty if gift == "1" else 0
        day["amount"] += amount

        # 全月
        if FULL_START <= d < FULL_END:
            f = period["full"]
            f["rows"] += 1; f["orders"].add(o); f["users"].add(u); f["skus"].add(s)
            f["qty"] += qty; f["gift_qty"] += qty if gift == "1" else 0
            f["amount"] += amount

        # 两周 + SKU delta（两期并集全量）
        in_prev = PREV_START <= d < PREV_END
        in_cur = CUR_START <= d < CUR_END
        if in_prev or in_cur:
            p = period["prev"] if in_prev else period["cur"]
            p["rows"] += 1; p["orders"].add(o); p["users"].add(u)
            p["qty"] += qty; p["gift_qty"] += qty if gift == "1" else 0
            p["amount"] += amount
            sku_delta[s] += amount if in_cur else -amount

    # 收敛 distinct 大小与枚举
    columns = []
    for i, (name, cn, src, rtype, ttype, note) in enumerate(defs):
        enums = enum_counter[i] if len(enum_counter[i]) <= 40 else {}
        columns.append({
            "name": name, "cn": cn, "source": src, "raw_type": rtype,
            "target_type": ttype, "note": note,
            "empty": empty[i], "empty_pct": round(empty[i] / row_count * 100, 4) if row_count else 0,
            "distinct": len(distinct[i]), "min": minval[i], "max": maxval[i],
            "decimal_places": decimal_places[i],
            "enum_values": dict(sorted(enums.items(), key=lambda x: (-x[1], x[0]))),
        })

    result = {
        "kind": kind, "file": FILE_FOR_KIND[kind],
        "header": header_seen, "row_count": row_count,
        "columns": columns, "bad_rows": bad_rows,
    }
    if kind == "order":
        def snap(p):
            return {
                "rows": p["rows"], "order_count": len(p["orders"]),
                "user_count": len(p["users"]), "sku_count": len(p.get("skus", set())),
                "qty": p["qty"], "gift_qty": p["gift_qty"],
                "amount": str(p["amount"]),
                "aov": str(p["amount"] / Decimal(len(p["orders"]))) if p["orders"] else None,
            }
        result["baseline"] = {
            "distinct_orders": len(orders), "distinct_users": len(users),
            "distinct_skus": len(skus),
            "full_month": snap(period["full"]),
            "prev_week": snap(period["prev"]),
            "cur_week": snap(period["cur"]),
            "daily": {
                d: {"rows": v["rows"], "order_count": len(v["orders"]), "qty": v["qty"],
                    "gift_qty": v["gift_qty"], "amount": str(v["amount"])}
                for d, v in sorted(daily.items())
            },
            "sku_delta": {s: str(a) for s, a in sku_delta.items()},
            "discount_mismatch": discount_mismatch,
            "gift_price_nonzero": gift_price_nonzero,
            "date_parse_fail": date_parse_fail,
            "qty_parse_fail": qty_parse_fail,
            "amt_parse_fail": amt_parse_fail,
        }
    return result


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    manifest = {
        "source_repo": "https://huggingface.co/datasets/a6687543/MSOM_Data_Driven_Challenge_2020",
        "commit_sha": None,
        "commit_note": "外网不可达，无法固定远端 commit；以本地文件 SHA-256 与获取时间为准",
        "obtained_at": datetime.now().astimezone().isoformat(),
        "license_note": "README 标注 odbl，正文声明 All CopyRights reserved by JD.com；第三方镜像，再分发权未确认，仅本地研究使用",
        "files": {},
    }
    profiles = {}
    for kind, fname in FILE_FOR_KIND.items():
        p = RAW / fname
        h = sha256_file(p)
        manifest["files"][fname] = {
            "bytes": p.stat().st_size, "sha256": h, "encoding": "utf-8-sig",
            "delimiter": ",", "expected_bytes": SOURCES[fname]["expected_bytes"],
            "url": SOURCES[fname]["url"],
            "size_ok": abs(p.stat().st_size - SOURCES[fname]["expected_bytes"]) < SOURCES[fname]["expected_bytes"] * 0.02,
        }
        print(f"[inspect] scanning {fname} ...", flush=True)
        profiles[kind] = profile_table(kind)
        manifest["files"][fname]["logical_rows"] = profiles[kind]["row_count"]
        manifest["files"][fname]["header"] = profiles[kind]["header"]
        manifest["files"][fname]["validation"] = "pass" if not profiles[kind]["bad_rows"] else "with_bad_rows"
        print(f"[inspect]   rows={profiles[kind]['row_count']}", flush=True)

    write_json(OUT / "manifest.json", manifest)
    write_json(OUT / "profiles.json", profiles)

    # 字段字典.csv
    with open(OUT / "字段字典.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["表", "原名", "中文定义", "参考来源", "样例脱敏值", "原始类型", "目标类型",
                    "空串数", "空值标记", "缺失率%", "不同值数", "范围/主要枚举", "单位", "异常处理规则"])
        for kind, prof in profiles.items():
            for c in prof["columns"]:
                sample = "" if c["min"] is None else str(c["min"])[:24]
                rng = str(c["enum_values"])[:160] if c["enum_values"] else f"{c['min']}~{c['max']}"
                w.writerow([kind, c["name"], c["cn"], c["source"], sample, c["raw_type"],
                            c["target_type"], c["empty"], "", c["empty_pct"], c["distinct"],
                            rng, "", c["note"]])

    # 质量报告.md
    lines = ["# 阶段1 全量质量报告", "", f"运行编号 {RUN_ID}", ""]
    for kind, prof in profiles.items():
        lines += [f"## {FILE_FOR_KIND[kind]}", f"- 逻辑行数：{prof['row_count']}",
                  f"- 坏行数：{len(prof['bad_rows'])}", ""]
        lines += ["| 字段 | 空串 | 缺失% | 不同值 | 小数位 | 备注 |", "|---|---:|---:|---:|---:|---|"]
        for c in prof["columns"]:
            lines.append(f"| {c['name']} | {c['empty']} | {c['empty_pct']} | {c['distinct']} | {c['decimal_places']} | {c['note']} |")
        lines.append("")
    b = profiles["order"]["baseline"]
    lines += ["## 订单表关键质量", f"- 折扣守恒不一致行：{b['discount_mismatch']}",
              f"- 赠品但实付价非0：{b['gift_price_nonzero']}",
              f"- 日期格式异常：{b['date_parse_fail']}", f"- 数量解析失败：{b['qty_parse_fail']}",
              f"- 明细行 {profiles['order']['row_count']}，去重订单 {b['distinct_orders']}，去重用户 {b['distinct_users']}，去重SKU {b['distinct_skus']}", ""]
    (OUT / "质量报告.md").write_text("\n".join(lines), encoding="utf-8")

    # source_reference.json（路径A独立基准，供阶段2 verify 对照）
    write_json(OUT / "source_reference.json", {
        "run_id": RUN_ID, "method": "Python csv + Decimal 独立计算，不复用导入/DB逻辑",
        "files": {k: {"bytes": v["bytes"], "sha256": v["sha256"]} for k, v in manifest["files"].items()},
        "order_baseline": b,
    })
    print("[inspect] DONE -> manifest.json / profiles.json / 字段字典.csv / 质量报告.md / source_reference.json", flush=True)


if __name__ == "__main__":
    main()
