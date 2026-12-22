"""基于 Docling 的 PDF 解析与 JSON 报告组装。"""

import json
import logging
import os
import time
from collections.abc import Iterable
from pathlib import Path

# from docling.backend.docling_parse_backend import DoclingParseDocumentBackend
from docling.backend.docling_parse_v2_backend import DoclingParseV2DocumentBackend

# from docling.backend.pypdfium2_backend import PyPdfiumDocumentBackend
from docling.datamodel.base_models import ConversionStatus
from docling.datamodel.document import ConversionResult
from tabulate import tabulate

_log = logging.getLogger(__name__)


def _process_chunk(
    pdf_paths, pdf_backend, output_dir, num_threads, metadata_lookup, debug_data_path
):
    """在子进程中实例化解析器并处理一批 PDF 路径。

    参数:
        pdf_paths: 待转换的 PDF 文件路径列表
        pdf_backend: Docling PDF 后端类
        output_dir: JSON 报告输出目录
        num_threads: OpenMP 线程数配置
        metadata_lookup: sha1 到公司元数据的查找字典
        debug_data_path: 调试 JSON 输出目录，可为 None

    返回:
        描述已处理 PDF 数量的摘要字符串
    """
    parser = PDFParser(
        pdf_backend=pdf_backend,
        output_dir=output_dir,
        num_threads=num_threads,
        csv_metadata_path=None,
    )
    parser.metadata_lookup = metadata_lookup
    parser.debug_data_path = debug_data_path
    parser.parse_and_export(pdf_paths)
    return f"Processed {len(pdf_paths)} PDFs."


class PDFParser:
    def __init__(
        self,
        pdf_backend=DoclingParseV2DocumentBackend,
        output_dir: Path = Path("./parsed_pdfs"),
        num_threads: int = None,
        csv_metadata_path: Path = None,
    ):
        """初始化 PDF 解析器、文档转换器及可选 CSV 元数据。

        参数:
            pdf_backend: Docling 使用的 PDF 解析后端类，默认 DoclingParseV2DocumentBackend
            output_dir: 解析结果 JSON 输出目录，默认 ./parsed_pdfs
            num_threads: 转换时 OMP 线程数，默认 None
            csv_metadata_path: 含 sha1 与公司名的 CSV 路径，默认 None

        返回:
            无
        """
        self.pdf_backend = pdf_backend
        self.output_dir = output_dir
        self.doc_converter = self._create_document_converter()
        self.num_threads = num_threads
        self.metadata_lookup = {}
        self.debug_data_path = None

        if csv_metadata_path is not None:
            self.metadata_lookup = self._parse_csv_metadata(csv_metadata_path)

        if self.num_threads is not None:
            os.environ["OMP_NUM_THREADS"] = str(self.num_threads)

    @staticmethod
    def _parse_csv_metadata(csv_path: Path) -> dict:
        """读取 CSV 并以 sha1 为键构建公司元数据查找表。

        参数:
            csv_path: CSV 文件路径

        返回:
            键为 sha1、值为含 company_name 的字典
        """
        import csv

        metadata_lookup = {}

        with open(csv_path, "r", encoding="utf-8") as csvfile:
            reader = csv.DictReader(csvfile)
            for row in reader:
                company_name = row.get("company_name", row.get("name", "")).strip('"')
                metadata_lookup[row["sha1"]] = {"company_name": company_name}
        return metadata_lookup

    def _create_document_converter(self) -> "DocumentConverter":  # type: ignore  # noqa: F821
        """创建带 OCR 与表格结构的 Docling DocumentConverter。

        返回:
            配置好 PDF 流水线选项的 DocumentConverter 实例
        """
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.pipeline_options import (
            EasyOcrOptions,
            PdfPipelineOptions,
            TableFormerMode,
        )
        from docling.document_converter import DocumentConverter, FormatOption
        from docling.pipeline.standard_pdf_pipeline import StandardPdfPipeline

        pipeline_options = PdfPipelineOptions()
        pipeline_options.do_ocr = True
        ocr_options = EasyOcrOptions(lang=["en"], force_full_page_ocr=False)
        pipeline_options.ocr_options = ocr_options
        pipeline_options.do_table_structure = True
        pipeline_options.table_structure_options.do_cell_matching = True
        pipeline_options.table_structure_options.mode = TableFormerMode.ACCURATE

        format_options = {
            InputFormat.PDF: FormatOption(
                pipeline_cls=StandardPdfPipeline,
                pipeline_options=pipeline_options,
                backend=self.pdf_backend,
            )
        }

        return DocumentConverter(format_options=format_options)

    def convert_documents(
        self, input_doc_paths: list[Path]
    ) -> Iterable[ConversionResult]:
        """批量将 PDF 路径交给 Docling 执行格式转换。

        参数:
            input_doc_paths: PDF 文件路径列表

        返回:
            ConversionResult 可迭代对象
        """
        conv_results = self.doc_converter.convert_all(source=input_doc_paths)
        return conv_results

    def process_documents(self, conv_results: Iterable[ConversionResult]):
        """将成功的转换结果组装为 JSON 报告并写入输出目录。

        参数:
            conv_results: Docling 转换结果迭代器

        返回:
            (success_count, failure_count) 成功与失败文档数
        """
        if self.output_dir is not None:
            self.output_dir.mkdir(parents=True, exist_ok=True)
        success_count = 0
        failure_count = 0

        for conv_res in conv_results:
            if conv_res.status == ConversionStatus.SUCCESS:
                success_count += 1
                processor = JsonReportProcessor(
                    metadata_lookup=self.metadata_lookup,
                    debug_data_path=self.debug_data_path,
                )

                data = conv_res.document.export_to_dict()
                normalized_data = self._normalize_page_sequence(data)

                processed_report = processor.assemble_report(conv_res, normalized_data)
                doc_filename = conv_res.input.file.stem
                if self.output_dir is not None:
                    with (self.output_dir / f"{doc_filename}.json").open(
                        "w", encoding="utf-8"
                    ) as fp:
                        json.dump(processed_report, fp, indent=2, ensure_ascii=False)
            else:
                failure_count += 1
                _log.info(f"Document {conv_res.input.file} failed to convert.")

        _log.info(
            f"Processed {success_count + failure_count} docs, of which {failure_count} failed"
        )
        return success_count, failure_count

    def _normalize_page_sequence(self, data: dict) -> dict:
        """补齐 content 中缺失的页码，使页序从 1 到最大页连续。

        参数:
            data: Docling 导出的文档字典

        返回:
            content 已补齐空页副本的字典
        """
        if "content" not in data:
            return data

        normalized_data = data.copy()

        existing_pages = {page["page"] for page in data["content"]}
        max_page = max(existing_pages)

        empty_page_template = {"content": [], "page_dimensions": {}}

        new_content = []
        for page_num in range(1, max_page + 1):
            page_content = next(
                (page for page in data["content"] if page["page"] == page_num),
                {"page": page_num, **empty_page_template},
            )
            new_content.append(page_content)

        normalized_data["content"] = new_content
        return normalized_data

    def parse_and_export(
        self, input_doc_paths: list[Path] = None, doc_dir: Path = None
    ):
        """顺序转换 PDF 并导出 JSON，若有失败则抛出 RuntimeError。

        参数:
            input_doc_paths: PDF 路径列表；为 None 时从 doc_dir 枚举
            doc_dir: 含 *.pdf 的目录，input_doc_paths 为 None 时使用

        返回:
            无
        """
        start_time = time.time()
        if input_doc_paths is None and doc_dir is not None:
            input_doc_paths = list(doc_dir.glob("*.pdf"))

        total_docs = len(input_doc_paths)
        _log.info(f"Starting to process {total_docs} documents")

        conv_results = self.convert_documents(input_doc_paths)
        success_count, failure_count = self.process_documents(conv_results=conv_results)
        elapsed_time = time.time() - start_time

        if failure_count > 0:
            error_message = (
                f"Failed converting {failure_count} out of {total_docs} documents."
            )
            failed_docs = "Paths of failed docs:\n" + "\n".join(
                str(path) for path in input_doc_paths
            )
            _log.error(error_message)
            _log.error(failed_docs)
            raise RuntimeError(error_message)

        _log.info(
            f"{'#' * 50}\nCompleted in {elapsed_time:.2f} seconds. Successfully converted {success_count}/{total_docs} documents.\n{'#' * 50}"
        )

    def parse_and_export_parallel(
        self,
        input_doc_paths: list[Path] = None,
        doc_dir: Path = None,
        optimal_workers: int = 10,
        chunk_size: int = None,
    ):
        """使用多进程分片并行解析 PDF 并导出 JSON。

        参数:
            input_doc_paths: PDF 路径列表；为 None 时从 doc_dir 枚举
            doc_dir: 含 *.pdf 的目录
            optimal_workers: 进程池 worker 数量，默认 10
            chunk_size: 每个子任务包含的 PDF 数，默认按 worker 自动均分

        返回:
            无
        """
        import multiprocessing
        from concurrent.futures import ProcessPoolExecutor, as_completed

        if input_doc_paths is None and doc_dir is not None:
            input_doc_paths = list(doc_dir.glob("*.pdf"))

        total_pdfs = len(input_doc_paths)
        _log.info(f"Starting parallel processing of {total_pdfs} documents")

        cpu_count = multiprocessing.cpu_count()

        if optimal_workers is None:
            optimal_workers = min(cpu_count, total_pdfs)

        if chunk_size is None:
            chunk_size = max(1, total_pdfs // optimal_workers)

        chunks = [
            input_doc_paths[i : i + chunk_size]
            for i in range(0, total_pdfs, chunk_size)
        ]

        start_time = time.time()
        processed_count = 0

        with ProcessPoolExecutor(max_workers=optimal_workers) as executor:
            futures = [
                executor.submit(
                    _process_chunk,
                    chunk,
                    self.pdf_backend,
                    self.output_dir,
                    self.num_threads,
                    self.metadata_lookup,
                    self.debug_data_path,
                )
                for chunk in chunks
            ]

            for future in as_completed(futures):
                try:
                    result = future.result()
                    processed_count += int(result.split()[1])
                    _log.info(
                        f"{'#' * 50}\n{result} ({processed_count}/{total_pdfs} total)\n{'#' * 50}"
                    )
                except Exception as e:
                    _log.error(f"Error processing chunk: {e!s}")
                    raise

        elapsed_time = time.time() - start_time
        _log.info(f"Parallel processing completed in {elapsed_time:.2f} seconds.")


class JsonReportProcessor:
    def __init__(self, metadata_lookup: dict = None, debug_data_path: Path = None):
        """初始化 JSON 报告组装器。

        参数:
            metadata_lookup: sha1 到公司元数据的字典，默认 None 表示空字典
            debug_data_path: 原始 Docling 字典调试输出目录，默认 None

        返回:
            无
        """
        self.metadata_lookup = metadata_lookup or {}
        self.debug_data_path = debug_data_path

    def assemble_report(self, conv_result, normalized_data=None):
        """将转换结果或规范化数据组装为统一 JSON 报告结构。

        参数:
            conv_result: Docling ConversionResult 对象
            normalized_data: 可选的已规范化文档字典；为 None 时从 conv_result 导出

        返回:
            含 metainfo、content、tables、pictures 的报告字典
        """
        data = (
            normalized_data
            if normalized_data is not None
            else conv_result.document.export_to_dict()
        )
        assembled_report = {}
        assembled_report["metainfo"] = self.assemble_metainfo(data)
        assembled_report["content"] = self.assemble_content(data)
        assembled_report["tables"] = self.assemble_tables(
            conv_result.document.tables, data
        )
        assembled_report["pictures"] = self.assemble_pictures(data)
        self.debug_data(data)
        return assembled_report

    def assemble_metainfo(self, data):
        """从文档 origin 与 CSV 查找表组装报告元信息。

        参数:
            data: Docling 文档字典

        返回:
            含 sha1、可选 company_name 的元信息字典
        """
        metainfo = {}
        if "sha1" in data["origin"]:
            metainfo["sha1"] = data["origin"]["sha1"]
        if self.metadata_lookup and metainfo.get("sha1") in self.metadata_lookup:
            csv_meta = self.metadata_lookup[metainfo["sha1"]]
            metainfo["company_name"] = csv_meta["company_name"]
        return metainfo

    def process_table(self, table_data):
        """表格处理占位方法（当前返回固定占位字符串）。

        参数:
            table_data: 表格原始数据

        返回:
            占位字符串 processed_table_content
        """
        return "processed_table_content"

    def debug_data(self, data):
        """若配置了调试目录则将原始文档字典写入 JSON 文件。

        参数:
            data: Docling 文档字典

        返回:
            无
        """
        if self.debug_data_path is None:
            return
        doc_name = data["name"]
        path = self.debug_data_path / f"{doc_name}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)

    def expand_groups(self, body_children, groups):
        """展开 body 中对 groups 的 $ref 引用为具体子块并附加组元数据。

        参数:
            body_children: document body 的子节点列表
            groups: 文档中的 groups 定义列表

        返回:
            展开后的 body 子节点列表
        """
        expanded_children = []

        for item in body_children:
            if isinstance(item, dict) and "$ref" in item:
                ref = item["$ref"]
                ref_type, ref_num = ref.split("/")[-2:]
                ref_num = int(ref_num)

                if ref_type == "groups":
                    group = groups[ref_num]
                    group_id = ref_num
                    group_name = group.get("name", "")
                    group_label = group.get("label", "")

                    for child in group["children"]:
                        child_copy = child.copy()
                        child_copy["group_id"] = group_id
                        child_copy["group_name"] = group_name
                        child_copy["group_label"] = group_label
                        expanded_children.append(child_copy)
                else:
                    expanded_children.append(item)
            else:
                expanded_children.append(item)

        return expanded_children

    def _process_text_reference(self, ref_num, data):
        """根据文本引用编号构建页面内容项字典。

        参数:
            ref_num: texts 数组中的引用索引
            data: 完整 Docling 文档字典

        返回:
            含 text、type、text_id 等字段的内容项字典
        """
        text_item = data["texts"][ref_num]
        item_type = text_item["label"]
        content_item = {
            "text": text_item.get("text", ""),
            "type": item_type,
            "text_id": ref_num,
        }

        orig_content = text_item.get("orig", "")
        if orig_content != text_item.get("text", ""):
            content_item["orig"] = orig_content

        if "enumerated" in text_item:
            content_item["enumerated"] = text_item["enumerated"]
        if "marker" in text_item:
            content_item["marker"] = text_item["marker"]

        return content_item

    def assemble_content(self, data):
        """按页聚合正文中的文本、表格与图片引用为 pages 列表。

        参数:
            data: Docling 文档字典

        返回:
            按页码排序的页面字典列表
        """
        pages = {}
        body_children = data["body"]["children"]
        groups = data.get("groups", [])
        expanded_body_children = self.expand_groups(body_children, groups)

        for item in expanded_body_children:
            if isinstance(item, dict) and "$ref" in item:
                ref = item["$ref"]
                ref_type, ref_num = ref.split("/")[-2:]
                ref_num = int(ref_num)

                if ref_type == "texts":
                    text_item = data["texts"][ref_num]
                    content_item = self._process_text_reference(ref_num, data)

                    if "group_id" in item:
                        content_item["group_id"] = item["group_id"]
                        content_item["group_name"] = item["group_name"]
                        content_item["group_label"] = item["group_label"]

                    if text_item.get("prov"):
                        page_num = text_item["prov"][0]["page_no"]

                        if page_num not in pages:
                            pages[page_num] = {
                                "page": page_num,
                                "content": [],
                                "page_dimensions": text_item["prov"][0].get("bbox", {}),
                            }

                        pages[page_num]["content"].append(content_item)

                elif ref_type == "tables":
                    table_item = data["tables"][ref_num]
                    content_item = {"type": "table", "table_id": ref_num}

                    if table_item.get("prov"):
                        page_num = table_item["prov"][0]["page_no"]

                        if page_num not in pages:
                            pages[page_num] = {
                                "page": page_num,
                                "content": [],
                                "page_dimensions": table_item["prov"][0].get(
                                    "bbox", {}
                                ),
                            }

                        pages[page_num]["content"].append(content_item)

                elif ref_type == "pictures":
                    picture_item = data["pictures"][ref_num]
                    content_item = {"type": "picture", "picture_id": ref_num}

                    if picture_item.get("prov"):
                        page_num = picture_item["prov"][0]["page_no"]

                        if page_num not in pages:
                            pages[page_num] = {
                                "page": page_num,
                                "content": [],
                                "page_dimensions": picture_item["prov"][0].get(
                                    "bbox", {}
                                ),
                            }

                        pages[page_num]["content"].append(content_item)

        sorted_pages = [pages[page_num] for page_num in sorted(pages.keys())]
        return sorted_pages

    def assemble_tables(self, tables, data):
        """将 Docling 表格对象列表组装为含 Markdown/HTML 的报告表格数组。

        参数:
            tables: ConversionResult.document.tables 列表
            data: Docling 文档字典（用于页码与网格尺寸）

        返回:
            表格信息字典列表
        """
        assembled_tables = []
        for i, table in enumerate(tables):
            table_json_obj = table.model_dump()
            table_md = self._table_to_md(table_json_obj)
            table_html = table.export_to_html()

            table_data = data["tables"][i]
            table_page_num = table_data["prov"][0]["page_no"]
            table_bbox = table_data["prov"][0]["bbox"]
            table_bbox = [
                table_bbox["l"],
                table_bbox["t"],
                table_bbox["r"],
                table_bbox["b"],
            ]

            nrows = table_data["data"]["num_rows"]
            ncols = table_data["data"]["num_cols"]

            ref_num = table_data["self_ref"].split("/")[-1]
            ref_num = int(ref_num)

            table_obj = {
                "table_id": ref_num,
                "page": table_page_num,
                "bbox": table_bbox,
                "#-rows": nrows,
                "#-cols": ncols,
                "markdown": table_md,
                "html": table_html,
                "json": table_json_obj,
            }
            assembled_tables.append(table_obj)
        return assembled_tables

    def _table_to_md(self, table):
        """将表格 JSON 网格渲染为 GitHub 风格 Markdown 表格字符串。

        参数:
            table: 含 data.grid 的表格 model_dump 字典

        返回:
            Markdown 表格文本
        """
        table_data = []
        for row in table["data"]["grid"]:
            table_row = [cell["text"] for cell in row]
            table_data.append(table_row)

        if len(table_data) > 1 and len(table_data[0]) > 0:
            try:
                md_table = tabulate(
                    table_data[1:], headers=table_data[0], tablefmt="github"
                )
            except ValueError:
                md_table = tabulate(
                    table_data[1:],
                    headers=table_data[0],
                    tablefmt="github",
                    disable_numparse=True,
                )
        else:
            md_table = tabulate(table_data, tablefmt="github")

        return md_table

    def assemble_pictures(self, data):
        """组装文档中所有图片的区域信息与附属文本子块。

        参数:
            data: Docling 文档字典

        返回:
            图片信息字典列表
        """
        assembled_pictures = []
        for i, picture in enumerate(data["pictures"]):
            children_list = self._process_picture_block(picture, data)

            ref_num = picture["self_ref"].split("/")[-1]
            ref_num = int(ref_num)

            picture_page_num = picture["prov"][0]["page_no"]
            picture_bbox = picture["prov"][0]["bbox"]
            picture_bbox = [
                picture_bbox["l"],
                picture_bbox["t"],
                picture_bbox["r"],
                picture_bbox["b"],
            ]

            picture_obj = {
                "picture_id": ref_num,
                "page": picture_page_num,
                "bbox": picture_bbox,
                "children": children_list,
            }
            assembled_pictures.append(picture_obj)
        return assembled_pictures

    def _process_picture_block(self, picture, data):
        """解析图片块内对 texts 的引用并收集子文本内容项。

        参数:
            picture: 图片节点字典
            data: 完整 Docling 文档字典

        返回:
            图片下属文本内容项列表
        """
        children_list = []

        for item in picture["children"]:
            if isinstance(item, dict) and "$ref" in item:
                ref = item["$ref"]
                ref_type, ref_num = ref.split("/")[-2:]
                ref_num = int(ref_num)

                if ref_type == "texts":
                    content_item = self._process_text_reference(ref_num, data)

                    children_list.append(content_item)

        return children_list

    def export_to_markdown(self, reports_dir: Path, output_dir: Path):
        """将目录下 JSON 报告导出为按页分隔的 Markdown（依赖 process_report）。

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
            report_name = report_data["metainfo"].get("sha1", "unknown")
            with open(output_dir / f"{report_name}.md", "w", encoding="utf-8") as f:
                f.write(document_text)
