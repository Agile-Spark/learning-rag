import {
  ListChecks,
  LoaderCircle,
  MessageCircleQuestion,
  Square,
  ArrowUp,
} from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { useLocation, useNavigate, useParams } from "react-router";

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
import {
  api,
  ApiError,
  usageText,
  type ChatEvent,
  type ChatResponse,
  type Citation,
  type SessionUsage,
  type TraceStep,
  type UsageTotals,
} from "../lib/api";
import { useAuth } from "../lib/auth";
import { useChatContext } from "../lib/chatContext";
import { notifyError } from "../lib/notify";
import { createTypewriter } from "../lib/typewriter";

// 限定检索的文档类别；空字符串表示不限。可选值与上传时填写的「类别」一致
const ALL_CATEGORIES = "all";
const CATEGORY_OPTIONS = ["现行制度", "内控"];
const HISTORY_POLL_INTERVAL_MS = 1000;
const HISTORY_POLL_MAX_ATTEMPTS = 60;

// 从评测集 dataset/kb_qa_testset_100.csv 随机抽取的短问句，空对话时一键发送
const CHAT_SUGGESTIONS = [
  "《控股子公司管理制度》中，所称控股子公司包括哪几类，各自的持股比例或控制标准是什么？",
  "2019年度，公司制定了哪项关于生产装置非计划停车的管理规定？",
  "根据2019年度内部控制自我评价报告，公司对工程、材料等款项的支付需要履行什么程序？",
  "2023年度，公司安全环保生产月结会和安全环保生产会议的召开频次分别是多少？",
  "《监事会议事规则》规定，监事会的议案应符合哪些要求？",
];

type MessageStatus = "streaming" | "done" | "error";
type HistoryState = "idle" | "loading" | "generating" | "poll-timeout";
type DoneData = Extract<ChatEvent, { event: "done" }>["data"];
type TraceState =
  | { status: "idle" | "loading" }
  | { status: "loaded"; steps: TraceStep[] }
  | { status: "error"; error: string };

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
          key={c.index}
          className="rounded-lg border p-2.5 text-xs"
        >
          <CollapsibleTrigger className="w-full cursor-pointer text-left">
            <span className="mr-1.5 font-medium text-primary">[{c.index}]</span>
            {c.title}
            {c.article_no ? ` · ${c.article_no}` : ""}
            {c.page != null ? ` · 第 ${c.page} 页` : ""}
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

function MessageTrace({ traceId, initialSteps }: { traceId: string; initialSteps: TraceStep[] }) {
  const [open, setOpen] = useState(false);
  const [trace, setTrace] = useState<TraceState>(() =>
    initialSteps.length ? { status: "loaded", steps: initialSteps } : { status: "idle" },
  );
  const abortRef = useRef<AbortController | null>(null);
  const requestSeqRef = useRef(0);

  useEffect(() => () => {
    requestSeqRef.current += 1;
    abortRef.current?.abort();
    abortRef.current = null;
  }, []);

  const loadTrace = async () => {
    if (abortRef.current) return;
    const controller = new AbortController();
    const seq = ++requestSeqRef.current;
    const isCurrentRequest = () => seq === requestSeqRef.current && !controller.signal.aborted;
    abortRef.current = controller;
    setTrace({ status: "loading" });
    try {
      const record = await api.chatTrace(traceId, { signal: controller.signal });
      if (isCurrentRequest()) setTrace({ status: "loaded", steps: record.steps });
    } catch (e) {
      if (!isCurrentRequest() || (e instanceof DOMException && e.name === "AbortError")) return;
      if (e instanceof ApiError && (e.status === 401 || e.message === "请求已取消。")) return;
      setTrace({ status: "error", error: errorText(e) });
    } finally {
      if (abortRef.current === controller) abortRef.current = null;
    }
  };

  const handleOpenChange = (nextOpen: boolean) => {
    setOpen(nextOpen);
    if (nextOpen && trace.status === "idle") void loadTrace();
  };

  return (
    <Trace className="mt-3">
      <TraceCollapsible open={open} onOpenChange={handleOpenChange}>
        <TraceCollapsibleTrigger>
          <TraceLine>
            <TraceIcon>
              <ListChecks />
            </TraceIcon>
            <TraceTitle>执行过程 · {traceId.slice(0, 8)}</TraceTitle>
          </TraceLine>
        </TraceCollapsibleTrigger>
        <TraceCollapsibleContent className="ml-0 border-l-0 pl-0">
          {trace.status === "loading" && (
            <div role="status" className="flex items-center gap-2 text-xs text-muted-foreground">
              <Spinner />
              加载中…
            </div>
          )}
          {trace.status === "loaded" && (
            trace.steps.length > 0 ? (
              <StepTimeline steps={trace.steps} />
            ) : (
              <p className="text-xs text-muted-foreground">暂无执行步骤记录。</p>
            )
          )}
          {trace.status === "error" && (
            <div className="flex items-center gap-2 text-xs">
              <p className="text-destructive">{trace.error}</p>
              <Button variant="link" size="xs" className="h-auto px-0" onClick={() => void loadTrace()}>
                重试
              </Button>
            </div>
          )}
        </TraceCollapsibleContent>
      </TraceCollapsible>
    </Trace>
  );
}

function turnUsage(
  message: ChatMessage,
  sessionUsage: SessionUsage | null,
): UsageTotals | null {
  return sessionUsage?.turns.find((t) => t.trace_id === message.traceId) ?? null;
}

function AssistantMessage({
  message,
  usage,
  showTrace,
}: {
  message: ChatMessage;
  usage: UsageTotals | null;
  showTrace: boolean;
}) {
  const { response } = message;
  const waiting = message.status === "streaming" && !message.content;
  return (
    <Message>
      <MessageContent className="min-w-0 py-1">
        {waiting ? (
          <Trace>
            <TraceLine status="running">
              <TraceIcon>
                <LoaderCircle className="animate-spin" />
              </TraceIcon>
              <TraceTitle>思考中…</TraceTitle>
            </TraceLine>
          </Trace>
        ) : (
          <Markdown>{message.content}</Markdown>
        )}
        {message.error && (
          <p className="mt-2 text-sm text-destructive">{message.error}</p>
        )}
        <CitationList citations={message.citations} />
        {(response || usage || message.latencyMs != null) && (
          <div className="mt-3 flex flex-wrap items-center gap-1.5">
            {response?.partial && <Badge variant="warning">部分作答</Badge>}
            {message.latencyMs != null && (
              <Badge variant="secondary">
                {(message.latencyMs / 1000).toFixed(1)}s
              </Badge>
            )}
            {usage && <Badge variant="outline">{usageText(usage)}</Badge>}
          </div>
        )}
        {showTrace && message.traceId && (
          <MessageTrace key={message.traceId} traceId={message.traceId} initialSteps={message.steps} />
        )}
      </MessageContent>
    </Message>
  );
}

export default function ChatPage() {
  const { sessionId } = useParams();
  const { key: locationKey } = useLocation();
  const blankSessionKey = sessionId ? null : locationKey;
  const navigate = useNavigate();
  const { user } = useAuth();
  const { touchSession, refreshSessions } = useChatContext();
  const isAdmin = user?.role === "admin";

  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState("");
  const [category, setCategory] = useState("");
  const [busy, setBusy] = useState(false);
  const [historyState, setHistoryState] = useState<HistoryState>(sessionId ? "loading" : "idle");
  const [historyReloadSeq, setHistoryReloadSeq] = useState(0);
  const [sessionUsage, setSessionUsage] = useState<SessionUsage | null>(null);
  const sessionRef = useRef("");
  const localSessionRef = useRef("");
  const abortRef = useRef<AbortController | null>(null);
  const turnIdRef = useRef(0);
  const typewriterRef = useRef<ReturnType<typeof createTypewriter<DoneData>> | null>(null);
  const usageSeqRef = useRef(0);
  const waitingForHistory = historyState !== "idle";

  const refreshUsage = useCallback((id: string, options?: { poll?: boolean; signal?: AbortSignal }) => {
    const seq = ++usageSeqRef.current;
    void api.chatSessionUsage(id, options)
      .then((usage) => {
        if (seq === usageSeqRef.current) setSessionUsage(usage);
      })
      .catch(() => undefined);
  }, []);

  const cancelTurn = useCallback(() => {
    turnIdRef.current += 1;
    abortRef.current?.abort();
    abortRef.current = null;
    typewriterRef.current?.cancel();
    typewriterRef.current = null;
  }, []);

  const leaveMissingSession = useCallback(() => {
    usageSeqRef.current += 1;
    cancelTurn();
    sessionRef.current = "";
    localSessionRef.current = "";
    setMessages([]);
    setSessionUsage(null);
    setBusy(false);
    setHistoryState("idle");
    notifyError("会话不存在或已删除。");
    navigate("/chat");
  }, [cancelTurn, navigate]);

  useEffect(() => {
    if (sessionId && sessionId === localSessionRef.current) {
      sessionRef.current = sessionId;
      return;
    }
    usageSeqRef.current += 1;
    cancelTurn();
    sessionRef.current = sessionId ?? "";
    localSessionRef.current = "";
    setBusy(false);
    setMessages([]);
    setSessionUsage(null);
    if (!sessionId) {
      setHistoryState("idle");
      return;
    }
    const controller = new AbortController();
    const { signal } = controller;
    let timerId: number | undefined;

    const loadHistory = async (attempt: number) => {
      const options = { poll: attempt > 0, signal };
      try {
        const history = await api.chatHistory(sessionId, options);
        if (signal.aborted) return;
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
      } catch (e) {
        if (signal.aborted || (e instanceof DOMException && e.name === "AbortError")) return;
        if (e instanceof ApiError && e.message === "请求已取消。") return;
        if (e instanceof ApiError && e.status === 409) {
          if (attempt >= HISTORY_POLL_MAX_ATTEMPTS) {
            setHistoryState("poll-timeout");
            return;
          }
          setHistoryState("generating");
          timerId = window.setTimeout(() => void loadHistory(attempt + 1), HISTORY_POLL_INTERVAL_MS);
          return;
        }
        setHistoryState("idle");
        if (e instanceof ApiError && e.status === 404) {
          leaveMissingSession();
        } else if (!(e instanceof ApiError && e.status === 401)) {
          notifyError(e);
        }
        return;
      }
      setHistoryState("idle");
      refreshUsage(sessionId, options);
    };

    setHistoryState("loading");
    void loadHistory(0);
    return () => {
      window.clearTimeout(timerId);
      controller.abort();
    };
  }, [sessionId, blankSessionKey, historyReloadSeq, cancelTurn, leaveMissingSession, refreshUsage]);

  useEffect(() => () => {
    cancelTurn();
    usageSeqRef.current += 1;
  }, [cancelTurn]);

  const patchLast = useCallback((patch: (m: ChatMessage) => Partial<ChatMessage>) => {
    setMessages((prev) => {
      const last = prev[prev.length - 1];
      if (!last) return prev;
      return [...prev.slice(0, -1), { ...last, ...patch(last) }];
    });
  }, []);

  const refreshTurnData = () => {
    refreshSessions();
    if (sessionRef.current) refreshUsage(sessionRef.current);
  };

  const send = async (preset?: string) => {
    const question = (preset ?? input).trim();
    if (!question || busy || typewriterRef.current || waitingForHistory) return;
    const turnId = ++turnIdRef.current;
    const isCurrentTurn = () => turnId === turnIdRef.current;
    const controller = new AbortController();
    abortRef.current = controller;

    const finalizeDone = (data: DoneData) => {
      patchLast(() => ({
        status: "done",
        content: data.response.answer,
        citations: data.response.citations,
        traceId: data.trace_id,
        response: data.response,
        latencyMs: data.latency_ms,
      }));
    };
    const finishTurn = () => {
      typewriterRef.current = null;
      setBusy(false);
      refreshTurnData();
    };
    const typewriter = createTypewriter<DoneData>({
      onEmit: (chunk) => {
        if (isCurrentTurn()) patchLast((m) => ({ content: m.content + chunk }));
      },
      onComplete: (data) => {
        if (!isCurrentTurn()) return;
        finalizeDone(data);
        if (abortRef.current === controller) controller.abort();
        finishTurn();
      },
    });
    typewriterRef.current = typewriter;

    const handleEvent = (ev: ChatEvent) => {
      if (!isCurrentTurn() || typewriterRef.current !== typewriter || controller.signal.aborted) return;
      switch (ev.event) {
        case "meta":
          if (sessionRef.current !== ev.data.session_id) {
            sessionRef.current = ev.data.session_id;
            localSessionRef.current = ev.data.session_id;
            navigate(`/chat/${ev.data.session_id}`);
          }
          touchSession(ev.data.session_id, question);
          break;
        case "token":
          typewriter.pushToken(ev.data.text);
          break;
        case "reset":
          typewriter.cancel();
          patchLast(() => ({ content: "" }));
          break;
        case "done":
          if (typewriter.deferDone(ev.data)) break;
          finalizeDone(ev.data);
          if (abortRef.current === controller) controller.abort();
          finishTurn();
          break;
        case "error":
          typewriter.cancel();
          patchLast(() => ({ status: "error", error: ev.data.message }));
          controller.abort();
          break;
      }
    };

    setInput("");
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
      if (isCurrentTurn() && typewriterRef.current === typewriter && !typewriter.hasPendingDone()) {
        typewriter.cancel();
        patchLast((m) =>
          m.status === "streaming" ? { status: "error", error: "连接意外中断。" } : {},
        );
      }
    } catch (e) {
      if (!isCurrentTurn() || typewriterRef.current !== typewriter || controller.signal.aborted) return;
      if (typewriter.hasPendingDone()) return;
      typewriter.cancel();
      if (e instanceof ApiError && e.message === "请求已取消。") return;
      if (e instanceof ApiError && e.status === 404) {
        leaveMissingSession();
        return;
      }
      if (e instanceof ApiError && e.status === 409) {
        notifyError("该会话正在生成回答，请稍后再试。");
        patchLast(() => ({
          status: "error",
          error: "该会话正在生成回答，请稍后再试。",
        }));
        return;
      }
      notifyError(e);
      patchLast(() => ({ status: "error", error: errorText(e) }));
    } finally {
      if (abortRef.current === controller) {
        abortRef.current = null;
        if (typewriterRef.current === typewriter && !typewriter.hasPendingDone()) finishTurn();
      }
    }
  };

  const stop = () => {
    cancelTurn();
    setBusy(false);
    patchLast((m) =>
      m.status === "streaming"
        ? { status: "done", content: m.content || "（已停止生成）" }
        : {},
    );
    refreshTurnData();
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
          disabled={waitingForHistory}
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
              disabled={!input.trim() || waitingForHistory}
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

  const shownUsage = sessionUsage;
  const usageLine = shownUsage && messages.length > 0 && (
    <p className="text-xs text-muted-foreground">
      本会话用量：{usageText(shownUsage)}
    </p>
  );

  if (messages.length === 0 && historyState === "idle") {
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
                {historyState === "loading" && (
                  <div className="flex justify-center py-16">
                    <Spinner className="size-6" />
                  </div>
                )}
                {historyState === "generating" && (
                  <div role="status" className="flex items-center justify-center gap-2 py-16 text-sm text-muted-foreground">
                    <Spinner className="size-5" />
                    <span>该会话正在生成回答，完成后将自动加载历史…</span>
                  </div>
                )}
                {historyState === "poll-timeout" && (
                  <div className="flex flex-col items-center gap-3 py-16 text-sm text-muted-foreground">
                    <p role="status">回答仍在生成中，自动等待已超时，请稍后重试。</p>
                    <Button variant="outline" onClick={() => setHistoryReloadSeq((n) => n + 1)}>
                      重新加载
                    </Button>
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
                        showTrace={isAdmin}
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
          {composer}
        </div>
      </div>
    </div>
  );
}
