import { useRef, useState } from "react";

import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Badge, type badgeVariants } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardFooter,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Separator } from "@/components/ui/separator";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import type { VariantProps } from "class-variance-authority";

import {
  api,
  formatSize,
  formatTime,
  STATUS_LABEL,
  type DocStatus,
  type DocumentItem,
} from "../lib/api";
import { useLoader } from "../lib/usePolling";
import ChunksDrawer from "./ChunksDrawer";

const PAGE_SIZE = 20;
const STATUS_VARIANT: Record<
  DocStatus,
  NonNullable<VariantProps<typeof badgeVariants>["variant"]>
> = {
  pending: "secondary",
  queued: "warning",
  processing: "default",
  ok: "success",
  failed: "destructive",
};

type Notice = { kind: "ok" | "error"; text: string } | null;

const errText = (e: unknown) => (e instanceof Error ? e.message : String(e));

export default function DocumentsPage() {
  const [page, setPage] = useState(1);
  const [status, setStatus] = useState("");
  const [category, setCategory] = useState("");
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [notice, setNotice] = useState<Notice>(null);
  const [uploading, setUploading] = useState(false);
  const [editing, setEditing] = useState<{
    id: string;
    title: string;
    category: string;
  } | null>(null);
  const [preview, setPreview] = useState<{
    doc: DocumentItem;
    seq: number;
    open: boolean;
  } | null>(null);
  const [pendingDelete, setPendingDelete] = useState<DocumentItem | null>(null);
  const [batchTotal, setBatchTotal] = useState(0);
  const fileInput = useRef<HTMLInputElement>(null);

  const { data, error, refresh } = useLoader(
    () =>
      api.documents({ status: status || undefined, page, pageSize: PAGE_SIZE }),
    [page, status],
    3000,
  );
  const items = data?.items ?? [];
  const pages = data ? Math.max(1, Math.ceil(data.total / data.page_size)) : 1;
  const busy = data?.busy ?? false;
  const remaining =
    (data?.status_counts.queued ?? 0) + (data?.status_counts.processing ?? 0);
  const allOnPageSelected =
    items.length > 0 && items.every((d) => selected.has(d.doc_id));

  const toggle = (id: string) =>
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  const togglePage = () =>
    setSelected((prev) => {
      const next = new Set(prev);
      for (const d of items) {
        if (allOnPageSelected) next.delete(d.doc_id);
        else next.add(d.doc_id);
      }
      return next;
    });

  const run = async (action: () => Promise<string>) => {
    try {
      setNotice({ kind: "ok", text: await action() });
    } catch (e) {
      setNotice({ kind: "error", text: errText(e) });
    }
    refresh();
  };

  const upload = async (files: FileList | null) => {
    if (!files?.length) return;
    setUploading(true);
    let ok = 0;
    const failures: string[] = [];
    for (const file of Array.from(files)) {
      try {
        await api.upload(file, category.trim());
        ok += 1;
      } catch (e) {
        failures.push(`${file.name}：${errText(e)}`);
      }
    }
    setUploading(false);
    if (fileInput.current) fileInput.current.value = "";
    setNotice({
      kind: failures.length ? "error" : "ok",
      text: `上传成功 ${ok} 份${failures.length ? `，失败 ${failures.length} 份：${failures.join("；")}` : "。"}`,
    });
    refresh();
  };

  const processIds = (ids: string[]) =>
    run(async () => {
      const res = await api.process(ids);
      setSelected(new Set());
      setBatchTotal(res.queued);
      return `已提交 ${res.queued} 份，worker 开始处理。`;
    });

  const processAllPending = () =>
    run(async () => {
      const ids: string[] = [];
      for (let p = 1; ; p += 1) {
        const res = await api.documents({
          status: "pending",
          page: p,
          pageSize: 200,
        });
        ids.push(...res.items.map((d) => d.doc_id));
        if (ids.length >= res.total || res.items.length === 0) break;
      }
      if (!ids.length) return "没有待处理的文档。";
      const res = await api.process(ids);
      setSelected(new Set());
      setBatchTotal(res.queued);
      return `已提交 ${res.queued} 份待处理文档，worker 开始处理。`;
    });

  const remove = (doc: DocumentItem) => {
    void run(async () => {
      await api.remove(doc.doc_id);
      setSelected((prev) => {
        const next = new Set(prev);
        next.delete(doc.doc_id);
        return next;
      });
      if (preview?.doc.doc_id === doc.doc_id) setPreview(null);
      return `已删除「${doc.title}」。`;
    });
  };

  const saveEdit = () => {
    if (!editing) return;
    void run(async () => {
      await api.patch(editing.id, {
        title: editing.title,
        category: editing.category,
      });
      setEditing(null);
      return "已保存。";
    });
  };

  return (
    <div className="flex h-full min-h-0 flex-col gap-4">
      <Card className="shrink-0">
        <CardHeader>
          <CardTitle>文档管理</CardTitle>
          <CardDescription>
            上传 PDF，选中后点「处理选中」：后台只会启动一个 worker
            逐份解析、切分、向量化；已有任务在执行时不能再次触发。
          </CardDescription>
        </CardHeader>
        <CardContent className="flex flex-col gap-3">
          <div className="flex flex-wrap items-center gap-2">
            <Input
              className="w-48"
              aria-label="类别"
              placeholder="类别（可选，如 现行制度）"
              value={category}
              onChange={(e) => setCategory(e.target.value)}
            />
            <input
              ref={fileInput}
              type="file"
              accept="application/pdf,.pdf"
              multiple
              hidden
              onChange={(e) => void upload(e.target.files)}
            />
            <Button
              disabled={uploading}
              onClick={() => fileInput.current?.click()}
            >
              {uploading ? "上传中…" : "上传 PDF"}
            </Button>
            <Separator orientation="vertical" className="mx-2 h-6" />
            <Button
              variant="secondary"
              disabled={busy || selected.size === 0}
              onClick={() => void processIds([...selected])}
            >
              处理选中（{selected.size}）
            </Button>
            <Button
              variant="secondary"
              disabled={busy}
              onClick={() => void processAllPending()}
            >
              处理全部待处理
            </Button>
            {(busy || remaining > 0) && (
              <Badge variant="warning">
                有任务在执行
                {batchTotal >= remaining &&
                  remaining > 0 &&
                  `：${batchTotal - remaining} / ${batchTotal}`}
              </Badge>
            )}
          </div>
          <div className="flex items-center gap-2 text-sm">
            <span className="text-muted-foreground">状态筛选</span>
            <Select
              value={status || "all"}
              onValueChange={(k) => {
                setStatus(k === "all" ? "" : k);
                setPage(1);
              }}
            >
              <SelectTrigger aria-label="状态筛选" className="w-40">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectGroup>
                  <SelectItem value="all">全部</SelectItem>
                  {(Object.keys(STATUS_LABEL) as DocStatus[]).map((s) => (
                    <SelectItem key={s} value={s}>
                      {STATUS_LABEL[s]}
                      {data ? `（${data.status_counts[s] ?? 0}）` : ""}
                    </SelectItem>
                  ))}
                </SelectGroup>
              </SelectContent>
            </Select>
          </div>
          {notice && (
            <Alert variant={notice.kind === "error" ? "destructive" : "default"}>
              <AlertDescription>{notice.text}</AlertDescription>
            </Alert>
          )}
          {error && <p className="text-sm text-destructive">{error}</p>}
        </CardContent>
      </Card>

      <Card className="min-h-0 flex-1">
        {/* Table 自带的 table-container 作为滚动容器，表头才能 sticky */}
        <CardContent className="min-h-0 flex-1 overflow-hidden [&_[data-slot=table-container]]:h-full [&_[data-slot=table-container]]:overflow-auto">
          <Table className="min-w-[760px]">
            <TableHeader className="sticky top-0 z-10 bg-card shadow-[0_1px_0_0_var(--border)]">
              <TableRow>
                <TableHead className="w-8">
                  <Checkbox
                    aria-label="选择本页"
                    checked={allOnPageSelected}
                    onCheckedChange={togglePage}
                  />
                </TableHead>
                <TableHead>标题</TableHead>
                <TableHead>类别</TableHead>
                <TableHead>状态</TableHead>
                <TableHead>块数</TableHead>
                <TableHead>大小</TableHead>
                <TableHead>更新时间</TableHead>
                <TableHead>操作</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {items.map((doc) => (
                <TableRow key={doc.doc_id} className="align-top">
                  <TableCell>
                    <Checkbox
                      aria-label={`选择 ${doc.title}`}
                      checked={selected.has(doc.doc_id)}
                      onCheckedChange={() => toggle(doc.doc_id)}
                    />
                  </TableCell>
                  <TableCell className="whitespace-normal">
                    {editing?.id === doc.doc_id ? (
                      <Input
                        aria-label="标题"
                        value={editing.title}
                        onChange={(e) =>
                          setEditing({ ...editing, title: e.target.value })
                        }
                      />
                    ) : (
                      <>
                        <div>{doc.title}</div>
                        {doc.status === "failed" && doc.error && (
                          <div className="mt-1 text-xs text-destructive">
                            {doc.error}
                          </div>
                        )}
                        {doc.ocr_needed && (
                          <div className="mt-1 text-xs text-muted-foreground">
                            含需 OCR 页（已跳过）
                          </div>
                        )}
                      </>
                    )}
                  </TableCell>
                  <TableCell>
                    {editing?.id === doc.doc_id ? (
                      <Input
                        aria-label="类别"
                        value={editing.category}
                        onChange={(e) =>
                          setEditing({ ...editing, category: e.target.value })
                        }
                      />
                    ) : (
                      doc.category || "-"
                    )}
                  </TableCell>
                  <TableCell>
                    <Badge variant={STATUS_VARIANT[doc.status]}>
                      {STATUS_LABEL[doc.status]}
                    </Badge>
                  </TableCell>
                  <TableCell>{doc.chunk_count}</TableCell>
                  <TableCell>{formatSize(doc.size)}</TableCell>
                  <TableCell>{formatTime(doc.updated_at)}</TableCell>
                  <TableCell>
                    <div className="flex flex-wrap gap-1">
                      {editing?.id === doc.doc_id ? (
                        <>
                          <Button size="sm" onClick={saveEdit}>
                            保存
                          </Button>
                          <Button
                            size="sm"
                            variant="ghost"
                            onClick={() => setEditing(null)}
                          >
                            取消
                          </Button>
                        </>
                      ) : (
                        <>
                          <Button
                            size="sm"
                            variant="secondary"
                            onClick={() =>
                              setPreview((p) => ({
                                doc,
                                seq: (p?.seq ?? 0) + 1,
                                open: true,
                              }))
                            }
                          >
                            块预览
                          </Button>
                          <Button
                            size="sm"
                            variant="secondary"
                            onClick={() =>
                              setEditing({
                                id: doc.doc_id,
                                title: doc.title,
                                category: doc.category,
                              })
                            }
                          >
                            编辑
                          </Button>
                          <Button
                            size="sm"
                            variant="destructive"
                            disabled={
                              doc.status === "queued" ||
                              doc.status === "processing"
                            }
                            onClick={() => setPendingDelete(doc)}
                          >
                            删除
                          </Button>
                        </>
                      )}
                    </div>
                  </TableCell>
                </TableRow>
              ))}
              {data && items.length === 0 && (
                <TableRow>
                  <TableCell
                    colSpan={8}
                    className="py-6 text-center text-muted-foreground"
                  >
                    暂无文档，先上传 PDF。
                  </TableCell>
                </TableRow>
              )}
            </TableBody>
          </Table>
        </CardContent>
        <CardFooter className="flex shrink-0 items-center gap-2">
          <Button
            size="sm"
            variant="secondary"
            disabled={page <= 1}
            onClick={() => setPage(page - 1)}
          >
            上一页
          </Button>
          <span className="text-sm">
            {page} / {pages}（共 {data?.total ?? 0} 份）
          </span>
          <Button
            size="sm"
            variant="secondary"
            disabled={page >= pages}
            onClick={() => setPage(page + 1)}
          >
            下一页
          </Button>
        </CardFooter>
      </Card>

      {preview && (
        <ChunksDrawer
          key={preview.seq}
          doc={preview.doc}
          isOpen={preview.open}
          onClose={() => setPreview((p) => (p ? { ...p, open: false } : p))}
        />
      )}

      <AlertDialog
        open={pendingDelete !== null}
        onOpenChange={(open) => {
          if (!open) setPendingDelete(null);
        }}
      >
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>删除文档</AlertDialogTitle>
            <AlertDialogDescription>
              确定删除「{pendingDelete?.title}」？文档、块和文件都会被删除。
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>取消</AlertDialogCancel>
            <AlertDialogAction
              variant="destructive"
              onClick={() => {
                if (pendingDelete) remove(pendingDelete);
              }}
            >
              删除
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
