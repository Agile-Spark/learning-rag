"""入库用的 LlamaIndex 转换组件：页清洗、法规 NodeParser。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from llama_index.core.node_parser import NodeParser
from llama_index.core.schema import (
    BaseNode,
    MetadataMode,
    NodeRelationship,
    RelatedNodeInfo,
    TextNode,
    TransformComponent,
)

from rag_agent.models.schemas import PageText
from rag_agent.rag.ingestion.cleaner import TextCleaner
from rag_agent.rag.ingestion.splitters.select import build_splitter, resolve_profile

# 节点 metadata 全部不参与向量化与 LLM 上下文：向量化的文本就是块正文本身。
NODE_METADATA_KEYS = (
    "chunk_index",
    "chapter",
    "article_no",
    "page",
    "ocr_needed",
    "company_id",
    "splitter",
)


def _page_of(node: BaseNode) -> PageText:
    return PageText(
        page=int(node.metadata["page"]),
        text=node.get_content(MetadataMode.NONE),
        ocr_needed=bool(node.metadata.get("ocr_needed", False)),
    )


class PageCleaner(TransformComponent):
    """去页码、目录去重、合并被拆断的标题。

    清洗要跨页（目录、被分页拆断的标题），所以按 doc_id 分组后，每份文档的全部页一起清洗。
    """

    def __call__(self, nodes: Sequence[BaseNode], **kwargs: Any) -> Sequence[BaseNode]:
        by_doc: dict[str, list[BaseNode]] = {}
        for node in nodes:
            by_doc.setdefault(str(node.metadata["doc_id"]), []).append(node)
        for page_nodes in by_doc.values():
            cleaned = {
                page.page: page for page in TextCleaner().clean([_page_of(n) for n in page_nodes])
            }
            for node in page_nodes:
                node.set_content(cleaned[int(node.metadata["page"])].text)  # type: ignore[attr-defined]
        return nodes


class LegalNodeParser(NodeParser):
    """按法规条文 / 章节 / 通用策略把各页文本切成 TextNode。

    - 节点 id = {doc_id}:{chunk_index}，SOURCE 关系指向 doc_id（PGVectorStore 据此写入 doc_id 列）。
    - 切分器本身沿用 splitters 包；标题与类别不写进节点，检索后再从 documents 表回填。
    """

    profile: str = "auto"
    company_id: str = ""

    @classmethod
    def class_name(cls) -> str:
        return "LegalNodeParser"

    def _parse_nodes(
        self, nodes: Sequence[BaseNode], show_progress: bool = False, **kwargs: Any
    ) -> list[BaseNode]:
        by_doc: dict[str, list[BaseNode]] = {}
        for node in nodes:
            by_doc.setdefault(str(node.metadata["doc_id"]), []).append(node)

        result: list[BaseNode] = []
        for doc_id, page_nodes in by_doc.items():
            pages = sorted((_page_of(n) for n in page_nodes), key=lambda p: p.page)
            ocr_needed = any(page.ocr_needed for page in pages)
            resolved = resolve_profile(self.profile, pages)
            index = 0
            for chunk in build_splitter(resolved).split(pages, title=""):
                if not chunk.text.strip():
                    continue
                metadata = {
                    "chunk_index": index,
                    "chapter": chunk.metadata.get("chapter", ""),
                    "article_no": chunk.metadata.get("article_no", ""),
                    "page": chunk.metadata.get("page", 1),
                    "ocr_needed": ocr_needed,
                    "company_id": self.company_id,
                    "splitter": resolved,
                }
                result.append(
                    TextNode(
                        id_=f"{doc_id}:{index}",
                        text=chunk.text,
                        metadata=metadata,
                        excluded_embed_metadata_keys=list(NODE_METADATA_KEYS),
                        excluded_llm_metadata_keys=list(NODE_METADATA_KEYS),
                        relationships={
                            NodeRelationship.SOURCE: RelatedNodeInfo(node_id=doc_id),
                        },
                    )
                )
                index += 1
        return result
