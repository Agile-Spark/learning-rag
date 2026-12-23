import { Badge } from "@/components/ui/badge";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";

import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";

import {
  api,
  formatTokens,
  STATUS_LABEL,
  usageText,
  type DocStatus,
} from "../lib/api";
import { useLoader } from "../lib/usePolling";

const STATUS_ORDER: DocStatus[] = [
  "pending",
  "queued",
  "processing",
  "ok",
  "failed",
];

function Row({ label, value }: { label: string; value: string | number }) {
  return (
    <div className="flex justify-between gap-6 border-b py-2 text-sm last:border-0">
      <span className="text-muted-foreground">{label}</span>
      <span className="text-right">{value}</span>
    </div>
  );
}

function Stat({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-lg border p-3">
      <div className="text-xs text-muted-foreground">{label}</div>
      <div className="mt-1 text-lg font-semibold">{value}</div>
    </div>
  );
}

export default function DashboardPage() {
  const { data, error } = useLoader(() => api.settings(), [], 5000);
  const usage = useLoader(() => api.usageStats(14), [], 5000);

  return (
    <div className="flex w-full flex-col gap-4">
      {error && <p className="text-sm text-destructive">{error}</p>}
      {usage.error && (
        <p className="text-sm text-destructive">{usage.error}</p>
      )}
      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle>{data?.name ?? "知识库"}</CardTitle>
            <CardDescription>
              {data?.description || "知识库设置只读，由后端环境变量决定。"}
            </CardDescription>
          </CardHeader>
          <CardContent>
            {data && (
              <>
                <Row
                  label="嵌入模型"
                  value={`${data.embedding_model}（${data.embedding_dim} 维）`}
                />
                <Row label="切分策略" value={data.splitter_profile} />
                <Row label="企业标识" value={data.company_id || "-"} />
                <Row label="单文件上限" value={`${data.max_upload_mb} MB`} />
                <Row
                  label="文档数 / 块数"
                  value={`${data.documents} / ${data.chunks}`}
                />
                <Row
                  label="后台任务"
                  value={data.busy ? "有任务在执行" : "空闲"}
                />
              </>
            )}
          </CardContent>
        </Card>
        <Card>
          <CardHeader>
            <CardTitle>文档状态</CardTitle>
          </CardHeader>
          <CardContent className="flex flex-wrap gap-2">
            {data &&
              STATUS_ORDER.map((s) => (
                <Badge
                  key={s}
                  variant={
                    s === "failed"
                      ? "destructive"
                      : s === "ok"
                        ? "success"
                        : "secondary"
                  }
                >
                  {STATUS_LABEL[s]} {data.status_counts[s] ?? 0}
                </Badge>
              ))}
          </CardContent>
        </Card>
      </div>
      <Card>
        <CardHeader>
          <CardTitle>用量统计</CardTitle>
          <CardDescription>
            统计已落库的聊天模型 Token。升级前的会话不计入；本地估算会单独标出。
          </CardDescription>
        </CardHeader>
        <CardContent className="flex flex-col gap-4">
          {usage.data && (
            <>
              <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
                <Stat
                  label="累计 Token"
                  value={formatTokens(usage.data.total_tokens)}
                />
                <Stat
                  label="今日 Token"
                  value={formatTokens(usage.data.today.total_tokens)}
                />
                <Stat
                  label="近 7 天 Token"
                  value={formatTokens(usage.data.last_7_days.total_tokens)}
                />
                <Stat
                  label="会话 / 轮次"
                  value={`${usage.data.sessions} / ${usage.data.turns}`}
                />
              </div>
              <p className="text-sm text-muted-foreground">
                {usageText(usage.data)}
              </p>
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>日期</TableHead>
                    <TableHead>轮次</TableHead>
                    <TableHead>输入</TableHead>
                    <TableHead>输出</TableHead>
                    <TableHead>合计</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {[...usage.data.daily].reverse().map((day) => (
                    <TableRow key={day.date}>
                      <TableCell>{day.date}</TableCell>
                      <TableCell>{day.turns}</TableCell>
                      <TableCell>{formatTokens(day.prompt_tokens)}</TableCell>
                      <TableCell>
                        {formatTokens(day.completion_tokens)}
                      </TableCell>
                      <TableCell>{formatTokens(day.total_tokens)}</TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
