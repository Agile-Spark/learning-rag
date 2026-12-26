// 管理后台对后端的唯一出口：Cookie 会话、内存 CSRF、统一错误与取消。
const LEGACY_TOKEN_KEY = "rag_admin_token";
export const AUTH_EVENT = "rag-auth-required";
export const FORBIDDEN_EVENT = "rag-auth-forbidden";

export type Role = "employee" | "admin";

export interface AuthUser {
  id: string;
  username: string;
  role: Role;
  csrf_token: string;
}

export type DocStatus = "pending" | "queued" | "processing" | "ok" | "failed";

export interface KbSettings {
  name: string;
  description: string;
  splitter_profile: string;
  company_id: string;
  embedding_model: string;
  embedding_dim: number;
  max_upload_mb: number;
  documents: number;
  chunks: number;
  status_counts: Record<DocStatus, number>;
  busy: boolean;
}

export interface DocumentItem {
  doc_id: string;
  title: string;
  category: string;
  original_name: string;
  size: number;
  status: DocStatus;
  error: string | null;
  ocr_needed: boolean;
  splitter: string | null;
  created_at: string;
  updated_at: string;
  processed_at: string | null;
  chunk_count: number;
}

export interface DocumentList {
  items: DocumentItem[];
  total: number;
  page: number;
  page_size: number;
  status_counts: Record<DocStatus, number>;
  busy: boolean;
}

export interface ChunkItem {
  chunk_id: string;
  chunk_index: number;
  text: string;
  metadata: Record<string, unknown>;
}

export interface ChunkList {
  items: ChunkItem[];
  total: number;
  page: number;
  page_size: number;
}

export type SearchMode = "vector" | "bm25" | "hybrid";

export const SEARCH_MODE_LABEL: Record<SearchMode, string> = {
  vector: "向量检索",
  bm25: "BM25 关键词",
  hybrid: "混合（向量 + BM25）",
};

export const SCORE_LABEL: Record<SearchMode, string> = {
  vector: "相似度",
  bm25: "BM25",
  hybrid: "RRF",
};

export interface SearchHit {
  rank: number;
  score: number;
  vector_rank: number | null;
  vector_score: number | null;
  bm25_rank: number | null;
  bm25_score: number | null;
  doc_id: string;
  title: string;
  category: string;
  article_no: string;
  page: number | null;
  chunk_id: string;
  text: string;
  metadata: Record<string, unknown>;
}

export interface Citation {
  index: number;
  title: string;
  category: string;
  article_no: string;
  page: number | null;
  text: string;
}

export interface TokenUsage {
  model: string;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  estimated: boolean;
}

export interface UsageTotals {
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  usage_recorded: boolean;
  estimated: boolean;
}

export interface TraceStep {
  node: string;
  status: "ok" | "degraded";
  duration_ms: number;
  input?: Record<string, unknown>;
  summary: Record<string, unknown>;
  reason?: string;
  usage?: TokenUsage;
}

export interface ChatResponse {
  answer: string;
  citations: Citation[];
  partial?: boolean;
}

export interface ChatHistoryMessage {
  role: "user" | "assistant";
  content: string;
  citations?: Citation[];
  trace_id?: string;
}

export interface ChatSessionItem extends UsageTotals {
  session_id: string;
  title: string;
  created_at: string;
  updated_at: string;
  turns: number;
}

export interface SessionUsageTurn extends UsageTotals {
  trace_id: string;
  question: string;
  created_at: string;
  latency_ms: number;
  status: "ok" | "error" | "cancelled";
}

export interface SessionUsage extends UsageTotals {
  session_id: string;
  turns: SessionUsageTurn[];
}

export interface UsageDay extends UsageTotals {
  date: string;
  turns: number;
}

export interface UsageStats extends UsageTotals {
  sessions: number;
  turns: number;
  today: Omit<UsageTotals, "usage_recorded" | "estimated"> & { turns: number };
  last_7_days: Omit<UsageTotals, "usage_recorded" | "estimated"> & {
    turns: number;
  };
  daily: UsageDay[];
}

export interface TraceRecord {
  trace_id: string;
  question: string;
  intent: string | null;
  status: "ok" | "error" | "cancelled";
  answer: string | null;
  error: string | null;
  steps: TraceStep[];
  latency_ms: number;
  created_at: string;
}

export interface UserAccount {
  id: string;
  username: string;
  role: Role;
  enabled: boolean;
}

export type ChatEvent =
  | { event: "meta"; data: { request_id: string; session_id: string } }
  | { event: "token"; data: { text: string } }
  | { event: "reset"; data: Record<string, never> }
  | {
      event: "done";
      data: {
        response: ChatResponse;
        trace_id: string;
        session_id: string;
        latency_ms: number;
      };
    }
  | { event: "error"; data: { code: string; message: string; request_id?: string } };

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

let csrfToken = "";
let generation = 0;
const inflight = new Set<AbortController>();

export const getGeneration = () => generation;
export const abortInflight = () => {
  generation += 1;
  for (const controller of inflight) controller.abort();
  inflight.clear();
  return generation;
};
export const bumpGeneration = () => {
  abortInflight();
  csrfToken = "";
  return generation;
};
export const clearCsrfToken = () => {
  csrfToken = "";
};
export const setCsrfToken = (token: string) => {
  csrfToken = token;
};
export const getCsrfToken = () => csrfToken;
export const clearLegacyToken = () => localStorage.removeItem(LEGACY_TOKEN_KEY);

function track(signal?: AbortSignal): AbortController {
  const controller = new AbortController();
  if (signal) {
    if (signal.aborted) controller.abort();
    else signal.addEventListener("abort", () => controller.abort(), { once: true });
  }
  inflight.add(controller);
  return controller;
}

async function send(
  path: string,
  init: RequestInit & { poll?: boolean; skipAuthEvent?: boolean } = {},
): Promise<Response> {
  const started = generation;
  const headers = new Headers(init.headers);
  if (csrfToken) headers.set("X-CSRF-Token", csrfToken);
  if (init.poll) headers.set("X-Nexa-Poll", "1");
  if (init.body && !(init.body instanceof FormData))
    headers.set("Content-Type", "application/json");
  const controller = track(init.signal ?? undefined);
  let resp: Response;
  try {
    resp = await fetch(`/api${path}`, {
      ...init,
      headers,
      credentials: "include",
      signal: controller.signal,
    });
  } catch (error) {
    inflight.delete(controller);
    if (started !== generation) throw new ApiError(0, "请求已取消。");
    if (error instanceof DOMException && error.name === "AbortError") throw error;
    throw new ApiError(0, "无法连接后端，请确认已启动 backend 服务。");
  }
  inflight.delete(controller);
  if (started !== generation) throw new ApiError(0, "请求已取消。");
  if (resp.status === 401 && !init.skipAuthEvent) {
    window.dispatchEvent(new Event(AUTH_EVENT));
    throw new ApiError(401, "登录已失效，请重新登录。");
  }
  if (resp.status === 403) {
    window.dispatchEvent(new Event(FORBIDDEN_EVENT));
  }
  if (!resp.ok) {
    let detail = `请求失败（${resp.status}）`;
    try {
      const body = (await resp.json()) as { detail?: unknown };
      detail = formatApiDetail(body.detail, detail);
    } catch {
      /* 响应体不是 JSON */
    }
    throw new ApiError(resp.status, detail);
  }
  return resp;
}

const FIELD_LABEL: Record<string, string> = {
  username: "登录名",
  password: "密码",
  new_password: "新密码",
  role: "角色",
  question: "问题",
  session_id: "会话",
  category: "类别",
  query: "检索词",
  title: "标题",
};

function fieldName(loc: unknown): string {
  if (!Array.isArray(loc) || loc.length === 0) return "输入";
  const key = String(loc[loc.length - 1]);
  return FIELD_LABEL[key] ?? key;
}

function formatValidationItem(item: unknown): string {
  if (!item || typeof item !== "object") return "输入不合法。";
  const entry = item as {
    type?: string;
    loc?: unknown;
    msg?: string;
    ctx?: { min_length?: number; max_length?: number };
  };
  const field = fieldName(entry.loc);
  if (entry.type === "string_too_short") {
    const min = entry.ctx?.min_length;
    if (min === 1) return `${field}不能为空。`;
    if (typeof min === "number") return `${field}至少 ${min} 个字符。`;
    return `${field}过短。`;
  }
  if (entry.type === "string_too_long") {
    const max = entry.ctx?.max_length;
    return typeof max === "number" ? `${field}不能超过 ${max} 个字符。` : `${field}过长。`;
  }
  if (entry.type === "missing") return `请填写${field}。`;
  if (typeof entry.msg === "string" && entry.msg) return `${field}：${entry.msg}`;
  return `${field}不合法。`;
}

export function formatApiDetail(detail: unknown, fallback: string): string {
  if (typeof detail === "string" && detail) return detail;
  if (Array.isArray(detail)) {
    const parts = detail.map(formatValidationItem).filter(Boolean);
    return parts.length ? parts.join(" ") : fallback;
  }
  return fallback;
}

async function request<T>(
  path: string,
  init: RequestInit & { poll?: boolean; skipAuthEvent?: boolean } = {},
): Promise<T> {
  const resp = await send(path, init);
  return resp.status === 204 ? (undefined as T) : ((await resp.json()) as T);
}

function parseFrame(frame: string): ChatEvent | null {
  let event = "message";
  const data: string[] = [];
  for (const line of frame.split("\n")) {
    if (line.startsWith("event:")) event = line.slice(6).trim();
    else if (line.startsWith("data:")) data.push(line.slice(5).trimStart());
  }
  if (!data.length) return null;
  try {
    return { event, data: JSON.parse(data.join("\n")) } as ChatEvent;
  } catch {
    return null;
  }
}

async function chatStream(
  body: { question: string; session_id?: string; category?: string },
  onEvent: (event: ChatEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  const started = generation;
  const payload: Record<string, string> = { question: body.question };
  if (body.session_id) payload.session_id = body.session_id;
  if (body.category) payload.category = body.category;
  const resp = await send("/chat", {
    method: "POST",
    body: JSON.stringify(payload),
    signal,
  });
  if (!resp.body) throw new ApiError(0, "浏览器不支持流式响应。");
  const reader = resp.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (started !== generation) {
      await reader.cancel();
      throw new ApiError(0, "请求已取消。");
    }
    buffer += decoder.decode(value, { stream: !done }).replace(/\r\n/g, "\n");
    let end = buffer.indexOf("\n\n");
    while (end >= 0) {
      const parsed = parseFrame(buffer.slice(0, end));
      if (parsed) onEvent(parsed);
      buffer = buffer.slice(end + 2);
      end = buffer.indexOf("\n\n");
    }
    if (done) break;
  }
}

export async function login(username: string, password: string): Promise<AuthUser> {
  const resp = await fetch("/api/auth/login", {
    method: "POST",
    credentials: "include",
    headers: {
      "Content-Type": "application/json",
      "X-Nexa-Request": "1",
    },
    body: JSON.stringify({ username, password }),
  });
  if (resp.status === 503) throw new ApiError(503, "认证服务暂不可用，请稍后重试。");
  if (!resp.ok) {
    let detail = "用户名或密码不正确。";
    try {
      const body = (await resp.json()) as { detail?: unknown };
      detail = formatApiDetail(body.detail, detail);
    } catch {
      /* ignore */
    }
    throw new ApiError(resp.status, detail);
  }
  return (await resp.json()) as AuthUser;
}

export async function fetchMe(): Promise<AuthUser> {
  const started = generation;
  let resp: Response;
  try {
    resp = await fetch("/api/auth/me", { credentials: "include" });
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error;
    throw new ApiError(0, "认证服务暂不可用，请稍后重试。");
  }
  if (started !== generation) throw new ApiError(0, "请求已取消。");
  if (resp.status === 503) throw new ApiError(503, "认证服务暂不可用，请稍后重试。");
  if (resp.status === 401) throw new ApiError(401, "未登录。");
  if (!resp.ok) throw new ApiError(resp.status, "无法确认登录状态。");
  let user: Partial<AuthUser> | null;
  try {
    user = (await resp.json()) as Partial<AuthUser> | null;
  } catch {
    throw new ApiError(502, "认证响应格式无效。");
  }
  if (
    !user ||
    typeof user.id !== "string" ||
    user.id.trim().length === 0 ||
    typeof user.username !== "string" ||
    (user.role !== "employee" && user.role !== "admin") ||
    typeof user.csrf_token !== "string" ||
    user.csrf_token.trim().length === 0
  ) {
    throw new ApiError(502, "认证响应格式无效。");
  }
  if (started !== generation) throw new ApiError(0, "请求已取消。");
  return user as AuthUser;
}

export async function logout(): Promise<void> {
  const token = csrfToken;
  const resp = await fetch("/api/auth/logout", {
    method: "POST",
    credentials: "include",
    headers: token ? { "X-CSRF-Token": token } : undefined,
  });
  if (!resp.ok && resp.status !== 401) {
    throw new ApiError(resp.status, "退出失败，请重试。");
  }
  csrfToken = "";
}

export const api = {
  chatStream,
  chatSessions: (poll = false) =>
    request<{ sessions: ChatSessionItem[] }>("/chat/sessions", { poll }),
  deleteChatSession: (sessionId: string) =>
    request<void>(`/chat/sessions/${sessionId}`, { method: "DELETE" }),
  chatHistory: (sessionId: string, options?: { poll?: boolean; signal?: AbortSignal }) =>
    request<{ session_id: string; messages: ChatHistoryMessage[] }>(
      `/chat/sessions/${sessionId}/messages`,
      options,
    ),
  chatTrace: (traceId: string, options?: { signal?: AbortSignal }) =>
    request<TraceRecord>(`/chat/traces/${traceId}`, options),
  chatSessionUsage: (sessionId: string, options?: { poll?: boolean; signal?: AbortSignal }) =>
    request<SessionUsage>(`/chat/sessions/${sessionId}/usage`, options),
  usageStats: (days = 30, poll = false) =>
    request<UsageStats>(`/chat/usage/stats?days=${days}`, { poll }),
  settings: (poll = false) => request<KbSettings>("/settings", { poll }),
  documents: (
    params: { status?: string; page: number; pageSize: number },
    poll = false,
  ) => {
    const q = new URLSearchParams({
      page: String(params.page),
      page_size: String(params.pageSize),
    });
    if (params.status) q.set("status", params.status);
    return request<DocumentList>(`/documents?${q}`, { poll });
  },
  upload: (file: File, category: string) => {
    const form = new FormData();
    form.set("file", file);
    form.set("category", category);
    return request<DocumentItem>("/documents", { method: "POST", body: form });
  },
  patch: (id: string, body: { title?: string; category?: string }) =>
    request<DocumentItem>(`/documents/${id}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  remove: (id: string) =>
    request<void>(`/documents/${id}`, { method: "DELETE" }),
  process: (docIds: string[]) =>
    request<{ queued: number }>("/documents/process", {
      method: "POST",
      body: JSON.stringify({ doc_ids: docIds }),
    }),
  chunks: (id: string, page: number) =>
    request<ChunkList>(`/documents/${id}/chunks?page=${page}&page_size=10`),
  search: (query: string, topK: number, mode: SearchMode) =>
    request<{ mode: SearchMode; results: SearchHit[] }>("/search", {
      method: "POST",
      body: JSON.stringify({ query, top_k: topK, mode }),
    }),
  users: (page = 1) =>
    request<{ items: UserAccount[]; total: number; page: number; page_size: number }>(
      `/users?page=${page}&page_size=50`,
    ),
  createUser: (body: { username: string; role: Role; password: string }) =>
    request<UserAccount>("/users", { method: "POST", body: JSON.stringify(body) }),
  patchUser: (id: string, body: { enabled?: boolean; role?: Role }) =>
    request<UserAccount>(`/users/${id}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  resetPassword: (id: string, newPassword: string) =>
    request<void>(`/users/${id}/reset-password`, {
      method: "POST",
      body: JSON.stringify({ new_password: newPassword }),
    }),
};

export const STATUS_LABEL: Record<DocStatus, string> = {
  pending: "待处理",
  queued: "排队中",
  processing: "处理中",
  ok: "已完成",
  failed: "失败",
};

export const formatSize = (bytes: number) =>
  bytes >= 1024 * 1024
    ? `${(bytes / 1024 / 1024).toFixed(1)} MB`
    : `${Math.max(1, Math.round(bytes / 1024))} KB`;

export const formatTime = (iso: string | null) =>
  iso ? new Date(iso).toLocaleString("zh-CN", { hour12: false }) : "-";

export const formatTokens = (n: number) => n.toLocaleString("zh-CN");

export const usageText = (usage: {
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  usage_recorded?: boolean;
  estimated?: boolean;
}) => {
  if (usage.usage_recorded === false) return "用量未记录";
  const base = `输入 ${formatTokens(usage.prompt_tokens)} · 输出 ${formatTokens(usage.completion_tokens)} · 合计 ${formatTokens(usage.total_tokens)}`;
  return usage.estimated ? `${base}（含估算）` : base;
};

export const sumStepUsage = (
  steps: { usage?: TokenUsage }[],
): UsageTotals | null => {
  const used = steps.filter((s) => s.usage);
  if (!used.length) return null;
  return {
    prompt_tokens: used.reduce((n, s) => n + (s.usage?.prompt_tokens ?? 0), 0),
    completion_tokens: used.reduce(
      (n, s) => n + (s.usage?.completion_tokens ?? 0),
      0,
    ),
    total_tokens: used.reduce((n, s) => n + (s.usage?.total_tokens ?? 0), 0),
    usage_recorded: true,
    estimated: used.some((s) => s.usage?.estimated),
  };
};
