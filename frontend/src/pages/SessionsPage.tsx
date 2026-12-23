import { Link } from "react-router";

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

import { api, formatTime, formatTokens, usageText } from "../lib/api";
import { useLoader } from "../lib/usePolling";

export default function SessionsPage() {
  const { data, error } = useLoader(() => api.chatSessions(), [], 5000);
  const sessions = data?.sessions ?? [];

  return (
    <div className="flex h-full min-h-0 flex-col gap-4">
      <Card className="shrink-0">
        <CardHeader>
          <CardTitle>历史会话</CardTitle>
          <CardDescription>
            每次问答结束后写入用量。升级前的会话没有记录，合计显示为未记录。
          </CardDescription>
        </CardHeader>
      </Card>
      {error && <p className="text-sm text-destructive">{error}</p>}
      <Card className="min-h-0 flex-1">
        <CardContent className="min-h-0 flex-1 overflow-hidden [&_[data-slot=table-container]]:h-full [&_[data-slot=table-container]]:overflow-auto">
          <Table className="min-w-[880px]">
            <TableHeader className="sticky top-0 z-10 bg-card shadow-[0_1px_0_0_var(--border)]">
              <TableRow>
                <TableHead>会话</TableHead>
                <TableHead>轮次</TableHead>
                <TableHead>输入</TableHead>
                <TableHead>输出</TableHead>
                <TableHead>合计</TableHead>
                <TableHead>最近活跃</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {sessions.length === 0 && (
                <TableRow>
                  <TableCell colSpan={6} className="text-muted-foreground">
                    还没有历史会话
                  </TableCell>
                </TableRow>
              )}
              {sessions.map((s) => (
                <TableRow key={s.session_id}>
                  <TableCell className="whitespace-normal">
                    <Link
                      to={`/chat/${s.session_id}`}
                      className="font-medium hover:underline"
                    >
                      {s.title}
                    </Link>
                    <div className="mt-1 text-xs text-muted-foreground">
                      {s.session_id}
                    </div>
                  </TableCell>
                  <TableCell>{s.turns}</TableCell>
                  <TableCell>
                    {s.usage_recorded ? formatTokens(s.prompt_tokens) : "-"}
                  </TableCell>
                  <TableCell>
                    {s.usage_recorded ? formatTokens(s.completion_tokens) : "-"}
                  </TableCell>
                  <TableCell>
                    {s.usage_recorded ? (
                      <span className="inline-flex items-center gap-1.5">
                        {formatTokens(s.total_tokens)}
                        {s.estimated && <Badge variant="warning">含估算</Badge>}
                      </span>
                    ) : (
                      <span className="text-muted-foreground">未记录</span>
                    )}
                  </TableCell>
                  <TableCell>{formatTime(s.updated_at)}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </CardContent>
      </Card>
      {sessions.length > 0 && (
        <p className="text-xs text-muted-foreground">
          当前列表合计：
          {usageText({
            prompt_tokens: sessions.reduce((n, s) => n + s.prompt_tokens, 0),
            completion_tokens: sessions.reduce(
              (n, s) => n + s.completion_tokens,
              0,
            ),
            total_tokens: sessions.reduce((n, s) => n + s.total_tokens, 0),
            usage_recorded: sessions.some((s) => s.usage_recorded),
            estimated: sessions.some((s) => s.estimated),
          })}
        </p>
      )}
    </div>
  );
}
