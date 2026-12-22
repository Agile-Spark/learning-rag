"""企业知识库 RAG 端到端流水线：解析、分块、索引与问答。"""

import json
import logging
import os
import shutil
import time
from dataclasses import dataclass
from pathlib import Path

import pandas as pd
from pyprojroot import here

from core import pdf_mineru
from core.ingestion import BM25Ingestor, VectorDBIngestor
from core.pdf_parsing import PDFParser
from core.questions_processing import QuestionsProcessor
from core.text_splitter import TextSplitter


@dataclass
class PipelineConfig:
    def __init__(
        self,
        root_path: Path,
        subset_name: str = "subset.csv",
        questions_file_name: str = "questions.json",
        pdf_reports_dir_name: str = "pdf_reports",
        serialized: bool = False,
        config_suffix: str = "",
    ):
        """初始化 RAG 流水线所需的各类路径与目录配置。

        参数:
            root_path: 数据集根目录
            subset_name: 子集元数据 CSV 文件名，默认 subset.csv
            questions_file_name: 问题 JSON 文件名，默认 questions.json
            pdf_reports_dir_name: PDF 报告存放目录名，默认 pdf_reports
            serialized: 是否启用表格序列化后缀的目录命名，默认 False
            config_suffix: 答案输出文件名后缀，默认空字符串

        返回:
            无
        """
        self.root_path = root_path
        suffix = "_ser_tab" if serialized else ""

        self.subset_path = root_path / subset_name
        self.questions_file_path = root_path / questions_file_name
        self.pdf_reports_dir = root_path / pdf_reports_dir_name

        self.answers_file_path = root_path / f"answers{config_suffix}.json"
        self.debug_data_path = root_path / "debug_data"
        self.databases_path = root_path / f"databases{suffix}"

        self.vector_db_dir = self.databases_path / "vector_dbs"
        self.documents_dir = self.databases_path / "chunked_reports"
        self.bm25_db_path = self.databases_path / "bm25_dbs"

        # self.parsed_reports_dirname = "01_parsed_reports"
        # self.parsed_reports_debug_dirname = "01_parsed_reports_debug"
        # self.merged_reports_dirname = f"02_merged_reports{suffix}"
        self.reports_markdown_dirname = f"03_reports_markdown{suffix}"

        # self.parsed_reports_path = self.debug_data_path / self.parsed_reports_dirname
        # self.parsed_reports_debug_path = self.debug_data_path / self.parsed_reports_debug_dirname
        # self.merged_reports_path = self.debug_data_path / self.merged_reports_dirname
        self.reports_markdown_path = (
            self.debug_data_path / self.reports_markdown_dirname
        )


@dataclass
class RunConfig:
    use_serialized_tables: bool = False
    parent_document_retrieval: bool = False
    use_vector_dbs: bool = True
    use_bm25_db: bool = False
    llm_reranking: bool = False
    llm_reranking_sample_size: int = 30
    top_n_retrieval: int = 10
    parallel_requests: int = 1  # 限制并行数，避免超出 Qwen-Turbo QPM/TPM 配额
    pipeline_details: str = ""
    submission_file: bool = True
    full_context: bool = False
    api_provider: str = "dashscope"
    answering_model: str = "qwen-turbo-latest"
    config_suffix: str = ""


class Pipeline:
    def __init__(
        self,
        root_path: Path,
        subset_name: str = "subset.csv",
        questions_file_name: str = "questions.json",
        pdf_reports_dir_name: str = "pdf_reports",
        run_config: RunConfig = RunConfig(),
    ):
        """初始化 RAG 主流程并准备路径与问题数据。

        参数:
            root_path: 数据集根目录
            subset_name: 子集元数据 CSV 文件名，默认 subset.csv
            questions_file_name: 问题 JSON 文件名，默认 questions.json
            pdf_reports_dir_name: PDF 报告目录名，默认 pdf_reports
            run_config: 运行配置，默认 RunConfig()

        返回:
            无
        """
        self.run_config = run_config
        self.paths = self._initialize_paths(
            root_path, subset_name, questions_file_name, pdf_reports_dir_name
        )
        self._convert_json_to_csv_if_needed()

    def _initialize_paths(
        self,
        root_path: Path,
        subset_name: str,
        questions_file_name: str,
        pdf_reports_dir_name: str,
    ) -> PipelineConfig:
        """根据运行配置构建 PipelineConfig 路径对象。

        参数:
            root_path: 数据集根目录
            subset_name: 子集 CSV 文件名
            questions_file_name: 问题 JSON 文件名
            pdf_reports_dir_name: PDF 报告目录名

        返回:
            包含各类输入输出路径的 PipelineConfig 实例
        """
        return PipelineConfig(
            root_path=root_path,
            subset_name=subset_name,
            questions_file_name=questions_file_name,
            pdf_reports_dir_name=pdf_reports_dir_name,
            serialized=self.run_config.use_serialized_tables,
            config_suffix=self.run_config.config_suffix,
        )

    def _convert_json_to_csv_if_needed(self):
        """在仅有 subset.json 时自动转换为 subset.csv。"""
        json_path = self.paths.root_path / "subset.json"
        csv_path = self.paths.root_path / "subset.csv"

        if json_path.exists() and not csv_path.exists():
            try:
                with open(json_path, "r") as f:
                    data = json.load(f)

                df = pd.DataFrame(data)

                df.to_csv(csv_path, index=False)

            except Exception as e:
                print(f"Error converting JSON to CSV: {e!s}")

    @staticmethod
    def download_docling_models():
        """预下载 Docling 解析所需模型，避免首次运行联网拉取。"""
        logging.basicConfig(level=logging.DEBUG)
        parser = PDFParser(output_dir=here())
        parser.parse_and_export(
            input_doc_paths=[Path(__file__).resolve().parent / "dummy_report.pdf"]
        )

    def parse_pdf_reports_parallel(self, chunk_size: int = 2, max_workers: int = 10):
        """多进程并行解析 PDF 报告并导出结构化结果。

        参数:
            chunk_size: 每个 worker 批次处理的 PDF 数量，默认 2
            max_workers: 最大并发 worker 数，默认 10

        返回:
            无
        """
        logging.basicConfig(level=logging.DEBUG)

        pdf_parser = PDFParser(
            output_dir=self.paths.parsed_reports_path,
            csv_metadata_path=self.paths.subset_path,
        )
        pdf_parser.debug_data_path = self.paths.parsed_reports_debug_path

        input_doc_paths = list(self.paths.pdf_reports_dir.glob("*.pdf"))

        pdf_parser.parse_and_export_parallel(
            input_doc_paths=input_doc_paths,
            optimal_workers=max_workers,
            chunk_size=chunk_size,
        )
        print(f"PDF reports parsed and saved to {self.paths.parsed_reports_path}")

    def export_reports_to_markdown(self, file_name):
        """调用 MinerU 将指定 PDF 转为 Markdown 并写入报告目录。

        参数:
            file_name: PDF 文件名（含扩展名）

        返回:
            无
        """
        print(f"开始处理: {file_name}")
        task_id = pdf_mineru.get_task_id(file_name)
        print(f"task_id: {task_id}")
        pdf_mineru.get_result(task_id)

        extract_dir = f"{task_id}"
        md_path = os.path.join(extract_dir, "full.md")
        if not os.path.exists(md_path):
            print(f"未找到 markdown 文件: {md_path}")
            return
        os.makedirs(self.paths.reports_markdown_path, exist_ok=True)
        base_name = os.path.splitext(file_name)[0]
        target_path = os.path.join(self.paths.reports_markdown_path, f"{base_name}.md")
        shutil.move(md_path, target_path)
        print(f"已将 {md_path} 移动到 {target_path}")

    def chunk_reports(self, include_serialized_tables: bool = False):
        """将 Markdown 报告切分为检索用文本块并落盘。

        参数:
            include_serialized_tables: 保留参数，当前未在实现中使用，默认 False

        返回:
            无
        """
        text_splitter = TextSplitter()
        print(f"开始分割 {self.paths.reports_markdown_path} 目录下的 markdown 文件...")
        text_splitter.split_markdown_reports(
            all_md_dir=self.paths.reports_markdown_path,
            output_dir=self.paths.documents_dir,
            subset_csv=self.paths.subset_path,
        )
        print(f"分割完成，结果已保存到 {self.paths.documents_dir}")

    def create_vector_dbs(self):
        """基于分块报告构建并保存向量数据库。"""
        input_dir = self.paths.documents_dir
        output_dir = self.paths.vector_db_dir

        vdb_ingestor = VectorDBIngestor()
        vdb_ingestor.process_reports(input_dir, output_dir)
        print(f"Vector databases created in {output_dir}")

    def create_bm25_db(self):
        """基于分块报告构建并保存 BM25 检索库。"""
        input_dir = self.paths.documents_dir
        output_file = self.paths.bm25_db_path

        bm25_ingestor = BM25Ingestor()
        bm25_ingestor.process_reports(input_dir, output_file)
        print(f"BM25 database created at {output_file}")

    def parse_pdf_reports(
        self, parallel: bool = True, chunk_size: int = 2, max_workers: int = 10
    ):
        """解析 PDF 报告，可按配置走并行流程。

        参数:
            parallel: 是否使用并行解析，默认 True
            chunk_size: 并行时每批 PDF 数量，默认 2
            max_workers: 并行最大 worker 数，默认 10

        返回:
            无
        """
        if parallel:
            self.parse_pdf_reports_parallel(
                chunk_size=chunk_size, max_workers=max_workers
            )

    def process_parsed_reports(self):
        """对已解析报告执行分块并创建向量库。"""
        print("开始处理报告流程...")

        print("步骤1：报告分块...")
        self.chunk_reports()

        print("步骤2：创建向量数据库...")
        self.create_vector_dbs()

        print("报告处理流程已成功完成！")

    def _get_next_available_filename(self, base_path: Path) -> Path:
        """在目标文件已存在时生成带递增编号的新路径。

        参数:
            base_path: 期望使用的原始文件路径

        返回:
            可用且不冲突的文件路径
        """
        if not base_path.exists():
            return base_path

        stem = base_path.stem
        suffix = base_path.suffix
        parent = base_path.parent

        counter = 1
        while True:
            new_filename = f"{stem}_{counter:02d}{suffix}"
            new_path = parent / new_filename

            if not new_path.exists():
                return new_path
            counter += 1

    def process_questions(self):
        """批量处理问题文件并保存答案与调试输出。"""
        processor = QuestionsProcessor(
            vector_db_dir=self.paths.vector_db_dir,
            documents_dir=self.paths.documents_dir,
            questions_file_path=self.paths.questions_file_path,
            new_challenge_pipeline=True,
            subset_path=self.paths.subset_path,
            parent_document_retrieval=self.run_config.parent_document_retrieval,
            llm_reranking=self.run_config.llm_reranking,
            llm_reranking_sample_size=self.run_config.llm_reranking_sample_size,
            top_n_retrieval=self.run_config.top_n_retrieval,
            parallel_requests=self.run_config.parallel_requests,
            api_provider=self.run_config.api_provider,
            answering_model=self.run_config.answering_model,
            full_context=self.run_config.full_context,
        )

        output_path = self._get_next_available_filename(self.paths.answers_file_path)

        _ = processor.process_all_questions(
            output_path=output_path,
            submission_file=self.run_config.submission_file,
            pipeline_details=self.run_config.pipeline_details,
        )
        print(f"Answers saved to {output_path}")

    def answer_single_question(self, question: str, kind: str = "string"):
        """对单条问题进行检索增强推理并返回结构化答案。

        参数:
            question: 自然语言问题文本
            kind: 答案类型（如 string、number、boolean、names），默认 string

        返回:
            含推理过程与 final_answer 等字段的字典
        """
        t0 = time.time()
        print("[计时] 开始初始化 QuestionsProcessor ...")
        processor = QuestionsProcessor(
            vector_db_dir=self.paths.vector_db_dir,
            documents_dir=self.paths.documents_dir,
            questions_file_path=None,
            new_challenge_pipeline=True,
            subset_path=self.paths.subset_path,
            parent_document_retrieval=self.run_config.parent_document_retrieval,
            llm_reranking=self.run_config.llm_reranking,
            llm_reranking_sample_size=self.run_config.llm_reranking_sample_size,
            top_n_retrieval=self.run_config.top_n_retrieval,
            parallel_requests=1,
            api_provider=self.run_config.api_provider,
            answering_model=self.run_config.answering_model,
            full_context=self.run_config.full_context,
        )
        t1 = time.time()
        print(f"[计时] QuestionsProcessor 初始化耗时: {t1 - t0:.2f} 秒")
        print("[计时] 开始调用 process_single_question ...")
        answer = processor.process_single_question(question, kind=kind)
        t2 = time.time()
        print(f"[计时] process_single_question 推理耗时: {t2 - t1:.2f} 秒")
        print(f"[计时] answer_single_question 总耗时: {t2 - t0:.2f} 秒")
        return answer


preprocess_configs = {
    "ser_tab": RunConfig(use_serialized_tables=True),
    "no_ser_tab": RunConfig(use_serialized_tables=False),
}

base_config = RunConfig(
    parallel_requests=10,
    submission_file=True,
    pipeline_details="Custom pdf parsing + vDB + Router + SO CoT; llm = GPT-4o-mini",
    config_suffix="_base",
)

parent_document_retrieval_config = RunConfig(
    parent_document_retrieval=True,
    parallel_requests=20,
    submission_file=True,
    pipeline_details="Custom pdf parsing + vDB + Router + Parent Document Retrieval + SO CoT; llm = GPT-4o",
    answering_model="gpt-4o-2024-08-06",
    config_suffix="_pdr",
)

max_config = RunConfig(
    use_serialized_tables=False,
    parent_document_retrieval=True,
    llm_reranking=True,
    parallel_requests=4,
    submission_file=True,
    pipeline_details="Custom pdf parsing + vDB + Router + Parent Document Retrieval + reranking + SO CoT; llm = qwen-turbo",
    answering_model="qwen-turbo-latest",
    config_suffix="_qwen_turbo",
)


configs = {
    "base": base_config,
    "pdr": parent_document_retrieval_config,
    "max": max_config,
}


if __name__ == "__main__":
    root_path = here() / "data" / "stock_data"
    print("root_path:", root_path)
    pipeline = Pipeline(root_path, run_config=max_config)

    print("4. 将pdf转化为纯markdown文本")
    # pipeline.export_reports_to_markdown('【财报】中芯国际：中芯国际2024年年度报告.pdf')

    print("5. 将规整后报告分块，便于后续向量化，输出到 databases/chunked_reports")
    pipeline.chunk_reports()

    print("6. 从分块报告创建向量数据库，输出到 databases/vector_dbs")
    pipeline.create_vector_dbs()

    print("7. 处理问题并生成答案，具体逻辑取决于 run_config")
    pipeline.process_questions()

    print("完成")
