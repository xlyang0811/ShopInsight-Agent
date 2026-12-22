/**
 * 会话本地持久化
 *
 * 把聊天会话与收藏状态写入 localStorage，解决刷新即丢失的问题。
 * 存储层只负责序列化与容错，不参与任何查询逻辑；写入失败时静默降级，
 * 不影响主查询体验。
 */
import type { ChatMessage } from "../types/agent";

import { isJD } from "./agentApi";

// 分开保存两套数据源的会话，保留原教学版键名。
const STORAGE_KEY = "shopinsight.sessions.v1" + (isJD ? ".jd" : "");
const ACTIVE_KEY = "shopinsight.active.v1" + (isJD ? ".jd" : "");
const MAX_SESSIONS = 50;

export type SavedSession = {
  id: string;
  title: string;
  createdAt: number;
  updatedAt: number;
  starred: boolean;
  messages: ChatMessage[];
};

function safeParse<T>(raw: string | null, fallback: T): T {
  if (!raw) return fallback;
  try {
    return JSON.parse(raw) as T;
  } catch {
    return fallback;
  }
}

export function loadSessions(): SavedSession[] {
  if (typeof localStorage === "undefined") return [];
  const data = safeParse<SavedSession[]>(localStorage.getItem(STORAGE_KEY), []);
  return Array.isArray(data) ? data : [];
}

export function persistSessions(sessions: SavedSession[]): void {
  if (typeof localStorage === "undefined") return;
  try {
    const trimmed = sessions
      .slice()
      .sort((a, b) => Number(b.starred) - Number(a.starred) || b.updatedAt - a.updatedAt)
      .slice(0, MAX_SESSIONS);
    localStorage.setItem(STORAGE_KEY, JSON.stringify(trimmed));
  } catch {
    // 存储超限或隐私模式下写入失败：静默降级为纯内存会话
  }
}

export function loadActiveId(): string | null {
  if (typeof localStorage === "undefined") return null;
  return localStorage.getItem(ACTIVE_KEY);
}

export function persistActiveId(id: string | null): void {
  if (typeof localStorage === "undefined") return;
  try {
    if (id) localStorage.setItem(ACTIVE_KEY, id);
    else localStorage.removeItem(ACTIVE_KEY);
  } catch {
    // 忽略写入失败
  }
}

/** 从消息列表推导会话标题：取第一条用户问题，截断到 24 字 */
export function deriveTitle(messages: ChatMessage[]): string {
  const firstUser = messages.find((message) => message.role === "user");
  if (!firstUser) return "新会话";
  const text = firstUser.content.trim().replace(/\s+/g, " ");
  return text.length > 24 ? `${text.slice(0, 24)}…` : text || "新会话";
}
