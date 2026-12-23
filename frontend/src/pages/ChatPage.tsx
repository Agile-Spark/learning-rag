import {
  ListChecks,
  LoaderCircle,
  MessageCircleQuestion,
  Square,
  ArrowUp,
} from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate, useParams } from "react-router";

import { Badge } from "@/components/ui/badge";
import { Bubble, BubbleContent } from "@/components/ui/bubble";
import { Button } from "@/components/ui/button";
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from "@/components/ui/collapsible";
import {
  Empty,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from "@/components/ui/empty";
import {
  InputGroup,
  InputGroupAddon,
  InputGroupButton,
  InputGroupTextarea,
} from "@/components/ui/input-group";
import { Message, MessageContent } from "@/components/ui/message";
import {
  MessageScroller,
  MessageScrollerButton,
  MessageScrollerContent,
  MessageScrollerItem,
  MessageScrollerProvider,
  MessageScrollerViewport,
} from "@/components/ui/message-scroller";
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Spinner } from "@/components/ui/spinner";
import {
  Trace,
  TraceCollapsible,
  TraceCollapsibleContent,
  TraceCollapsibleTrigger,
  TraceIcon,
  TraceLine,
  TraceTitle,
} from "@/components/ui/trace";

import Markdown from "../components/Markdown";
import StepTimeline from "../components/StepTimeline";
import { NODE_LABEL } from "../lib/nodes";
import {
  api,
  sumStepUsage,
  usageText,
  type ChatEvent,
  type ChatResponse,
  type Citation,
  type SessionUsage,
  type TraceStep,
  type UsageTotals,
} from "../lib/api";
import { useChatContext } from "../lib/chatContext";

const INTENT_LABEL: Record<string, string> = {
  knowledge_qa: "知识问答",
  chitchat: "闲聊",
  out_of_scope: "超出范围",
};

// 限定检索的文档类别；空字符串表示不限。可选值与上传时填写的「类别」一致
const ALL_CATEGORIES = "all";
const CATEGORY_OPTIONS = ["现行制度", "内控"];

// 从评测集 dataset/kb_qa_testset_100.csv 随机抽取的短问句，空对话时一键发送
const CHAT_SUGGESTIONS = [
  "《控股子公司管理制度》中，所称控股子公司包括哪几类，各自的持股比例或控制标准是什么？",
  "2019年度，公司制定了哪项关于生产装置非计划停车的管理规定？",
  "根据2019年度内部控制自我评价报告，公司对工程、材料等款项的支付需要履行什么程序？",
  "2023年度，公司安全环保生产月结会和安全环保生产会议的召开频次分别是多少？",
  "《监事会议事规则》规定，监事会的议案应符合哪些要求？",
];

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

function CitationList({ citations }: { citations: Citation[] }) {
  if (!citations.length) return null;
  return (
    <div className="mt-3 flex flex-col gap-2">
      <div className="text-xs text-muted-foreground">引用来源</div>
      {citations.map((c) => (
        <Collapsible
          key={c.chunk_id}
          className="rounded-lg border p-2.5 text-xs"
        >
          <CollapsibleTrigger className="w-full cursor-pointer text-left">
            <span className="mr-1.5 font-medium text-primary">[{c.index}]</span>
            {c.title}
            {c.article_no ? ` · ${c.article_no}` : ""}
            {c.page != null ? ` · 第 ${c.page} 页` : ""}
            <Badge className="ml-2 bg-sky-50 text-sky-700 dark:bg-sky-950 dark:text-sky-300">
               得分 {c.score.toFixed(3)}
            </Badge>
          </CollapsibleTrigger>
          <CollapsibleContent>
            <p className="mt-2 rounded-md bg-muted p-2 leading-relaxed whitespace-pre-wrap">
              {c.text}
            </p>
          </CollapsibleContent>
        </Collapsible>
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
  if (steps) return <StepTimeline steps={steps} />;
  return (
    <div className="flex items-center gap-2 text-xs">
      <Button
        variant="link"
        size="xs"
        className="px-0"
        disabled={loading}
        onClick={() => void load()}
      >
        {loading ? "加载中…" : "加载详情"}
      </Button>
      {error && <span className="text-destructive">{error}</span>}
    </div>
  );
}

function turnUsage(
  message: ChatMessage,
  sessionUsage: SessionUsage | null,
): UsageTotals | null {
  return (
    sumStepUsage(message.steps) ??
    sessionUsage?.turns.find((t) => t.trace_id === message.traceId) ??
    null
  );
}

function AssistantMessage({
  message,
  usage,
}: {
  message: ChatMessage;
  usage: UsageTotals | null;
}) {
  const { response } = message;
  const waiting = message.status === "streaming" && !message.content;
  const last = message.steps[message.steps.length - 1];
  return (
    <Message>
      <MessageContent className="min-w-0 py-1">
        {waiting ? (
          <Trace>
            <TraceLine status="running">
              <TraceIcon>
                <LoaderCircle className="animate-spin" />
              </TraceIcon>
              <TraceTitle>
                {last ? `${NODE_LABEL[last.node] ?? last.node}完成…` : "思考中…"}
              </TraceTitle>
            </TraceLine>
          </Trace>
        ) : (
          <Markdown>{message.content}</Markdown>
        )}
        {message.error && (
          <p className="mt-2 text-sm text-destructive">{message.error}</p>
        )}
        <CitationList citations={message.citations} />
        {response && (
          <div className="mt-3 flex flex-wrap items-center gap-1.5">
            <Badge>{INTENT_LABEL[response.intent] ?? response.intent}</Badge>
            {response.mode && <Badge variant="outline">{response.mode}</Badge>}
            {response.task && <Badge variant="outline">{response.task}</Badge>}
            {response.partial && <Badge variant="warning">部分作答</Badge>}
            {response.evidence_score > 0 && (
              <Badge
                variant={response.evidence_sufficient ? "success" : "warning"}
              >
                证据 {response.evidence_score.toFixed(3)}
              </Badge>
            )}
            {response.validation.fallback && (
              <Badge variant="warning">已降级为原文摘录</Badge>
            )}
            {response.retry_count > 0 && (
              <Badge variant="secondary">重试 {response.retry_count} 次</Badge>
            )}
            {message.latencyMs != null && (
              <Badge variant="secondary">
                {(message.latencyMs / 1000).toFixed(1)}s
              </Badge>
            )}
            {usage && (
              <Badge variant="outline">{usageText(usage)}</Badge>
            )}
            {response.rewritten_query && (
              <span className="text-xs text-muted-foreground">
                改写为：{response.rewritten_query}
              </span>
            )}
          </div>
        )}
        {!response && usage && (
          <p className="mt-2 text-xs text-muted-foreground">{usageText(usage)}</p>
        )}
        {(message.steps.length > 0 || message.traceId) && (
          <Trace className="mt-3">
            <TraceCollapsible>
              <TraceCollapsibleTrigger>
                <TraceLine>
                  <TraceIcon>
                    <ListChecks />
                  </TraceIcon>
                  <TraceTitle>
                    执行过程
                    {message.steps.length
                      ? `（${message.steps.length} 步）`
                      : ""}
                    {message.traceId ? ` · ${message.traceId.slice(0, 8)}` : ""}
                  </TraceTitle>
                </TraceLine>
              </TraceCollapsibleTrigger>
              <TraceCollapsibleContent className="ml-0 border-l-0 pl-0">
                {message.steps.length > 0 ? (
                  <StepTimeline steps={message.steps} />
                ) : (
                  <TraceLoader traceId={message.traceId} />
                )}
              </TraceCollapsibleContent>
            </TraceCollapsible>
          </Trace>
        )}
      </MessageContent>
    </Message>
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
  const [sessionUsage, setSessionUsage] = useState<SessionUsage | null>(null);
  // 当前对话的会话 id；空表示还没发过消息的新对话
  const sessionRef = useRef("");
  // 在本页通过发送消息新建的会话：消息已在内存里，URL 随之变化时不用再从服务端加载
  const localSessionRef = useRef("");
  const questionRef = useRef("");
  const abortRef = useRef<AbortController | null>(null);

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
    setSessionUsage(null);
    if (!sessionId) {
      setLoadingHistory(false);
      return;
    }
    const controller = new AbortController();
    setLoadingHistory(true);
    Promise.all([api.chatHistory(sessionId), api.chatSessionUsage(sessionId)])
      .then(([history, usage]) => {
        if (controller.signal.aborted) return;
        setMessages(
          history.messages.map((m) => ({
            id: newId(),
            role: m.role,
            content: m.content,
            status: "done",
            citations: m.citations ?? [],
            steps: [],
            traceId: m.trace_id ?? "",
          })),
        );
        setSessionUsage(usage);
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

  const send = async (preset?: string) => {
    const question = (preset ?? input).trim();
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
        if (sessionRef.current) {
          void api
            .chatSessionUsage(sessionRef.current)
            .then(setSessionUsage)
            .catch(() => undefined);
        }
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
    if (sessionRef.current) {
      void api
        .chatSessionUsage(sessionRef.current)
        .then(setSessionUsage)
        .catch(() => undefined);
    }
  };

  const suggestions = (
    <div className="scrollbar-none flex w-full min-w-0 scroll-fade-x gap-2 overflow-x-auto overscroll-x-contain">
      {CHAT_SUGGESTIONS.map((suggestion) => (
        <Button
          key={suggestion}
          type="button"
          variant="outline"
          size="sm"
          className="shrink-0"
          disabled={busy}
          onClick={() => void send(suggestion)}
        >
          {suggestion}
        </Button>
      ))}
    </div>
  );

  const composer = (
    <div className="flex flex-col gap-2">
      <InputGroup className="rounded-lg has-[[data-slot=input-group-control]:focus-visible]:border-input! has-[[data-slot=input-group-control]:focus-visible]:ring-0!">
        <InputGroupTextarea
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
        <InputGroupAddon align="block-end">
          <Select
            value={category || ALL_CATEGORIES}
            onValueChange={(v) => setCategory(v === ALL_CATEGORIES ? "" : v)}
          >
            <SelectTrigger
              size="sm"
              aria-label="限定类别"
              className="border-0 bg-transparent shadow-none dark:bg-transparent"
            >
              <SelectValue />
            </SelectTrigger>
            <SelectContent side="top" align="start">
              <SelectGroup>
                <SelectItem value={ALL_CATEGORIES}>全部类别</SelectItem>
                {CATEGORY_OPTIONS.map((c) => (
                  <SelectItem key={c} value={c}>
                    {c}
                  </SelectItem>
                ))}
              </SelectGroup>
            </SelectContent>
          </Select>
          {busy ? (
            <InputGroupButton
              variant="secondary"
              size="sm"
              className="ml-auto"
              onClick={stop}
            >
              <Square />
              停止
            </InputGroupButton>
          ) : (
            <InputGroupButton
              variant="default"
              size="sm"
              className="ml-auto"
              disabled={!input.trim()}
              onClick={() => void send()}
            >
              <ArrowUp />
              发送
            </InputGroupButton>
          )}
        </InputGroupAddon>
      </InputGroup>
    </div>
  );

  const errorLine = error && (
    <p className="mb-2 text-sm text-destructive">{error}</p>
  );

  const assistantTurns = messages.filter((m) => m.role === "assistant");
  const liveTotals = assistantTurns.reduce<UsageTotals>(
    (acc, m) => {
      const usage = turnUsage(m, sessionUsage);
      if (!usage) return acc;
      return {
        prompt_tokens: acc.prompt_tokens + usage.prompt_tokens,
        completion_tokens: acc.completion_tokens + usage.completion_tokens,
        total_tokens: acc.total_tokens + usage.total_tokens,
        usage_recorded: acc.usage_recorded || usage.usage_recorded,
        estimated: acc.estimated || usage.estimated,
      };
    },
    {
      prompt_tokens: 0,
      completion_tokens: 0,
      total_tokens: 0,
      usage_recorded: false,
      estimated: false,
    },
  );
  const shownUsage =
    liveTotals.usage_recorded || liveTotals.total_tokens > 0
      ? liveTotals
      : sessionUsage;
  const usageLine = shownUsage && messages.length > 0 && (
    <p className="text-xs text-muted-foreground">
      本会话用量：{usageText(shownUsage)}
    </p>
  );

  if (messages.length === 0 && !loadingHistory) {
    return (
      <div className="flex h-full flex-col items-center justify-center px-4">
        <div className="w-full max-w-3xl">
          <Empty className="mb-4 flex-none">
            <EmptyHeader className="max-w-none">
              <EmptyMedia variant="icon">
                <MessageCircleQuestion />
              </EmptyMedia>
              <EmptyTitle className="text-2xl">有什么可以帮你的？</EmptyTitle>
              <EmptyDescription>
                基于知识库回答，答案附带引用来源；同一会话支持多轮追问，例如“员工迟到怎么处理？”。
              </EmptyDescription>
            </EmptyHeader>
          </Empty>
          <div className="flex flex-col gap-3">
            {errorLine}
            {suggestions}
            {composer}
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="flex h-full min-h-0 flex-col">
      <MessageScrollerProvider autoScroll defaultScrollPosition="end">
        <div className="min-h-0 flex-1">
          <MessageScroller>
            <MessageScrollerViewport>
              <MessageScrollerContent
                aria-busy={busy}
                className="mx-auto w-full max-w-3xl px-4 pt-14 pb-6"
              >
                {loadingHistory && (
                  <div className="flex justify-center py-16">
                    <Spinner className="size-6" />
                  </div>
                )}
                {messages.map((m) => (
                  <MessageScrollerItem
                    key={m.id}
                    messageId={m.id}
                    scrollAnchor={m.role === "user"}
                  >
                    {m.role === "user" ? (
                      <Message align="end">
                        <MessageContent>
                          <Bubble align="end" variant="muted">
                            <BubbleContent className="whitespace-pre-wrap">
                              {m.content}
                            </BubbleContent>
                          </Bubble>
                        </MessageContent>
                      </Message>
                    ) : (
                      <AssistantMessage
                        message={m}
                        usage={turnUsage(m, sessionUsage)}
                      />
                    )}
                  </MessageScrollerItem>
                ))}
              </MessageScrollerContent>
            </MessageScrollerViewport>
            <MessageScrollerButton />
          </MessageScroller>
        </div>
      </MessageScrollerProvider>
      <div className="shrink-0 px-4 pb-4">
        <div className="mx-auto flex w-full max-w-3xl flex-col gap-2">
          {usageLine}
          {errorLine}
          {composer}
        </div>
      </div>
    </div>
  );
}
