import { SearchX, Search as SearchIcon } from "lucide-react";
import { useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardFooter,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import {
  Empty,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
} from "@/components/ui/empty";
import { Field, FieldGroup, FieldLabel } from "@/components/ui/field";
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Spinner } from "@/components/ui/spinner";
import { Textarea } from "@/components/ui/textarea";

import MetadataChips from "../components/MetadataChips";
import {
  api,
  SCORE_LABEL,
  SEARCH_MODE_LABEL,
  type SearchHit,
  type SearchMode,
} from "../lib/api";

const TOP_K_OPTIONS = [3, 5, 10, 20];
const MODES = Object.keys(SEARCH_MODE_LABEL) as SearchMode[];

function HitCard({ hit, mode }: { hit: SearchHit; mode: SearchMode }) {
  return (
    <Card size="sm" className="shrink-0">
      <CardHeader>
        <div className="flex flex-wrap items-center gap-1.5">
          <Badge variant="secondary">#{hit.rank}</Badge>
          <Badge variant="success">
            {SCORE_LABEL[mode]} {hit.score.toFixed(mode === "bm25" ? 3 : 4)}
          </Badge>
          {mode === "hybrid" && (
            <>
              <Badge variant={hit.vector_rank ? "default" : "secondary"}>
                向量 {hit.vector_rank ? `第 ${hit.vector_rank} 名` : "未命中"}
              </Badge>
              <Badge variant={hit.bm25_rank ? "default" : "secondary"}>
                BM25 {hit.bm25_rank ? `第 ${hit.bm25_rank} 名` : "未命中"}
              </Badge>
            </>
          )}
          {hit.article_no && <Badge>{hit.article_no}</Badge>}
          {hit.page != null && (
            <Badge variant="secondary">第 {hit.page} 页</Badge>
          )}
          {hit.category && <Badge variant="secondary">{hit.category}</Badge>}
        </div>
        <CardTitle>{hit.title}</CardTitle>
      </CardHeader>
      <CardContent>
        <p className="rounded-md bg-muted p-2.5 text-xs leading-relaxed whitespace-pre-wrap">
          {hit.text}
        </p>
        <MetadataChips metadata={hit.metadata} />
      </CardContent>
    </Card>
  );
}

export default function SearchPage() {
  const [query, setQuery] = useState("员工迟到怎么处理？");
  const [topK, setTopK] = useState(5);
  const [mode, setMode] = useState<SearchMode>("hybrid");
  const [resultMode, setResultMode] = useState<SearchMode>("hybrid");
  const [hits, setHits] = useState<SearchHit[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  const run = async () => {
    const text = query.trim();
    if (!text || loading) return;
    setLoading(true);
    setError(null);
    try {
      const res = await api.search(text, topK, mode);
      setHits(res.results);
      setResultMode(res.mode);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="grid h-full min-h-0 grid-cols-1 gap-4 lg:grid-cols-[22rem_minmax(0,1fr)]">
      <Card className="h-fit">
        <CardHeader>
          <CardTitle>检索调试</CardTitle>
          <CardDescription>
            输入查询，返回 top_k 块与相似度分数，用于验证召回效果（不做问答）。
          </CardDescription>
        </CardHeader>
        <CardContent>
          <FieldGroup>
            <Field>
              <FieldLabel htmlFor="search-query">查询</FieldLabel>
              <Textarea
                id="search-query"
                rows={5}
                placeholder="例如：员工迟到怎么处理（Ctrl/⌘ + Enter 检索）"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && (e.metaKey || e.ctrlKey))
                    void run();
                }}
              />
            </Field>
            <Field>
              <FieldLabel htmlFor="search-mode">检索方式</FieldLabel>
              <Select
                value={mode}
                onValueChange={(v) => setMode(v as SearchMode)}
              >
                <SelectTrigger id="search-mode" className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectGroup>
                    {MODES.map((m) => (
                      <SelectItem key={m} value={m}>
                        {SEARCH_MODE_LABEL[m]}
                      </SelectItem>
                    ))}
                  </SelectGroup>
                </SelectContent>
              </Select>
            </Field>
            <Field>
              <FieldLabel htmlFor="search-top-k">返回条数</FieldLabel>
              <Select
                value={String(topK)}
                onValueChange={(v) => setTopK(Number(v))}
              >
                <SelectTrigger id="search-top-k" className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectGroup>
                    {TOP_K_OPTIONS.map((n) => (
                      <SelectItem key={n} value={String(n)}>
                        top {n}
                      </SelectItem>
                    ))}
                  </SelectGroup>
                </SelectContent>
              </Select>
            </Field>
            {error && <p className="text-sm text-destructive">{error}</p>}
          </FieldGroup>
        </CardContent>
        <CardFooter>
          <Button
            className="w-full"
            disabled={loading || !query.trim()}
            onClick={() => void run()}
          >
            {loading ? "检索中…" : "检索"}
          </Button>
        </CardFooter>
      </Card>

      <Card className="min-h-0">
        <CardHeader className="shrink-0">
          <CardTitle>检索结果</CardTitle>
          <CardDescription>
            {hits
              ? `${SEARCH_MODE_LABEL[resultMode]} · 共 ${hits.length} 条`
              : "尚未检索"}
          </CardDescription>
        </CardHeader>
        <CardContent className="min-h-0 flex-1 overflow-y-auto">
          {loading ? (
            <div className="flex items-center justify-center gap-2 py-16 text-sm text-muted-foreground">
              <Spinner />
              检索中…
            </div>
          ) : hits === null ? (
            <Empty className="py-16">
              <EmptyHeader>
                <EmptyMedia variant="icon">
                  <SearchIcon />
                </EmptyMedia>
                <EmptyDescription>
                  在左侧输入查询后，结果会显示在这里。
                </EmptyDescription>
              </EmptyHeader>
            </Empty>
          ) : hits.length === 0 ? (
            <Empty className="py-16">
              <EmptyHeader>
                <EmptyMedia variant="icon">
                  <SearchX />
                </EmptyMedia>
                <EmptyDescription>
                  没有结果（知识库可能还没有已完成的文档）。
                </EmptyDescription>
              </EmptyHeader>
            </Empty>
          ) : (
            <div className="flex flex-col gap-3">
              {hits.map((hit) => (
                <HitCard key={hit.chunk_id} hit={hit} mode={resultMode} />
              ))}
            </div>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
