import { Badge } from "@/components/ui/badge";
import { Separator } from "@/components/ui/separator";

// 已知字段给中文名并固定顺序，其余字段（后端新增的）按原名追加在后面
const META_LABELS: Record<string, string> = {
  title: "标题",
  category: "类别",
  chapter: "章节",
  article_no: "条号",
  page: "页码",
  chunk_index: "块序号",
  ocr_needed: "需 OCR",
  company_id: "公司标识",
  source: "来源",
  doc_id: "文档 ID",
  content_sha256: "内容哈希",
};

const formatMeta = (value: unknown): string => {
  if (value === null || value === undefined || value === "") return "-";
  if (typeof value === "boolean") return value ? "是" : "否";
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
};

export default function MetadataChips({
  metadata,
}: {
  metadata?: Record<string, unknown> | null;
}) {
  // 旧版后端的接口没有返回 metadata，缺失时不渲染
  if (!metadata) return null;
  const known = Object.keys(META_LABELS).filter((k) => k in metadata);
  const extra = Object.keys(metadata).filter((k) => !(k in META_LABELS));
  return (
    <div className="mt-3 flex flex-col gap-2">
      <Separator />
      <div className="text-xs font-medium text-muted-foreground">元数据</div>
      <div className="flex flex-wrap gap-1.5">
        {[...known, ...extra].map((key) => (
          <Badge
            key={key}
            variant="secondary"
            className="h-auto max-w-full py-0.5 break-all whitespace-normal"
          >
            <span className="text-muted-foreground">
              {META_LABELS[key] ?? key}：
            </span>
            {formatMeta(metadata[key])}
          </Badge>
        ))}
      </div>
    </div>
  );
}
