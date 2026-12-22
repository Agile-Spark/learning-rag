"""用 LangSmith 数据集评测问答 Agent。

    cd backend
    uv run python -m worker.evaluation --limit 5          # 先小跑几条
    uv run python -m worker.evaluation                    # 跑完整数据集

在进程内直接构造 AgentRuntime（与 POST /chat 同一张图），所以需要本机 PostgreSQL、BGE-M3
（uv sync --extra local）、聊天模型配置，以及 .env 里的 LANGSMITH_API_KEY。不需要先启动 API。
每个问题用独立会话，跑完默认删除对应会话与轨迹（--keep-sessions 保留，方便在管理后台里看）。

数据集默认 kb_qa_testset_100：输入字段 `Inputs`（问题），参考答案字段 `Reference Outputs`。
评估器：
  - answered / has_citation / validation_passed：不需要模型的规则检查；
  - correctness：用聊天模型（或 --judge-model）对照参考答案打 0~1 分（--no-judge 关闭）。
"""

from __future__ import annotations

import argparse
import json
import logging
import re
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from dotenv import load_dotenv
from langsmith import Client, evaluate

from rag_agent.agent.deps import AgentDeps
from rag_agent.agent.runtime import AgentRuntime
from rag_agent.config import EMBEDDING_DIM, REAL_MODEL_NAME, Settings, load_settings
from rag_agent.config.settings import resolve_env_file
from rag_agent.infrastructure.db.connect import connect
from rag_agent.knowledge.documents import DocumentStore
from rag_agent.model_gateway.chat import ChatClient
from rag_agent.model_gateway.client import ModelGateway
from rag_agent.models.schemas import ChatMessage
from rag_agent.observability.traces import TraceStore
from rag_agent.rag.adapters.embedding import LlamaEmbedding
from rag_agent.rag.adapters.vector_store import build_vector_store
from rag_agent.rag.retrieval.search import SearchService

logger = logging.getLogger(__name__)

DEFAULT_DATASET = "kb_qa_testset_100"
INPUT_KEY = "Inputs"
REFERENCE_KEY = "Reference Outputs"

JUDGE_PROMPT = """你是严格的评测员。对照「参考答案」判断「模型答案」是否正确回答了「问题」。
只看事实是否一致（数字、结论、条件），不看措辞与详略；模型答案漏掉关键事实或与参考答案矛盾要扣分。
只输出一个 JSON：{{"score": 0 到 1 的小数, "reason": "一句话理由"}}
评分：1=完全正确；0.5=部分正确；0=错误或没有回答。

问题：{question}
参考答案：{reference}
模型答案：{answer}"""


def build_runtime(settings: Settings, gateway: ModelGateway) -> AgentRuntime:
    vector_store = build_vector_store(
        settings.database_url, settings.schema, model_name=REAL_MODEL_NAME, dim=EMBEDDING_DIM
    )
    embedder = gateway.embedder()

    @contextmanager
    def open_docs() -> Iterator[DocumentStore]:
        conn = connect(settings.database_url)
        try:
            yield DocumentStore(
                conn, settings.schema, model_name=REAL_MODEL_NAME, dim=EMBEDDING_DIM
            )
        finally:
            conn.close()

    search = SearchService(
        vector_store, open_docs, lambda: LlamaEmbedding(embedder), settings.bm25_tokenizer
    )
    deps = AgentDeps(
        settings=settings,
        search=search,
        chat=gateway.chat(),
        rewrite_chat=gateway.chat(settings.rewrite_model) if settings.rewrite_model else None,
        docs=open_docs,
        reranker=gateway.reranker() if settings.agent_rerank else None,
        traces=TraceStore(settings.database_url, settings.schema),
    )
    return AgentRuntime.create(deps)


def make_target(runtime: AgentRuntime, *, keep_sessions: bool):
    def target(inputs: dict[str, Any]) -> dict[str, Any]:
        question = str(inputs[INPUT_KEY]).strip()
        response: dict[str, Any] = {}
        error = ""
        session_id = ""
        for event in runtime.stream_chat(question):
            data = event["data"]
            if event["event"] == "meta":
                session_id = data["session_id"]
            elif event["event"] == "done":
                response = data["response"]
            elif event["event"] == "error":
                error = f"{data['code']}: {data['message']}"
        if session_id and not keep_sessions:
            try:
                runtime.delete_session(session_id)
            except Exception:
                logger.warning("删除评测会话失败 %s", session_id, exc_info=True)
        return {
            "answer": response.get("answer", ""),
            "citations": [
                {"index": c["index"], "title": c.get("title", "")}
                for c in response.get("citations", [])
            ],
            "intent": response.get("intent", ""),
            "rewritten_query": response.get("rewritten_query", ""),
            "evidence_score": response.get("evidence_score", 0.0),
            "validation": response.get("validation", {}),
            "error": error,
        }

    return target


# ---- 评估器 ----


def answered(outputs: dict[str, Any]) -> dict[str, Any]:
    ok = bool(outputs.get("answer", "").strip()) and not outputs.get("error")
    return {"key": "answered", "score": int(ok), "comment": outputs.get("error", "")}


def has_citation(outputs: dict[str, Any]) -> dict[str, Any]:
    return {"key": "has_citation", "score": int(bool(outputs.get("citations")))}


def validation_passed(outputs: dict[str, Any]) -> dict[str, Any]:
    validation = outputs.get("validation") or {}
    ok = bool(validation.get("passed")) and not validation.get("fallback")
    return {
        "key": "validation_passed",
        "score": int(ok),
        "comment": str(validation.get("issues", "")),
    }


def make_correctness(judge: ChatClient):
    def correctness(
        inputs: dict[str, Any], outputs: dict[str, Any], reference_outputs: dict[str, Any]
    ) -> dict[str, Any]:
        answer = outputs.get("answer", "").strip()
        if not answer:
            return {"key": "correctness", "score": 0, "comment": "没有回答"}
        prompt = JUDGE_PROMPT.format(
            question=inputs[INPUT_KEY],
            reference=reference_outputs[REFERENCE_KEY],
            answer=answer,
        )
        result = judge.complete([ChatMessage("user", prompt)], temperature=0)
        match = re.search(r"\{.*\}", result.text, re.S)
        try:
            parsed = json.loads(match.group(0)) if match else {}
            score = max(0.0, min(1.0, float(parsed["score"])))
        except (ValueError, KeyError, TypeError):
            return {"key": "correctness", "comment": f"裁判输出无法解析：{result.text[:200]}"}
        return {"key": "correctness", "score": score, "comment": str(parsed.get("reason", ""))}

    return correctness


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m worker.evaluation",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--dataset", default=DEFAULT_DATASET, help="LangSmith 数据集名")
    parser.add_argument("--limit", type=int, default=0, help="只跑前 N 条，0 表示全部")
    parser.add_argument("--prefix", default="rag-qa", help="experiment 名称前缀")
    parser.add_argument("--concurrency", type=int, default=2, help="并发问题数")
    parser.add_argument("--judge-model", default="", help="裁判模型（逻辑名），默认同聊天模型")
    parser.add_argument("--no-judge", action="store_true", help="不跑 correctness 评分")
    parser.add_argument("--keep-sessions", action="store_true", help="评测会话与轨迹不删除")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    env_file = resolve_env_file()
    if env_file:
        load_dotenv(env_file)
    settings = load_settings()
    gateway = ModelGateway(settings)
    runtime = build_runtime(settings, gateway)

    evaluators: list[Any] = [answered, has_citation, validation_passed]
    if not args.no_judge:
        evaluators.append(make_correctness(gateway.chat(args.judge_model or None)))

    client = Client()
    data: Any = args.dataset
    if args.limit > 0:
        data = list(client.list_examples(dataset_name=args.dataset, limit=args.limit))
    try:
        results = evaluate(
            make_target(runtime, keep_sessions=args.keep_sessions),
            data=data,
            evaluators=evaluators,
            experiment_prefix=args.prefix,
            max_concurrency=args.concurrency,
            client=client,
            metadata={
                "chat_model": settings.chat_model,
                "rewrite_model": settings.rewrite_model,
                "agent_rerank": settings.agent_rerank,
            },
        )
        print(f"实验：{results.experiment_name}，到 LangSmith → Datasets & Experiments 查看。")
    finally:
        runtime.close()
    return 0
