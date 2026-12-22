import { Check, Copy, Xmark } from "@gravity-ui/icons";
import { Button, Chip, Drawer } from "@heroui/react";
import { useState } from "react";

import { api, type ChunkItem, type DocumentItem } from "../lib/api";
import { useLoader } from "../lib/usePolling";
import MetadataChips from "../components/MetadataChips";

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
  const onPress = async () => {
    setState((await copyText(text)) ? "ok" : "fail");
    setTimeout(() => setState("idle"), 1500);
  };
  const label = state === "ok" ? "已复制" : state === "fail" ? "复制失败" : "复制";
  return (
    <Button
      isIconOnly
      size="sm"
      variant="ghost"
      aria-label={label}
      className="absolute top-1 right-1 size-7 min-w-0"
      onPress={() => void onPress()}
    >
      {state === "ok" ? (
        <Check width={14} height={14} className="text-green-600" />
      ) : state === "fail" ? (
        <Xmark width={14} height={14} className="text-red-600" />
      ) : (
        <Copy width={14} height={14} />
      )}
    </Button>
  );
}

function ChunkCard({ chunk }: { chunk: ChunkItem }) {
  const { article_no, page, chapter } = chunk.metadata;
  return (
    <div className="rounded-lg border border-black/10 p-3 dark:border-white/15">
      <div className="mb-2 flex flex-wrap items-center gap-1.5 text-xs">
        <Chip size="sm" variant="soft">
          #{chunk.chunk_index}
        </Chip>
        {article_no ? (
          <Chip size="sm" variant="soft" color="accent">
            {String(article_no)}
          </Chip>
        ) : null}
        {page != null ? (
          <Chip size="sm" variant="soft">
            第 {String(page)} 页
          </Chip>
        ) : null}
        {chapter ? <span className="opacity-60">{String(chapter)}</span> : null}
        <span className="ml-auto opacity-50">{chunk.text.length} 字</span>
      </div>
      <div className="relative rounded-md bg-black/5 dark:bg-white/10">
        <p className="p-2.5 pr-9 text-xs leading-relaxed whitespace-pre-wrap">
          {chunk.text}
        </p>
        <CopyButton text={chunk.text} />
      </div>
      <MetadataChips metadata={chunk.metadata} />
    </div>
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
    <Drawer.Backdrop
      isOpen={isOpen}
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
    >
      <Drawer.Content placement="right">
        {/* 内联样式：HeroUI 默认带 sm:w-96，用 class 覆盖不可靠 */}
        <Drawer.Dialog style={{ width: "min(56rem, 92vw)", maxWidth: "none" }}>
          <Drawer.CloseTrigger />
          <Drawer.Header>
            <Drawer.Heading>块预览：{doc.title}</Drawer.Heading>
            <p className="text-sm opacity-60">
              共 {data?.total ?? "-"} 块
              {doc.category ? ` · ${doc.category}` : ""}
            </p>
          </Drawer.Header>
          <Drawer.Body className="flex flex-col gap-3">
            {error && <p className="text-sm text-red-600">{error}</p>}
            {!data && !error && <p className="text-sm opacity-60">加载中…</p>}
            {data?.items.map((chunk) => (
              <ChunkCard key={chunk.chunk_id} chunk={chunk} />
            ))}
            {data && data.total === 0 && (
              <p className="text-sm opacity-70">
                该文档还没有块（尚未处理成功）。
              </p>
            )}
          </Drawer.Body>
          <Drawer.Footer className="flex items-center justify-between gap-2">
            <Button
              size="sm"
              variant="secondary"
              isDisabled={page <= 1}
              onPress={() => setPage(page - 1)}
            >
              上一页
            </Button>
            <span className="text-sm">
              {page} / {pages}
            </span>
            <Button
              size="sm"
              variant="secondary"
              isDisabled={page >= pages}
              onPress={() => setPage(page + 1)}
            >
              下一页
            </Button>
          </Drawer.Footer>
        </Drawer.Dialog>
      </Drawer.Content>
    </Drawer.Backdrop>
  );
}
