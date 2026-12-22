"""京东阶段2可复用命令入口。

子命令：plan / import / verify / publish / status / rollback
（inspect 由 inspect_jd.py 承担；本入口也可代理调用）

运行（工作目录任意，用绝对路径）：
  PY=.../shopkeeper-agent/.venv/Scripts/python.exe
  $PY app/scripts/jd/jd_pipeline.py plan
  $PY app/scripts/jd/jd_pipeline.py import
  $PY app/scripts/jd/jd_pipeline.py verify
  $PY app/scripts/jd/jd_pipeline.py publish
  $PY app/scripts/jd/jd_pipeline.py status
  $PY app/scripts/jd/jd_pipeline.py rollback [--execute]
"""
from __future__ import annotations

import asyncio
import csv
import json
import sys
import time
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

from app.scripts.jd.jd_common import (
    BASE, RAW, RUNS, TARGET_DB, FILE_FOR_KIND, FIELD_DEFS,
    sha256_file, dec, write_json,
)
from app.scripts.jd.db_utils import DB, compute_batch, MAPPING_VERSION, METRIC_VERSION

RUN_ID = (RUNS / ".current_run").read_text(encoding="utf-8").strip()
OUT = RUNS / RUN_ID
BATCH_LOG = RUNS / ".published_batch"
Q = Decimal("0.0001")


def q4(v) -> Decimal:
    return Decimal(v).quantize(Q, rounding=ROUND_HALF_UP)


def now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


# --------------------------------------------------------------------------
# plan
# --------------------------------------------------------------------------
async def cmd_plan():
    batch, hashes = compute_batch()
    print("=== PLAN ===")
    print("target_db:", TARGET_DB, "(new, isolated; 教学库 dw/meta 不动)")
    print("batch:", batch)
    for k, h in hashes.items():
        p = RAW / FILE_FOR_KIND[k]
        print(f"  {FILE_FOR_KIND[k]}: {p.stat().st_size} bytes sha256={h[:16]}...")
    # 权限与目标检查
    async with DB() as db:
        dbs = [r[0] for r in await db.fetchall("SHOW DATABASES")]
        print("shopkeeper_jd exists:", TARGET_DB in dbs)
        grants = (await db.fetchone("SHOW GRANTS FOR CURRENT_USER"))[0]
        print("has CREATE:", "CREATE" in grants)
    ref = json.loads((OUT / "source_reference.json").read_text(encoding="utf-8"))
    b = ref["order_baseline"]
    print("expected full rows:", b["full_month"]["rows"],
          "amount(4dp):", q4(b["full_month"]["amount"]))
    print("write plan: stg_* -> fact_order_item_{b} / dim_sku_{b} / dim_user_{b}, 视图 v_order_item_base 切换")
    print("no existing assets overwritten; no docker/service changes")


# --------------------------------------------------------------------------
# import
# --------------------------------------------------------------------------
HEADERS = {k: [d[0] for d in FIELD_DEFS[k]] for k in ("order", "sku", "user")}


def parse_date(v):
    v = v.strip()
    if len(v) == 10 and v[4] == "-" and v[7] == "-":
        return v
    raise ValueError(f"bad date: {v[:20]}")


def parse_dt(v):
    v = v.strip()
    if not v:
        return None
    # 2018-03-01 17:14:25.0 -> 2018-03-01 17:14:25
    return v.split(".", 1)[0] if "." in v else v


async def import_table(db: DB, batch: str, kind: str, chunk: int = 3000) -> dict:
    """分批：先写 stg_（原始字符串），再写候选表（类型转换）。"""
    path = RAW / FILE_FOR_KIND[kind]
    stg = f"{TARGET_DB}.stg_{kind}_{batch}"
    cols = HEADERS[kind]
    stg_cols = ["src_line"] + cols
    stg_sql = (f"INSERT INTO {stg} ({','.join(stg_cols)}) VALUES "
               "(" + ",".join(["%s"] * len(stg_cols)) + ")")
    n = 0
    buf = []
    with open(path, encoding="utf-8-sig", newline="") as f:
        r = csv.reader(f)
        hdr = next(r)
        assert hdr == cols, (kind, hdr, cols)
        for line, row in enumerate(r, start=2):
            if len(row) != len(cols):
                continue
            buf.append([line] + [c.strip() for c in row])
            if len(buf) >= chunk:
                await db.executemany(stg_sql, buf)
                await db.commit()
                n += len(buf); buf = []
                if n % 30000 < chunk:
                    print(f"  import {kind}: {n}", flush=True)
        if buf:
            await db.executemany(stg_sql, buf); await db.commit(); n += len(buf)
    return {"stg_rows": n}


async def build_candidates(db: DB, batch: str) -> dict:
    """从 stg 转换到候选事实/维表，坏行进 rejects。"""
    fact = f"{TARGET_DB}.fact_order_item_{batch}"
    dsku = f"{TARGET_DB}.dim_sku_{batch}"
    duser = f"{TARGET_DB}.dim_user_{batch}"
    stgo = f"{TARGET_DB}.stg_order_{batch}"
    stgs = f"{TARGET_DB}.stg_sku_{batch}"
    stgu = f"{TARGET_DB}.stg_user_{batch}"
    rejects = f"{TARGET_DB}.jd_rejects"

    # 事实表：INSERT SELECT，严格转换；非法金额/日期/数量走 rejects（逐条留痕）
    fact_sql = f"""
    INSERT INTO {fact}
      (src_line, order_ID, user_ID, sku_ID, order_date, order_time, quantity, type,
       promise, original_unit_price, final_unit_price, direct_discount_per_unit,
       quantity_discount_per_unit, bundle_discount_per_unit, coupon_discount_per_unit,
       gift_item, dc_ori, dc_des, line_amount)
    SELECT src_line, order_ID, user_ID, sku_ID,
           STR_TO_DATE(order_date, '%Y-%m-%d'),
           STR_TO_DATE(SUBSTRING_INDEX(order_time, '.', 1), '%Y-%m-%d %H:%i:%s'),
           CAST(quantity AS SIGNED), type, promise,
           CAST(original_unit_price AS DECIMAL(20,8)),
           CAST(final_unit_price AS DECIMAL(20,8)),
           CAST(COALESCE(NULLIF(direct_discount_per_unit,''),'0') AS DECIMAL(20,8)),
           CAST(COALESCE(NULLIF(quantity_discount_per_unit,''),'0') AS DECIMAL(20,8)),
           CAST(COALESCE(NULLIF(bundle_discount_per_unit,''),'0') AS DECIMAL(20,8)),
           CAST(COALESCE(NULLIF(coupon_discount_per_unit,''),'0') AS DECIMAL(20,8)),
           CAST(gift_item AS SIGNED), dc_ori, dc_des,
           CAST(quantity AS SIGNED) * CAST(final_unit_price AS DECIMAL(20,8))
    FROM {stgo}
    WHERE order_date REGEXP '^[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}$'
      AND quantity REGEXP '^[0-9]+$'
      AND (final_unit_price REGEXP '^[0-9.\\-]+$' OR final_unit_price REGEXP '^[0-9.\\-]+e[0-9\\-]+$')
      AND order_ID <> '' AND user_ID <> '' AND sku_ID <> ''
    """
    await db.execute(fact_sql)
    # 坏行登记
    reject_sql = f"""
    INSERT INTO {rejects} (batch_id, source_file, line_no, field_name, reason)
    SELECT %s, %s, src_line, 'row', 'failed strict filter (date/qty/amount/key)'
    FROM {stgo}
    WHERE NOT (order_date REGEXP '^[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}$'
      AND quantity REGEXP '^[0-9]+$'
      AND NOT (final_unit_price REGEXP '^[0-9.\\-]+$' OR final_unit_price REGEXP '^[0-9.\\-]+e[0-9\\-]+$')
      AND order_ID <> '' AND user_ID <> '' AND sku_ID <> '')
    """
    await db.execute(reject_sql, (batch, FILE_FOR_KIND["order"]))
    await db.commit()

    # 维表：重复键隔离；数字字段用 REGEXP 保护，异常值置 NULL 并登记
    # 用 ROW_NUMBER 窗口函数一次扫描去重，避免相关子查询的 O(n^2) 全表扫描
    await db.execute(f"""
    INSERT INTO {dsku}
    SELECT sku_ID, ty, brand_ID, a1, a2, act, deact
    FROM (
      SELECT sku_ID,
             CASE WHEN type REGEXP '^[0-9]+$' THEN CAST(type AS SIGNED) ELSE NULL END AS ty,
             brand_ID,
             CASE WHEN attribute1 REGEXP '^\\-?[0-9]+(\\.[0-9]+)?$'
                  THEN CAST(attribute1 AS DECIMAL(20,8)) ELSE NULL END AS a1,
             CASE WHEN attribute2 REGEXP '^\\-?[0-9]+(\\.[0-9]+)?$'
                  THEN CAST(attribute2 AS DECIMAL(20,8)) ELSE NULL END AS a2,
             CASE WHEN activate_date REGEXP '^[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}$'
                  THEN STR_TO_DATE(activate_date,'%Y-%m-%d') ELSE NULL END AS act,
             CASE WHEN deactivate_date REGEXP '^[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}$'
                  THEN STR_TO_DATE(deactivate_date,'%Y-%m-%d') ELSE NULL END AS deact,
             ROW_NUMBER() OVER (PARTITION BY sku_ID ORDER BY src_line) AS rn
      FROM {stgs} WHERE sku_ID <> ''
    ) t WHERE rn = 1
    """)
    await db.execute(f"""
    INSERT INTO {rejects} (batch_id, source_file, line_no, field_name, reason)
    SELECT %s, %s, src_line, 'sku_ID', 'duplicate dimension key isolated'
    FROM (
      SELECT src_line, ROW_NUMBER() OVER (PARTITION BY sku_ID ORDER BY src_line) AS rn
      FROM {stgs} WHERE sku_ID <> ''
    ) t WHERE rn > 1
    """, (batch, FILE_FOR_KIND["sku"]))
    await db.execute(f"""
    INSERT INTO {duser}
    SELECT user_ID,
           CASE WHEN user_level REGEXP '^\\-?[0-9]+$' THEN CAST(user_level AS SIGNED) ELSE NULL END,
           first_order_month,
           CASE WHEN plus REGEXP '^[0-9]+$' THEN CAST(plus AS SIGNED) ELSE NULL END,
           gender, age, marital_status, education,
           CASE WHEN city_level REGEXP '^[0-9]+$' THEN CAST(city_level AS SIGNED) ELSE NULL END,
           purchase_power
    FROM {stgu} WHERE user_ID <> ''
    """)
    await db.commit()

    counts = {
        "fact_rows": (await db.fetchone(f"SELECT COUNT(*) FROM {fact}"))[0],
        "dim_sku_rows": (await db.fetchone(f"SELECT COUNT(*) FROM {dsku}"))[0],
        "dim_user_rows": (await db.fetchone(f"SELECT COUNT(*) FROM {duser}"))[0],
        "rejects": (await db.fetchone(f"SELECT COUNT(*) FROM {rejects} WHERE batch_id=%s", (batch,)))[0],
    }
    return counts


async def cmd_import(resume: bool = False):
    batch, hashes = compute_batch()
    print("=== IMPORT batch:", batch, "===")
    async with DB() as db:
        await db.ensure_db()
        await db.apply_schema(batch)
        await db.execute(f"USE {TARGET_DB}")
        # 批次登记
        await db.execute(f"""
          INSERT INTO jd_import_runs
            (batch_id, file_hashes, mapping_version, metric_version, started_at, status, note)
          VALUES (%s,%s,%s,%s,%s,'running',%s)
          ON DUPLICATE KEY UPDATE started_at=VALUES(started_at), status='running'
        """, (batch, json.dumps(hashes), MAPPING_VERSION, METRIC_VERSION, now(),
              "import started"))
        await db.commit()
        t0 = time.perf_counter()
        if resume:
            expected = {"sku": 31868, "user": 457298, "order": 549989}
            for kind, exp in expected.items():
                n = (await db.fetchone(f"SELECT COUNT(*) FROM stg_{kind}_{batch}"))[0]
                if n != exp:
                    print(f"BLOCKED resume: stg_{kind}={n}, expected {exp}"); sys.exit(2)
            print("  stg checkpoint verified (skip re-import)", flush=True)
        else:
            for kind in ("sku", "user", "order"):
                res = await import_table(db, batch, kind)
                print("  stg", kind, res["stg_rows"], flush=True)
        # 重建候选表，保证幂等
        for t in (f"fact_order_item_{batch}", f"dim_sku_{batch}", f"dim_user_{batch}"):
            await db.execute(f"DELETE FROM {TARGET_DB}.{t}")
        await db.execute(f"DELETE FROM {TARGET_DB}.jd_rejects WHERE batch_id=%s", (batch,))
        await db.commit()
        counts = await build_candidates(db, batch)
        print("  candidates:", counts, flush=True)
        await db.execute(f"""
          UPDATE jd_import_runs SET finished_at=%s, status='imported', row_counts=%s,
            fact_table=%s, dim_sku_table=%s, dim_user_table=%s
          WHERE batch_id=%s
        """, (now(), json.dumps(counts), f"fact_order_item_{batch}",
              f"dim_sku_{batch}", f"dim_user_{batch}", batch))
        await db.commit()
        print("import elapsed_sec:", round(time.perf_counter() - t0, 2))
        print("NEXT: verify")


async def cmd_build_dims():
    """只重建维表，不触碰已成功写入的事实表（大表 DELETE 回滚代价高的恢复路径）。"""
    batch, _ = compute_batch()
    dsku = f"{TARGET_DB}.dim_sku_{batch}"
    duser = f"{TARGET_DB}.dim_user_{batch}"
    stgs = f"{TARGET_DB}.stg_sku_{batch}"
    stgu = f"{TARGET_DB}.stg_user_{batch}"
    rejects = f"{TARGET_DB}.jd_rejects"
    print("=== BUILD DIMS batch:", batch, "===", flush=True)
    async with DB() as db:
        for t in (dsku, duser):
            await db.execute(f"DELETE FROM {t}")
        await db.execute(f"DELETE FROM {rejects} WHERE batch_id=%s AND field_name='sku_ID'", (batch,))
        await db.commit()

        # SKU 维表：窗口函数一次扫描去重
        await db.execute(f"""
        INSERT INTO {dsku}
        SELECT sku_ID, ty, brand_ID, a1, a2, act, deact
        FROM (
          SELECT sku_ID,
                 CASE WHEN type REGEXP '^[0-9]+$' THEN CAST(type AS SIGNED) ELSE NULL END AS ty,
                 brand_ID,
                 CASE WHEN attribute1 REGEXP '^\\-?[0-9]+(\\.[0-9]+)?$'
                      THEN CAST(attribute1 AS DECIMAL(20,8)) ELSE NULL END AS a1,
                 CASE WHEN attribute2 REGEXP '^\\-?[0-9]+(\\.[0-9]+)?$'
                      THEN CAST(attribute2 AS DECIMAL(20,8)) ELSE NULL END AS a2,
                 CASE WHEN activate_date REGEXP '^[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}$'
                      THEN STR_TO_DATE(activate_date,'%Y-%m-%d') ELSE NULL END AS act,
                 CASE WHEN deactivate_date REGEXP '^[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}$'
                      THEN STR_TO_DATE(deactivate_date,'%Y-%m-%d') ELSE NULL END AS deact,
                 ROW_NUMBER() OVER (PARTITION BY sku_ID ORDER BY src_line) AS rn
          FROM {stgs} WHERE sku_ID <> ''
        ) t WHERE rn = 1
        """)
        print("  dim_sku built", flush=True)
        await db.execute(f"""
        INSERT INTO {rejects} (batch_id, source_file, line_no, field_name, reason)
        SELECT %s, %s, src_line, 'sku_ID', 'duplicate dimension key isolated'
        FROM (
          SELECT src_line, ROW_NUMBER() OVER (PARTITION BY sku_ID ORDER BY src_line) AS rn
          FROM {stgs} WHERE sku_ID <> ''
        ) t WHERE rn > 1
        """, (batch, FILE_FOR_KIND["sku"]))
        await db.commit()

        # USER 维表
        await db.execute(f"""
        INSERT INTO {duser}
        SELECT user_ID,
               CASE WHEN user_level REGEXP '^\\-?[0-9]+$' THEN CAST(user_level AS SIGNED) ELSE NULL END,
               first_order_month,
               CASE WHEN plus REGEXP '^[0-9]+$' THEN CAST(plus AS SIGNED) ELSE NULL END,
               gender, age, marital_status, education,
               CASE WHEN city_level REGEXP '^[0-9]+$' THEN CAST(city_level AS SIGNED) ELSE NULL END,
               purchase_power
        FROM {stgu} WHERE user_ID <> ''
        """)
        await db.commit()
        print("  dim_user built", flush=True)

        counts = {
            "fact_rows": (await db.fetchone(f"SELECT COUNT(*) FROM {TARGET_DB}.fact_order_item_{batch}"))[0],
            "dim_sku_rows": (await db.fetchone(f"SELECT COUNT(*) FROM {dsku}"))[0],
            "dim_user_rows": (await db.fetchone(f"SELECT COUNT(*) FROM {duser}"))[0],
        }
        print("  counts:", counts, flush=True)
        await db.execute(f"""
          UPDATE {TARGET_DB}.jd_import_runs SET finished_at=%s, status='imported', row_counts=%s,
            fact_table='fact_order_item_{batch}', dim_sku_table='dim_sku_{batch}',
            dim_user_table='dim_user_{batch}'
          WHERE batch_id=%s
        """, (now(), json.dumps(counts), batch))
        await db.commit()
        print("NEXT: verify", flush=True)


# --------------------------------------------------------------------------
# verify：两条路径对照（路径A=source_reference.json，路径B=人工SQL）
# --------------------------------------------------------------------------
def load_ref():
    return json.loads((OUT / "source_reference.json").read_text(encoding="utf-8"))["order_baseline"]


SQL_PERIOD = """
SELECT CASE WHEN order_date < '2018-03-19' THEN 'prev' ELSE 'cur' END AS period_name,
       COUNT(*) AS item_rows, COUNT(DISTINCT order_ID) AS order_count,
       COUNT(DISTINCT user_ID) AS user_count,
       SUM(quantity) AS qty,
       SUM(CASE WHEN gift_item=1 THEN quantity ELSE 0 END) AS gift_qty,
       SUM(line_amount) AS amount
FROM {fact}
WHERE order_date >= '2018-03-12' AND order_date < '2018-03-26'
GROUP BY period_name
"""

SQL_FULL = """
SELECT COUNT(*), COUNT(DISTINCT order_ID), COUNT(DISTINCT user_ID), COUNT(DISTINCT sku_ID),
       SUM(quantity), SUM(CASE WHEN gift_item=1 THEN quantity ELSE 0 END), SUM(line_amount),
       MIN(order_date), MAX(order_date)
FROM {fact}
"""

SQL_DAILY = """
SELECT order_date, COUNT(*), COUNT(DISTINCT order_ID), SUM(quantity),
       SUM(CASE WHEN gift_item=1 THEN quantity ELSE 0 END), SUM(line_amount)
FROM {fact} GROUP BY order_date ORDER BY order_date
"""

SQL_JOIN = """
SELECT COUNT(*), COUNT(DISTINCT o.order_ID), SUM(o.line_amount)
FROM {fact} o LEFT JOIN {dsku} s ON o.sku_ID=s.sku_ID
            LEFT JOIN {duser} u ON o.user_ID=u.user_ID
"""


async def cmd_verify():
    batch, hashes = compute_batch()
    ref = load_ref()
    rows = []
    def chk(metric, csv_v, mysql_v, tol="0.0001"):
        csv_d, mys_d = Decimal(str(csv_v)), Decimal(str(mysql_v))
        diff = csv_d - mys_d
        ok = abs(diff) <= Decimal(tol)
        rows.append({"metric": metric, "csv": str(csv_d), "mysql": str(mys_d),
                     "diff": str(diff), "status": "PASS" if ok else "FAIL"})
        print(f"  [{'PASS' if ok else 'FAIL'}] {metric}: CSV={csv_d} MySQL={mys_d} diff={diff}")

    print("=== VERIFY batch:", batch, "===")
    async with DB(database=TARGET_DB) as db:
        fact = f"{TARGET_DB}.fact_order_item_{batch}"
        dsku = f"{TARGET_DB}.dim_sku_{batch}"
        duser = f"{TARGET_DB}.dim_user_{batch}"
        # 全量
        f = await db.fetchone(SQL_FULL.format(fact=fact))
        base = ref["full_month"]
        for name, cv, mv in [
            ("全月明细行", base["rows"], f[0]),
            ("全月去重订单", base["order_count"], f[1]),
            ("全月去重用户", base["user_count"], f[2]),
            ("全月去重SKU", base["sku_count"], f[3]),
            ("全月销量", base["qty"], f[4]),
            ("全月赠品件数", base["gift_qty"], f[5]),
        ]:
            chk(name, cv, mv, tol="0")
        chk("全月成交额", q4(base["amount"]), q4(f[6]))
        # 日期覆盖
        chk("最小日期", 1, 1 if str(f[7])[:10] == min(ref["daily"]) else 0, tol="0")
        chk("最大日期", 1, 1 if str(f[8])[:10] == max(ref["daily"]) else 0, tol="0")
        # 两周
        pr = await db.fetchall(SQL_PERIOD.format(fact=fact))
        pd = {r[0]: r for r in pr}
        for key, refkey in [("prev", "prev_week"), ("cur", "cur_week")]:
            r = pd[key]; b = ref[refkey]
            for name, cv, mv in [
                (f"{key}明细行", b["rows"], r[1]),
                (f"{key}去重订单", b["order_count"], r[2]),
                (f"{key}去重用户", b["user_count"], r[3]),
                (f"{key}销量", b["qty"], r[4]),
                (f"{key}赠品件数", b["gift_qty"], r[5]),
            ]:
                chk(name, cv, mv, tol="0")
            chk(f"{key}成交额", q4(b["amount"]), q4(r[6]))
            chk(f"{key}客单价", q4(b["aov"]), q4(Decimal(str(r[6])) / Decimal(r[2])))
        # 每日
        dy = await db.fetchall(SQL_DAILY.format(fact=fact))
        daily_map = {str(r[0])[:10]: r for r in dy}
        chk("每日分组数", len(ref["daily"]), len(daily_map), tol="0")
        # 左连接不放大
        j = await db.fetchone(SQL_JOIN.format(fact=fact, dsku=dsku, duser=duser))
        chk("左连接明细数不变", f[0], j[0], tol="0")
        chk("左连接订单数不变", f[1], j[1], tol="0")
        chk("左连接金额不变", q4(f[6]), q4(j[2]))

    failed = [r for r in rows if r["status"] != "PASS"]
    write_json(OUT / "reconciliation.json", {"batch": batch, "checks": rows,
               "pass": len(rows) - len(failed), "fail": len(failed)})
    print(f"VERIFY summary: {len(rows)-len(failed)} PASS / {len(failed)} FAIL")
    if failed:
        print("FAILED:", [r["metric"] for r in failed])
        sys.exit(2)


# --------------------------------------------------------------------------
# publish / status / rollback
# --------------------------------------------------------------------------
async def cmd_publish():
    batch, hashes = compute_batch()
    async with DB(database=TARGET_DB) as db:
        # 只允许发布已 verify 通过的批次
        rec = (OUT / "reconciliation.json")
        if not rec.exists():
            print("BLOCKED: 未找到 verify 结果，禁止发布"); sys.exit(2)
        r = json.loads(rec.read_text(encoding="utf-8"))
        if r.get("batch") != batch or r.get("fail", 1) != 0:
            print("BLOCKED: verify 未通过或批次不匹配，禁止发布"); sys.exit(2)
        # 校验输入哈希未变
        run = await db.fetchone("SELECT file_hashes FROM jd_import_runs WHERE batch_id=%s", (batch,))
        if not run or json.loads(run[0]) != hashes:
            print("BLOCKED: 输入哈希已变化，禁止发布"); sys.exit(2)
        prev = await db.fetchone("SELECT current_batch FROM jd_publish WHERE id=1")
        prev_batch = prev[0] if prev else None
        await db.execute("UPDATE jd_publish SET current_batch=%s, updated_at=NOW() WHERE id=1", (batch,))
        # 受控视图指向当前批次
        for v, t in [
            ("v_fact_order_item", f"fact_order_item_{batch}"),
            ("v_dim_sku", f"dim_sku_{batch}"),
            ("v_dim_user", f"dim_user_{batch}"),
        ]:
            await db.execute(f"DROP VIEW IF EXISTS {TARGET_DB}.{v}")
            await db.execute(f"""CREATE VIEW {TARGET_DB}.{v} AS
                SELECT * FROM {TARGET_DB}.{t}""")
        await db.commit()
        BATCH_LOG.write_text(batch, encoding="utf-8")
        write_json(OUT / "publish.json", {"batch": batch, "previous_batch": prev_batch,
                    "published_at": now(), "views": ["v_fact_order_item", "v_dim_sku", "v_dim_user"]})
        print("PUBLISHED batch:", batch, "previous:", prev_batch)


async def cmd_status():
    async with DB(database=TARGET_DB) as db:
        cur = await db.fetchone("SELECT current_batch, updated_at FROM jd_publish WHERE id=1")
        print("current published batch:", cur[0] if cur else None, "at", cur[1] if cur else None)
        runs = await db.fetchall("SELECT batch_id,status,row_counts,finished_at FROM jd_import_runs ORDER BY started_at")
        for r in runs:
            print(" run", r[0], r[1], r[3], r[2])
        try:
            v = await db.fetchone("SELECT COUNT(*), SUM(line_amount) FROM v_fact_order_item")
            print(" view rows / amount:", v)
        except Exception as e:
            print(" view not ready:", str(e)[:100])


async def cmd_case_study():
    """真实经营案例：两周对比 + SKU 变化贡献 + 用户分组（全部基于已发布视图）。"""
    print("=== CASE STUDY: 2018-03-19~25 vs 03-12~18 ===", flush=True)
    async with DB(database=TARGET_DB) as db:
        # 1) 周期完整性：逐日明细行数
        daily = {str(r[0])[:10]: r[1] for r in await db.fetchall(f"""
          SELECT order_date, COUNT(*) FROM {TARGET_DB}.v_fact_order_item
          WHERE order_date >= '2018-03-12' AND order_date < '2018-03-26'
          GROUP BY order_date ORDER BY order_date
        """)}
        prev_days = [f"2018-03-{d:02d}" for d in range(12, 19)]
        cur_days = [f"2018-03-{d:02d}" for d in range(19, 26)]
        prev_missing = [d for d in prev_days if d not in daily]
        cur_missing = [d for d in cur_days if d not in daily]
        print("周期完整性: 基期", len(prev_days) - len(prev_missing), "/7 天, 当期",
              len(cur_days) - len(cur_missing), "/7 天", flush=True)
        print("  基期缺失:", prev_missing or "无", " 当期缺失:", cur_missing or "无", flush=True)

        # 2) 核心指标
        metrics = {r[0]: r for r in await db.fetchall(f"""
          SELECT CASE WHEN order_date < '2018-03-19' THEN '基期' ELSE '当期' END AS p,
                 COUNT(*) AS rows_, COUNT(DISTINCT order_ID) AS orders,
                 COUNT(DISTINCT user_ID) AS users, SUM(quantity) AS qty,
                 SUM(line_amount) AS amount
          FROM {TARGET_DB}.v_fact_order_item
          WHERE order_date >= '2018-03-12' AND order_date < '2018-03-26'
          GROUP BY p ORDER BY p
        """)}
        result = {"period_completeness": {"prev_days": 7 - len(prev_missing), "cur_days": 7 - len(cur_missing),
                   "prev_missing": prev_missing, "cur_missing": cur_missing}}
        summary = {}
        for p in ("基期", "当期"):
            r = metrics[p]
            summary[p] = {"明细行": int(r[1]), "订单数": int(r[2]), "用户数": int(r[3]), "销量": int(r[4]),
                          "成交额": str(q4(r[5])), "客单价": str(q4(Decimal(r[5]) / Decimal(r[2])))}
            print(f"  {p}: 成交额={q4(r[5])} 订单={r[2]} 客单价={q4(Decimal(r[5])/Decimal(r[2]))} 销量={r[4]}", flush=True)
        amt_prev = Decimal(metrics["基期"][5]); amt_cur = Decimal(metrics["当期"][5])
        delta = amt_cur - amt_prev
        rate = (delta / amt_prev * 100).quantize(Decimal("0.01")) if amt_prev else None
        summary["变化"] = {"成交额变化额": str(q4(delta)), "变化率%": str(rate)}
        print(f"  变化: {q4(delta)} 元 ({rate}%)", flush=True)
        result["metrics"] = summary

        # 3) SKU 变化贡献（两期并集，全量计算，非 Top5 相减）
        sku_rows = await db.fetchall(f"""
          SELECT sku_ID,
                 SUM(CASE WHEN order_date >= '2018-03-19' THEN line_amount ELSE -line_amount END) AS delta
          FROM {TARGET_DB}.v_fact_order_item
          WHERE order_date >= '2018-03-12' AND order_date < '2018-03-26'
          GROUP BY sku_ID
        """)
        sku_delta = [(r[0], Decimal(r[1])) for r in sku_rows]
        down = sorted(sku_delta, key=lambda x: (x[1], x[0]))[:5]
        up = sorted(sku_delta, key=lambda x: (-x[1], x[0]))[:5]
        total_delta = sum(d for _, d in sku_delta)
        rest = total_delta - sum(d for _, d in down) - sum(d for _, d in up)
        def sku_name(sid):
            return sid  # SKU 维表无可解释的商品名，按编码列示，不编造
        print("  降幅 Top5:", [(s, str(q4(d))) for s, d in down], flush=True)
        print("  增幅 Top5:", [(s, str(q4(d))) for s, d in up], flush=True)
        print(f"  SKU 差额之和={q4(total_delta)} (应等于整体变化 {q4(delta)})", flush=True)
        result["sku_contribution"] = {
            "down_top5": [{"sku": s, "delta": str(q4(d))} for s, d in down],
            "up_top5": [{"sku": s, "delta": str(q4(d))} for s, d in up],
            "rest_sum": str(q4(rest)), "sum_check": str(q4(total_delta))}

        # 4) 用户分组（user_level 编码，保留未知 -1）
        grp = await db.fetchall(f"""
          SELECT COALESCE(u.user_level, -1) AS lvl, COUNT(DISTINCT o.order_ID) AS orders,
                 SUM(o.line_amount) AS amount
          FROM {TARGET_DB}.v_fact_order_item o
          LEFT JOIN {TARGET_DB}.v_dim_user u ON o.user_ID = u.user_ID
          WHERE o.order_date >= '2018-03-12' AND o.order_date < '2018-03-26'
          GROUP BY lvl ORDER BY lvl
        """)
        grp_sum = sum(Decimal(r[2]) for r in grp)
        print("  用户分组(user_level)金额:", [(r[0], str(q4(r[2]))) for r in grp], flush=True)
        print(f"  分组金额之和={q4(grp_sum)}", flush=True)
        result["user_group"] = {"field": "user_level(编码，未做画像解释)",
                                "groups": [{"level": r[0], "orders": r[1], "amount": str(q4(r[2]))} for r in grp],
                                "sum": str(q4(grp_sum))}

        write_json(OUT / "case_study.json", result)
        print("CASE STUDY saved -> case_study.json", flush=True)


async def cmd_rollback(execute: bool):
    print("=== ROLLBACK preview ===")
    pub = OUT / "publish.json"
    if not pub.exists():
        print("no published batch record; nothing to roll back"); return
    info = json.loads(pub.read_text(encoding="utf-8"))
    prev = info.get("previous_batch")
    print("current:", info["batch"], "-> previous:", prev or "(none)")
    if not prev:
        print("首批无前版本： rollback 将停用候选发布视图（保留文件与原库）")
    if not execute:
        print("预览模式，未执行。加 --execute 才真正切换。")
        return
    async with DB(database=TARGET_DB) as db:
        if prev:
            await db.execute("UPDATE jd_publish SET current_batch=%s,updated_at=NOW() WHERE id=1", (prev,))
            for v, t in [("v_fact_order_item", f"fact_order_item_{prev}"),
                         ("v_dim_sku", f"dim_sku_{prev}"), ("v_dim_user", f"dim_user_{prev}")]:
                await db.execute(f"DROP VIEW IF EXISTS {TARGET_DB}.{v}")
                await db.execute(f"CREATE VIEW {TARGET_DB}.{v} AS SELECT * FROM {TARGET_DB}.{t}")
            BATCH_LOG.write_text(prev, encoding="utf-8")
        else:
            await db.execute("UPDATE jd_publish SET current_batch=NULL,updated_at=NOW() WHERE id=1")
            for v in ("v_fact_order_item", "v_dim_sku", "v_dim_user"):
                await db.execute(f"DROP VIEW IF EXISTS {TARGET_DB}.{v}")
        await db.commit()
        print("rollback executed. 未删除任何表/库/文件。")


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd == "plan":
        asyncio.run(cmd_plan())
    elif cmd == "import":
        asyncio.run(cmd_import())
    elif cmd == "resume":
        asyncio.run(cmd_import(resume=True))
    elif cmd == "build-dims":
        asyncio.run(cmd_build_dims())
    elif cmd == "case-study":
        asyncio.run(cmd_case_study())
    elif cmd == "verify":
        asyncio.run(cmd_verify())
    elif cmd == "publish":
        asyncio.run(cmd_publish())
    elif cmd == "status":
        asyncio.run(cmd_status())
    elif cmd == "rollback":
        asyncio.run(cmd_rollback("--execute" in sys.argv))
    else:
        print("unknown command:", cmd)


if __name__ == "__main__":
    main()
