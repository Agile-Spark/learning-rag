import { Badge } from "@/components/ui/badge";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";

import { api, STATUS_LABEL, type DocStatus } from "../lib/api";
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

export default function DashboardPage() {
  const { data, error } = useLoader(() => api.settings(), [], 5000);

  return (
    <div className="flex max-w-3xl flex-col gap-4">
      {error && <p className="text-sm text-destructive">{error}</p>}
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
      {data && (
        <Card>
          <CardHeader>
            <CardTitle>文档状态</CardTitle>
          </CardHeader>
          <CardContent className="flex flex-wrap gap-2">
            {STATUS_ORDER.map((s) => (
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
      )}
    </div>
  );
}
