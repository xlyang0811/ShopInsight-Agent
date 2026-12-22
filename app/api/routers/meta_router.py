"""
元数据与反馈接口路由

提供两条把"平台能力"产品化的接口：
1. GET  /api/dictionary —— 只读数据字典，让用户知道这个 Agent 懂哪些表和指标，
   同时把指标口径矛盾显式暴露出来，作为指标治理的可观察入口。
2. POST /api/feedback   —— 把用户对某次结果的点赞/点错回写到评测候选池，
   让静态评测集升级为可持续积累的飞轮。

这两条接口不触碰问数主链路，属于独立的横切能力。
"""

import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal, Optional

import yaml
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.core.log import logger

meta_router = APIRouter()

# 以文件位置定位项目根目录，避免依赖进程启动时的 cwd
_PROJECT_ROOT = Path(__file__).resolve().parents[3]
_META_CONFIG_PATH = _PROJECT_ROOT / "conf" / "meta_config.yaml"
_FEEDBACK_PATH = _PROJECT_ROOT / "data" / "feedback.jsonl"

# 北京时间，避免反馈时间戳与用户感知不一致
_CST = timezone(timedelta(hours=8))


def _metric_note(metric: dict[str, Any]) -> Optional[str]:
    """检测指标描述与依赖字段之间的口径矛盾。

    这是一个可解释的规则：当描述强调"金额/价值"却依赖数量型字段时，
    极可能是配置错误。评测阶段已发现 AOV 存在这一问题，这里把它产品化暴露。
    """
    description = str(metric.get("description") or "")
    columns = " ".join(str(c) for c in (metric.get("relevant_columns") or [])).lower()
    if ("金额" in description or "value" in description.lower()) and (
        "quantity" in columns or "count" in columns
    ):
        return "描述为金额口径，但依赖字段是数量型；疑似指标配置矛盾，需人工确认。"
    return None


@meta_router.get("/api/dictionary")
async def get_dictionary(dataset: Literal["demo", "jd"] = "demo"):
    """返回数据字典：表、字段、别名、指标及其口径提示"""

    try:
        path = _META_CONFIG_PATH.with_name("meta_config_jd.yaml") if dataset == "jd" else _META_CONFIG_PATH
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception as exc:
        logger.error(f"读取数据字典配置失败: {exc}")
        raise HTTPException(status_code=500, detail="数据字典配置读取失败")

    tables: list[dict[str, Any]] = []
    for table in raw.get("tables") or []:
        columns = []
        for column in table.get("columns") or []:
            columns.append(
                {
                    "name": column.get("name", ""),
                    "role": column.get("role", ""),
                    "description": column.get("description", ""),
                    "alias": column.get("alias") or [],
                    "synced": bool(column.get("sync", False)),
                }
            )
        tables.append(
            {
                "name": table.get("name", ""),
                "role": table.get("role", ""),
                "description": table.get("description", ""),
                "columns": columns,
            }
        )

    metrics: list[dict[str, Any]] = []
    for metric in raw.get("metrics") or []:
        metrics.append(
            {
                "name": metric.get("name", ""),
                "description": metric.get("description", ""),
                "relevant_columns": metric.get("relevant_columns") or [],
                "alias": metric.get("alias") or [],
                "note": _metric_note(metric),
            }
        )

    return {
        "tables": tables,
        "metrics": metrics,
        "stats": {
            "tables": len(tables),
            "columns": sum(len(t["columns"]) for t in tables),
            "metrics": len(metrics),
        },
    }


class FeedbackSchema(BaseModel):
    """一次结果反馈的载荷"""

    query: str
    sql: Optional[str] = None
    result: Any = None
    verdict: Literal["up", "down"]
    comment: Optional[str] = None
    message_id: Optional[str] = None


@meta_router.post("/api/feedback")
async def post_feedback(payload: FeedbackSchema):
    """把反馈写入评测候选池；相同 query+sql+verdict 幂等只记一次"""

    _FEEDBACK_PATH.parent.mkdir(parents=True, exist_ok=True)

    digest = hashlib.sha256(
        f"{payload.query}|{payload.sql or ''}|{payload.verdict}".encode("utf-8")
    ).hexdigest()[:16]

    # 幂等检查：文件通常很小，逐行比对即可，避免引入额外存储依赖
    if _FEEDBACK_PATH.exists():
        try:
            for line in _FEEDBACK_PATH.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    if json.loads(line).get("id") == digest:
                        return {"ok": True, "duplicate": True, "id": digest}
                except json.JSONDecodeError:
                    continue
        except OSError as exc:
            logger.error(f"读取反馈文件失败: {exc}")

    record = {
        "id": digest,
        "query": payload.query,
        "sql": payload.sql,
        "result": payload.result,
        "verdict": payload.verdict,
        "comment": payload.comment,
        "message_id": payload.message_id,
        "created_at": datetime.now(_CST).isoformat(timespec="seconds"),
    }

    try:
        with _FEEDBACK_PATH.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
    except OSError as exc:
        logger.error(f"写入反馈文件失败: {exc}")
        raise HTTPException(status_code=500, detail="反馈写入失败")

    return {"ok": True, "duplicate": False, "id": digest}
