"""完整版 C：Function Calling 多轮 Agent 决策循环。

与固定流水线不同，本模块把决策权交给模型：
- 模型先看问题，自主选择调用 get_metric / get_schema / execute_sql 或直接用自然语言回答；
- 工具结果作为 tool message 回灌，模型据此决定下一步（继续调用工具或给出最终答案）；
- 最多循环 MAX_ROUNDS 轮，超限则强制收敛，避免无限调用。

可靠性设计：
- 模型调用走 llm_guard.guarded_fc_create，复用全局锁与瞬时错误重试；
- 未知工具名、参数解析失败都转成 tool message 反馈给模型，不直接抛异常中断；
- 全程 SSE 事件可观测：decision / tool_call / tool_result / answer / error。
"""

import json
from collections.abc import AsyncGenerator
from contextlib import nullcontext
from typing import Any

from openai import AsyncOpenAI

from app.agent.llm_guard import guarded_fc_create
from app.agent.tools import (
    TOOL_NAMES,
    TOOL_SCHEMAS,
    run_execute_sql,
    run_get_metric,
    run_get_schema,
)
from app.conf.app_config import app_config
from app.core import observability as obs
from app.core.log import logger

MAX_ROUNDS = 6

SYSTEM_PROMPT = """你是电商销售数据分析助手。你可以调用工具获取口径、字段信息或查询数据。

规则：
1. 用户询问指标口径/定义/含义/怎么算时，必须先调用 get_metric，再基于返回的真实定义作答，不得凭记忆回答。
2. 用户提到某个业务词需要确认对应字段，或询问表/字段构成时，调用 get_schema。
3. 用户需要具体数据/统计/排名/汇总时，调用 execute_sql。question 写完整问题。
4. 一句话里既问口径又要数据时，先调 get_metric 拿口径，再把口径写进 execute_sql 的 question。
5. 与电商数据无关的问题（天气、闲聊、通用知识），不要调用任何工具，直接说明你只能回答电商销售数据相关问题。
6. 调用工具拿到结果后，用自然语言组织最终答案，必须引用工具返回的具体数值或定义，不得编造。
7. 最终回答简洁、分点、用中文。不要输出 Markdown 代码块。
8. 用户使用业务词（如销售额、营收、订单金额、收入）时，必须先调用 get_metric 查询口径。字段别名与指标名已统一：销售额/订单金额/收入就是 GMV，指 fact_order.order_amount 的求和。不得把已定义的别名说成“平台没有该指标”，也不要用别的指标“替代”后再作答，应直接说明它就是哪个平台口径。
9. 严禁臆造平台数据字典中不存在的口径或字段（如退款、净额、成本、利润、优惠券、折扣）。若数据里没有相关字段，不得主动提议“按净额口径重查”；用户坚持时要明确说明平台数据不支持该口径。"""


class AgentLoop:
    """一次多轮工具调用会话。"""

    def __init__(self) -> None:
        # 复用与 SQL 链路相同的模型配置，单独持有原生异步客户端以支持 function calling
        self.client = AsyncOpenAI(
            api_key=app_config.llm.api_key,
            base_url=app_config.llm.base_url,
            timeout=90,
        )

    async def run(
        self,
        query: str,
        context: Any,
        write_event: Any,
        history: list[dict] | None = None,
    ) -> AsyncGenerator[dict[str, Any], None]:
        """驱动一次多轮决策，逐段 yield SSE 事件字典。

        write_event: 由服务层提供的异步回调，用于把 execute_sql 内部链路事件透传出去；
        本方法自身 yield 的事件由服务层统一包装成 SSE 文本。
        """
        adapter = getattr(context, "tool_adapter", None)
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": adapter.prompt if adapter else SYSTEM_PROMPT},
            {"role": "user", "content": query},
        ]
        yield {"type": "agent_step", "phase": "decide", "round": 0, "text": "正在理解问题并选择工具"}

        reminded = False
        # 两期分析需要先取得同一快照上的比较凭证，后续工具仍由模型选择。
        require_evidence = getattr(adapter, "require_comparison", False)
        for round_no in range(1, MAX_ROUNDS + 1):
            # 1) 模型决策（原生 function calling）
            try:
                response = await guarded_fc_create(
                    self.client.chat.completions.create,
                    model=adapter.model if adapter else app_config.llm.model_name,
                    messages=messages,
                    observer=adapter.log if adapter else None,
                    tools=adapter.available_tools(require_evidence) if adapter else TOOL_SCHEMAS,
                    tool_choice="required" if require_evidence or (
                        round_no == 1 and getattr(adapter, "require_first_tool", False)
                    ) else "auto",
                    temperature=0,
                )
            except Exception as exc:
                logger.error(f"Agent 决策调用失败: {exc}")
                yield {"type": "error", "message": f"模型决策失败：{exc}"}
                return

            if adapter:
                require_evidence = False
                adapter.decision(response, round_no)
            choice = response.choices[0]
            message = choice.message
            tool_calls = message.tool_calls or []

            # 2) 无工具调用：模型给出最终自然语言答案，循环结束
            if not tool_calls:
                if adapter and not reminded and adapter.needs_evidence():
                    reminded = True
                    require_evidence = True
                    adapter.log("missing_evidence")
                    messages.append({"role":"user","content":"尚无工具证据。请检查是否应调用相应工具；若仍有歧义，说明需补充的条件。"})
                    continue
                content = (message.content or "").strip()
                if not content:
                    content = "模型未返回有效答案。"
                # 把 assistant 文本补进 messages，保证会话语义完整（便于后续扩展）
                messages.append({"role": "assistant", "content": content})
                yield {"type": "agent_step", "phase": "answer", "round": round_no, "text": "已生成回答"}
                yield {"type": "answer", "content": content}
                return

            # 3) 有工具调用：先记录 assistant 的 tool_calls，再逐个执行
            messages.append(
                {
                    "role": "assistant",
                    "content": message.content or "",
                    "tool_calls": [
                        {
                            "id": tc.id,
                            "type": "function",
                            "function": {"name": tc.function.name, "arguments": tc.function.arguments},
                        }
                        for tc in tool_calls
                    ],
                }
            )

            for tc in tool_calls:
                if adapter:
                    adapter.begin(tc,round_no)
                name = tc.function.name
                raw_args = tc.function.arguments
                # 参数解析失败也要回灌 tool message，让模型自行纠正
                try:
                    arguments = json.loads(raw_args) if raw_args else {}
                except json.JSONDecodeError:
                    arguments = {}

                yield {
                    "type": "tool_call",
                    "name": name,
                    "arguments": arguments,
                    "round": round_no,
                }

                # 京东工具在 dispatch 层统一计时，包括无模型的确定步骤。
                with (
                    nullcontext(None)
                    if adapter
                    else obs.span(
                        "tool",
                        name,
                        arguments=obs.redact(raw_args),
                        round=round_no,
                        origin="model",
                    ) as node
                ):
                    tool_result = await self._dispatch(
                        name, arguments, context, write_event, history, raw_args
                    )
                    if node:
                        obs.update(intent=name, route="AgentLoop")
                        node["data"]["result"] = obs.redact(tool_result)[:650]
                        if "失败" in tool_result or "未知工具" in tool_result:
                            node["status"] = "error"

                yield {
                    "type": "tool_result",
                    "name": name,
                    "result": tool_result,
                    "round": round_no,
                }
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "content": tool_result,
                    }
                )

                if adapter:
                    adapter.filled(tc.id,tool_result)
                    if getattr(adapter, "require_comparison", False):
                        # 新证据可能只覆盖一部分问题，允许针对剩余缺口提醒。
                        reminded = False
                    if getattr(adapter, 'stop', False):
                        return

        # 4) 达到轮次上限：强制收敛，要求模型基于已有信息作答
        logger.warning(f"Agent 达到最大轮次 {MAX_ROUNDS}，强制收敛")
        yield {
            "type": "agent_step",
            "phase": "answer",
            "round": MAX_ROUNDS,
            "text": "已达工具调用上限，正在总结",
        }
        try:
            final = await guarded_fc_create(
                self.client.chat.completions.create,
                model=adapter.model if adapter else app_config.llm.model_name,
                messages=messages + [
                    {"role": "user", "content": "请基于已获取的信息，直接给出最终中文回答，不要再调用工具。"}
                ],
                temperature=0,
            )
            content = (final.choices[0].message.content or "已获取相关信息，但未能生成最终答案。").strip()
        except Exception as exc:
            content = f"回答生成失败：{exc}"
        yield {"type": "answer", "content": content}

    async def _dispatch(
        self,
        name: str,
        arguments: dict[str, Any],
        context: Any,
        write_event: Any,
        history: list[dict] | None,
        raw_args: str,
    ) -> str:
        """按工具名分发执行，所有异常转为 tool message，不中断循环。"""
        adapter = getattr(context, "tool_adapter", None)
        if adapter:
            return await adapter.dispatch(name,arguments)
        if name not in TOOL_NAMES:
            return f"未知工具：{name}。可用工具：{', '.join(sorted(TOOL_NAMES))}。"
        if not arguments and raw_args.strip():
            return f"工具 {name} 的参数解析失败，原始参数：{raw_args}。请用正确 JSON 重试。"
        try:
            if name == "get_metric":
                return run_get_metric(arguments)
            if name == "get_schema":
                return run_get_schema(arguments)
            if name == "execute_sql":
                return await run_execute_sql(
                    arguments=arguments,
                    context=context,
                    writer=write_event,
                    history=history,
                )
        except Exception as exc:
            logger.error(f"工具 {name} 执行异常: {exc}")
            return f"工具 {name} 执行失败：{exc}。请调整参数重试或改用其他方式回答。"
        return f"工具 {name} 未实现。"


