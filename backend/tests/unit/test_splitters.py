from rag_ingest.domain import PageText
from rag_ingest.splitters.articles import ArticleSplitter
from rag_ingest.splitters.sections import SectionSplitter


def test_article_split_keeps_article_no_and_limit() -> None:
    long_body = "内容" * 500
    pages = [
        PageText(
            page=1,
            text=(f"第一章 总则\n第一条 短条款。\n第二条 {long_body}\n第三条 结束。\n"),
        )
    ]
    chunks = ArticleSplitter().split(pages, kind="现行制度", title="示例")
    article_nos = [chunk.metadata["article_no"] for chunk in chunks]
    assert "第一条" in article_nos
    assert "第二条" in article_nos
    assert "第三条" in article_nos
    long_chunks = [chunk for chunk in chunks if chunk.metadata["article_no"] == "第二条"]
    assert len(long_chunks) >= 2
    assert all(chunk.text.startswith("第二条") for chunk in long_chunks)
    assert all(len(chunk.text) <= 1500 for chunk in chunks)


def test_section_split_and_merge_short() -> None:
    pages = [
        PageText(
            page=1,
            text="前言说明文字足够长，用来作为开头段落。\n一、目标\n公司内部控制目标说明。\n（一）合法\n短\n二、声明\n董事会保证内容真实。\n",
        )
    ]
    chunks = SectionSplitter().split(pages, kind="内控与评价报告", title="内控")
    assert chunks
    assert all(len(chunk.text) <= 1500 for chunk in chunks)
    joined = "\n".join(chunk.text for chunk in chunks)
    assert "一、目标" in joined
    assert "二、声明" in joined
