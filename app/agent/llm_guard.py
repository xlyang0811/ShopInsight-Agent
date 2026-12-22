"""LLM 调用串行化保护 + 瞬时错误重试。

当前使用的 OpenAI 兼容服务在多路并发请求下会出现请求挂起：四个并发调用中有一路
长时间无响应。LangGraph 的字段/取值/指标三路召回天然并行，但它们共享同一个模型
服务端；这里用全局异步锁把实际模型请求串行化，保留图层面的并行召回结构，同时
避免触发服务端并发限流。

此外，服务端偶发连接中断（ServerDisconnectedError / 超时 / 429 / 5xx）会让整个
查询链失败。这类瞬时错误重试一次通常即可恢复，因此对实际模型请求加指数退避重试。
业务性错误（如 JSON 解析失败、提示词问题）不重试，避免掩盖真实缺陷或浪费额度。
"""

import asyncio
from typing import Any

from app.core import observability as obs
from app.core.log import logger

_llm_lock = asyncio.Lock()

# 单次调用最多尝试次数（含首次），退避基数秒：1s -> 2s
MAX_ATTEMPTS = 3
BACKOFF_BASE = 1.0

# 瞬时错误特征：同时匹配异常类名与消息文本，兼容 httpx / openai / langchain 各层包装
_TRANSIENT_MARKERS = (
    "serverdisconnected",
    "server disconnected",
    "connectionerror",
    "connection error",
    "connecterror",
    "remoteprotocolerror",
    "apiconnectionerror",
    "apitimeouterror",
    "ratelimiterror",
    "internalservererror",
    "timeout",
    "timed out",
    "temporarily unavailable",
    "error code: 429",
    "error code: 5",
    "broken pipe",
)


def _is_transient(exc: BaseException) -> bool:
    """判断异常是否为可重试的瞬时错误。"""
    text = f"{type(exc).__name__} {exc}".lower()
    return any(marker in text for marker in _TRANSIENT_MARKERS)


async def guarded_ainvoke(chain: Any, payload: Any) -> Any:
    """在全局锁内执行 LCEL chain 的异步调用，瞬时错误指数退避重试。"""
    async with _llm_lock:
        last_exc: BaseException | None = None
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                if obs.current.get() is None:
                    return await chain.ainvoke(payload)
                from langchain_core.callbacks import UsageMetadataCallbackHandler

                usage = UsageMetadataCallbackHandler()
                with obs.span("model", "LangChain", attempt=attempt) as node:
                    result = await chain.ainvoke(payload, config={"callbacks": [usage]})
                    for model, counts in usage.usage_metadata.items():
                        node["data"].update(
                            model=model,
                            input=counts.get("input_tokens"),
                            output=counts.get("output_tokens"),
                            total=counts.get("total_tokens"),
                        )
                    return result
            except Exception as e:
                last_exc = e
                if not _is_transient(e) or attempt == MAX_ATTEMPTS:
                    raise
                delay = BACKOFF_BASE * (2 ** (attempt - 1))
                logger.warning(
                    f"LLM 调用第 {attempt}/{MAX_ATTEMPTS} 次遇瞬时错误"
                    f"（{type(e).__name__}），{delay:.0f}s 后重试：{e}"
                )
                await asyncio.sleep(delay)
        # 理论不可达，兜底防止类型检查误判
        assert last_exc is not None
        raise last_exc


async def guarded_fc_create(create_fn: Any, *, observer=None, **kwargs: Any) -> Any:
    """在全局锁内执行 OpenAI 原生 chat.completions.create（function calling 用）。

    function calling 走 AsyncOpenAI 原生客户端而非 LCEL chain，但共享同一个模型
    服务端，因此必须复用 _llm_lock 串行化，避免触发服务端并发挂起。重试策略与
    guarded_ainvoke 完全一致，保证两条链路的可靠性行为一致。
    """
    if observer:
        observer("waiting")
    async with _llm_lock:
        if observer:
            observer("acquired")
        last_exc: BaseException | None = None
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                with obs.span(
                    "model", "AgentLoop", model=kwargs.get("model"), attempt=attempt
                ) as node:
                    result = await create_fn(**kwargs)
                    if node:
                        u = getattr(result, "usage", None)
                        node["data"].update(
                            response_model=getattr(result, "model", None),
                            input=getattr(u, "prompt_tokens", None),
                            output=getattr(u, "completion_tokens", None),
                            total=getattr(u, "total_tokens", None),
                        )
                    return result
            except Exception as e:
                if observer:
                    observer("model_error", kind=type(e).__name__, attempt=attempt)
                last_exc = e
                if not _is_transient(e) or attempt == MAX_ATTEMPTS:
                    raise
                # 京东请求给服务端留出释放并发名额的时间。
                delay = (5 if observer else BACKOFF_BASE) * (2 ** (attempt - 1))
                logger.warning(
                    f"FC 调用第 {attempt}/{MAX_ATTEMPTS} 次遇瞬时错误"
                    f"（{type(e).__name__}），{delay:.0f}s 后重试：{e}"
                )
                await asyncio.sleep(delay)
        assert last_exc is not None
        raise last_exc
