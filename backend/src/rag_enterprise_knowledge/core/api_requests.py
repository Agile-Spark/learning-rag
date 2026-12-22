"""多厂商 LLM API 封装、RAG 答题与异步结构化批处理。"""

import asyncio
import json
import os
from typing import Literal

import dashscope
import google.generativeai as genai
import requests
import tiktoken
from dotenv import load_dotenv
from json_repair import repair_json
from openai import OpenAI
from openai.lib._parsing import type_to_response_format_param
from pydantic import BaseModel
from tenacity import retry, stop_after_attempt, wait_fixed

from core import prompts
from core.api_request_parallel_processor import process_api_requests_from_file


class BaseOpenaiProcessor:
    def __init__(self):
        """初始化 OpenAI 客户端与默认模型配置。
        """
        self.llm = self.set_up_llm()
        self.default_model = "gpt-4o-2024-08-06"

    def set_up_llm(self):
        """从环境变量加载密钥并创建 OpenAI 客户端。

        参数:
            无

        返回:
            配置好的 OpenAI 客户端实例
        """
        load_dotenv()
        llm = OpenAI(api_key=os.getenv("OPENAI_API_KEY"), timeout=None, max_retries=2)
        return llm

    def send_message(
        self,
        model=None,
        temperature=0.5,
        seed=None,  # For deterministic ouptputs
        system_content="You are a helpful assistant.",
        human_content="Hello!",
        is_structured=False,
        response_format=None,
    ):
        """向 OpenAI 发送对话请求，支持结构化解析。

        参数:
            model: 模型名称，默认使用 default_model
            temperature: 采样温度，默认 0.5
            seed: 随机种子，用于确定性输出，可选
            system_content: 系统提示词，默认通用助手
            human_content: 用户消息内容，默认 Hello!
            is_structured: 是否按 response_format 解析，默认 False
            response_format: 结构化输出对应的 Pydantic 模型，可选

        返回:
            文本字符串或解析后的字典
        """
        if model is None:
            model = self.default_model
        params = {
            "model": model,
            "seed": seed,
            "messages": [
                {"role": "system", "content": system_content},
                {"role": "user", "content": human_content},
            ],
        }

        # 部分模型不支持temperature
        if "o3-mini" not in model:
            params["temperature"] = temperature

        if not is_structured:
            completion = self.llm.chat.completions.create(**params)
            content = completion.choices[0].message.content

        elif is_structured:
            params["response_format"] = response_format
            completion = self.llm.beta.chat.completions.parse(**params)

            response = completion.choices[0].message.parsed
            content = response.dict()

        self.response_data = {
            "model": completion.model,
            "input_tokens": completion.usage.prompt_tokens,
            "output_tokens": completion.usage.completion_tokens,
        }
        print(self.response_data)

        return content

    @staticmethod
    def count_tokens(string, encoding_name="o200k_base"):
        """统计字符串在指定编码下的 token 数量。

        参数:
            string: 待计数的文本
            encoding_name: tiktoken 编码名，默认 o200k_base

        返回:
            token 数量
        """
        encoding = tiktoken.get_encoding(encoding_name)
        tokens = encoding.encode(string)
        token_count = len(tokens)
        return token_count


class BaseIBMAPIProcessor:
    def __init__(self):
        """初始化 IBM RAG API 的令牌与默认模型。
        """
        load_dotenv()
        self.api_token = os.getenv("IBM_API_KEY")
        self.base_url = "https://rag.timetoact.at/ibm"
        self.default_model = "meta-llama/llama-3-3-70b-instruct"

    def check_balance(self):
        """查询 IBM API 账户余额。

        参数:
            无

        返回:
            余额 JSON 字典；失败时返回 None
        """
        balance_url = f"{self.base_url}/balance"
        headers = {"Authorization": f"Bearer {self.api_token}"}

        try:
            response = requests.get(balance_url, headers=headers)
            response.raise_for_status()
            return response.json()
        except requests.HTTPError as err:
            print(f"Error checking balance: {err}")
            return None

    def get_available_models(self):
        """获取 IBM 平台可用基础模型规格列表。

        参数:
            无

        返回:
            模型规格 JSON；失败时返回 None
        """
        models_url = f"{self.base_url}/foundation_model_specs"

        try:
            response = requests.get(models_url)
            response.raise_for_status()
            return response.json()
        except requests.HTTPError as err:
            print(f"Error getting available models: {err}")
            return None

    def get_embeddings(self, texts, model_id="ibm/granite-embedding-278m-multilingual"):
        """调用 IBM 嵌入接口获取文本向量。

        参数:
            texts: 单条或批量待嵌入文本
            model_id: 嵌入模型 ID，默认 granite 多语言模型

        返回:
            嵌入结果 JSON；失败时返回 None
        """
        embeddings_url = f"{self.base_url}/embeddings"
        headers = {
            "Authorization": f"Bearer {self.api_token}",
            "Content-Type": "application/json",
        }
        payload = {"inputs": texts, "model_id": model_id}

        try:
            response = requests.post(embeddings_url, headers=headers, json=payload)
            response.raise_for_status()
            return response.json()
        except requests.HTTPError as err:
            print(f"Error getting embeddings: {err}")
            return None

    def send_message(
        self,
        # model='meta-llama/llama-3-1-8b-instruct',
        model=None,
        temperature=0.5,
        seed=None,  # For deterministic outputs
        system_content="You are a helpful assistant.",
        human_content="Hello!",
        is_structured=False,
        response_format=None,
        max_new_tokens=5000,
        min_new_tokens=1,
        **kwargs,
    ):
        """向 IBM 文本生成 API 发送对话并可选结构化校验。

        参数:
            model: 模型 ID，默认使用 default_model
            temperature: 采样温度，默认 0.5
            seed: 随机种子，可选
            system_content: 系统提示词
            human_content: 用户消息
            is_structured: 是否按 response_format 校验，默认 False
            response_format: Pydantic 响应模型，可选
            max_new_tokens: 最大生成 token 数，默认 5000
            min_new_tokens: 最小生成 token 数，默认 1
            **kwargs: 透传至 API parameters 的额外字段

        返回:
            生成文本或解析后的字典；失败时返回 None
        """
        if model is None:
            model = self.default_model
        text_generation_url = f"{self.base_url}/text_generation"
        headers = {
            "Authorization": f"Bearer {self.api_token}",
            "Content-Type": "application/json",
        }

        input_messages = [
            {"role": "system", "content": system_content},
            {"role": "user", "content": human_content},
        ]

        parameters = {
            "temperature": temperature,
            "random_seed": seed,
            "max_new_tokens": max_new_tokens,
            "min_new_tokens": min_new_tokens,
            **kwargs,
        }

        payload = {"input": input_messages, "model_id": model, "parameters": parameters}

        try:
            response = requests.post(text_generation_url, headers=headers, json=payload)
            response.raise_for_status()
            completion = response.json()

            content = completion.get("results")[0].get("generated_text")
            self.response_data = {
                "model": completion.get("model_id"),
                "input_tokens": completion.get("results")[0].get("input_token_count"),
                "output_tokens": completion.get("results")[0].get(
                    "generated_token_count"
                ),
            }
            print(self.response_data)
            if is_structured and response_format is not None:
                try:
                    repaired_json = repair_json(content)
                    parsed_dict = json.loads(repaired_json)
                    validated_data = response_format.model_validate(parsed_dict)
                    content = validated_data.model_dump()
                    return content

                except Exception:
                    print(
                        "Error processing structured response, attempting to reparse the response..."
                    )
                    reparsed = self._reparse_response(content, system_content)
                    try:
                        repaired_json = repair_json(reparsed)
                        reparsed_dict = json.loads(repaired_json)
                        try:
                            validated_data = response_format.model_validate(
                                reparsed_dict
                            )
                            print("Reparsing successful!")
                            content = validated_data.model_dump()
                            return content

                        except Exception:
                            return reparsed_dict

                    except Exception as reparse_err:
                        print(f"Reparse failed with error: {reparse_err}")
                        print(f"Reparsed response: {reparsed}")
                        return content

            return content

        except requests.HTTPError as err:
            print(f"Error generating text: {err}")
            return None

    def _reparse_response(self, response, system_content):
        """用修复提示词让模型将无效输出整理为合法 JSON 文本。

        参数:
            response: 原始模型输出字符串
            system_content: 原任务系统提示，用于修复上下文

        返回:
            修复后的响应文本
        """
        user_prompt = prompts.AnswerSchemaFixPrompt.user_prompt.format(
            system_prompt=system_content, response=response
        )

        reparsed_response = self.send_message(
            system_content=prompts.AnswerSchemaFixPrompt.system_prompt,
            human_content=user_prompt,
            is_structured=False,
        )

        return reparsed_response


class BaseGeminiProcessor:
    def __init__(self):
        """初始化 Gemini SDK 与默认模型。
        """
        self.llm = self._set_up_llm()
        self.default_model = "gemini-2.0-flash-001"

    def _set_up_llm(self):
        """从环境变量配置 Gemini API 并返回 genai 模块。

        参数:
            无

        返回:
            已 configure 的 google.generativeai 模块
        """
        load_dotenv()
        api_key = os.getenv("GEMINI_API_KEY")
        genai.configure(api_key=api_key)
        return genai

    def list_available_models(self) -> None:
        """打印支持文本生成的 Gemini 模型及 token 限额。
        """
        print("Available models for text generation:")
        for model in self.llm.list_models():
            if "generateContent" in model.supported_generation_methods:
                print(f"- {model.name}")
                print(f"  Input token limit: {model.input_token_limit}")
                print(f"  Output token limit: {model.output_token_limit}")
                print()

    def _log_retry_attempt(retry_state):
        """在重试前打印 API 错误与等待信息。

        参数:
            retry_state: tenacity 重试状态对象

        返回:
            无
        """
        exception = retry_state.outcome.exception()
        print(f"\nAPI Error encountered: {exception!s}")
        print("Waiting 20 seconds before retry...\n")

    @retry(
        wait=wait_fixed(20),
        stop=stop_after_attempt(3),
        before_sleep=_log_retry_attempt,
    )
    def _generate_with_retry(self, model, human_content, generation_config):
        """带有限次重试的 generate_content 封装。

        参数:
            model: GenerativeModel 实例
            human_content: 完整提示文本
            generation_config: 生成参数字典

        返回:
            Gemini API 的生成响应对象
        """
        try:
            return model.generate_content(
                human_content, generation_config=generation_config
            )
        except Exception as e:
            if getattr(e, "_attempt_number", 0) == 3:
                print(f"\nRetry failed. Error: {e!s}\n")
            raise

    def _parse_structured_response(self, response_text, response_format):
        """将模型文本解析并校验为 Pydantic 字典。

        参数:
            response_text: 模型返回的原始文本
            response_format: 目标 Pydantic 模型类

        返回:
            校验后的 model_dump 字典，失败时走重解析逻辑
        """
        try:
            repaired_json = repair_json(response_text)
            parsed_dict = json.loads(repaired_json)
            validated_data = response_format.model_validate(parsed_dict)
            return validated_data.model_dump()
        except Exception as err:
            print(f"Error parsing structured response: {err}")
            print("Attempting to reparse the response...")
            reparsed = self._reparse_response(response_text, response_format)
            return reparsed

    def _reparse_response(self, response, response_format):
        """调用修复提示词将无效 JSON 重新解析为结构化字典。

        参数:
            response: 原始无效响应文本
            response_format: 目标 Pydantic 模型类

        返回:
            解析后的字典或回退的原始文本
        """
        user_prompt = prompts.AnswerSchemaFixPrompt.user_prompt.format(
            system_prompt=prompts.AnswerSchemaFixPrompt.system_prompt, response=response
        )

        try:
            reparsed_response = self.send_message(
                model="gemini-2.0-flash-001",
                system_content=prompts.AnswerSchemaFixPrompt.system_prompt,
                human_content=user_prompt,
                is_structured=False,
            )

            try:
                repaired_json = repair_json(reparsed_response)
                reparsed_dict = json.loads(repaired_json)
                try:
                    validated_data = response_format.model_validate(reparsed_dict)
                    print("Reparsing successful!")
                    return validated_data.model_dump()
                except Exception:
                    return reparsed_dict
            except Exception as reparse_err:
                print(f"Reparse failed with error: {reparse_err}")
                print(f"Reparsed response: {reparsed_response}")
                return response
        except Exception as e:
            print(f"Reparse attempt failed: {e}")
            return response

    def send_message(
        self,
        model=None,
        temperature: float = 0.5,
        seed=12345,  # For back compatibility
        system_content: str = "You are a helpful assistant.",
        human_content: str = "Hello!",
        is_structured: bool = False,
        response_format: type[BaseModel] | None = None,
    ) -> str | dict | None:
        """向 Gemini 发送拼接后的对话并可选结构化解析。

        参数:
            model: 模型名称，默认 default_model
            temperature: 采样温度，默认 0.5
            seed: 兼容参数，当前未使用，默认 12345
            system_content: 系统提示词
            human_content: 用户内容
            is_structured: 是否解析为 response_format，默认 False
            response_format: Pydantic 响应模型，可选

        返回:
            文本或字典；重试耗尽时抛出异常
        """
        if model is None:
            model = self.default_model

        generation_config = {"temperature": temperature}

        prompt = f"{system_content}\n\n---\n\n{human_content}"

        model_instance = self.llm.GenerativeModel(
            model_name=model, generation_config=generation_config
        )

        try:
            response = self._generate_with_retry(
                model_instance, prompt, generation_config
            )

            self.response_data = {
                "model": response.model_version,
                "input_tokens": response.usage_metadata.prompt_token_count,
                "output_tokens": response.usage_metadata.candidates_token_count,
            }
            print(self.response_data)

            if is_structured and response_format is not None:
                return self._parse_structured_response(response.text, response_format)

            return response.text
        except Exception as e:
            raise Exception(f"API request failed after retries: {e!s}")


class APIProcessor:
    def __init__(
        self, provider: Literal["openai", "ibm", "gemini", "dashscope"] = "dashscope"
    ):
        """按提供方选择底层 LLM 处理器。

        参数:
            provider: API 提供方，默认 dashscope

        返回:
            无
        """
        self.provider = provider.lower()
        if self.provider == "openai":
            self.processor = BaseOpenaiProcessor()
        elif self.provider == "ibm":
            self.processor = BaseIBMAPIProcessor()
        elif self.provider == "gemini":
            self.processor = BaseGeminiProcessor()
        elif self.provider == "dashscope":
            self.processor = BaseDashscopeProcessor()

    def send_message(
        self,
        model=None,
        temperature=0.5,
        seed=None,
        system_content="You are a helpful assistant.",
        human_content="Hello!",
        is_structured=False,
        response_format=None,
        **kwargs,
    ):
        """将对话请求转发至当前 provider 对应的处理器。

        参数:
            model: 模型名称，默认使用底层 default_model
            temperature: 采样温度，默认 0.5
            seed: 随机种子，可选
            system_content: 系统提示词
            human_content: 用户消息
            is_structured: 是否结构化输出，默认 False
            response_format: Pydantic 响应模型，可选
            **kwargs: 透传给底层处理器的额外参数

        返回:
            底层 send_message 的返回值
        """
        if model is None:
            model = self.processor.default_model
        return self.processor.send_message(
            model=model,
            temperature=temperature,
            seed=seed,
            system_content=system_content,
            human_content=human_content,
            is_structured=is_structured,
            response_format=response_format,
            **kwargs,
        )

    def get_answer_from_rag_context(self, question, rag_context, schema, model):
        """基于检索上下文调用 LLM 生成结构化 RAG 答案。

        参数:
            question: 用户问题文本
            rag_context: 检索上下文或比较题时的多公司答案
            schema: 答案类型（name、number、boolean 等）
            model: 使用的模型名称

        返回:
            含 step_by_step_analysis 与 final_answer 等的字典
        """
        system_prompt, response_format, user_prompt = self._build_rag_context_prompts(
            schema
        )

        answer_dict = self.processor.send_message(
            model=model,
            system_content=system_prompt,
            human_content=user_prompt.format(context=rag_context, question=question),
            is_structured=True,
            response_format=response_format,
        )
        self.response_data = self.processor.response_data

        # DashScope 等返回可能缺少 step_by_step_analysis，需兜底为统一字段
        if (
            not isinstance(answer_dict, dict)
            or "step_by_step_analysis" not in answer_dict
        ):
            if isinstance(answer_dict, dict) and "final_answer" in answer_dict:
                final_answer_content = answer_dict.get("final_answer", "N/A")

                if isinstance(
                    final_answer_content, str
                ) and final_answer_content.strip().startswith("{"):
                    try:
                        structured_data = json.loads(final_answer_content)
                        answer_dict = structured_data
                    except json.JSONDecodeError:
                        answer_dict = {
                            "step_by_step_analysis": answer_dict.get(
                                "step_by_step_analysis", ""
                            ),
                            "reasoning_summary": answer_dict.get(
                                "reasoning_summary", ""
                            ),
                            "relevant_pages": answer_dict.get("relevant_pages", []),
                            "final_answer": answer_dict.get("final_answer", "N/A"),
                        }
                else:
                    answer_dict = {
                        "step_by_step_analysis": answer_dict.get(
                            "step_by_step_analysis", ""
                        ),
                        "reasoning_summary": answer_dict.get("reasoning_summary", ""),
                        "relevant_pages": answer_dict.get("relevant_pages", []),
                        "final_answer": answer_dict.get("final_answer", "N/A"),
                    }
            else:
                answer_dict = {
                    "step_by_step_analysis": "",
                    "reasoning_summary": "",
                    "relevant_pages": [],
                    "final_answer": "N/A",
                }
        return answer_dict

    def _build_rag_context_prompts(self, schema):
        """按 schema 选择系统提示、响应模型与用户模板。

        参数:
            schema: 答案类型标识

        返回:
            (system_prompt, response_format, user_prompt) 三元组
        """
        use_schema_prompt = (
            True if self.provider == "ibm" or self.provider == "gemini" else False
        )

        if schema == "name":
            system_prompt = (
                prompts.AnswerWithRAGContextNamePrompt.system_prompt_with_schema
                if use_schema_prompt
                else prompts.AnswerWithRAGContextNamePrompt.system_prompt
            )
            response_format = prompts.AnswerWithRAGContextNamePrompt.AnswerSchema
            user_prompt = prompts.AnswerWithRAGContextNamePrompt.user_prompt
        elif schema == "number":
            system_prompt = (
                prompts.AnswerWithRAGContextNumberPrompt.system_prompt_with_schema
                if use_schema_prompt
                else prompts.AnswerWithRAGContextNumberPrompt.system_prompt
            )
            response_format = prompts.AnswerWithRAGContextNumberPrompt.AnswerSchema
            user_prompt = prompts.AnswerWithRAGContextNumberPrompt.user_prompt
        elif schema == "boolean":
            system_prompt = (
                prompts.AnswerWithRAGContextBooleanPrompt.system_prompt_with_schema
                if use_schema_prompt
                else prompts.AnswerWithRAGContextBooleanPrompt.system_prompt
            )
            response_format = prompts.AnswerWithRAGContextBooleanPrompt.AnswerSchema
            user_prompt = prompts.AnswerWithRAGContextBooleanPrompt.user_prompt
        elif schema == "names":
            system_prompt = (
                prompts.AnswerWithRAGContextNamesPrompt.system_prompt_with_schema
                if use_schema_prompt
                else prompts.AnswerWithRAGContextNamesPrompt.system_prompt
            )
            response_format = prompts.AnswerWithRAGContextNamesPrompt.AnswerSchema
            user_prompt = prompts.AnswerWithRAGContextNamesPrompt.user_prompt
        elif schema == "comparative":
            system_prompt = (
                prompts.ComparativeAnswerPrompt.system_prompt_with_schema
                if use_schema_prompt
                else prompts.ComparativeAnswerPrompt.system_prompt
            )
            response_format = prompts.ComparativeAnswerPrompt.AnswerSchema
            user_prompt = prompts.ComparativeAnswerPrompt.user_prompt
        elif schema == "string":
            system_prompt = (
                prompts.AnswerWithRAGContextStringPrompt.system_prompt_with_schema
                if use_schema_prompt
                else prompts.AnswerWithRAGContextStringPrompt.system_prompt
            )
            response_format = prompts.AnswerWithRAGContextStringPrompt.AnswerSchema
            user_prompt = prompts.AnswerWithRAGContextStringPrompt.user_prompt
        else:
            raise ValueError(f"Unsupported schema: {schema}")
        return system_prompt, response_format, user_prompt

    def get_rephrased_questions(
        self, original_question: str, companies: list[str]
    ) -> dict[str, str]:
        """将比较类问题拆分为各公司独立子问题。

        参数:
            original_question: 原始比较问题文本
            companies: 涉及的公司名称列表

        返回:
            公司名到子问题的映射字典
        """
        answer_dict = self.processor.send_message(
            system_content=prompts.RephrasedQuestionsPrompt.system_prompt,
            human_content=prompts.RephrasedQuestionsPrompt.user_prompt.format(
                question=original_question,
                companies=", ".join([f'"{company}"' for company in companies]),
            ),
            is_structured=True,
            response_format=prompts.RephrasedQuestionsPrompt.RephrasedQuestions,
        )

        questions_dict = {
            item["company_name"]: item["question"] for item in answer_dict["questions"]
        }

        return questions_dict


class AsyncOpenaiProcessor:
    def _get_unique_filepath(self, base_filepath):
        """在文件已存在时生成带递增后缀的唯一路径。

        参数:
            base_filepath: 期望使用的基础文件路径

        返回:
            不冲突的文件路径字符串
        """
        if not os.path.exists(base_filepath):
            return base_filepath

        base, ext = os.path.splitext(base_filepath)
        counter = 1
        while os.path.exists(f"{base}_{counter}{ext}"):
            counter += 1
        return f"{base}_{counter}{ext}"

    async def process_structured_ouputs_requests(
        self,
        model="gpt-4o-mini-2024-07-18",
        temperature=0.5,
        seed=None,
        system_content="You are a helpful assistant.",
        queries=None,
        response_format=None,
        requests_filepath="./temp_async_llm_requests.jsonl",
        save_filepath="./temp_async_llm_results.jsonl",
        preserve_requests=False,
        preserve_results=True,
        request_url="https://api.openai.com/v1/chat/completions",
        max_requests_per_minute=3_500,
        max_tokens_per_minute=3_500_000,
        token_encoding_name="o200k_base",
        max_attempts=5,
        logging_level=20,
        progress_callback=None,
    ):
        """批量构建 jsonl 请求并异步并行调用 OpenAI 结构化接口。

        参数:
            model: 模型名称，默认 gpt-4o-mini-2024-07-18
            temperature: 采样温度，默认 0.5
            seed: 随机种子，可选
            system_content: 系统提示词
            queries: 用户消息列表
            response_format: Pydantic 响应模型类
            requests_filepath: 请求 jsonl 路径
            save_filepath: 结果 jsonl 路径
            preserve_requests: 是否保留请求文件，默认 False
            preserve_results: 是否保留结果文件，默认 True
            request_url: Chat Completions API URL
            max_requests_per_minute: 每分钟最大请求数
            max_tokens_per_minute: 每分钟最大 token 数
            token_encoding_name: tiktoken 编码名
            max_attempts: 单请求最大重试次数
            logging_level: 日志级别
            progress_callback: 每完成一条结果时的回调，可选

        返回:
            按原始顺序排列的 question/answer 字典列表
        """
        jsonl_requests = []
        for idx, query in enumerate(queries):
            request = {
                "model": model,
                "temperature": temperature,
                "seed": seed,
                "messages": [
                    {"role": "system", "content": system_content},
                    {"role": "user", "content": query},
                ],
                "response_format": type_to_response_format_param(response_format),
                "metadata": {"original_index": idx},
            }
            jsonl_requests.append(request)

        requests_filepath = self._get_unique_filepath(requests_filepath)
        save_filepath = self._get_unique_filepath(save_filepath)

        with open(requests_filepath, "w") as f:
            for request in jsonl_requests:
                json_string = json.dumps(request)
                f.write(json_string + "\n")

        total_requests = len(jsonl_requests)

        async def monitor_progress():
            """轮询结果文件并在有新条目时触发进度回调。

            参数:
                无

            返回:
                无
            """
            last_count = 0
            while True:
                try:
                    with open(save_filepath, "r") as f:
                        current_count = sum(1 for _ in f)
                        if current_count > last_count:
                            if progress_callback:
                                for _ in range(current_count - last_count):
                                    progress_callback()
                            last_count = current_count
                        if current_count >= total_requests:
                            break
                except FileNotFoundError:
                    pass
                await asyncio.sleep(0.1)

        async def process_with_progress():
            """并行执行 API 批处理与进度监控直至全部完成。

            参数:
                无

            返回:
                无
            """
            await asyncio.gather(
                process_api_requests_from_file(
                    requests_filepath=requests_filepath,
                    save_filepath=save_filepath,
                    request_url=request_url,
                    api_key=os.getenv("OPENAI_API_KEY"),
                    max_requests_per_minute=max_requests_per_minute,
                    max_tokens_per_minute=max_tokens_per_minute,
                    token_encoding_name=token_encoding_name,
                    max_attempts=max_attempts,
                    logging_level=logging_level,
                ),
                monitor_progress(),
            )

        await process_with_progress()

        with open(save_filepath, "r") as f:
            validated_data_list = []
            results = []
            for line_number, line in enumerate(f, start=1):
                raw_line = line.strip()
                try:
                    result = json.loads(raw_line)
                except json.JSONDecodeError:
                    print(
                        f"[ERROR] Line {line_number}: Failed to load JSON from line: {raw_line}"
                    )
                    continue

                finish_reason = result[1]["choices"][0].get("finish_reason", "")
                if finish_reason != "stop":
                    print(
                        f"[WARNING] Line {line_number}: finish_reason is '{finish_reason}' (expected 'stop')."
                    )

                try:
                    answer_content = result[1]["choices"][0]["message"]["content"]
                    answer_parsed = json.loads(answer_content)
                    answer = response_format(**answer_parsed).model_dump()
                except Exception as e:
                    print(
                        f"[ERROR] Line {line_number}: Failed to parse answer JSON. Error: {e}."
                    )
                    answer = ""

                results.append(
                    {
                        "index": result[2],
                        "question": result[0]["messages"],
                        "answer": answer,
                    }
                )

            validated_data_list = [
                {"question": r["question"], "answer": r["answer"]}
                for r in sorted(results, key=lambda x: x["index"]["original_index"])
            ]

        if not preserve_requests:
            os.remove(requests_filepath)

        if not preserve_results:
            os.remove(save_filepath)
        else:
            with open(save_filepath, "r") as f:
                results = [json.loads(line) for line in f]

            sorted_results = sorted(results, key=lambda x: x[2]["original_index"])

            with open(save_filepath, "w") as f:
                for result in sorted_results:
                    json_string = json.dumps(result)
                    f.write(json_string + "\n")

        return validated_data_list


class BaseDashscopeProcessor:
    def __init__(self):
        """从环境变量加载 DashScope API Key 并设置默认模型。
        """
        dashscope.api_key = os.getenv("DASHSCOPE_API_KEY")
        self.default_model = "qwen-turbo-latest"

    def send_message(
        self,
        model="qwen-turbo-latest",
        temperature=0.1,
        seed=None,  # 兼容参数，暂不使用
        system_content="You are a helpful assistant.",
        human_content="Hello!",
        is_structured=False,
        response_format=None,
        **kwargs,
    ):
        """调用 DashScope Qwen 对话接口并尝试解析 JSON 答案。

        参数:
            model: 模型名称，默认 qwen-turbo-latest
            temperature: 采样温度，默认 0.1
            seed: 兼容参数，当前未使用
            system_content: 系统提示词
            human_content: 用户消息
            is_structured: 兼容参数，由 JSON 解析体现
            response_format: 兼容参数，当前未强制校验
            **kwargs: 预留扩展参数

        返回:
            解析后的字典；非 JSON 时返回带 final_answer 的兜底字典
        """
        if model is None:
            model = self.default_model
        messages = []
        if system_content:
            messages.append({"role": "system", "content": system_content})
        if human_content:
            messages.append({"role": "user", "content": human_content})
        response = dashscope.Generation.call(
            model=model,
            messages=messages,
            temperature=temperature,
            result_format="message",
        )
        print("dashscope.api_key=", dashscope.api_key)
        print("model=", model)
        print("response=", response)
        if hasattr(response, "output") and hasattr(response.output, "choices"):
            content = response.output.choices[0].message.content
        else:
            content = str(response)
        self.response_data = {
            "model": model,
            "input_tokens": response.usage.input_tokens
            if hasattr(response, "usage") and hasattr(response.usage, "input_tokens")
            else None,
            "output_tokens": response.usage.output_tokens
            if hasattr(response, "usage") and hasattr(response.usage, "output_tokens")
            else None,
        }
        print("content=", content)

        try:
            content_str = content.strip()
            if content_str.startswith("```") and "```" in content_str[3:]:
                first_backtick = content_str.find("```") + 3
                next_newline = content_str.find("\n", first_backtick)
                if next_newline > 0:
                    first_backtick = next_newline + 1
                last_backtick = content_str.rfind("```")
                if last_backtick > first_backtick:
                    json_str = content_str[first_backtick:last_backtick].strip()
                else:
                    json_str = content_str
            else:
                json_str = content_str

            parsed_content = json.loads(json_str)
            return parsed_content
        except (json.JSONDecodeError, TypeError):
            print(f"Content is not valid JSON, returning basic format: {content}")
            return {
                "final_answer": content,
                "step_by_step_analysis": "",
                "reasoning_summary": "",
                "relevant_pages": [],
            }
