// 管理后台对后端的唯一出口：带 admin token，统一错误。
const TOKEN_KEY = "rag_admin_token";
export const AUTH_EVENT = "rag-auth-required";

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

// score 含义随 mode 变化：vector=余弦相似度；bm25=BM25 分数；hybrid=RRF 分数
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
  chunk_id: string;
  doc_id: string;
  title: string;
  category: string;
  article_no: string;
  page: number | null;
  score: number;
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
  // 节点收到的输入；旧版后端保存的轨迹没有这个字段
  input?: Record<string, unknown>;
  // 节点的输出摘要
  summary: Record<string, unknown>;
  reason?: string;
  // 这一步调用了聊天模型时才有
  usage?: TokenUsage;
}

export interface ChatResponse {
  answer: string;
  citations: Citation[];
  intent: string;
  mode?: string;
  task?: string;
  evidence_kind?: string;
  partial?: boolean;
  rewritten_query: string;
  evidence_score: number;
  evidence_sufficient: boolean;
  validation: {
    passed: boolean;
    issues: string[];
    warnings: string[];
    fallback: boolean;
  };
  retry_count: number;
  degraded: string[];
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
  status: "ok" | "error";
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
  status: "ok" | "error";
  answer: string | null;
  error: string | null;
  steps: TraceStep[];
  latency_ms: number;
  created_at: string;
}

// POST /chat 的 SSE 事件，与 backend rag_agent.agent.runtime 保持一致
export type ChatEvent =
  | { event: "meta"; data: { request_id: string; session_id: string } }
  | { event: "node"; data: TraceStep }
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
  | { event: "error"; data: { code: string; message: string } };

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

export const getToken = () => localStorage.getItem(TOKEN_KEY) ?? "";
export const setToken = (token: string) =>
  localStorage.setItem(TOKEN_KEY, token);
export const clearToken = () => localStorage.removeItem(TOKEN_KEY);

async function send(path: string, init: RequestInit = {}): Promise<Response> {
  const headers = new Headers(init.headers);
  headers.set("Authorization", `Bearer ${getToken()}`);
  if (init.body && !(init.body instanceof FormData))
    headers.set("Content-Type", "application/json");
  let resp: Response;
  try {
    resp = await fetch(`/api${path}`, { ...init, headers });
  } catch {
    throw new ApiError(0, "无法连接后端，请确认已启动 backend 服务。");
  }
  if (resp.status === 401) {
    clearToken();
    window.dispatchEvent(new Event(AUTH_EVENT));
    throw new ApiError(401, "token 无效，请重新输入。");
  }
  if (!resp.ok) {
    let detail = `请求失败（${resp.status}）`;
    try {
      const body = (await resp.json()) as { detail?: unknown };
      if (typeof body.detail === "string") detail = body.detail;
      else if (body.detail) detail = JSON.stringify(body.detail);
    } catch {
      /* 响应体不是 JSON */
    }
    throw new ApiError(resp.status, detail);
  }
  return resp;
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const resp = await send(path, init);
  return resp.status === 204 ? (undefined as T) : ((await resp.json()) as T);
}

// 一个 SSE 帧：若干 "field: value" 行，以空行结束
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

// fetch 而不是 EventSource：后者不能带 Authorization 头，也不能 POST
async function chatStream(
  body: { question: string; session_id?: string; category?: string },
  onEvent: (event: ChatEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  const resp = await send("/chat", {
    method: "POST",
    body: JSON.stringify(body),
    signal,
  });
  if (!resp.body) throw new ApiError(0, "浏览器不支持流式响应。");
  const reader = resp.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { done, value } = await reader.read();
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

export const api = {
  chatStream,
  chatSessions: () =>
    request<{ sessions: ChatSessionItem[] }>("/chat/sessions"),
  deleteChatSession: (sessionId: string) =>
    request<void>(`/chat/sessions/${sessionId}`, { method: "DELETE" }),
  chatHistory: (sessionId: string) =>
    request<{ session_id: string; messages: ChatHistoryMessage[] }>(
      `/chat/sessions/${sessionId}/messages`,
    ),
  chatTrace: (traceId: string) =>
    request<TraceRecord>(`/chat/traces/${traceId}`),
  chatSessionUsage: (sessionId: string) =>
    request<SessionUsage>(`/chat/sessions/${sessionId}/usage`),
  usageStats: (days = 30) =>
    request<UsageStats>(`/chat/usage/stats?days=${days}`),
  settings: () => request<KbSettings>("/settings"),
  documents: (params: { status?: string; page: number; pageSize: number }) => {
    const q = new URLSearchParams({
      page: String(params.page),
      page_size: String(params.pageSize),
    });
    if (params.status) q.set("status", params.status);
    return request<DocumentList>(`/documents?${q}`);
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
