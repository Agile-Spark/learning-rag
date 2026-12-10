"""报告 JSON 与 Markdown 的文本分块工具。"""

import json
import os
from pathlib import Path

import pandas as pd
import tiktoken
from langchain.text_splitter import RecursiveCharacterTextSplitter


class TextSplitter:
    def _get_serialized_tables_by_page(
        self, tables: list[dict]
    ) -> dict[int, list[dict]]:
        """按页码分组序列化表格，便于插入对应页面的分块列表。

        参数:
            tables: 含 page、serialized 等字段的表格字典列表

        返回:
            键为页码、值为该页表格分块字典列表的字典
        """
        tables_by_page = {}
        for table in tables:
            if "serialized" not in table:
                continue

            page = table["page"]
            if page not in tables_by_page:
                tables_by_page[page] = []

            table_text = "\n".join(
                block["information_block"]
                for block in table["serialized"]["information_blocks"]
            )

            tables_by_page[page].append(
                {
                    "page": page,
                    "text": table_text,
                    "table_id": table["table_id"],
                    "length_tokens": self.count_tokens(table_text),
                }
            )

        return tables_by_page

    def _split_report(
        self,
        file_content: dict[str, any],
        serialized_tables_report_path: Path | None = None,
    ) -> dict[str, any]:
        """将报告按页切分为内容块，并可选插入序列化表格块。

        参数:
            file_content: 含 content.pages 的报告 JSON 字典
            serialized_tables_report_path: 序列化表格报告 JSON 路径，默认 None 表示不插入

        返回:
            已写入 content.chunks 的更新后报告字典
        """
        chunks = []
        chunk_id = 0

        tables_by_page = {}
        if serialized_tables_report_path is not None:
            with open(serialized_tables_report_path, "r", encoding="utf-8") as f:
                parsed_report = json.load(f)
            tables_by_page = self._get_serialized_tables_by_page(
                parsed_report.get("tables", [])
            )

        for page in file_content["content"]["pages"]:
            page_chunks = self._split_page(page)
            for chunk in page_chunks:
                chunk["id"] = chunk_id
                chunk["type"] = "content"
                chunk_id += 1
                chunks.append(chunk)

            if tables_by_page and page["page"] in tables_by_page:
                for table in tables_by_page[page["page"]]:
                    table["id"] = chunk_id
                    table["type"] = "serialized_table"
                    chunk_id += 1
                    chunks.append(table)

        file_content["content"]["chunks"] = chunks
        return file_content

    def count_tokens(self, string: str, encoding_name="o200k_base"):
        """统计字符串在指定 tiktoken 编码下的 token 数量。

        参数:
            string: 待统计的文本
            encoding_name: tiktoken 编码名称，默认 o200k_base

        返回:
            token 个数（整数）
        """
        encoding = tiktoken.get_encoding(encoding_name)
        tokens = encoding.encode(string)
        token_count = len(tokens)
        return token_count

    def _split_page(
        self, page: dict[str, any], chunk_size: int = 300, chunk_overlap: int = 50
    ) -> list[dict[str, any]]:
        """将单页文本按 token 窗口递归切分并附带页码与长度元数据。

        参数:
            page: 含 page、text 字段的单页字典
            chunk_size: 每个分块的目标 token 数，默认 300
            chunk_overlap: 相邻分块重叠 token 数，默认 50

        返回:
            分块字典列表，每项含 page、length_tokens、text
        """
        text_splitter = RecursiveCharacterTextSplitter.from_tiktoken_encoder(
            model_name="gpt-4o", chunk_size=chunk_size, chunk_overlap=chunk_overlap
        )
        chunks = text_splitter.split_text(page["text"])
        chunks_with_meta = []
        for chunk in chunks:
            chunks_with_meta.append(
                {
                    "page": page["page"],
                    "length_tokens": self.count_tokens(chunk),
                    "text": chunk,
                }
            )
        return chunks_with_meta

    def split_all_reports(
        self,
        all_report_dir: Path,
        output_dir: Path,
        serialized_tables_dir: Path | None = None,
    ):
        """批量对目录下 JSON 报告分块并写出到输出目录。

        参数:
            all_report_dir: 待处理报告 JSON 所在目录
            output_dir: 分块结果 JSON 输出目录
            serialized_tables_dir: 序列化表格 JSON 目录，默认 None

        返回:
            无
        """
        all_report_paths = list(all_report_dir.glob("*.json"))

        for report_path in all_report_paths:
            serialized_tables_path = None
            if serialized_tables_dir is not None:
                serialized_tables_path = serialized_tables_dir / report_path.name
                if not serialized_tables_path.exists():
                    print(f"警告：未找到 {report_path.name} 的序列化表格报告")

            with open(report_path, "r", encoding="utf-8") as file:
                report_data = json.load(file)

            updated_report = self._split_report(report_data, serialized_tables_path)
            output_dir.mkdir(parents=True, exist_ok=True)

            with open(output_dir / report_path.name, "w", encoding="utf-8") as file:
                json.dump(updated_report, file, indent=2, ensure_ascii=False)

        print(f"已分块处理 {len(all_report_paths)} 个文件")

    def split_markdown_file(
        self, md_path: Path, chunk_size: int = 30, chunk_overlap: int = 5
    ):
        """按行滑动窗口切分单个 Markdown 文件。

        参数:
            md_path: Markdown 文件路径
            chunk_size: 每个分块包含的最大行数，默认 30
            chunk_overlap: 分块间重叠行数，默认 5

        返回:
            分块列表，每项含 lines（起止行号）与 text
        """
        with open(md_path, "r", encoding="utf-8") as f:
            lines = f.readlines()
        chunks = []
        i = 0
        total_lines = len(lines)
        while i < total_lines:
            start = i
            end = min(i + chunk_size, total_lines)
            chunk_text = "".join(lines[start:end])
            chunks.append({"lines": [start + 1, end], "text": chunk_text})
            i += chunk_size - chunk_overlap
        return chunks

    def split_markdown_reports(
        self,
        all_md_dir: Path,
        output_dir: Path,
        chunk_size: int = 30,
        chunk_overlap: int = 5,
        subset_csv: Path = None,
    ):
        """批量切分目录下 Markdown 并输出为带元信息的 JSON。

        参数:
            all_md_dir: 存放 .md 文件的目录
            output_dir: 输出 .json 文件的目录
            chunk_size: 每个分块的最大行数，默认 30
            chunk_overlap: 分块重叠行数，默认 5
            subset_csv: subset.csv 路径，用于 file_name/sha1 到公司名映射

        返回:
            无
        """
        file2company = {}
        file2sha1 = {}
        if subset_csv is not None and os.path.exists(subset_csv):
            try:
                df = pd.read_csv(subset_csv, encoding="utf-8")
            except UnicodeDecodeError:
                print("警告：subset.csv 不是 utf-8 编码，自动尝试 gbk 编码...")
                df = pd.read_csv(subset_csv, encoding="gbk")
            if "file_name" in df.columns:
                for _, row in df.iterrows():
                    file_no_ext = os.path.splitext(str(row["file_name"]))[0]
                    file2company[file_no_ext] = row["company_name"]
                    if "sha1" in row:
                        file2sha1[file_no_ext] = row["sha1"]
            elif "sha1" in df.columns:
                for _, row in df.iterrows():
                    file_no_ext = str(row["sha1"])
                    file2company[file_no_ext] = row["company_name"]
                    file2sha1[file_no_ext] = row["sha1"]
            else:
                raise ValueError(
                    "subset.csv 缺少 file_name 或 sha1 列，无法建立文件名到公司名的映射"
                )

        all_md_paths = list(all_md_dir.glob("*.md"))
        output_dir.mkdir(parents=True, exist_ok=True)
        for md_path in all_md_paths:
            chunks = self.split_markdown_file(md_path, chunk_size, chunk_overlap)
            output_json_path = output_dir / (md_path.stem + ".json")
            file_no_ext = md_path.stem
            company_name = file2company.get(file_no_ext, "")
            sha1 = file2sha1.get(file_no_ext, "")
            metainfo = {
                "sha1": sha1,
                "company_name": company_name,
                "file_name": md_path.name,
            }
            with open(output_json_path, "w", encoding="utf-8") as f:
                json.dump(
                    {"metainfo": metainfo, "content": {"chunks": chunks}},
                    f,
                    ensure_ascii=False,
                    indent=2,
                )
            print(f"已处理: {md_path.name} -> {output_json_path.name}")
        print(f"共分割 {len(all_md_paths)} 个 markdown 文件")
