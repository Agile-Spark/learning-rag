import {
  ListChecks,
  LoaderCircle,
  MessageCircleQuestion,
  Square,
  ArrowUp,
} from "lucide-react";
import { useCallback, useLayoutEffect, useRef, useState } from "react";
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
import { createTypewriterController } from "../lib/typewriter";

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

type PendingDone = Extract<ChatEvent, { event: "done" }>["data"];

interface RunContext {
  messageId: string;
  controller: AbortController;
  typewriter: ReturnType<typeof createTypewriterController>;
  pendingDone: PendingDone | null;
  hasContent: boolean;
}

const newId = () => Math.random().toString(36).slice(2);

const errorText = (e: unknown) => (e instanceof Error ? e.message : String(e));

const isCanceled = (e: unknown) =>
  (e instanceof DOMException && e.name === "AbortError") ||
  (e instanceof ApiError && e.message === "请求已取消。");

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

function MessageTrace({ traceId, steps }: { traceId: string; steps: TraceStep[] }) {
  const [open, setOpen] = useState(false);
  const [status, setStatus] = useState<"idle" | "loading" | "loaded" | "error">("idle");
  const [cachedSteps, setCachedSteps] = useState<TraceStep[] | null>(null);
  const requestRef = useRef<AbortController | null>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const errorBoxRef = useRef<HTMLDivElement>(null);
  const resolvedSteps = steps.length > 0 ? steps : cachedSteps;

  useLayoutEffect(() => () => {
    requestRef.current?.abort();
    requestRef.current = null;
  }, []);

  const load = async () => {
    if (requestRef.current || resolvedSteps !== null) return;
    const controller = new AbortController();
    requestRef.current = controller;
    setStatus("loading");
    try {
      const record = await api.chatTrace(traceId, { signal: controller.signal });
      if (requestRef.current !== controller || controller.signal.aborted) return;
      setCachedSteps(record.steps);
      setStatus("loaded");
    } catch (e) {
      if (requestRef.current === controller && !controller.signal.aborted && !isCanceled(e)) {
        setStatus("error");
      }
    } finally {
      if (requestRef.current === controller) requestRef.current = null;
    }
  };

  return (
    <Trace className="mt-3">
      <TraceCollapsible
        open={open}
        onOpenChange={(nextOpen) => {
          setOpen(nextOpen);
          if (nextOpen && status === "idle") void load();
        }}
        className="motion-reduce:[&_[data-slot=trace-collapsible-content]]:animate-none motion-reduce:[&_[data-slot=trace-collapsible-content]]:duration-0"
      >
        <TraceCollapsibleTrigger ref={triggerRef} className="motion-reduce:[&_[data-slot=trace-icon]]:transition-none">
          <TraceLine>
            <TraceIcon>
              <ListChecks />
            </TraceIcon>
            <span className="shrink-0">执行过程</span>
            <TraceTitle>· {traceId.slice(0, 8)}</TraceTitle>
          </TraceLine>
        </TraceCollapsibleTrigger>
        <TraceCollapsibleContent className="ml-0 border-l-0 pl-0">
          {resolvedSteps !== null && (resolvedSteps.length > 0 ? (
            <StepTimeline steps={resolvedSteps} />
          ) : (
            <p role="status" className="text-xs text-muted-foreground">暂无执行步骤。</p>
          ))}
          {resolvedSteps === null && status === "loading" && (
            <div role="status" className="flex items-center gap-2 text-xs">
              <Spinner aria-hidden="true" role={undefined} className="motion-reduce:animate-none" />
              <span>加载中…</span>
            </div>
          )}
          {resolvedSteps === null && status === "error" && (
            <div ref={errorBoxRef} className="flex flex-wrap items-center gap-x-2 text-xs">
              <p role="alert" className="text-destructive">执行过程加载失败。</p>
              <Button
                variant="link"
                size="xs"
                className="px-0"
                onClick={() => {
                  if (errorBoxRef.current?.contains(document.activeElement)) triggerRef.current?.focus();
                  void load();
                }}
              >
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
  isReleasing,
}: {
  message: ChatMessage;
  usage: UsageTotals | null;
  showTrace: boolean;
  isReleasing: boolean;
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
                <LoaderCircle className="animate-spin motion-reduce:animate-none" />
              </TraceIcon>
              <TraceTitle>思考中…</TraceTitle>
            </TraceLine>
          </Trace>
        ) : (
          <div
            data-releasing={isReleasing && message.content ? "" : undefined}
            className="
              data-releasing:[&>div>:is(p,h1,h2,h3,h4):last-child]:after:inline-block
              data-releasing:[&>div>:is(ul,ol):last-child>li:last-child:not(:has(>p:last-child))]:after:inline-block
              data-releasing:[&>div>:is(ul,ol):last-child>li:last-child>p:last-child]:after:inline-block
              data-releasing:[&>div>:is(p,h1,h2,h3,h4):last-child,&>div>:is(ul,ol):last-child>li:last-child:not(:has(>p:last-child)),&>div>:is(ul,ol):last-child>li:last-child>p:last-child]:after:ms-[0.2em]
              data-releasing:[&>div>:is(p,h1,h2,h3,h4):last-child,&>div>:is(ul,ol):last-child>li:last-child:not(:has(>p:last-child)),&>div>:is(ul,ol):last-child>li:last-child>p:last-child]:after:align-[-0.12em]
              data-releasing:[&>div>:is(p,h1,h2,h3,h4):last-child,&>div>:is(ul,ol):last-child>li:last-child:not(:has(>p:last-child)),&>div>:is(ul,ol):last-child>li:last-child>p:last-child,&:has(>div>:is(pre,div,blockquote,hr):last-child)]:after:h-[0.95em]
              data-releasing:[&>div>:is(p,h1,h2,h3,h4):last-child,&>div>:is(ul,ol):last-child>li:last-child:not(:has(>p:last-child)),&>div>:is(ul,ol):last-child>li:last-child>p:last-child,&:has(>div>:is(pre,div,blockquote,hr):last-child)]:after:w-0.5
              data-releasing:[&>div>:is(p,h1,h2,h3,h4):last-child,&>div>:is(ul,ol):last-child>li:last-child:not(:has(>p:last-child)),&>div>:is(ul,ol):last-child>li:last-child>p:last-child,&:has(>div>:is(pre,div,blockquote,hr):last-child)]:after:bg-muted-foreground
              data-releasing:[&:has(>div>:is(pre,div,blockquote,hr):last-child)]:after:mt-1.5
              data-releasing:[&:has(>div>:is(pre,div,blockquote,hr):last-child)]:after:block"
          >
            <Markdown>{message.content}</Markdown>
          </div>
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
          <MessageTrace key={message.traceId} traceId={message.traceId} steps={message.steps} />
        )}
      </MessageContent>
    </Message>
  );
}

export default function ChatPage() {
  const { sessionId } = useParams();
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
  const [releasingMessageId, setReleasingMessageId] = useState<string | null>(null);
  const [statusAnnouncement, setStatusAnnouncement] = useState("");
  const sessionRef = useRef("");
  const localSessionRef = useRef("");
  const activeRunRef = useRef<RunContext | null>(null);
  const stopButtonRef = useRef<HTMLButtonElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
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

  const cancelActiveRun = useCallback(() => {
    const run = activeRunRef.current;
    if (!run) return;
    activeRunRef.current = null;
    run.pendingDone = null;
    run.typewriter.clear();
    run.controller.abort();
  }, []);

  const leaveMissingSession = useCallback(() => {
    usageSeqRef.current += 1;
    cancelActiveRun();
    sessionRef.current = "";
    localSessionRef.current = "";
    setMessages([]);
    setSessionUsage(null);
    setBusy(false);
    setReleasingMessageId(null);
    setStatusAnnouncement("");
    setHistoryState("idle");
    notifyError("会话不存在或已删除。");
    navigate("/chat");
  }, [cancelActiveRun, navigate]);

  useLayoutEffect(() => {
    if (sessionId && sessionId === localSessionRef.current) {
      sessionRef.current = sessionId;
      return;
    }
    usageSeqRef.current += 1;
    cancelActiveRun();
    sessionRef.current = sessionId ?? "";
    localSessionRef.current = "";
    setBusy(false);
    setReleasingMessageId(null);
    setStatusAnnouncement("");
    setMessages([]);
    setSessionUsage(null);
    setHistoryState(sessionId ? "loading" : "idle");
    if (!sessionId) return;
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

    void loadHistory(0);
    return () => {
      window.clearTimeout(timerId);
      controller.abort();
    };
  }, [sessionId, historyReloadSeq, cancelActiveRun, leaveMissingSession, refreshUsage]);

  useLayoutEffect(() => () => {
    cancelActiveRun();
    usageSeqRef.current += 1;
  }, [cancelActiveRun]);

  const patchMessage = (messageId: string, patch: (m: ChatMessage) => Partial<ChatMessage>) => {
    setMessages((prev) =>
      prev.map((m) => m.id === messageId ? { ...m, ...patch(m) } : m),
    );
  };

  const finishRun = (announcement: string) => {
    if (document.activeElement === stopButtonRef.current) inputRef.current?.focus();
    setReleasingMessageId(null);
    setBusy(false);
    setStatusAnnouncement(announcement);
    refreshSessions();
    if (sessionRef.current) refreshUsage(sessionRef.current);
  };

  const append = (run: RunContext, text: string) => {
    if (!text) return;
    if (!run.hasContent) {
      run.hasContent = true;
      setStatusAnnouncement("正在显示回答。");
    }
    patchMessage(run.messageId, (m) => ({ content: m.content + text }));
  };

  const finalizeDone = (run: RunContext, done: PendingDone) => {
    activeRunRef.current = null;
    run.pendingDone = null;
    patchMessage(run.messageId, () => ({
      status: "done",
      content: done.response.answer,
      citations: done.response.citations,
      traceId: done.trace_id,
      response: done.response,
      latencyMs: done.latency_ms,
    }));
    finishRun("回答已完成。");
  };

  const finalizeError = (run: RunContext, error: string) => {
    cancelActiveRun();
    patchMessage(run.messageId, () => ({ status: "error", error }));
    finishRun(error);
  };

  const finalizeStop = (run: RunContext, visibleContent?: string) => {
    cancelActiveRun();
    patchMessage(run.messageId, (m) => ({
      status: "done",
      content: (visibleContent ?? m.content) || "（已停止生成）",
    }));
    finishRun("已停止生成。");
  };

  const send = async (preset?: string) => {
    const question = (preset ?? input).trim();
    if (!question || busy || activeRunRef.current || waitingForHistory) return;
    const run: RunContext = {
      messageId: newId(),
      controller: new AbortController(),
      pendingDone: null,
      hasContent: false,
      typewriter: createTypewriterController({
        onEmit: (chunk) => {
          if (activeRunRef.current === run) append(run, chunk);
        },
        onDrain: () => {
          if (activeRunRef.current !== run) return;
          if (run.pendingDone) finalizeDone(run, run.pendingDone);
          else setReleasingMessageId(null);
        },
      }),
    };
    activeRunRef.current = run;
    setInput("");
    setBusy(true);
    setReleasingMessageId(null);
    setStatusAnnouncement("思考中。");
    const { messageId } = run;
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
        id: messageId,
        role: "assistant",
        content: "",
        status: "streaming",
        citations: [],
        steps: [],
        traceId: "",
      },
    ]);

    const handleEvent = (ev: ChatEvent) => {
      if (activeRunRef.current !== run) return;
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
          if (run.typewriter.push(ev.data.text) === "queued") {
            setReleasingMessageId(run.messageId);
          } else {
            append(run, ev.data.text);
          }
          break;
        case "reset":
          run.typewriter.clear();
          run.pendingDone = null;
          run.hasContent = false;
          setReleasingMessageId(null);
          setStatusAnnouncement("思考中。");
          patchMessage(run.messageId, () => ({ content: "" }));
          break;
        case "done":
          run.pendingDone = ev.data;
          if (!run.typewriter.isActive()) finalizeDone(run, ev.data);
          break;
        case "error":
          finalizeError(run, ev.data.message);
          break;
      }
    };

    try {
      await api.chatStream(
        {
          question,
          session_id: sessionRef.current || undefined,
          category: category.trim() || undefined,
        },
        handleEvent,
        run.controller.signal,
      );
      if (activeRunRef.current === run && !run.pendingDone) {
        finalizeError(run, "连接意外中断。");
      }
    } catch (e) {
      if (activeRunRef.current !== run) return;
      if (isCanceled(e)) {
        finalizeStop(run);
        return;
      }
      if (e instanceof ApiError && e.status === 404) {
        leaveMissingSession();
        return;
      }
      const message = e instanceof ApiError && e.status === 409
        ? "该会话正在生成回答，请稍后再试。"
        : errorText(e);
      notifyError(message);
      finalizeError(run, message);
    }
  };

  const stop = () => {
    const run = activeRunRef.current;
    if (!run) return;
    const content = messages.find((m) => m.id === run.messageId)?.content ?? "";
    finalizeStop(run, content);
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
          ref={inputRef}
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
              ref={stopButtonRef}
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

  const announcement = <div className="sr-only" role="status" aria-live="polite">{statusAnnouncement}</div>;

  if (messages.length === 0 && historyState === "idle") {
    return (
      <div className="flex h-full flex-col items-center justify-center px-4">
        {announcement}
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
      {announcement}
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
                        isReleasing={m.id === releasingMessageId}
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
