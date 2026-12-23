import { Check, Copy, X } from "lucide-react";
import { useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader } from "@/components/ui/card";
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetFooter,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet";

import MetadataChips from "../components/MetadataChips";
import { api, type ChunkItem, type DocumentItem } from "../lib/api";
import { useLoader } from "../lib/usePolling";

// 非 https / 非 localhost 访问时没有 navigator.clipboard，退回 execCommand
async function copyText(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    const area = document.createElement("textarea");
    area.value = text;
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    try {
      return document.execCommand("copy");
    } finally {
      area.remove();
    }
  }
}

function CopyButton({ text }: { text: string }) {
  const [state, setState] = useState<"idle" | "ok" | "fail">("idle");
  const onClick = async () => {
    setState((await copyText(text)) ? "ok" : "fail");
    setTimeout(() => setState("idle"), 1500);
  };
  const label = state === "ok" ? "已复制" : state === "fail" ? "复制失败" : "复制";
  return (
    <Button
      variant="ghost"
      size="icon-sm"
      aria-label={label}
      title={label}
      className="absolute top-1 right-1"
      onClick={() => void onClick()}
    >
      {state === "ok" ? (
        <Check className="text-success" />
      ) : state === "fail" ? (
        <X className="text-destructive" />
      ) : (
        <Copy />
      )}
    </Button>
  );
}

function ChunkCard({ chunk }: { chunk: ChunkItem }) {
  const { article_no, page, chapter } = chunk.metadata;
  return (
    <Card size="sm" className="shrink-0">
      <CardHeader>
        <div className="flex flex-wrap items-center gap-1.5 text-xs">
          <Badge variant="secondary">#{chunk.chunk_index}</Badge>
          {article_no ? <Badge>{String(article_no)}</Badge> : null}
          {page != null ? (
            <Badge variant="secondary">第 {String(page)} 页</Badge>
          ) : null}
          {chapter ? (
            <span className="text-muted-foreground">{String(chapter)}</span>
          ) : null}
          <span className="ml-auto text-muted-foreground">
            {chunk.text.length} 字
          </span>
        </div>
      </CardHeader>
      <CardContent>
        <div className="relative rounded-md bg-muted">
          <p className="p-2.5 pr-11 text-xs leading-relaxed whitespace-pre-wrap">
            {chunk.text}
          </p>
          <CopyButton text={chunk.text} />
        </div>
        <MetadataChips metadata={chunk.metadata} />
      </CardContent>
    </Card>
  );
}

// 块预览：右侧抽屉，分页浏览某份文档切出的块。isOpen 由父组件控制，关闭时保留退出动画。
export default function ChunksDrawer({
  doc,
  isOpen,
  onClose,
}: {
  doc: DocumentItem;
  isOpen: boolean;
  onClose: () => void;
}) {
  const [page, setPage] = useState(1);
  const { data, error } = useLoader(
    () => api.chunks(doc.doc_id, page),
    [doc.doc_id, page],
    null,
  );
  const pages = data ? Math.max(1, Math.ceil(data.total / data.page_size)) : 1;

  return (
    <Sheet
      open={isOpen}
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
    >
      <SheetContent
        side="right"
        className="data-[side=right]:w-[min(56rem,92vw)] data-[side=right]:sm:max-w-none"
      >
        <SheetHeader>
          <SheetTitle>块预览：{doc.title}</SheetTitle>
          <SheetDescription>
            共 {data?.total ?? "-"} 块{doc.category ? ` · ${doc.category}` : ""}
          </SheetDescription>
        </SheetHeader>
        <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto px-4">
          {error && <p className="text-sm text-destructive">{error}</p>}
          {!data && !error && (
            <p className="text-sm text-muted-foreground">加载中…</p>
          )}
          {data?.items.map((chunk) => (
            <ChunkCard key={chunk.chunk_id} chunk={chunk} />
          ))}
          {data && data.total === 0 && (
            <p className="text-sm text-muted-foreground">
              该文档还没有块（尚未处理成功）。
            </p>
          )}
        </div>
        <SheetFooter className="flex-row items-center justify-between gap-2">
          <Button
            size="sm"
            variant="secondary"
            disabled={page <= 1}
            onClick={() => setPage(page - 1)}
          >
            上一页
          </Button>
          <span className="text-sm">
            {page} / {pages}
          </span>
          <Button
            size="sm"
            variant="secondary"
            disabled={page >= pages}
            onClick={() => setPage(page + 1)}
          >
            下一页
          </Button>
        </SheetFooter>
      </SheetContent>
    </Sheet>
  );
}
