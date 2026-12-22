import { Button, Card, Chip, EmptyState, Input, Spinner, TextArea } from "@heroui/react";
import { Fragment, useCallback, useEffect, useRef, useState } from "react";

import {
  api,
  type ChatEvent,
  type ChatResponse,
  type Citation,
  type TraceStep,
} from "../lib/api";

const SESSION_KEY = "rag_chat_session";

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
    <div className="max-w-[85%] rounded-2xl bg-black/5 px-4 py-3 dark:bg-white/10">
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
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState("");
  const [category, setCategory] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const sessionRef = useRef(localStorage.getItem(SESSION_KEY) ?? "");
  const abortRef = useRef<AbortController | null>(null);
  const bottomRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ block: "end" });
  }, [messages]);

  useEffect(() => {
    const controller = new AbortController();
    const sessionId = sessionRef.current;
    if (sessionId) {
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
        });
    }
    return () => {
      controller.abort();
      abortRef.current?.abort();
    };
  }, []);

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
          sessionRef.current = ev.data.session_id;
          localStorage.setItem(SESSION_KEY, ev.data.session_id);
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
    [patchLast],
  );

  const send = async () => {
    const question = input.trim();
    if (!question || busy) return;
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
      if (abortRef.current === controller) abortRef.current = null;
      setBusy(false);
    }
  };

  const reset = () => {
    abortRef.current?.abort();
    abortRef.current = null;
    sessionRef.current = "";
    localStorage.removeItem(SESSION_KEY);
    setMessages([]);
    setError(null);
    setBusy(false);
  };

  return (
    <Card className="flex h-full min-h-0 flex-col">
      <Card.Header className="shrink-0">
        <div className="flex items-start justify-between gap-4">
          <div>
            <Card.Title>智能问答</Card.Title>
            <Card.Description>
              基于知识库回答，答案附带引用来源；同一会话支持多轮追问。
            </Card.Description>
          </div>
          <div className="flex shrink-0 items-center gap-2">
            <Input
              aria-label="限定类别"
              placeholder="限定类别（可选）"
              value={category}
              onChange={(e) => setCategory(e.target.value)}
            />
            <Button variant="secondary" onPress={reset}>
              新对话
            </Button>
          </div>
        </div>
      </Card.Header>
      <Card.Content className="min-h-0 flex-1 overflow-y-auto">
        {messages.length === 0 ? (
          <EmptyState className="py-16 text-sm opacity-60">
            输入问题开始对话，例如“员工迟到怎么处理？”。
          </EmptyState>
        ) : (
          <div className="flex flex-col gap-4">
            {messages.map((m) =>
              m.role === "user" ? (
                <div key={m.id} className="flex justify-end">
                  <div className="max-w-[85%] rounded-2xl bg-blue-600 px-4 py-2.5 text-sm whitespace-pre-wrap text-white">
                    {m.content}
                  </div>
                </div>
              ) : (
                <div key={m.id} className="flex justify-start">
                  <AssistantBubble message={m} />
                </div>
              ),
            )}
            <div ref={bottomRef} />
          </div>
        )}
      </Card.Content>
      <Card.Footer className="shrink-0 flex-col items-stretch gap-2">
        {error && <p className="text-sm text-red-600">{error}</p>}
        <div className="flex items-end gap-2">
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
          <Button isDisabled={busy || !input.trim()} onPress={() => void send()}>
            {busy ? "回答中…" : "发送"}
          </Button>
        </div>
      </Card.Footer>
    </Card>
  );
}
