import {
  Button,
  Card,
  Chip,
  EmptyState,
  Label,
  ListBox,
  Select,
  Spinner,
  TextArea,
} from "@heroui/react";
import { useState } from "react";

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
    <div className="rounded-lg border border-black/10 p-3 dark:border-white/15">
      <div className="mb-2 flex flex-wrap items-center gap-1.5">
        <Chip size="sm" variant="soft">
          #{hit.rank}
        </Chip>
        <Chip size="sm" variant="soft" color="success">
          {SCORE_LABEL[mode]} {hit.score.toFixed(mode === "bm25" ? 3 : 4)}
        </Chip>
        {mode === "hybrid" && (
          <>
            <Chip size="sm" variant="soft" color={hit.vector_rank ? "accent" : "default"}>
              向量 {hit.vector_rank ? `第 ${hit.vector_rank} 名` : "未命中"}
            </Chip>
            <Chip size="sm" variant="soft" color={hit.bm25_rank ? "accent" : "default"}>
              BM25 {hit.bm25_rank ? `第 ${hit.bm25_rank} 名` : "未命中"}
            </Chip>
          </>
        )}
        {hit.article_no && (
          <Chip size="sm" variant="soft" color="accent">
            {hit.article_no}
          </Chip>
        )}
        {hit.page != null && (
          <Chip size="sm" variant="soft">
            第 {hit.page} 页
          </Chip>
        )}
        {hit.category && (
          <Chip size="sm" variant="soft">
            {hit.category}
          </Chip>
        )}
      </div>
      <div className="mb-2 text-sm font-medium">{hit.title}</div>
      <p className="rounded-md bg-black/5 p-2.5 text-xs leading-relaxed whitespace-pre-wrap dark:bg-white/10">
        {hit.text}
      </p>
      <MetadataChips metadata={hit.metadata} />
    </div>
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
        <Card.Header>
          <Card.Title>检索调试</Card.Title>
          <Card.Description>
            输入查询，返回 top_k 块与相似度分数，用于验证召回效果（不做问答）。
          </Card.Description>
        </Card.Header>
        <Card.Content className="flex flex-col gap-4">
          <div className="flex flex-col gap-1.5">
            <Label>查询</Label>
            <TextArea
              fullWidth
              rows={5}
              aria-label="查询"
              placeholder="例如：员工迟到怎么处理（Ctrl/⌘ + Enter 检索）"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && (e.metaKey || e.ctrlKey))
                  void run();
              }}
            />
          </div>
          <Select
            fullWidth
            aria-label="检索方式"
            value={mode}
            onChange={(key) => setMode(String(key) as SearchMode)}
          >
            <Label>检索方式</Label>
            <Select.Trigger>
              <Select.Value />
              <Select.Indicator />
            </Select.Trigger>
            <Select.Popover>
              <ListBox>
                {MODES.map((m) => (
                  <ListBox.Item
                    key={m}
                    id={m}
                    textValue={SEARCH_MODE_LABEL[m]}
                  >
                    {SEARCH_MODE_LABEL[m]}
                    <ListBox.ItemIndicator />
                  </ListBox.Item>
                ))}
              </ListBox>
            </Select.Popover>
          </Select>
          <Select
            fullWidth
            aria-label="top_k"
            value={String(topK)}
            onChange={(key) => setTopK(Number(key))}
          >
            <Label>返回条数</Label>
            <Select.Trigger>
              <Select.Value />
              <Select.Indicator />
            </Select.Trigger>
            <Select.Popover>
              <ListBox>
                {TOP_K_OPTIONS.map((n) => (
                  <ListBox.Item key={n} id={String(n)} textValue={`top ${n}`}>
                    top {n}
                    <ListBox.ItemIndicator />
                  </ListBox.Item>
                ))}
              </ListBox>
            </Select.Popover>
          </Select>
          {error && <p className="text-sm text-red-600">{error}</p>}
        </Card.Content>
        <Card.Footer>
          <Button
            fullWidth
            isDisabled={loading || !query.trim()}
            onPress={() => void run()}
          >
            {loading ? "检索中…" : "检索"}
          </Button>
        </Card.Footer>
      </Card>

      <Card className="min-h-0">
        <Card.Header className="shrink-0">
          <Card.Title>检索结果</Card.Title>
          <Card.Description>
            {hits
              ? `${SEARCH_MODE_LABEL[resultMode]} · 共 ${hits.length} 条`
              : "尚未检索"}
          </Card.Description>
        </Card.Header>
        <Card.Content className="min-h-0 flex-1 overflow-y-auto">
          {loading ? (
            <div className="flex items-center justify-center gap-2 py-16 text-sm opacity-70">
              <Spinner size="sm" />
              检索中…
            </div>
          ) : hits === null ? (
            <EmptyState className="py-16 text-sm opacity-60">
              在左侧输入查询后，结果会显示在这里。
            </EmptyState>
          ) : hits.length === 0 ? (
            <EmptyState className="py-16 text-sm opacity-60">
              没有结果（知识库可能还没有已完成的文档）。
            </EmptyState>
          ) : (
            <div className="flex flex-col gap-3">
              {hits.map((hit) => (
                <HitCard key={hit.chunk_id} hit={hit} mode={resultMode} />
              ))}
            </div>
          )}
        </Card.Content>
      </Card>
    </div>
  );
}
