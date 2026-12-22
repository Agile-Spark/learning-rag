import { Button, Chip, Input, Spinner, TextArea } from "@heroui/react";
import { Fragment, useCallback, useEffect, useRef, useState } from "react";
import { useNavigate, useParams } from "react-router";

import {
  api,
  type ChatEvent,
  type ChatResponse,
  type Citation,
  type TraceStep,
} from "../lib/api";
import { useChatContext } from "../lib/chatContext";

const NODE_LABEL: Record<string, string> = {
  initialize: "初始化",
  classify_intent: "意图识别",
  rewrite_query: "问题改写",
  plan_query: "检索规划",
  dense_retrieval: "向量检索",
  sparse_retrieval: "关键词检索",
  fusion: "结果融合",
  rerank: "重排序",
  evaluate_retrieval: "证据评估",
  assemble_context: "上下文组装",
  generate_answer: "生成回答",
  validate_answer: "答案校验",
  quality_gate: "质量把关",
  format_response: "格式化",
  persist_trace: "保存轨迹",
};

const INTENT_LABEL: Record<string, string> = {
  knowledge_qa: "知识问答",
  chitchat: "闲聊",
  out_of_scope: "超出范围",
};

type MessageStatus = "streaming" | "done" | "error";

interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  status: MessageStatus;
  citations: Citation[];
  steps: TraceStep[];
  traceId: string;
  error?: string;
  response?: ChatResponse;
  latencyMs?: number;
}

const newId = () => Math.random().toString(36).slice(2);

const errorText = (e: unknown) => (e instanceof Error ? e.message : String(e));

// 把答案里的 [1] 标成小徽标，对应下方的引用块
function AnswerText({ text }: { text: string }) {
  return (
    <p className="text-sm leading-relaxed whitespace-pre-wrap">
      {text.split(/(\[\d+\])/).map((part, i) =>
        /^\[\d+\]$/.test(part) ? (
          <sup key={i} className="mx-0.5 font-medium text-blue-600 dark:text-blue-400">
            {part}
          </sup>
        ) : (
          <Fragment key={i}>{part}</Fragment>
        ),
      )}
    </p>
  );
}

function StepChips({ steps }: { steps: TraceStep[] }) {
  return (
    <div className="flex flex-wrap gap-1.5">
      {steps.map((step, i) => (
        <Chip
          key={`${step.node}-${i}`}
          size="sm"
          variant="soft"
          color={step.status === "degraded" ? "warning" : "default"}
        >
          {NODE_LABEL[step.node] ?? step.node} · {step.duration_ms}ms
          {step.status === "degraded" ? "（降级）" : ""}
        </Chip>
      ))}
    </div>
  );
}

function CitationList({ citations }: { citations: Citation[] }) {
  if (!citations.length) return null;
  return (
    <div className="mt-3 flex flex-col gap-2">
      <div className="text-xs opacity-60">引用来源</div>
      {citations.map((c) => (
        <details
          key={c.chunk_id}
          className="rounded-lg border border-black/10 p-2.5 text-xs dark:border-white/15"
        >
          <summary className="cursor-pointer">
            <span className="mr-1.5 font-medium text-blue-600 dark:text-blue-400">[{c.index}]</span>
            {c.title}
            {c.article_no ? ` · ${c.article_no}` : ""}
            {c.page != null ? ` · 第 ${c.page} 页` : ""}
            <span className="ml-1.5 opacity-60">得分 {c.score.toFixed(3)}</span>
          </summary>
          <p className="mt-2 rounded-md bg-black/5 p-2 leading-relaxed whitespace-pre-wrap dark:bg-white/10">
            {c.text}
          </p>
        </details>
      ))}
    </div>
  );
}

// 历史消息没有现成的步骤，点开时才去取这条回答的执行轨迹
function TraceLoader({ traceId }: { traceId: string }) {
  const [steps, setSteps] = useState<TraceStep[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const load = async () => {
    setLoading(true);
    setError(null);
    try {
      setSteps((await api.chatTrace(traceId)).steps);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setLoading(false);
    }
  };
  if (steps) return <StepChips steps={steps} />;
  return (
    <div className="flex items-center gap-2 text-xs">
      <button
        type="button"
        className="opacity-60 hover:opacity-100"
        disabled={loading}
        onClick={() => void load()}
      >
        {loading ? "加载中…" : "加载详情"}
      </button>
      {error && <span className="text-red-600">{error}</span>}
    </div>
  );
}

function AssistantBubble({ message }: { message: ChatMessage }) {
  const { response } = message;
  const waiting = message.status === "streaming" && !message.content;
  const last = message.steps[message.steps.length - 1];
  return (
    <div className="w-full min-w-0 py-1">
      {waiting ? (
        <div className="flex items-center gap-2 text-sm opacity-70">
          <Spinner size="sm" />
          {last ? `${NODE_LABEL[last.node] ?? last.node}完成…` : "思考中…"}
        </div>
      ) : (
        <AnswerText text={message.content} />
      )}
      {message.error && <p className="mt-2 text-sm text-red-600">{message.error}</p>}
      <CitationList citations={message.citations} />
      {response && (
        <div className="mt-3 flex flex-wrap items-center gap-1.5">
          <Chip size="sm" variant="soft" color="accent">
            {INTENT_LABEL[response.intent] ?? response.intent}
          </Chip>
          {response.evidence_score > 0 && (
            <Chip
              size="sm"
              variant="soft"
              color={response.evidence_sufficient ? "success" : "warning"}
            >
              证据 {response.evidence_score.toFixed(3)}
            </Chip>
          )}
          {response.validation.fallback && (
            <Chip size="sm" variant="soft" color="warning">
              已降级为原文摘录
            </Chip>
          )}
          {response.retry_count > 0 && (
            <Chip size="sm" variant="soft">
              重试 {response.retry_count} 次
            </Chip>
          )}
          {message.latencyMs != null && (
            <Chip size="sm" variant="soft">
              {(message.latencyMs / 1000).toFixed(1)}s
            </Chip>
          )}
          {response.rewritten_query && (
            <span className="text-xs opacity-60">改写为：{response.rewritten_query}</span>
          )}
        </div>
      )}
      {(message.steps.length > 0 || message.traceId) && (
        <details className="mt-3 text-xs">
          <summary className="cursor-pointer opacity-60">
            执行过程{message.steps.length ? `（${message.steps.length} 步）` : ""}
            {message.traceId ? ` · ${message.traceId.slice(0, 8)}` : ""}
          </summary>
          <div className="mt-2">
            {message.steps.length > 0 ? (
              <StepChips steps={message.steps} />
            ) : (
              <TraceLoader traceId={message.traceId} />
            )}
          </div>
        </details>
      )}
    </div>
  );
}

export default function ChatPage() {
  const { sessionId } = useParams();
  const navigate = useNavigate();
  const { touchSession, refreshSessions } = useChatContext();

  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState("");
  const [category, setCategory] = useState("");
  const [busy, setBusy] = useState(false);
  const [loadingHistory, setLoadingHistory] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // 当前对话的会话 id；空表示还没发过消息的新对话
  const sessionRef = useRef("");
  // 在本页通过发送消息新建的会话：消息已在内存里，URL 随之变化时不用再从服务端加载
  const localSessionRef = useRef("");
  const questionRef = useRef("");
  const abortRef = useRef<AbortController | null>(null);
  const bottomRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ block: "end" });
  }, [messages]);

  // URL 里的会话变化（点侧边栏、新对话、浏览器前进后退）时切换对话内容
  useEffect(() => {
    if (sessionId && sessionId === localSessionRef.current) {
      sessionRef.current = sessionId;
      return;
    }
    abortRef.current?.abort();
    abortRef.current = null;
    sessionRef.current = sessionId ?? "";
    localSessionRef.current = "";
    setBusy(false);
    setError(null);
    setMessages([]);
    if (!sessionId) {
      setLoadingHistory(false);
      return;
    }
    const controller = new AbortController();
    setLoadingHistory(true);
    api
      .chatHistory(sessionId)
      .then((res) => {
        if (controller.signal.aborted) return;
        setMessages(
          res.messages.map((m) => ({
            id: newId(),
            role: m.role,
            content: m.content,
            status: "done",
            citations: m.citations ?? [],
            steps: [],
            traceId: m.trace_id ?? "",
          })),
        );
      })
      .catch((e) => {
        if (!controller.signal.aborted) setError(errorText(e));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoadingHistory(false);
      });
    return () => controller.abort();
  }, [sessionId]);

  useEffect(() => () => abortRef.current?.abort(), []);

  const patchLast = useCallback((patch: (m: ChatMessage) => Partial<ChatMessage>) => {
    setMessages((prev) => {
      const last = prev[prev.length - 1];
      if (!last) return prev;
      return [...prev.slice(0, -1), { ...last, ...patch(last) }];
    });
  }, []);

  const handleEvent = useCallback(
    (ev: ChatEvent) => {
      switch (ev.event) {
        case "meta":
          if (sessionRef.current !== ev.data.session_id) {
            sessionRef.current = ev.data.session_id;
            localSessionRef.current = ev.data.session_id;
            navigate(`/chat/${ev.data.session_id}`);
          }
          touchSession(ev.data.session_id, questionRef.current);
          break;
        case "node":
          patchLast((m) => ({ steps: [...m.steps, ev.data] }));
          break;
        case "token":
          patchLast((m) => ({ content: m.content + ev.data.text }));
          break;
        case "reset":
          patchLast(() => ({ content: "" }));
          break;
        case "done":
          patchLast(() => ({
            status: "done",
            // 以服务端最终答案为准（校验失败重试、降级后可能与流式草稿不同）
            content: ev.data.response.answer,
            citations: ev.data.response.citations,
            traceId: ev.data.trace_id,
            response: ev.data.response,
            latencyMs: ev.data.latency_ms,
          }));
          break;
        case "error":
          patchLast(() => ({ status: "error", error: ev.data.message }));
          break;
      }
    },
    [patchLast, navigate, touchSession],
  );

  const send = async () => {
    const question = input.trim();
    if (!question || busy) return;
    questionRef.current = question;
    setInput("");
    setError(null);
    setBusy(true);
    setMessages((prev) => [
      ...prev,
      {
        id: newId(),
        role: "user",
        content: question,
        status: "done",
        citations: [],
        steps: [],
        traceId: "",
      },
      {
        id: newId(),
        role: "assistant",
        content: "",
        status: "streaming",
        citations: [],
        steps: [],
        traceId: "",
      },
    ]);
    const controller = new AbortController();
    abortRef.current = controller;
    try {
      await api.chatStream(
        {
          question,
          session_id: sessionRef.current || undefined,
          category: category.trim() || undefined,
        },
        handleEvent,
        controller.signal,
      );
      // 连接正常结束却没有 done / error（例如被中间层截断）
      patchLast((m) =>
        m.status === "streaming" ? { status: "error", error: "连接意外中断。" } : {},
      );
    } catch (e) {
      if (controller.signal.aborted) return;
      patchLast(() => ({ status: "error", error: errorText(e) }));
    } finally {
      if (abortRef.current === controller) {
        abortRef.current = null;
        setBusy(false);
        refreshSessions();
      }
    }
  };

  const stop = () => {
    abortRef.current?.abort();
    abortRef.current = null;
    setBusy(false);
    patchLast((m) =>
      m.status === "streaming"
        ? { status: "done", content: m.content || "（已停止生成）" }
        : {},
    );
    refreshSessions();
  };

  const composer = (
    <div className="rounded-3xl border border-black/10 bg-white p-3 shadow-sm dark:border-white/15 dark:bg-white/5">
      <TextArea
        fullWidth
        rows={2}
        aria-label="问题"
        placeholder="输入问题（Enter 发送，Shift + Enter 换行）"
        value={input}
        onChange={(e) => setInput(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
            e.preventDefault();
            void send();
          }
        }}
      />
      <div className="mt-2 flex items-center justify-between gap-2">
        <Input
          aria-label="限定类别"
          placeholder="限定类别（可选）"
          className="w-48"
          value={category}
          onChange={(e) => setCategory(e.target.value)}
        />
        {busy ? (
          <Button variant="secondary" onPress={stop}>
            停止
          </Button>
        ) : (
          <Button isDisabled={!input.trim()} onPress={() => void send()}>
            发送
          </Button>
        )}
      </div>
    </div>
  );

  const errorLine = error && <p className="mb-2 text-sm text-red-600">{error}</p>;

  if (messages.length === 0 && !loadingHistory) {
    return (
      <div className="flex h-full flex-col items-center justify-center px-4">
        <div className="w-full max-w-3xl">
          <h1 className="mb-6 text-center text-2xl font-semibold">有什么可以帮你的？</h1>
          <p className="mb-6 text-center text-sm opacity-60">
            基于知识库回答，答案附带引用来源；同一会话支持多轮追问，例如“员工迟到怎么处理？”。
          </p>
          {errorLine}
          {composer}
        </div>
      </div>
    );
  }

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="min-h-0 flex-1 overflow-y-auto">
        <div className="mx-auto flex w-full max-w-3xl flex-col gap-6 px-4 pt-14 pb-6">
          {loadingHistory && (
            <div className="flex justify-center py-16">
              <Spinner />
            </div>
          )}
          {messages.map((m) =>
            m.role === "user" ? (
              <div key={m.id} className="flex justify-end">
                <div className="max-w-[85%] rounded-3xl bg-black/[0.06] px-4 py-2.5 text-sm whitespace-pre-wrap dark:bg-white/10">
                  {m.content}
                </div>
              </div>
            ) : (
              <AssistantBubble key={m.id} message={m} />
            ),
          )}
          <div ref={bottomRef} />
        </div>
      </div>
      <div className="shrink-0 px-4 pb-4">
        <div className="mx-auto w-full max-w-3xl">
          {errorLine}
          {composer}
        </div>
      </div>
    </div>
  );
}
