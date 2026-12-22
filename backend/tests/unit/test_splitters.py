from rag_agent.models.schemas import PageText
from rag_agent.rag.ingestion.splitters.articles import ArticleSplitter
from rag_agent.rag.ingestion.splitters.generic import GenericSplitter
from rag_agent.rag.ingestion.splitters.sections import SectionSplitter
from rag_agent.rag.ingestion.splitters.select import resolve_profile


def test_article_split_keeps_article_no_and_limit() -> None:
    long_body = "内容" * 500
    pages = [
        PageText(
            page=1,
            text=(f"第一章 总则\n第一条 短条款。\n第二条 {long_body}\n第三条 结束。\n"),
        )
    ]
    chunks = ArticleSplitter().split(pages, title="示例")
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
    chunks = SectionSplitter().split(pages, title="内控")
    assert chunks
    assert all(len(chunk.text) <= 1500 for chunk in chunks)
    joined = "\n".join(chunk.text for chunk in chunks)
    assert "一、目标" in joined
    assert "二、声明" in joined


def test_generic_split_has_no_headings_and_respects_limit() -> None:
    pages = [
        PageText(page=1, text="\n".join(f"普通段落第{i}行，" + "文字" * 40 for i in range(30)))
    ]
    chunks = GenericSplitter().split(pages, title="说明")
    assert len(chunks) >= 2
    assert all(len(chunk.text) <= 1500 for chunk in chunks)
    assert all(chunk.metadata["article_no"] == "" for chunk in chunks)
    assert [chunk.chunk_index for chunk in chunks] == list(range(len(chunks)))


def test_auto_profile_picks_by_content() -> None:
    article = [PageText(page=1, text="第一条 甲。\n第二条 乙。\n第三条 丙。\n")]
    section = [PageText(page=1, text="一、目标\n内容。\n二、范围\n内容。\n三、声明\n内容。\n")]
    plain = [PageText(page=1, text="只是一段普通文字。\n另一段。\n")]
    assert resolve_profile("auto", article) == "articles"
    assert resolve_profile("auto", section) == "sections"
    assert resolve_profile("auto", plain) == "generic"
    assert resolve_profile("sections", article) == "sections"
