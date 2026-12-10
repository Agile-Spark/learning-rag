"""解析报告按页规整文本并清洗 PDF 导出残留。"""

import json
import re
from pathlib import Path


class PageTextPreparation:
    """按规则清洗并格式化年报页面块，处理表格、列表与脚注分组。"""

    def __init__(
        self,
        use_serialized_tables: bool = False,
        serialized_tables_instead_of_markdown: bool = False,
    ):
        """初始化页面文本规整器及表格输出策略。

        参数:
            use_serialized_tables: 是否在表格位置使用序列化表格文本，默认 False
            serialized_tables_instead_of_markdown: 为 True 时仅用序列化文本替代 Markdown，默认 False

        返回:
            无
        """
        self.use_serialized_tables = use_serialized_tables
        self.serialized_tables_instead_of_markdown = (
            serialized_tables_instead_of_markdown
        )

    def process_reports(
        self,
        reports_dir: Path = None,
        reports_paths: list[Path] = None,
        output_dir: Path = None,
    ):
        """批量规整 JSON 报告为按页文本结构，可选写入输出目录。

        参数:
            reports_dir: 报告 JSON 所在目录；与 reports_paths 二选一
            reports_paths: 待处理的报告文件路径列表
            output_dir: 规整结果输出目录，默认 None 表示不写文件

        返回:
            规整后的报告字典列表（含 metainfo 与 content）
        """
        all_reports = []

        if reports_dir:
            reports_paths = list(reports_dir.glob("*.json"))

        for report_path in reports_paths:
            with open(report_path, "r", encoding="utf-8") as file:
                report_data = json.load(file)

            full_report_text = self.process_report(report_data)
            report = {"metainfo": report_data["metainfo"], "content": full_report_text}
            all_reports.append(report)

            if output_dir:
                output_dir.mkdir(parents=True, exist_ok=True)
                with open(output_dir / report_path.name, "w", encoding="utf-8") as file:
                    json.dump(report, file, indent=2, ensure_ascii=False)

        return all_reports

    def process_report(self, report_data):
        """规整单份解析报告为 pages 列表并对文本执行清洗。

        参数:
            report_data: 原始解析报告字典（含 metainfo、content 块列表）

        返回:
            含 chunks（None）与 pages（每页 page、text）的 content 字典
        """
        self.report_data = report_data
        processed_pages = []
        total_corrections = 0
        corrections_list = []

        for page_content in self.report_data["content"]:
            page_number = page_content["page"]
            page_text = self.prepare_page_text(page_number)
            cleaned_text, corrections_count, corrections = self._clean_text(page_text)
            total_corrections += corrections_count
            corrections_list.extend(corrections)
            page_data = {"page": page_number, "text": cleaned_text}
            processed_pages.append(page_data)

        if total_corrections > 0:
            print(
                f"Fixed {total_corrections} occurrences in the file "
                f"{self.report_data['metainfo']['sha1_name']}"
            )
            print(corrections_list[:30])

        processed_report = {"chunks": None, "pages": processed_pages}

        return processed_report

    def prepare_page_text(self, page_number):
        """过滤、格式化页面块并拼接为单页 Markdown 风格文本。

        参数:
            page_number: 目标页码

        返回:
            该页规整后的完整文本字符串
        """
        page_data = self._get_page_data(page_number)
        if not page_data or "content" not in page_data:
            return ""

        blocks = page_data["content"]

        filtered_blocks = self._filter_blocks(blocks)
        final_blocks = self._apply_formatting_rules(filtered_blocks)

        if final_blocks:
            final_blocks[0] = final_blocks[0].lstrip()
            final_blocks[-1] = final_blocks[-1].rstrip()

        return "\n".join(final_blocks)

    def _get_page_data(self, page_number):
        """在 report_data 中按页码查找页面记录。

        参数:
            page_number: 目标页码

        返回:
            匹配页的页面字典；未找到时为 None
        """
        all_pages = self.report_data.get("content", [])
        for page in all_pages:
            if page.get("page") == page_number:
                return page
        return None

    def _filter_blocks(self, blocks):
        """过滤页脚、图片等不参与正文组装的块。

        参数:
            blocks: 页面原始内容块列表

        返回:
            过滤后的块列表
        """
        ignored_types = {"page_footer", "picture"}
        filtered_blocks = []
        for block in blocks:
            block_type = block.get("type")
            if block_type in ignored_types:
                continue
            filtered_blocks.append(block)
        return filtered_blocks

    def _clean_text(self, text):
        """用正则替换 PDF 导出残留命令与异常字形并记录修正。

        参数:
            text: 待清洗的页面文本

        返回:
            三元组：(清洗后文本, 修正次数, 修正明细列表)
        """
        command_mapping = {
            "zero": "0",
            "one": "1",
            "two": "2",
            "three": "3",
            "four": "4",
            "five": "5",
            "six": "6",
            "seven": "7",
            "eight": "8",
            "nine": "9",
            "period": ".",
            "comma": ",",
            "colon": ":",
            "hyphen": "-",
            "percent": "%",
            "dollar": "$",
            "space": " ",
            "plus": "+",
            "minus": "-",
            "slash": "/",
            "asterisk": "*",
            "lparen": "(",
            "rparen": ")",
            "parenright": ")",
            "parenleft": "(",
            "wedge.1_E": "",
        }

        recognized_commands = "|".join(command_mapping.keys())
        slash_command_pattern = rf"/({recognized_commands})(\.pl\.tnum|\.tnum\.pl|\.pl|\.tnum|\.case|\.sups)"

        occurrences_amount = len(re.findall(slash_command_pattern, text))
        occurrences_amount += len(re.findall(r"glyph<[^>]*>", text))
        occurrences_amount += len(re.findall(r"/([A-Z])\.cap", text))

        corrections = []

        def replace_command(match):
            """将斜杠字体命令替换为映射字符并记录修正。

            参数:
                match: 正则匹配对象

            返回:
                替换后的字符或原匹配文本
            """
            base_command = match.group(1)
            replacement = command_mapping.get(base_command)
            if replacement is not None:
                corrections.append((match.group(0), replacement))
            return replacement if replacement is not None else match.group(0)

        def replace_glyph(match):
            """删除 glyph 占位标记并记录修正。

            参数:
                match: 正则匹配对象

            返回:
                空字符串
            """
            corrections.append((match.group(0), ""))
            return ""

        def replace_cap(match):
            """将 /X.cap 形式替换为对应大写字母并记录修正。

            参数:
                match: 正则匹配对象

            返回:
                单个大写字母字符串
            """
            original = match.group(0)
            replacement = match.group(1)
            corrections.append((original, replacement))
            return replacement

        text = re.sub(slash_command_pattern, replace_command, text)
        text = re.sub(r"glyph<[^>]*>", replace_glyph, text)
        text = re.sub(r"/([A-Z])\.cap", replace_cap, text)

        return text, occurrences_amount, corrections

    def _block_ends_with_colon(self, block):
        """判断文本类块是否以冒号结尾（用于表格/列表分组）。

        参数:
            block: 页面内容块字典

        返回:
            满足类型且以冒号结尾时为 True，否则 False
        """
        block_type = block.get("type")
        text = block.get("text", "").rstrip()
        if block_type in {"text", "caption", "section_header", "paragraph"}:
            return text.endswith(":")
        return False

    def _apply_formatting_rules(self, blocks):
        """按块类型应用标题、表格组、列表组等排版规则并输出文本行。

        参数:
            blocks: 过滤后的页面块列表

        返回:
            格式化后的字符串块列表
        """
        page_header_in_first_3 = False
        section_header_in_first_3 = False
        for blk in blocks[:3]:
            if blk["type"] == "page_header":
                page_header_in_first_3 = True
            if blk["type"] == "section_header":
                section_header_in_first_3 = True

        final_blocks = []
        first_section_header_index = 0

        i = 0
        n = len(blocks)

        while i < n:
            block = blocks[i]
            block_type = block.get("type")
            text = block.get("text", "").strip()

            if block_type == "page_header":
                prefix = "\n# " if i < 3 else "\n## "
                final_blocks.append(f"{prefix}{text}\n")
                i += 1
                continue

            if block_type == "section_header":
                first_section_header_index += 1
                if (
                    first_section_header_index == 1
                    and i < 3
                    and not page_header_in_first_3
                ):
                    prefix = "\n# "
                else:
                    prefix = "\n## "
                final_blocks.append(f"{prefix}{text}\n")
                i += 1
                continue

            if block_type == "paragraph":
                if self._block_ends_with_colon(block) and i + 1 < n:
                    next_block_type = blocks[i + 1].get("type")
                    if next_block_type not in ("table", "list_item"):
                        final_blocks.append(f"\n### {text}\n")
                        i += 1
                        continue
                else:
                    final_blocks.append(f"\n### {text}\n")
                    i += 1
                    continue

            if block_type == "table" or (
                self._block_ends_with_colon(block)
                and i + 1 < n
                and blocks[i + 1].get("type") == "table"
            ):
                group_blocks = []
                header_for_table = None
                if self._block_ends_with_colon(block) and i + 1 < n:
                    header_for_table = block
                    table_block = blocks[i + 1]
                    i += 2
                else:
                    table_block = block
                    i += 1

                if header_for_table:
                    group_blocks.append(header_for_table)
                group_blocks.append(table_block)

                footnote_candidates_start = i
                if i < n:
                    maybe_text_block = blocks[i]
                    if maybe_text_block.get("type") == "text":
                        if (i + 1 < n) and (blocks[i + 1].get("type") == "footnote"):
                            group_blocks.append(maybe_text_block)
                            i += 1

                while i < n and blocks[i].get("type") == "footnote":
                    group_blocks.append(blocks[i])
                    i += 1

                group_text = self._render_table_group(group_blocks)
                final_blocks.append(group_text)
                continue

            if block_type == "list_item" or (
                self._block_ends_with_colon(block)
                and i + 1 < n
                and blocks[i + 1].get("type") == "list_item"
            ):
                group_blocks = []
                if self._block_ends_with_colon(block) and i + 1 < n:
                    header_for_list = block
                    i += 1
                    group_blocks.append(header_for_list)

                while i < n and blocks[i].get("type") == "list_item":
                    group_blocks.append(blocks[i])
                    i += 1

                if i < n and blocks[i].get("type") == "text":
                    if (i + 1 < n) and (blocks[i + 1].get("type") == "footnote"):
                        group_blocks.append(blocks[i])
                        i += 1

                while i < n and blocks[i].get("type") == "footnote":
                    group_blocks.append(blocks[i])
                    i += 1

                group_text = self._render_list_group(group_blocks)
                final_blocks.append(group_text)
                continue

            if block_type in (
                "text",
                "caption",
                "footnote",
                "checkbox_selected",
                "checkbox_unselected",
                "formula",
            ):
                if not text.strip():
                    i += 1
                    continue
                else:
                    final_blocks.append(f"{text}\n")
                    i += 1
                continue

            raise ValueError(f"Unknown block type: {block_type}")

        return final_blocks

    def _render_table_group(self, group_blocks):
        """将表格分组（含标题、表格、脚注）渲染为单一文本段。

        参数:
            group_blocks: 属于同一表格组的块列表

        返回:
            带首尾换行的合并 Markdown 文本
        """
        chunk = []
        for blk in group_blocks:
            blk_type = blk.get("type")
            blk_text = blk.get("text", "").strip()
            if blk_type in {"text", "caption", "section_header", "paragraph"}:
                chunk.append(f"{blk_text}\n")

            elif blk_type == "table":
                table_id = blk.get("table_id")
                if table_id is None:
                    continue
                table_markdown = self._get_table_by_id(table_id)
                chunk.append(f"{table_markdown}\n")

            elif blk_type == "footnote" or blk_type == "text":
                chunk.append(f"{blk_text}\n")

            else:
                raise ValueError(f"Unexpected block type in table group: {blk_type}")

        return "\n" + "".join(chunk) + "\n"

    def _render_list_group(self, group_blocks):
        """将列表分组（含标题、列表项、脚注）渲染为单一文本段。

        参数:
            group_blocks: 属于同一列表组的块列表

        返回:
            带首尾换行的合并文本
        """
        chunk = []
        for blk in group_blocks:
            blk_type = blk.get("type")
            blk_text = blk.get("text", "").strip()
            if blk_type in {"text", "caption", "section_header", "paragraph"}:
                chunk.append(f"{blk_text}\n")

            elif blk_type == "list_item":
                chunk.append(f"- {blk_text}\n")

            elif blk_type == "footnote":
                chunk.append(f"{blk_text}\n")

            elif blk_type == "checkbox_selected":
                chunk.append(f"[x] {blk_text}\n")

            elif blk_type == "checkbox_unselected":
                chunk.append(f"[ ] {blk_text}\n")

            else:
                chunk.append(f"{blk_text}\n")

        return "\n" + "".join(chunk) + "\n"

    def _get_table_by_id(self, table_id):
        """按 table_id 从报告中取表格的 Markdown 或序列化文本。

        参数:
            table_id: 表格在报告 tables 中的 ID

        返回:
            表格 Markdown 或序列化后的文本字符串
        """
        for t in self.report_data.get("tables", []):
            if t.get("table_id") == table_id:
                if self.use_serialized_tables:
                    return self._get_serialized_table_text(
                        t, self.serialized_tables_instead_of_markdown
                    )
                return t.get("markdown", "")
        raise ValueError(f"Table with ID={table_id} not found in report_data!")

    def _get_serialized_table_text(self, table, serialized_tables_instead_of_markdown):
        """将序列化表格信息块拼接为文本或与 Markdown 组合输出。

        参数:
            table: 含 serialized、markdown 等字段的表格字典
            serialized_tables_instead_of_markdown: 为 True 时仅返回序列化文本

        返回:
            序列化文本、或 Markdown 与描述的组合字符串
        """
        if not table.get("serialized"):
            return table.get("markdown", "")

        info_blocks = table["serialized"].get("information_blocks", [])
        text_blocks = [block["information_block"] for block in info_blocks]
        serialized_text = "\n".join(text_blocks)
        if serialized_tables_instead_of_markdown:
            return serialized_text
        else:
            markdown = table.get("markdown", "")
            combined_text = (
                f"{markdown}\nDescription of the table entities:\n{serialized_text}"
            )
            return combined_text

    def export_to_markdown(self, reports_dir: Path, output_dir: Path):
        """批量将 JSON 报告规整后导出为按页分隔的 Markdown 文件。

        参数:
            reports_dir: 输入 JSON 报告目录
            output_dir: 输出 .md 文件目录

        返回:
            无
        """
        output_dir.mkdir(parents=True, exist_ok=True)

        for report_path in reports_dir.glob("*.json"):
            with open(report_path, "r", encoding="utf-8") as f:
                report_data = json.load(f)

            processed_report = self.process_report(report_data)

            document_text = ""
            for page in processed_report["pages"]:
                document_text += f"\n\n---\n\n# Page {page['page']}\n\n"
                document_text += page["text"]

            report_name = report_data["metainfo"]["sha1_name"]
            with open(output_dir / f"{report_name}.md", "w", encoding="utf-8") as f:
                f.write(document_text)
