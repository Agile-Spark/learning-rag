"""批量/单条问题的检索、答题与提交格式后处理。"""

import concurrent.futures
import json
import re
import threading
import time
from pathlib import Path

import pandas as pd
from tqdm import tqdm

from core.api_requests import APIProcessor
from core.retrieval import HybridRetriever, VectorRetriever


class QuestionsProcessor:
    def __init__(
        self,
        vector_db_dir: str | Path = "./vector_dbs",
        documents_dir: str | Path = "./documents",
        questions_file_path: str | Path | None = None,
        new_challenge_pipeline: bool = False,
        subset_path: str | Path | None = None,
        parent_document_retrieval: bool = False,
        llm_reranking: bool = False,
        llm_reranking_sample_size: int = 5,
        top_n_retrieval: int = 10,
        parallel_requests: int = 10,
        api_provider: str = "dashscope",
        answering_model: str = "qwen-turbo-latest",
        full_context: bool = False,
    ):
        """初始化问题处理器，配置检索、模型与并发参数。

        参数:
            vector_db_dir: 向量库目录，默认 ./vector_dbs
            documents_dir: 分块文档目录，默认 ./documents
            questions_file_path: 问题 JSON 路径，单问场景可为 None
            new_challenge_pipeline: 是否使用新挑战赛道字段格式，默认 False
            subset_path: 公司元数据 CSV 路径，可选
            parent_document_retrieval: 是否返回父文档页，默认 False
            llm_reranking: 是否启用 LLM 重排，默认 False
            llm_reranking_sample_size: 重排采样块数，默认 5
            top_n_retrieval: 检索返回条数，默认 10
            parallel_requests: 并行请求线程数，默认 10
            api_provider: API 提供方（openai、ibm、gemini、dashscope），默认 dashscope
            answering_model: 答题模型名称，默认 qwen-turbo-latest
            full_context: 是否使用公司全量上下文，默认 False

        返回:
            无
        """
        self.questions = self._load_questions(questions_file_path)
        self.documents_dir = Path(documents_dir)
        self.vector_db_dir = Path(vector_db_dir)
        self.subset_path = Path(subset_path) if subset_path else None

        self.new_challenge_pipeline = new_challenge_pipeline
        self.return_parent_pages = parent_document_retrieval
        self.llm_reranking = llm_reranking
        self.llm_reranking_sample_size = llm_reranking_sample_size
        self.top_n_retrieval = top_n_retrieval
        self.answering_model = answering_model
        self.parallel_requests = parallel_requests
        self.api_provider = api_provider
        self.openai_processor = APIProcessor(provider=api_provider)
        self.full_context = full_context

        self.answer_details = []
        self.detail_counter = 0
        self._lock = threading.Lock()

    def _load_questions(
        self, questions_file_path: str | Path | None
    ) -> list[dict[str, str]]:
        """从 JSON 文件加载问题列表。

        参数:
            questions_file_path: 问题文件路径；为 None 时返回空列表

        返回:
            问题字典列表
        """
        if questions_file_path is None:
            return []
        with open(questions_file_path, "r", encoding="utf-8") as file:
            return json.load(file)

    def _format_retrieval_results(self, retrieval_results) -> str:
        """将检索结果格式化为 RAG 上下文字符串。

        参数:
            retrieval_results: 含 page 与 text 的检索结果列表

        返回:
            拼接后的上下文字符串；无结果时返回空字符串
        """
        if not retrieval_results:
            return ""

        context_parts = []
        for result in retrieval_results:
            page_number = result["page"]
            text = result["text"]
            context_parts.append(
                f'Text retrieved from page {page_number}: \n"""\n{text}\n"""'
            )

        return "\n\n---\n\n".join(context_parts)

    def _extract_references(self, pages_list: list, company_name: str) -> list:
        """根据公司名与页码列表生成 PDF 引用信息。

        参数:
            pages_list: 1-based 页码列表
            company_name: 公司名称，用于在 subset 中查找 sha1

        返回:
            含 pdf_sha1 与 page_index 的引用字典列表
        """
        if self.subset_path is None:
            raise ValueError(
                "subset_path is required for new challenge pipeline when processing references."
            )
        # 优先尝试 utf-8，失败则尝试 gbk
        try:
            self.companies_df = pd.read_csv(self.subset_path, encoding="utf-8")
        except UnicodeDecodeError:
            print("警告：subset.csv 不是 utf-8 编码，自动尝试 gbk 编码...")
            self.companies_df = pd.read_csv(self.subset_path, encoding="gbk")

        matching_rows = self.companies_df[
            self.companies_df["company_name"] == company_name
        ]
        if matching_rows.empty:
            company_sha1 = ""
        else:
            company_sha1 = matching_rows.iloc[0]["sha1"]

        refs = []
        for page in pages_list:
            refs.append({"pdf_sha1": company_sha1, "page_index": page})
        return refs

    def _validate_page_references(
        self,
        claimed_pages: list,
        retrieval_results: list,
        min_pages: int = 2,
        max_pages: int = 8,
    ) -> list:
        """校验并修正 LLM 声称的引用页码。

        参数:
            claimed_pages: 模型给出的页码列表，可为 None
            retrieval_results: 实际检索结果列表
            min_pages: 至少保留的页码数，默认 2
            max_pages: 最多保留的页码数，默认 8

        返回:
            经去幻觉、补足与截断后的页码列表
        """
        if claimed_pages is None:
            claimed_pages = []

        retrieved_pages = [result["page"] for result in retrieval_results]

        validated_pages = [page for page in claimed_pages if page in retrieved_pages]

        if len(validated_pages) < len(claimed_pages):
            removed_pages = set(claimed_pages) - set(validated_pages)
            print(
                f"Warning: Removed {len(removed_pages)} hallucinated page references: {removed_pages}"
            )

        if len(validated_pages) < min_pages and retrieval_results:
            existing_pages = set(validated_pages)

            for result in retrieval_results:
                page = result["page"]
                if page not in existing_pages:
                    validated_pages.append(page)
                    existing_pages.add(page)

                    if len(validated_pages) >= min_pages:
                        break

        if len(validated_pages) > max_pages:
            print(
                f"Trimming references from {len(validated_pages)} to {max_pages} pages"
            )
            validated_pages = validated_pages[:max_pages]

        return validated_pages

    def get_answer_for_company(
        self, company_name: str, question: str, schema: str
    ) -> dict:
        """针对单个公司检索上下文并调用 LLM 生成答案。

        参数:
            company_name: 目标公司名称
            question: 问题文本
            schema: 答案结构类型（name、number 等）

        返回:
            含推理字段与 final_answer 的答案字典
        """
        t0 = time.time()
        if self.llm_reranking:
            retriever = HybridRetriever(
                vector_db_dir=self.vector_db_dir, documents_dir=self.documents_dir
            )
        else:
            retriever = VectorRetriever(
                vector_db_dir=self.vector_db_dir, documents_dir=self.documents_dir
            )
        t1 = time.time()
        print(f"[计时] [get_answer_for_company] 检索器初始化耗时: {t1 - t0:.2f} 秒")
        if self.full_context:
            retrieval_results = retriever.retrieve_all(company_name)
        else:
            t2 = time.time()
            retrieval_results = retriever.retrieve_by_company_name(
                company_name=company_name,
                query=question,
                llm_reranking_sample_size=self.llm_reranking_sample_size,
                top_n=self.top_n_retrieval,
                return_parent_pages=self.return_parent_pages,
            )
            t3 = time.time()
            print(f"[计时] [get_answer_for_company] 检索耗时: {t3 - t2:.2f} 秒")
        if not retrieval_results:
            raise ValueError("No relevant context found")
        t4 = time.time()
        rag_context = self._format_retrieval_results(retrieval_results)
        t5 = time.time()
        print(f"[计时] [get_answer_for_company] 构建rag_context耗时: {t5 - t4:.2f} 秒")
        answer_dict = self.openai_processor.get_answer_from_rag_context(
            question=question,
            rag_context=rag_context,
            schema=schema,
            model=self.answering_model,
        )
        t6 = time.time()
        print(f"[计时] [get_answer_for_company] LLM调用耗时: {t6 - t5:.2f} 秒")
        self.response_data = self.openai_processor.response_data
        if self.new_challenge_pipeline:
            pages = answer_dict.get("relevant_pages", [])
            validated_pages = self._validate_page_references(pages, retrieval_results)
            answer_dict["relevant_pages"] = validated_pages
            answer_dict["references"] = self._extract_references(
                validated_pages, company_name
            )
        print(f"[计时] [get_answer_for_company] 总耗时: {t6 - t0:.2f} 秒")
        return answer_dict

    def _extract_companies_from_subset(self, question_text: str) -> list[str]:
        """从问题文本中匹配 subset 内出现的公司名。

        参数:
            question_text: 原始问题文本

        返回:
            按匹配顺序得到的公司名称列表
        """
        if not hasattr(self, "companies_df"):
            if self.subset_path is None:
                raise ValueError(
                    "subset_path must be provided to use subset extraction"
                )
            # 优先尝试 utf-8，失败则尝试 gbk
            try:
                self.companies_df = pd.read_csv(self.subset_path, encoding="utf-8")
            except UnicodeDecodeError:
                print("警告：subset.csv 不是 utf-8 编码，自动尝试 gbk 编码...")
                self.companies_df = pd.read_csv(self.subset_path, encoding="gbk")

        found_companies = []
        company_names = sorted(
            self.companies_df["company_name"].unique(), key=len, reverse=True
        )

        for company in company_names:
            if company in question_text:
                found_companies.append(company)
                question_text = question_text.replace(company, "")

        return found_companies

    def process_question(self, question: str, schema: str):
        """处理单条问题，单公司直接答题或多公司走比较流程。

        参数:
            question: 问题文本
            schema: 答案结构类型

        返回:
            单公司或多公司比较后的答案字典
        """
        if self.new_challenge_pipeline:
            extracted_companies = self._extract_companies_from_subset(question)
        else:
            extracted_companies = re.findall(r'"([^"]*)"', question)

        if len(extracted_companies) == 0:
            raise ValueError("No company name found in the question.")

        if len(extracted_companies) == 1:
            company_name = extracted_companies[0]
            answer_dict = self.get_answer_for_company(
                company_name=company_name, question=question, schema=schema
            )
            return answer_dict
        else:
            return self.process_comparative_question(
                question, extracted_companies, schema
            )

    def _create_answer_detail_ref(self, answer_dict: dict, question_index: int) -> str:
        """写入答案详情并返回 JSON 引用路径。

        参数:
            answer_dict: 含推理与页码等字段的答案字典
            question_index: 问题在批次中的索引

        返回:
            形如 #/answer_details/{index} 的引用字符串
        """
        ref_id = f"#/answer_details/{question_index}"
        with self._lock:
            self.answer_details[question_index] = {
                "step_by_step_analysis": answer_dict["step_by_step_analysis"],
                "reasoning_summary": answer_dict["reasoning_summary"],
                "relevant_pages": answer_dict["relevant_pages"],
                "response_data": self.response_data,
                "self": ref_id,
            }
        return ref_id

    def _calculate_statistics(
        self, processed_questions: list[dict], print_stats: bool = False
    ) -> dict:
        """统计批量问答的成功、错误与 N/A 数量。

        参数:
            processed_questions: 已处理的问题结果列表
            print_stats: 是否打印统计摘要，默认 False

        返回:
            含 total_questions、error_count、na_count、success_count 的字典
        """
        total_questions = len(processed_questions)
        error_count = sum(1 for q in processed_questions if "error" in q)
        na_count = sum(
            1
            for q in processed_questions
            if (q.get("value") if "value" in q else q.get("answer")) == "N/A"
        )
        success_count = total_questions - error_count - na_count
        if print_stats:
            print("\nFinal Processing Statistics:")
            print(f"Total questions: {total_questions}")
            print(
                f"Errors: {error_count} ({(error_count / total_questions) * 100:.1f}%)"
            )
            print(
                f"N/A answers: {na_count} ({(na_count / total_questions) * 100:.1f}%)"
            )
            print(
                f"Successfully answered: {success_count} ({(success_count / total_questions) * 100:.1f}%)\n"
            )

        return {
            "total_questions": total_questions,
            "error_count": error_count,
            "na_count": na_count,
            "success_count": success_count,
        }

    def process_questions_list(
        self,
        questions_list: list[dict],
        output_path: str = None,
        submission_file: bool = False,
        pipeline_details: str = "",
    ) -> dict:
        """批量处理问题列表，支持并行与进度落盘。

        参数:
            questions_list: 待处理的问题字典列表
            output_path: 结果输出路径，可选
            submission_file: 是否同时写出提交格式文件，默认 False
            pipeline_details: 写入提交文件的流水线说明，默认空字符串

        返回:
            含 questions、answer_details、statistics 的结果字典
        """
        total_questions = len(questions_list)
        questions_with_index = [
            {**q, "_question_index": i} for i, q in enumerate(questions_list)
        ]
        self.answer_details = [None] * total_questions
        processed_questions = []
        parallel_threads = self.parallel_requests

        if parallel_threads <= 1:
            for question_data in tqdm(
                questions_with_index, desc="Processing questions"
            ):
                processed_question = self._process_single_question(question_data)
                processed_questions.append(processed_question)
                if output_path:
                    self._save_progress(
                        processed_questions,
                        output_path,
                        submission_file=submission_file,
                        pipeline_details=pipeline_details,
                    )
        else:
            with tqdm(total=total_questions, desc="Processing questions") as pbar:
                for i in range(0, total_questions, parallel_threads):
                    batch = questions_with_index[i : i + parallel_threads]
                    with concurrent.futures.ThreadPoolExecutor(
                        max_workers=parallel_threads
                    ) as executor:
                        batch_results = list(
                            executor.map(self._process_single_question, batch)
                        )
                    processed_questions.extend(batch_results)

                    if output_path:
                        self._save_progress(
                            processed_questions,
                            output_path,
                            submission_file=submission_file,
                            pipeline_details=pipeline_details,
                        )
                    pbar.update(len(batch_results))

        statistics = self._calculate_statistics(processed_questions, print_stats=True)

        return {
            "questions": processed_questions,
            "answer_details": self.answer_details,
            "statistics": statistics,
        }

    def _process_single_question(self, question_data: dict) -> dict:
        """处理带索引的单条问题并封装标准输出结构。

        参数:
            question_data: 含 _question_index 及问题字段的字典

        返回:
            符合当前 pipeline 模式的问题结果字典
        """
        question_index = question_data.get("_question_index", 0)

        if self.new_challenge_pipeline:
            question_text = question_data.get("text")
            schema = question_data.get("kind")
        else:
            question_text = question_data.get("question")
            schema = question_data.get("schema")
        try:
            answer_dict = self.process_question(question_text, schema)

            if "error" in answer_dict:
                detail_ref = self._create_answer_detail_ref(
                    {
                        "step_by_step_analysis": None,
                        "reasoning_summary": None,
                        "relevant_pages": None,
                    },
                    question_index,
                )
                if self.new_challenge_pipeline:
                    return {
                        "question_text": question_text,
                        "kind": schema,
                        "value": None,
                        "references": [],
                        "error": answer_dict["error"],
                        "answer_details": {"$ref": detail_ref},
                    }
                else:
                    return {
                        "question": question_text,
                        "schema": schema,
                        "answer": None,
                        "error": answer_dict["error"],
                        "answer_details": {"$ref": detail_ref},
                    }
            detail_ref = self._create_answer_detail_ref(answer_dict, question_index)
            if self.new_challenge_pipeline:
                return {
                    "question_text": question_text,
                    "kind": schema,
                    "value": answer_dict.get("final_answer"),
                    "references": answer_dict.get("references", []),
                    "answer_details": {"$ref": detail_ref},
                }
            else:
                return {
                    "question": question_text,
                    "schema": schema,
                    "answer": answer_dict.get("final_answer"),
                    "answer_details": {"$ref": detail_ref},
                }
        except Exception as err:
            return self._handle_processing_error(
                question_text, schema, err, question_index
            )

    def _handle_processing_error(
        self, question_text: str, schema: str, err: Exception, question_index: int
    ) -> dict:
        """捕获单问异常并写入详情与错误结果。

        参数:
            question_text: 出问题的问题文本
            schema: 问题类型或 schema 字段
            err: 触发的异常对象
            question_index: 问题索引

        返回:
            含 error 与 answer_details 引用的问题结果字典
        """
        import traceback

        error_message = str(err)
        tb = traceback.format_exc()
        error_ref = f"#/answer_details/{question_index}"
        error_detail = {"error_traceback": tb, "self": error_ref}

        with self._lock:
            self.answer_details[question_index] = error_detail

        print(f"Error encountered processing question: {question_text}")
        print(f"Error type: {type(err).__name__}")
        print(f"Error message: {error_message}")
        print(f"Full traceback:\n{tb}\n")

        if self.new_challenge_pipeline:
            return {
                "question_text": question_text,
                "kind": schema,
                "value": None,
                "references": [],
                "error": f"{type(err).__name__}: {error_message}",
                "answer_details": {"$ref": error_ref},
            }
        else:
            return {
                "question": question_text,
                "schema": schema,
                "answer": None,
                "error": f"{type(err).__name__}: {error_message}",
                "answer_details": {"$ref": error_ref},
            }

    def _post_process_submission_answers(
        self, processed_questions: list[dict]
    ) -> list[dict]:
        """将内部结果转换为比赛提交所需的答案格式。

        参数:
            processed_questions: 批量处理后的原始结果列表

        返回:
            符合提交 schema 的答案字典列表
        """
        submission_answers = []

        for q in processed_questions:
            question_text = q.get("question_text") or q.get("question")
            kind = q.get("kind") or q.get("schema")
            value = (
                "N/A"
                if "error" in q
                else (q.get("value") if "value" in q else q.get("answer"))
            )
            references = q.get("references", [])

            answer_details_ref = q.get("answer_details", {}).get("$ref", "")
            step_by_step_analysis = None
            if answer_details_ref and answer_details_ref.startswith(
                "#/answer_details/"
            ):
                try:
                    index = int(answer_details_ref.split("/")[-1])
                    if (
                        0 <= index < len(self.answer_details)
                        and self.answer_details[index]
                    ):
                        step_by_step_analysis = self.answer_details[index].get(
                            "step_by_step_analysis"
                        )
                except (ValueError, IndexError):
                    pass

            if value == "N/A":
                references = []
            else:
                # 提交要求 0-based 页码；内部调试沿用 1-based
                references = [
                    {"pdf_sha1": ref["pdf_sha1"], "page_index": ref["page_index"] - 1}
                    for ref in references
                ]

            submission_answer = {
                "question_text": question_text,
                "kind": kind,
                "value": value,
                "references": references,
            }

            if step_by_step_analysis:
                submission_answer["reasoning_process"] = step_by_step_analysis

            submission_answers.append(submission_answer)

        return submission_answers

    def _save_progress(
        self,
        processed_questions: list[dict],
        output_path: str | None,
        submission_file: bool = False,
        pipeline_details: str = "",
    ):
        """将当前进度写入调试 JSON 及可选提交文件。

        参数:
            processed_questions: 已处理的问题结果列表
            output_path: 主输出路径；为 None 时不写入
            submission_file: 是否写出提交格式，默认 False
            pipeline_details: 提交文件中的流水线描述，默认空字符串

        返回:
            无
        """
        if output_path:
            statistics = self._calculate_statistics(processed_questions)

            result = {
                "questions": processed_questions,
                "answer_details": self.answer_details,
                "statistics": statistics,
            }
            output_file = Path(output_path)
            debug_file = output_file.with_name(
                output_file.stem + "_debug" + output_file.suffix
            )
            with open(debug_file, "w", encoding="utf-8") as file:
                json.dump(result, file, ensure_ascii=False, indent=2)

            if submission_file:
                submission_answers = self._post_process_submission_answers(
                    processed_questions
                )
                submission = {
                    "answers": submission_answers,
                    "details": pipeline_details,
                }
                with open(output_file, "w", encoding="utf-8") as file:
                    json.dump(submission, file, ensure_ascii=False, indent=2)

    def process_all_questions(
        self,
        output_path: str = "questions_with_answers.json",
        submission_file: bool = False,
        pipeline_details: str = "",
    ):
        """处理初始化时加载的全部问题。

        参数:
            output_path: 结果输出路径，默认 questions_with_answers.json
            submission_file: 是否生成提交文件，默认 False
            pipeline_details: 提交说明文本，默认空字符串

        返回:
            process_questions_list 的完整结果字典
        """
        result = self.process_questions_list(
            self.questions,
            output_path,
            submission_file=submission_file,
            pipeline_details=pipeline_details,
        )
        return result

    def process_comparative_question(
        self, question: str, companies: list[str], schema: str
    ) -> dict:
        """处理多公司比较题：拆问、并行单公司答题再综合结论。

        参数:
            question: 原始比较问题文本
            companies: 参与比较的公司名列表
            schema: 单公司子问题使用的答案类型（内部子问固定 number）

        返回:
            含最终比较结论与合并引用的答案字典
        """
        rephrased_questions = self.openai_processor.get_rephrased_questions(
            original_question=question, companies=companies
        )

        individual_answers = {}
        aggregated_references = []

        def process_company_question(company: str) -> tuple[str, dict]:
            """处理单个公司的子问题并返回答案元组。

            参数:
                company: 公司名称

            返回:
                (公司名称, 该公司答案字典) 元组
            """
            sub_question = rephrased_questions.get(company)
            if not sub_question:
                raise ValueError(
                    f"Could not generate sub-question for company: {company}"
                )

            answer_dict = self.get_answer_for_company(
                company_name=company, question=sub_question, schema="number"
            )
            return company, answer_dict

        with concurrent.futures.ThreadPoolExecutor() as executor:
            future_to_company = {
                executor.submit(process_company_question, company): company
                for company in companies
            }

            for future in concurrent.futures.as_completed(future_to_company):
                try:
                    company, answer_dict = future.result()
                    individual_answers[company] = answer_dict

                    company_references = answer_dict.get("references", [])
                    aggregated_references.extend(company_references)
                except Exception as e:
                    company = future_to_company[future]
                    print(f"Error processing company {company}: {e!s}")
                    raise

        unique_refs = {}
        for ref in aggregated_references:
            key = (ref.get("pdf_sha1"), ref.get("page_index"))
            unique_refs[key] = ref
        aggregated_references = list(unique_refs.values())

        comparative_answer = self.openai_processor.get_answer_from_rag_context(
            question=question,
            rag_context=individual_answers,
            schema="comparative",
            model=self.answering_model,
        )
        self.response_data = self.openai_processor.response_data

        comparative_answer["references"] = aggregated_references
        return comparative_answer

    def process_single_question(self, question: str, kind: str = "string"):
        """对单条问题执行检索增强推理（含多公司分支）。

        参数:
            question: 问题文本
            kind: 答案类型，默认 string

        返回:
            结构化答案字典
        """
        t0 = time.time()
        print("[计时] [单问] 开始公司名抽取 ...")
        if self.new_challenge_pipeline:
            extracted_companies = self._extract_companies_from_subset(question)
        else:
            extracted_companies = re.findall(r'"([^"]*)"', question)
        t1 = time.time()
        print(f"[计时] [单问] 公司名抽取耗时: {t1 - t0:.2f} 秒")
        if len(extracted_companies) == 0:
            raise ValueError("No company name found in the question.")
        if len(extracted_companies) == 1:
            company_name = extracted_companies[0]
            print("[计时] [单问] 开始检索与LLM推理 ...")
            t2 = time.time()
            answer_dict = self.get_answer_for_company(
                company_name=company_name, question=question, schema=kind
            )
            t3 = time.time()
            print(f"[计时] [单问] 检索+LLM推理耗时: {t3 - t2:.2f} 秒")
            print(f"[计时] [单问] 总耗时: {t3 - t0:.2f} 秒")
            return answer_dict
        else:
            print("[计时] [单问] 开始多公司比较 ...")
            t2 = time.time()
            answer_dict = self.process_comparative_question(
                question, extracted_companies, kind
            )
            t3 = time.time()
            print(f"[计时] [单问] 多公司比较耗时: {t3 - t2:.2f} 秒")
            print(f"[计时] [单问] 总耗时: {t3 - t0:.2f} 秒")
            return answer_dict
