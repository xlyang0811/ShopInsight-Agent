/**
 * 前端应用主组件
 * 负责聊天会话状态、SSE 事件消费、会话历史/收藏、视图切换和整体页面布局
 */
import {
  BarChart3,
  BookOpen,
  CalendarDays,
  Database,
  Eraser,
  MessageSquarePlus,
  MessagesSquare,
  Star,
  Trash2,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { Composer } from "./components/Composer";
import { DataDictionary } from "./components/DataDictionary";
import { EmptyState } from "./components/EmptyState";
import { MessageBubble } from "./components/MessageBubble";
import { isJD, streamQuery } from "./lib/agentApi";
import { cn } from "./lib/format";
import {
  deriveTitle,
  loadActiveId,
  loadSessions,
  persistActiveId,
  persistSessions,
  type SavedSession,
} from "./lib/storage";
import type {
  AgentEvent,
  ChatMessage,
  StepState,
} from "./types/agent";

const examples = isJD ? [
    "3月12—18日比5—11日为什么少卖了？主要是自营还是第三方？",
  "3月19日至25日每天的销售额",
  "按商品类型统计3月销量",
  "3月成交额最高的前5个品牌",
  "2018年3月19日至25日，各城市等级的成交额和客单价是多少？",
] : [
  "统计 2025 年第一季度各大区的 GMV，并按 GMV 从高到低排序",
  "统计 2025 年 3 月各商品品类的销量和销售额",
  "查询华东地区 2025 年第一季度销售额最高的前 5 个商品",
  "按会员等级统计 2025 年第一季度的订单数和销售额",
];

import Workbench, {type Page} from "./Workbench";

function makeId() {
  return crypto.randomUUID?.() ?? `${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

function upsertStep(steps: StepState[] = [], event: Extract<AgentEvent, { type: "progress" }>) {
  const next = steps.filter((item) => item.step !== event.step);
  next.push({
    step: event.step,
    status: event.status,
    updatedAt: Date.now(),
  });
  return next;
}

/** 从当前会话构造多轮追问上下文：最近 3 轮成功问答的 query / sql / 结果摘要 */
function buildHistory(messages: ChatMessage[]): Array<{ query: string; sql?: string; summary?: string }> {
  const history: Array<{ query: string; sql?: string; summary?: string }> = [];
  for (let i = 0; i < messages.length; i += 1) {
    const message = messages[i];
    if (message.role !== "user") continue;
    const answer = messages[i + 1];
    if (!answer || answer.role !== "assistant" || answer.status !== "done") continue;
    let summary = "";
    if (Array.isArray(answer.result)) {
      summary = JSON.stringify(answer.result.slice(0, 5));
    } else if (answer.result !== undefined) {
      summary = JSON.stringify(answer.result);
    }
    history.push({ query: message.content, sql: answer.insight?.sql, summary });
  }
  return history.slice(-3);
}

export default function App() {
  const [view, setView] = useState<Page>(isJD ? "overview" : "chat");
  const [sessions, setSessions] = useState<SavedSession[]>(() => loadSessions());
  const [activeId, setActiveId] = useState<string | null>(() => loadActiveId());
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [draft, setDraft] = useState("");
  // 统一入口：后端 AgentLoop 自主决策，前端不再维护模式状态
  const [activeController, setActiveController] = useState<AbortController | null>(null);
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const hydratedRef = useRef(false);

  const isStreaming = Boolean(activeController);
  const canSubmit = draft.trim().length > 0 && !isStreaming;

  const completedCount = useMemo(
    () => messages.filter((message) => message.role === "assistant" && message.status === "done").length,
    [messages],
  );

  // 首屏：若本地存在激活会话则恢复其消息，否则从空会话开始
  useEffect(() => {
    if (hydratedRef.current) return;
    hydratedRef.current = true;
    const restored = sessions.find((session) => session.id === activeId);
    if (restored) setMessages(restored.messages);
  }, [sessions, activeId]);

  // 消息变化回写到当前会话（节流由 React 批处理天然提供）
  useEffect(() => {
    if (!hydratedRef.current) return;
    setSessions((current) => {
      const idx = current.findIndex((session) => session.id === activeId);
      if (idx === -1) {
        if (messages.length === 0) return current;
        const created: SavedSession = {
          id: activeId ?? makeId(),
          title: deriveTitle(messages),
          createdAt: Date.now(),
          updatedAt: Date.now(),
          starred: false,
          messages,
        };
        if (!activeId) setActiveId(created.id);
        return [created, ...current];
      }
      const existing = current[idx];
      if (existing.messages === messages) return current;
      const updated: SavedSession = {
        ...existing,
        title: deriveTitle(messages),
        updatedAt: Date.now(),
        messages,
      };
      const next = current.slice();
      next[idx] = updated;
      return next;
    });
  }, [messages, activeId]);

  // 会话列表或激活 ID 变化时持久化到 localStorage
  useEffect(() => {
    persistSessions(sessions);
  }, [sessions]);
  useEffect(() => {
    persistActiveId(activeId);
  }, [activeId]);

  useEffect(() => {
    // 新会话显示提问入口，只有已有对话才滚到最新消息。
    if (isJD && !messages.length) return;
    scrollRef.current?.scrollTo({
      top: scrollRef.current.scrollHeight,
      behavior: "smooth",
    });
  }, [messages, view]);

  const startQuery = async (rawQuery: string) => {
    const query = rawQuery.trim();
    if (!query || isStreaming) return;
    if (view !== "chat") setView("chat");

    // 追问上下文必须在追加本轮消息之前构造
    // 京东仅传最近一轮明确的分析条件，不传旧 SQL、结果或模型摘要。
    const prior = messages.at(-1)?.insight?.period_task;
    const windowTask = messages.at(-1)?.insight?.window_task;
    const history = isJD ? (prior ? [{ query: "", period_task: { periods: prior.periods, scope: prior.scope, dims: prior.dims } }] : windowTask ? [{query:"", window_task:windowTask}] : []) : buildHistory(messages);

    const userMessage: ChatMessage = {
      id: makeId(),
      role: "user",
      content: query,
      createdAt: Date.now(),
    };

    const sessionId = activeId ?? makeId();
    if (!activeId) setActiveId(sessionId);
    const assistantId = makeId();
    const assistantMessage: ChatMessage = {
      id: assistantId,
      role: "assistant",
      content: isJD ? "正在检索京东指标并核对查询条件..." : "正在分析问题并选择工具...",
      createdAt: Date.now(),
      status: "streaming",
      steps: [],
      query,
      mode: "agent",
    };

    const controller = new AbortController();
    setActiveController(controller);
    setDraft("");
    setMessages((current) => [...current, userMessage, assistantMessage]);

    const onEvent = (event: AgentEvent) => {
      setMessages((current) =>
        current.map((message) => {
          if (message.id !== assistantId) return message;

          if (event.type === "progress") {
            // 统一 Agent 入口下，进度只更新步骤条，不覆盖决策/工具链提示文案
            return {
              ...message,
              steps: upsertStep(message.steps, event),
            };
          }

          if (event.type === "insight") {
            const { type: _type, ...insight } = event;
            return { ...message, insight };
          }

          if (event.type === "result") {
            // 结果表与最终 answer 并存：result 只填数据，不结束/覆盖文案
            return {
              ...message,
              result: event.data,
            };
          }

          // 完整版 C：最终自然语言回答，结束流式状态
          if (event.type === "answer") {
            return {
              ...message,
              status: "done",
              content: "",
              answer: event.content,
            };
          }

          if (event.type !== "error") return message;
          return {
            ...message,
            status: "error",
            content: "这次查询没有成功。",
            error: event.message,
          };
        }),
      );
    };

    try {
      await streamQuery(query, {
        signal: controller.signal, onEvent, history, sessionId,
      });
      setMessages((current) =>
        current.map((message) =>
          message.id === assistantId && message.status === "streaming"
            ? { ...message, status: "done", content: "流程已结束，后端未返回查询结果。" }
            : message,
        ),
      );
    } catch (error) {
      const isAbort = error instanceof DOMException && error.name === "AbortError";
      setMessages((current) =>
        current.map((message) =>
          message.id === assistantId
            ? {
                ...message,
                status: isAbort ? "done" : "error",
                content: isAbort ? "已停止本次查询。" : "无法连接问数接口。",
                error: isAbort ? undefined : error instanceof Error ? error.message : String(error),
              }
            : message,
        ),
      );
    } finally {
      setActiveController(null);
    }
  };

  const stopQuery = () => {
    activeController?.abort();
  };

  const clearConversation = () => {
    if (isStreaming) return;
    setMessages([]);
    setDraft("");
  };

  const createSession = () => {
    if (isStreaming) return;
    const id = makeId();
    setActiveId(id);
    setMessages([]);
    setDraft("");
    setView("chat");
  };

  const openSession = (session: SavedSession) => {
    if (isStreaming) return;
    setActiveId(session.id);
    setMessages(session.messages);
    setView("chat");
  };

  const toggleStar = (id: string) => {
    setSessions((current) =>
      current.map((session) =>
        session.id === id ? { ...session, starred: !session.starred } : session,
      ),
    );
  };

  const deleteSession = (id: string) => {
    if (isStreaming) return;
    const remaining = sessions.filter((session) => session.id !== id);
    setSessions(remaining);
    if (id === activeId) {
      const next = remaining[0];
      setActiveId(next?.id ?? null);
      setMessages(next?.messages ?? []);
    }
  };

  if (isJD) return <Workbench page={view} go={setView} sessions={sessions} messages={messages}
    busy={isStreaming} scroll={scrollRef} create={createSession} clear={clearConversation}
    open={openSession} star={toggleStar} remove={deleteSession} draft={setDraft}
    composer={<Composer value={draft} disabled={!canSubmit} isStreaming={isStreaming}
      onChange={setDraft} onSubmit={()=>startQuery(draft)} onStop={stopQuery}/>}/>;

  return (
    <div className="relative flex h-dvh flex-col overflow-hidden bg-base text-ink">
      <div className="pointer-events-none absolute inset-0 z-0 ambient-glow" />

      <div className="relative z-10 flex h-full min-h-0">
        {/* 侧边栏（宽屏） */}
        <aside className="hidden w-[264px] shrink-0 flex-col border-r border-line bg-surface/60 backdrop-blur-xl lg:flex">
          <div className="flex items-center gap-3 border-b border-line px-5 py-5">
            <div className="grid h-10 w-10 place-items-center rounded-xl bg-brand-gradient shadow-glow">
              <BarChart3 className="h-5 w-5 text-white" aria-hidden="true" />
            </div>
            <span className="text-[15px] font-semibold tracking-tight">电商问数</span>
          </div>

          <div className="min-h-0 flex-1 space-y-5 overflow-y-auto px-4 py-5">
            <div className="flex gap-1 rounded-xl bg-wash p-1">
              <button
                type="button"
                onClick={() => setView("chat")}
                className={cn(
                  "flex h-9 flex-1 items-center justify-center gap-1.5 rounded-lg text-[12px] font-medium transition",
                  view === "chat" ? "bg-brand/10 text-brand-soft" : "text-faint hover:text-ink",
                )}
              >
                <MessagesSquare className="h-3.5 w-3.5" aria-hidden="true" />
                问数
              </button>
              <button
                type="button"
                onClick={() => setView("dictionary")}
                className={cn(
                  "flex h-9 flex-1 items-center justify-center gap-1.5 rounded-lg text-[12px] font-medium transition",
                  view === "dictionary" ? "bg-brand/10 text-brand-soft" : "text-faint hover:text-ink",
                )}
              >
                <BookOpen className="h-3.5 w-3.5" aria-hidden="true" />
                数据字典
              </button>
            </div>

            {view === "chat" ? (
              <>
                <button
                  type="button"
                  onClick={createSession}
                  disabled={isStreaming}
                  className="flex h-11 w-full items-center justify-center gap-2 rounded-xl bg-wash text-[13px] font-medium text-ink transition hover:bg-wash-strong disabled:cursor-not-allowed disabled:opacity-40"
                >
                  <MessageSquarePlus className="h-4 w-4" aria-hidden="true" />
                  新会话
                </button>

                {/* 历史会话列表：收藏优先，点击切换，星标收藏，垃圾桶删除 */}
                {sessions.length > 0 && (
                  <div className="flex flex-col">
                    <div className="px-2 pb-1 text-[10px] font-semibold uppercase tracking-wider text-faint">
                      历史会话 · {sessions.length}
                    </div>
                    {sessions.map((session) => (
                      <div
                        key={session.id}
                        className={cn(
                          "group flex items-center gap-1 rounded-lg px-2 py-1.5 transition",
                          session.id === activeId ? "bg-brand/10" : "hover:bg-wash",
                        )}
                      >
                        <button
                          type="button"
                          onClick={() => openSession(session)}
                          disabled={isStreaming}
                          className="min-w-0 flex-1 truncate text-left text-[11px] leading-5 text-subtle disabled:cursor-not-allowed"
                          title={session.title}
                        >
                          {session.starred && (
                            <Star className="mr-1 inline h-3 w-3 fill-warn text-warn" aria-hidden="true" />
                          )}
                          {session.title}
                        </button>
                        <button
                          type="button"
                          onClick={() => toggleStar(session.id)}
                          className="rounded p-1 text-faint transition hover:text-warn"
                          title={session.starred ? "取消收藏" : "收藏"}
                          aria-label={session.starred ? "取消收藏" : "收藏"}
                        >
                          <Star className={cn("h-3 w-3", session.starred && "fill-warn text-warn")} aria-hidden="true" />
                        </button>
                        <button
                          type="button"
                          onClick={() => deleteSession(session.id)}
                          disabled={isStreaming}
                          className="rounded p-1 text-faint opacity-0 transition hover:text-danger focus:opacity-100 group-hover:opacity-100 disabled:cursor-not-allowed"
                          title="删除会话"
                          aria-label="删除会话"
                        >
                          <Trash2 className="h-3 w-3" aria-hidden="true" />
                        </button>
                      </div>
                    ))}
                  </div>
                )}

                <div className="flex flex-col">
                  <div className="px-2 pb-1 text-[10px] font-semibold uppercase tracking-wider text-faint">
                    示例问题
                  </div>
                  {examples.map((example) => (
                    <button
                      key={example}
                      type="button"
                      disabled={isStreaming}
                      onClick={() => startQuery(example)}
                      className="rounded-lg px-2 py-2.5 text-left text-[12px] leading-[1.6] text-subtle transition hover:bg-wash hover:text-ink disabled:cursor-not-allowed disabled:opacity-40"
                    >
                      {example}
                    </button>
                  ))}
                </div>
              </>
            ) : (
              <p className="px-2 text-[11px] leading-5 text-faint">
                当前智能体可见的全部表结构、字段别名与业务指标口径。点击表可展开字段明细。
              </p>
            )}
          </div>

          <div className="border-t border-line px-5 py-4">
            <span className="font-mono text-[11px] tabular-nums text-faint">
              {completedCount} / 会话
            </span>
          </div>
        </aside>

        {/* 主区 */}
        <main className="flex min-h-0 min-w-0 flex-1 flex-col">
          <header className="flex h-[72px] shrink-0 items-center justify-between gap-3 border-b border-line bg-surface px-5 lg:px-8">
            {/* 左侧：移动端视图切换 + 标题与数据集副标题 */}
            <div className="flex min-w-0 items-center gap-3">
              <div className="flex items-center gap-2 lg:hidden">
                <button
                  type="button"
                  onClick={() => setView("chat")}
                  className={cn(
                    "rounded-lg px-2.5 py-1.5 text-[12px] transition",
                    view === "chat" ? "bg-brand/10 text-brand-soft" : "text-faint",
                  )}
                >
                  问数
                </button>
                <button
                  type="button"
                  onClick={() => setView("dictionary")}
                  className={cn(
                    "rounded-lg px-2.5 py-1.5 text-[12px] transition",
                    view === "dictionary" ? "bg-brand/10 text-brand-soft" : "text-faint",
                  )}
                >
                  字典
                </button>
              </div>
              <div className="hidden min-w-0 lg:block">
                <h1 className="truncate text-[15px] font-semibold tracking-tight">
                  {view === "chat" ? "智能数据分析" : "数据字典"}
                </h1>
                <p className="mt-0.5 truncate text-[11px] text-faint">
                  {view === "chat" ? "基于统一语义层的自然语言问数" : "表结构、字段别名与指标口径"}
                </p>
              </div>
            </div>

            {/* 右侧：数据集上下文标签（真实信息，非假筛选器）+ 清空 */}
            <div className="flex shrink-0 items-center gap-2">
              <select
                aria-label="问数数据源"
                className="rounded-lg border border-line bg-base px-2 py-1.5 text-xs text-ink"
                value={isJD ? "jd" : "demo"}
                disabled={isStreaming}
                onChange={(e) => window.location.assign(e.target.value === "jd" ? "?dataset=jd" : "./")}
              >
                <option value="demo">教学版</option>
                <option value="jd">京东 · 经营分析</option>
              </select>
              {view === "chat" && (
                <>
                  <button
                    type="button"
                    onClick={() => setView("dictionary")}
                    title="查看当前数据字典"
                    className="hidden items-center gap-1.5 rounded-lg border border-line bg-base px-2.5 py-1.5 text-[11px] text-subtle transition hover:border-brand/40 hover:text-brand-soft sm:flex"
                  >
                    <Database className="h-3.5 w-3.5 text-brand-soft" aria-hidden="true" />
                    {isJD ? "京东订单" : "电商销售数据集"}
                  </button>
                  <span
                    title="当前数据时间范围"
                    className="hidden items-center gap-1.5 rounded-lg border border-line bg-base px-2.5 py-1.5 font-mono text-[11px] tabular-nums text-subtle md:flex"
                  >
                    <CalendarDays className="h-3.5 w-3.5 text-faint" aria-hidden="true" />
                    {isJD ? "2018年3月" : "2025"}
                  </span>
                </>
              )}
              <button
                type="button"
                onClick={clearConversation}
                disabled={view !== "chat" || messages.length === 0 || isStreaming}
                className={cn(
                  "grid h-9 w-9 place-items-center rounded-lg border border-line text-subtle transition hover:border-danger/40 hover:bg-danger/10 hover:text-danger disabled:cursor-not-allowed disabled:opacity-30",
                )}
                title="清空当前会话"
                aria-label="清空当前会话"
              >
                <Eraser className="h-4 w-4" aria-hidden="true" />
              </button>
            </div>
          </header>

          {view === "dictionary" ? (
            <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain">
              <DataDictionary />
            </div>
          ) : (
            <>
              <div ref={scrollRef} className="min-h-0 flex-1 overflow-y-auto overscroll-contain">
                {messages.length === 0 ? (
                  <EmptyState examples={examples} onUseExample={(example) => setDraft(example)} />
                ) : (
                  <div className="mx-auto flex max-w-4xl flex-col gap-7 px-5 py-8 lg:px-8">
                    {messages.map((message) => (
                      <MessageBubble key={message.id} message={message} />
                    ))}
                  </div>
                )}
              </div>

              <Composer
                value={draft}
                disabled={!canSubmit}
                isStreaming={isStreaming}
                onChange={setDraft}
                onSubmit={() => startQuery(draft)}
                onStop={stopQuery}
              />
            </>
          )}
        </main>
      </div>
    </div>
  );
}
