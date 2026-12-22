import { Button, Card, Chip, Input, ListBox, Select } from "@heroui/react";
import { useRef, useState } from "react";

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
const STATUS_COLOR: Record<
  DocStatus,
  "default" | "accent" | "success" | "warning" | "danger"
> = {
  pending: "default",
  queued: "warning",
  processing: "accent",
  ok: "success",
  failed: "danger",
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
    if (!window.confirm(`确定删除「${doc.title}」？文档、块和文件都会被删除。`))
      return;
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
        <Card.Header>
          <Card.Title>文档管理</Card.Title>
          <Card.Description>
            上传 PDF，选中后点「处理选中」：后台只会启动一个 worker
            逐份解析、切分、向量化；已有任务在执行时不能再次触发。
          </Card.Description>
        </Card.Header>
        <Card.Content className="flex flex-col gap-3">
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
              isDisabled={uploading}
              onPress={() => fileInput.current?.click()}
            >
              {uploading ? "上传中…" : "上传 PDF"}
            </Button>
            <span className="mx-2 h-6 w-px bg-black/15 dark:bg-white/20" />
            <Button
              variant="secondary"
              isDisabled={busy || selected.size === 0}
              onPress={() => void processIds([...selected])}
            >
              处理选中（{selected.size}）
            </Button>
            <Button
              variant="secondary"
              isDisabled={busy}
              onPress={() => void processAllPending()}
            >
              处理全部待处理
            </Button>
            {(busy || remaining > 0) && (
              <Chip color="warning" variant="soft">
                有任务在执行
                {batchTotal >= remaining &&
                  remaining > 0 &&
                  `：${batchTotal - remaining} / ${batchTotal}`}
              </Chip>
            )}
          </div>
          <div className="flex items-center gap-2 text-sm">
            <span className="opacity-60">状态筛选</span>
            <Select
              aria-label="状态筛选"
              className="w-40"
              value={status || "all"}
              onChange={(key) => {
                const k = String(key);
                setStatus(k === "all" ? "" : k);
                setPage(1);
              }}
            >
              <Select.Trigger>
                <Select.Value />
                <Select.Indicator />
              </Select.Trigger>
              <Select.Popover>
                <ListBox>
                  <ListBox.Item id="all" textValue="全部">
                    全部
                    <ListBox.ItemIndicator />
                  </ListBox.Item>
                  {(Object.keys(STATUS_LABEL) as DocStatus[]).map((s) => {
                    const label = `${STATUS_LABEL[s]}${data ? `（${data.status_counts[s] ?? 0}）` : ""}`;
                    return (
                      <ListBox.Item key={s} id={s} textValue={label}>
                        {label}
                        <ListBox.ItemIndicator />
                      </ListBox.Item>
                    );
                  })}
                </ListBox>
              </Select.Popover>
            </Select>
          </div>
          {notice && (
            <p
              className={`text-sm ${notice.kind === "error" ? "text-red-600" : "text-green-700"}`}
            >
              {notice.text}
            </p>
          )}
          {error && <p className="text-sm text-red-600">{error}</p>}
        </Card.Content>
      </Card>

      <Card className="min-h-0 flex-1">
        <Card.Content className="min-h-0 flex-1 overflow-auto">
          <table className="w-full min-w-[760px] text-left text-sm">
            <thead className="sticky top-0 z-10 bg-surface shadow-[0_1px_0_0_rgba(0,0,0,0.1)] dark:shadow-[0_1px_0_0_rgba(255,255,255,0.15)]">
              <tr className="border-b border-black/10 dark:border-white/15">
                <th className="w-8 py-2">
                  <input
                    type="checkbox"
                    aria-label="选择本页"
                    checked={allOnPageSelected}
                    onChange={togglePage}
                  />
                </th>
                <th className="py-2">标题</th>
                <th className="py-2">类别</th>
                <th className="py-2">状态</th>
                <th className="py-2">块数</th>
                <th className="py-2">大小</th>
                <th className="py-2">更新时间</th>
                <th className="py-2">操作</th>
              </tr>
            </thead>
            <tbody>
              {items.map((doc) => (
                <tr
                  key={doc.doc_id}
                  className="border-b border-black/5 align-top dark:border-white/10"
                >
                  <td className="py-2">
                    <input
                      type="checkbox"
                      aria-label={`选择 ${doc.title}`}
                      checked={selected.has(doc.doc_id)}
                      onChange={() => toggle(doc.doc_id)}
                    />
                  </td>
                  <td className="py-2">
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
                          <div className="mt-1 text-xs text-red-600">
                            {doc.error}
                          </div>
                        )}
                        {doc.ocr_needed && (
                          <div className="mt-1 text-xs opacity-60">
                            含需 OCR 页（已跳过）
                          </div>
                        )}
                      </>
                    )}
                  </td>
                  <td className="py-2">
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
                  </td>
                  <td className="py-2">
                    <Chip color={STATUS_COLOR[doc.status]} variant="soft">
                      {STATUS_LABEL[doc.status]}
                    </Chip>
                  </td>
                  <td className="py-2">{doc.chunk_count}</td>
                  <td className="py-2">{formatSize(doc.size)}</td>
                  <td className="py-2">{formatTime(doc.updated_at)}</td>
                  <td className="py-2">
                    <div className="flex flex-wrap gap-1">
                      {editing?.id === doc.doc_id ? (
                        <>
                          <Button size="sm" onPress={saveEdit}>
                            保存
                          </Button>
                          <Button
                            size="sm"
                            variant="ghost"
                            onPress={() => setEditing(null)}
                          >
                            取消
                          </Button>
                        </>
                      ) : (
                        <>
                          <Button
                            size="sm"
                            variant="secondary"
                            onPress={() =>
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
                            onPress={() =>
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
                            variant="danger-soft"
                            isDisabled={
                              doc.status === "queued" ||
                              doc.status === "processing"
                            }
                            onPress={() => remove(doc)}
                          >
                            删除
                          </Button>
                        </>
                      )}
                    </div>
                  </td>
                </tr>
              ))}
              {data && items.length === 0 && (
                <tr>
                  <td colSpan={8} className="py-6 text-center opacity-60">
                    暂无文档，先上传 PDF。
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </Card.Content>
        <Card.Footer className="flex shrink-0 items-center gap-2">
          <Button
            size="sm"
            variant="secondary"
            isDisabled={page <= 1}
            onPress={() => setPage(page - 1)}
          >
            上一页
          </Button>
          <span className="text-sm">
            {page} / {pages}（共 {data?.total ?? 0} 份）
          </span>
          <Button
            size="sm"
            variant="secondary"
            isDisabled={page >= pages}
            onPress={() => setPage(page + 1)}
          >
            下一页
          </Button>
        </Card.Footer>
      </Card>

      {preview && (
        <ChunksDrawer
          key={preview.seq}
          doc={preview.doc}
          isOpen={preview.open}
          onClose={() => setPreview((p) => (p ? { ...p, open: false } : p))}
        />
      )}
    </div>
  );
}
