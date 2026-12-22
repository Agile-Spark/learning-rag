from rag_agent.models.schemas import PageText
from rag_agent.rag.ingestion.cleaner import TextCleaner


def test_removes_page_numbers_and_toc() -> None:
    pages = [
        PageText(
            page=1,
            text="1 / 3\n示例制度\n目录\n第一章 总则\n第二章 附则\n",
        ),
        PageText(
            page=2,
            text=(
                "2 / 3\n第一章 总则\n第一条 为了规范管理，制定本制度。\n第二条 本制度适用于公司。\n"
            ),
        ),
    ]
    cleaned = TextCleaner().clean(pages)
    joined = "\n".join(page.text for page in cleaned)
    assert "1 / 3" not in joined
    assert "目录" not in joined
    assert "第一条 为了规范管理" in joined
    assert joined.count("第一章") == 1


def test_merges_broken_article_heading() -> None:
    pages = [PageText(page=1, text="第一条\n为了加强印章管理。\n")]
    cleaned = TextCleaner().clean(pages)
    assert "第一条为了加强印章管理。" in cleaned[0].text
