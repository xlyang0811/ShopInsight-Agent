"""JD 阶段1-2 共用常量与工具。

只依赖标准库 + 项目现有 .venv（asyncmy），不引入新依赖。
所有路径基于文件位置推算，避免依赖进程 cwd。
"""
from __future__ import annotations

import csv
import hashlib
import json
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
BASE = ROOT
RAW = BASE / "data" / "jd" / "raw"
RUNS = BASE / "data" / "jd" / "runs"

TARGET_DB = "shopkeeper_jd"

# 预期文件与远端来源（镜像仓库，外网不可达时无法固定 commit）
SOURCES = {
    "JD_order_data.csv": {
        "url": "https://huggingface.co/datasets/a6687543/MSOM_Data_Driven_Challenge_2020/resolve/main/JD_order_data.csv?download=true",
        "expected_bytes": 58859000,
    },
    "JD_sku_data.csv": {
        "url": "https://huggingface.co/datasets/a6687543/MSOM_Data_Driven_Challenge_2020/resolve/main/JD_sku_data.csv?download=true",
        "expected_bytes": 1080000,
    },
    "JD_user_data.csv": {
        "url": "https://huggingface.co/datasets/a6687543/MSOM_Data_Driven_Challenge_2020/resolve/main/JD_user_data.csv?download=true",
        "expected_bytes": 17900000,
    },
    "MSOM%20Research%20Challenge_jan5_2020_final%20%281%29.docx": {
        "url": "https://huggingface.co/datasets/a6687543/MSOM_Data_Driven_Challenge_2020/resolve/main/MSOM%20Research%20Challenge_jan5_2020_final%20%281%29.docx?download=true",
        "expected_bytes": 199000,
    },
}

# 字段定义：name, 中文含义, 来源(paper Table/字段说明), 原始类型, 目标类型, 备注
ORDER_FIELDS = [
    ("order_ID", "订单号（匿名编码）", "paper Table4", "str", "VARCHAR(32)", "一个订单可含多个SKU，同号多行；非主键"),
    ("user_ID", "用户号（匿名编码）", "paper Table4", "str", "VARCHAR(32)", "保留前导零与大小写"),
    ("sku_ID", "商品SKU号（匿名编码）", "paper Table4", "str", "VARCHAR(32)", "保留前导零与大小写"),
    ("order_date", "下单日期", "paper Table4", "date", "DATE", "格式 yyyy-mm-dd；左闭右开区间分析"),
    ("order_time", "下单时间", "paper Table4", "datetime", "DATETIME(0)", "源含 .0 小数秒，解析后截断到秒"),
    ("quantity", "购买件数", "paper Table4", "int", "INT", "数量，非订单数"),
    ("type", "SKU 类型", "paper Table4", "str", "VARCHAR(8)", "1P/3P 标记，原样保留并统计取值"),
    ("promise", "承诺送达时长", "paper Table4", "int", "INT", "原样保留"),
    ("original_unit_price", "原价（单件）", "paper Table4", "decimal", "DECIMAL(18,4)", "吊牌价"),
    ("final_unit_price", "实付价（单件）", "paper Table4", "decimal", "DECIMAL(18,4)", "顾客实付，已含全部优惠；成交额=quantity*该值"),
    ("direct_discount_per_unit", "单品直降（单件）", "paper Table4", "decimal", "DECIMAL(18,4)", "SKU direct discount"),
    ("quantity_discount_per_unit", "数量折扣（单件）", "paper Table4", "decimal", "DECIMAL(18,4)", "order级按规则分摊到SKU"),
    ("bundle_discount_per_unit", "组合折扣（单件）", "paper Table4", "decimal", "DECIMAL(18,4)", "bundle promotion"),
    ("coupon_discount_per_unit", "优惠券折扣（单件）", "paper Table4", "decimal", "DECIMAL(18,4)", "coupon 分摊"),
    ("gift_item", "赠品标记", "paper Table4", "int", "TINYINT", "值=1 为赠品；赠品 final_unit_price 应为0"),
    ("dc_ori", "发货配送中心ID", "paper Table4", "str", "VARCHAR(32)", "原样保留"),
    ("dc_des", "目的配送中心ID", "paper Table4", "str", "VARCHAR(32)", "原样保留"),
]

SKU_FIELDS = [
    ("sku_ID", "商品SKU号", "paper Table1", "str", "VARCHAR(32)", "主键，需验证唯一"),
    ("type", "SKU 归属类型", "paper Table1", "int", "TINYINT", "1=1P(JD自营), 2=3P(第三方)"),
    ("brand_ID", "品牌ID（匿名）", "paper Table1", "str", "VARCHAR(32)", "原样保留，不还原品牌名"),
    ("attribute1", "匿名属性1", "paper Table1", "decimal", "DECIMAL(18,4)", "类别未披露，原样保留"),
    ("attribute2", "匿名属性2", "paper Table1", "decimal", "DECIMAL(18,4)", "类别未披露，原样保留"),
    ("activate_date", "上架日期", "paper Table1", "date", "DATE", "通常为空，仅3月内上架才有值"),
    ("deactivate_date", "下架日期", "paper Table1", "date", "DATE", "通常为空"),
]

USER_FIELDS = [
    ("user_ID", "用户号（匿名）", "paper Table2", "str", "VARCHAR(32)", "主键，需验证唯一；保留前导零"),
    ("user_level", "用户等级", "paper Table2", "int", "SMALLINT", "0-4普通；10企业；-1首单；含义已核实可做分组"),
    ("first_order_month", "首次下单月份", "paper Table2", "str", "VARCHAR(7)", "格式 yyyy-mm"),
    ("plus", "PLUS会员标记", "paper Table2", "int", "TINYINT", "是否已开通 PLUS"),
    ("gender", "性别（估计）", "paper Table2", "str", "VARCHAR(8)", "估计值，原样保留"),
    ("age", "年龄段（估计）", "paper Table2", "str", "VARCHAR(16)", "估计值，如 26-35"),
    ("marital_status", "婚姻状况（估计）", "paper Table2", "str", "VARCHAR(16)", "估计值，原样保留"),
    ("education", "学历（估计）", "paper Table2", "str", "VARCHAR(16)", "估计值，原样保留"),
    ("city_level", "城市级别", "paper Table2", "int", "TINYINT", "1-5；1最发达，5最小；含义已核实可做分组"),
    ("purchase_power", "购买力（估计）", "paper Table2", "str", "VARCHAR(16)", "估计值，原样保留"),
]

FIELD_DEFS = {
    "order": ORDER_FIELDS,
    "sku": SKU_FIELDS,
    "user": USER_FIELDS,
}

FILE_FOR_KIND = {
    "order": "JD_order_data.csv",
    "sku": "JD_sku_data.csv",
    "user": "JD_user_data.csv",
}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def iter_rows(path: Path):
    """逐行读 CSV（utf-8-sig），yield list[str]，不含表头。"""
    with open(path, "r", encoding="utf-8-sig", errors="strict", newline="") as f:
        r = csv.reader(f)
        header = next(r)
        yield header
        for row in r:
            yield row


def dec(value: str) -> Decimal:
    """空串视为 0 金额仅用于折扣汇总；核心金额字段另做空值统计。"""
    v = (value or "").strip()
    return Decimal(v) if v else Decimal("0")


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
