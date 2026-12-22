"""公开版只返回业务结果，不收集或导出请求链路。"""

import json
import re
from contextlib import nullcontext
from contextvars import ContextVar

from starlette.responses import StreamingResponse

current = ContextVar("trace", default=None)


def redact(value):
    text = re.sub(
        r"(?i)(?:bearer\s+|(?:api[_-]?key|password|token|密钥|密码)\s*[:=：]\s*)[^\s,，;]+|sk-[\w-]{8,}|[\w.+-]+@[\w.-]+\.\w+|(?<!\d)1[3-9]\d{9}(?!\d)",
        "[已隐藏]",
        str(value),
    )
    return text[:6000]


# 保留业务模块的调用接口，关闭采集和写盘。
def update(**fields):
    pass


def span(kind, name, **data):
    return nullcontext({})


def tool(fn):
    return fn


def graph_node(fn):
    return fn


def response(stream, query, dataset):
    async def results():
        async for chunk in stream:
            event = json.loads(chunk.strip().removeprefix("data:"))
            if event["type"] in ("answer", "result", "error"):
                fields = {"answer": "content", "result": "data", "error": "message"}
                field = fields[event["type"]]
                payload = {"type": event["type"], field: event.get(field)}
            elif event["type"] == "insight":
                # 仅保留报表和下一轮追问必需的字段。
                keys = ("type", "period_task", "window_task", "contributions",
                        "result_scope", "window_mode")
                payload = {k: event[k] for k in keys if k in event}
            else:
                continue
            yield "data: " + json.dumps(payload, ensure_ascii=False) + "\n\n"

    return StreamingResponse(results(), media_type="text/event-stream")
