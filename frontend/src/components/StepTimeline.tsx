import { Badge } from "@/components/ui/badge";

import { NODE_LABEL } from "../lib/nodes";
import { formatTokens, type TraceStep } from "../lib/api";

// 耗时分档：<1000ms 绿色，1000~3000ms 灰色，>3000ms 红色
function durationVariant(ms: number): "success" | "secondary" | "destructive" {
  if (ms < 1000) return "success";
  if (ms <= 3000) return "secondary";
  return "destructive";
}

// 节点输入 / 输出里各字段的中文名；没有登记的字段按原名显示
const FIELD_LABEL: Record<string, string> = {
  question: "问题",
  category: "类别",
  history_messages: "历史消息数",
  rewritten_query: "改写后的问题",
  query: "查询",
  retry: "重试次数",
  retry_count: "重试次数",
  candidate_k: "候选数（每路）",
  filtered: "按类别过滤",
  vector_hits: "向量命中数",
  keyword_hits: "关键词命中数",
  fusion_k: "融合保留数",
  candidates: "候选块数",
  top_k: "取前 K 块",
  rerank: "启用重排",
  hits: "命中块数",
  top_score: "最高分",
  fused: "融合块数",
  results: "结果块数",
  reranked: "已重排",
  threshold: "证据阈值",
  evidence_score: "证据分",
  evidence_sufficient: "证据充足",
  need_retrieval: "需要检索",
  intent: "意图",
  needs_plan: "需要规划",
  mode: "模式",
  task: "任务",
  citations: "引用数",
  context_chars: "上下文字数",
  answer_chars: "答案字数",
  passed: "校验通过",
  issues: "问题",
  warnings: "警告",
  cited: "被引用编号",
  next_action: "下一步",
  steps: "步骤数",
  request_id: "请求 ID",
  session_id: "会话 ID",
  trace_id: "轨迹 ID",
};

const formatValue = (value: unknown): string => {
  if (value === null || value === undefined || value === "") return "-";
  if (typeof value === "boolean") return value ? "是" : "否";
  if (Array.isArray(value))
    return value.length ? value.map((v) => formatValue(v)).join("、") : "-";
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
};

function Fields({
  title,
  data,
}: {
  title: string;
  data?: Record<string, unknown>;
}) {
  const entries = Object.entries(data ?? {});
  return (
    <div className="min-w-0 rounded-md bg-muted p-2">
      <div className="mb-1 font-medium text-muted-foreground">{title}</div>
      {entries.length === 0 ? (
        <div className="text-muted-foreground">-</div>
      ) : (
        <dl className="flex flex-col gap-0.5">
          {entries.map(([key, value]) => (
            <div key={key} className="flex gap-2">
              <dt className="shrink-0 text-muted-foreground">
                {FIELD_LABEL[key] ?? key}
              </dt>
              <dd className="min-w-0 break-words whitespace-pre-wrap">
                {formatValue(value)}
              </dd>
            </div>
          ))}
        </dl>
      )}
    </div>
  );
}

// 执行过程时间轴：每一步显示节点名、耗时、输入与输出
export default function StepTimeline({ steps }: { steps: TraceStep[] }) {
  return (
    <ol className="flex flex-col text-xs">
      {steps.map((step, i) => {
        const degraded = step.status === "degraded";
        const last = i === steps.length - 1;
        return (
          <li key={`${step.node}-${i}`} className="relative flex gap-3">
            <div className="flex flex-col items-center">
              <span
                className={`mt-1.5 size-2.5 shrink-0 rounded-full ${
                  degraded ? "bg-warning" : "bg-primary"
                }`}
              />
              {!last && <span className="w-px flex-1 bg-border" />}
            </div>
            <div className="min-w-0 flex-1 pb-4">
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-sm font-medium text-foreground">
                  {NODE_LABEL[step.node] ?? step.node}
                </span>
                <Badge variant={durationVariant(step.duration_ms)}>
                  {step.duration_ms}ms
                </Badge>
                {degraded && <Badge variant="warning">降级</Badge>}
                {step.usage && (
                  <Badge variant="outline">
                    {formatTokens(step.usage.total_tokens)} tokens
                    {step.usage.estimated ? " · 估算" : ""}
                  </Badge>
                )}
              </div>
              {step.usage && (
                <p className="mt-1 text-muted-foreground">
                  {step.usage.model} · 输入 {formatTokens(step.usage.prompt_tokens)} ·
                  输出 {formatTokens(step.usage.completion_tokens)}
                </p>
              )}
              {step.reason && (
                <p className="mt-1 break-words text-warning">{step.reason}</p>
              )}
              <div className="mt-2 flex flex-col gap-2">
                <Fields title="输入" data={step.input} />
                <Fields title="输出" data={step.summary} />
              </div>
            </div>
          </li>
        );
      })}
    </ol>
  );
}
