/**
 * 智能体类型定义
 * 定义问数智能体前端使用的 SSE 事件、流程步骤、链路中间态和聊天消息类型
 */
export type ProgressStatus = "running" | "success" | "error";

export type ProgressEvent = {
  type: "progress";
  step: string;
  status: ProgressStatus;
};

export type ResultEvent = {
  type: "result";
  data: unknown;
};

export type ErrorEvent = {
  type: "error";
  message: string;
};

/** Agent 决策步骤：decide 选择工具 / answer 生成回答 */
export type AgentStepEvent = {
  type: "agent_step";
  phase: "decide" | "answer";
  round: number;
  text: string;
};

/** 模型决定调用某个工具 */
export type ToolCallEvent = {
  type: "tool_call";
  name: string;
  arguments: Record<string, unknown>;
  round: number;
};

/** 工具执行结果（回灌给模型的文本摘要） */
export type ToolResultEvent = {
  type: "tool_result";
  name: string;
  result: string;
  round: number;
};

/** 最终自然语言回答 */
export type AnswerEvent = {
  type: "answer";
  content: string;
};

/** 召回到的字段元数据（真实样例值是避免枚举值幻觉的关键证据） */
export type RecalledColumn = {
  id?: string;
  name: string;
  type?: string;
  role?: string;
  examples?: unknown[];
  description?: string;
  alias?: string[];
  table_id?: string;
};

/** 召回到的业务指标及其依赖字段 */
export type RecalledMetric = {
  id?: string;
  name: string;
  description?: string;
  relevant_columns?: string[];
  alias?: string[];
};

/** ES 命中的字段真实取值，例如 dim_customer.member_level = 黄金 */
export type RecalledValue = {
  id?: string;
  value: string;
  column_id?: string;
};

/** 过滤后真正用于生成 SQL 的表 */
export type RecalledTable = {
  name?: string;
  role?: string;
  description?: string;
};

/** 链路中间态：把 12 节点的产出暴露给前端，让技术深度可感知 */
export type InsightData = {
  analysis?: string[];
  window_mode?: string;
  window_task?: {start:number;end:number;scope:Record<string,string>};
  result_scope?: string;
  contributions?: Array<{scope:string; dimension:string; groups:Array<{label:string; amount:string; share:string}>}>;
  period_task?: { periods: number[][]; dims?: string[]; scope: Record<string,string> };
  sql: string;
  keywords: string[];
  columns: RecalledColumn[];
  metrics: RecalledMetric[];
  values: RecalledValue[];
  tables: RecalledTable[];
  validate_error?: string | null;
};

export type InsightEvent = InsightData & { type: "insight" };

export type AgentEvent =
  | ProgressEvent
  | ResultEvent
  | InsightEvent
  | ErrorEvent
  | AgentStepEvent
  | ToolCallEvent
  | ToolResultEvent
  | AnswerEvent;

export type StepState = {
  step: string;
  status: ProgressStatus;
  updatedAt: number;
};

export type ChatMessage = {
  id: string;
  role: "user" | "assistant";
  content: string;
  createdAt: number;
  status?: "streaming" | "done" | "error";
  steps?: StepState[];
  result?: unknown;
  insight?: InsightData;
  /** 运行模式：sql 固定流水线 / agent 多工具决策 */
  mode?: QueryMode;
  /** 完整版 C：最终自然语言回答（与 result 表格可共存） */
  answer?: string;
  /** 关联的用户问题，用于结果反馈回写 */
  query?: string;
  error?: string;
};

/** 查询模式 */
export type QueryMode = "sql" | "agent";

/** 数据字典（后端 /api/dictionary 返回） */
export type DictionaryColumn = {
  name: string;
  role: string;
  description: string;
  alias: string[];
  synced: boolean;
};

export type DictionaryTable = {
  name: string;
  role: string;
  description: string;
  columns: DictionaryColumn[];
};

export type DictionaryMetric = {
  name: string;
  description: string;
  relevant_columns: string[];
  alias: string[];
  note: string | null;
};

export type DictionaryData = {
  tables: DictionaryTable[];
  metrics: DictionaryMetric[];
  stats: { tables: number; columns: number; metrics: number };
};
