"""用 LangSmith 数据集评测问答 Agent。

    cd backend
    uv run python -m worker.evaluation --limit 5          # 先小跑几条
    uv run python -m worker.evaluation                    # 跑完整数据集

在进程内直接构造 AgentRuntime（与 POST /chat 同一张图），所以需要本机 PostgreSQL、BGE-M3
（uv sync --extra local）、聊天模型配置，以及 .env 里的 LANGSMITH_API_KEY。不需要先启动 API。
每个问题用独立会话，跑完默认删除对应会话与轨迹（--keep-sessions 保留，方便在管理后台里看）。

评测进程之间不互斥，可以按分片横向扩展：先启动一片拿到实验名，其余进程用 --experiment 写入同一实验。
规则检查、裁判与 RAGAS 指标在 rag_agent.evaluation，本进程只负责取数、跑问答、上报 LangSmith。

数据集默认 kb_qa_testset_100：输入字段 `Inputs`（问题），参考答案字段 `Reference Outputs`。
也可用 --local-dataset 对仓库内 JSONL 做离线事实核验（固定候选或真实生成），此时不访问 LangSmith。
--mode multi-branch 在固定候选答案上强制跑 standard / adaptive / agentic 三条流水线，输出多分支
质量基线（Markdown + JSON）；--compare 读取既有基线 JSON，核对规则得分并按分支与样本 id 列出差异。
评估器：
  - answered / refused / clarified / has_citation / validation_passed：不需要模型的规则检查；
  - correctness：用聊天模型（或 --judge-model）对照参考答案打 0~1 分（--no-judge 关闭）；
  - RAGAS：faithfulness / answer_relevancy / context_precision / context_recall / answer_correctness
    （--no-ragas 关闭）。同一实验里和规则检查一起看，做组合验证。
"""

from __future__ import annotations

import argparse
import asyncio
import logging
from collections.abc import AsyncIterator, Iterator, Sequence
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from langsmith import Client, aevaluate

from rag_agent.agent.authorized import evaluation_context
from rag_agent.agent.deps import AgentDeps
from rag_agent.agent.runtime import AgentRuntime
from rag_agent.config import EMBEDDING_DIM, REAL_MODEL_NAME, Settings, load_settings
from rag_agent.config.settings import resolve_env_file
from rag_agent.evaluation import (
    Score,
    answered,
    build_ragas_metrics,
    clarified,
    has_citation,
    judge_correctness,
    refused,
    score_ragas_metric,
    validation_passed,
)
from rag_agent.infrastructure.db.connect import connect
from rag_agent.knowledge.documents import DocumentStore
from rag_agent.model_gateway.chat import ChatClient
from rag_agent.model_gateway.client import ModelGateway
from rag_agent.model_gateway.embedding import Embedder
from rag_agent.observability.traces import TraceStore
from rag_agent.rag.adapters.embedding import LlamaEmbedding
from rag_agent.rag.adapters.vector_store import build_vector_store
from rag_agent.rag.retrieval.search import SearchService

logger = logging.getLogger(__name__)

DEFAULT_DATASET = "kb_qa_testset_100"
INPUT_KEY = "Inputs"
REFERENCE_KEY = "Reference Outputs"


@asynccontextmanager
async def abuild_runtime(
    settings: Settings, gateway: ModelGateway
) -> AsyncIterator[tuple[AgentRuntime, Embedder]]:
    vector_store = build_vector_store(
        settings.database_url, settings.schema, model_name=REAL_MODEL_NAME, dim=EMBEDDING_DIM
    )
    try:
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
            judge_chat=gateway.chat(settings.judge_model) if settings.judge_model else None,
            docs=open_docs,
            reranker=gateway.reranker() if settings.agent_rerank else None,
            traces=TraceStore(settings.database_url, settings.schema),
        )
        runtime = await AgentRuntime.acreate(deps)
        try:
            yield runtime, embedder
        finally:
            await runtime.aclose()
    finally:
        await vector_store.close()


def select_examples(
    examples: Sequence[Any],
    *,
    offset: int = 0,
    limit: int = 0,
    shard: int | None = None,
    shards: int | None = None,
) -> list[Any]:
    """先按全局下标分片，再在该分片内做 offset / limit。"""
    if offset < 0:
        raise ValueError("offset 不能为负")
    if limit < 0:
        raise ValueError("limit 不能为负")
    if (shard is None) != (shards is None):
        raise ValueError("--shard 与 --shards 要一起用")
    picked = list(examples)
    if shards is not None:
        if shards < 1 or shard is None or not 0 <= shard < shards:
            raise ValueError("shard 必须满足 0 <= shard < shards")
        picked = [item for i, item in enumerate(picked) if i % shards == shard]
    picked = picked[offset:]
    if limit > 0:
        picked = picked[:limit]
    return picked


def make_target(runtime: AgentRuntime, *, keep_sessions: bool):
    async def target(inputs: dict[str, Any]) -> dict[str, Any]:
        question = str(inputs[INPUT_KEY]).strip()
        response: dict[str, Any] = {}
        error = ""
        chat = evaluation_context()
        try:
            async for event in runtime.astream_chat(question, chat):
                data = event["data"]
                if event["event"] == "done":
                    response = data["response"]
                elif event["event"] == "error":
                    error = f"{data['code']}: {data['message']}"
        finally:
            if not keep_sessions:
                try:
                    await runtime.adelete_evaluation_session(chat)
                except Exception:
                    logger.warning("删除评测会话失败 %s", chat.session_id, exc_info=True)
        return {
            "answer": response.get("answer", ""),
            "citations": [
                {"index": c["index"], "title": c.get("title", "")}
                for c in response.get("citations", [])
            ],
            "contexts": [
                str(text)
                for text in (
                    response.get("contexts")
                    or [c.get("text", "") for c in response.get("citations", [])]
                )
                if str(text).strip()
            ],
            "intent": response.get("intent", ""),
            "rewritten_query": response.get("rewritten_query", ""),
            "evidence_score": response.get("evidence_score", 0.0),
            "validation": response.get("validation", {}),
            "error": error,
        }

    return target


def _feedback(score: Score) -> dict[str, Any]:
    result: dict[str, Any] = {"key": score.key}
    if score.score is not None:
        result["score"] = score.score
    if score.comment:
        result["comment"] = score.comment
    return result


def answered_eval(outputs: dict[str, Any]) -> dict[str, Any]:
    return _feedback(answered(str(outputs.get("answer", "")), str(outputs.get("error", ""))))


def has_citation_eval(outputs: dict[str, Any]) -> dict[str, Any]:
    return _feedback(has_citation(outputs.get("citations")))


def validation_passed_eval(outputs: dict[str, Any]) -> dict[str, Any]:
    return _feedback(validation_passed(outputs.get("validation")))


def refused_eval(outputs: dict[str, Any]) -> dict[str, Any]:
    return _feedback(refused(str(outputs.get("answer", "")), str(outputs.get("error", ""))))


def clarified_eval(outputs: dict[str, Any]) -> dict[str, Any]:
    return _feedback(clarified(str(outputs.get("answer", "")), str(outputs.get("error", ""))))


def make_correctness(judge: ChatClient):
    def correctness(
        inputs: dict[str, Any], outputs: dict[str, Any], reference_outputs: dict[str, Any]
    ) -> dict[str, Any]:
        return _feedback(
            judge_correctness(
                judge,
                question=str(inputs.get(INPUT_KEY, "")),
                reference=str(reference_outputs.get(REFERENCE_KEY, "")),
                answer=str(outputs.get("answer", "")),
            )
        )

    return correctness


def make_ragas_eval(name: str, metric: Any):
    def evaluate_one(
        inputs: dict[str, Any], outputs: dict[str, Any], reference_outputs: dict[str, Any]
    ) -> dict[str, Any]:
        contexts = [str(item) for item in outputs.get("contexts") or [] if str(item).strip()]
        return _feedback(
            score_ragas_metric(
                name,
                metric,
                question=str(inputs.get(INPUT_KEY, "")),
                answer=str(outputs.get("answer", "")),
                contexts=contexts,
                reference=str(reference_outputs.get(REFERENCE_KEY, "")),
            )
        )

    evaluate_one.__name__ = name
    return evaluate_one


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m worker.evaluation",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--dataset", default=DEFAULT_DATASET, help="LangSmith 数据集名")
    parser.add_argument("--offset", type=int, default=0, help="跳过前 N 条，分片时作用在该分片内")
    parser.add_argument("--limit", type=int, default=0, help="只跑 N 条，0 表示全部")
    parser.add_argument("--shard", type=int, default=None, help="当前进程的分片编号，从 0 开始")
    parser.add_argument("--shards", type=int, default=None, help="分片总数，多进程横向扩展时使用")
    parser.add_argument("--prefix", default="rag-qa", help="experiment 名称前缀")
    parser.add_argument("--experiment", default="", help="写入已有 experiment，供其余分片汇合")
    parser.add_argument("--concurrency", type=int, default=2, help="单进程内并发问题数")
    parser.add_argument("--judge-model", default="", help="裁判模型（逻辑名），默认同聊天模型")
    parser.add_argument("--no-judge", action="store_true", help="不跑 correctness 评分")
    parser.add_argument("--no-ragas", action="store_true", help="不跑 RAGAS 指标")
    parser.add_argument("--keep-sessions", action="store_true", help="评测会话与轨迹不删除")
    parser.add_argument("--local-dataset", default="", help="本地 JSONL 路径；出现时走离线事实核验")
    parser.add_argument(
        "--mode",
        default="",
        help="本地评测模式：fixed-candidate 或 live-agent（仅 --local-dataset 时需要）",
    )
    parser.add_argument(
        "--report", default="", help="本地评测报告路径（仅 --local-dataset 时需要）"
    )
    parser.add_argument("--summary", default="", help="可选，汇总 before.md 的路径")
    parser.add_argument(
        "--compare", default="", help="多分支基线复跑核对：读取既有基线 JSON 并定位差异"
    )
    args = parser.parse_args(argv)
    try:
        select_examples(
            [],
            offset=args.offset,
            limit=args.limit,
            shard=args.shard,
            shards=args.shards,
        )
    except ValueError as exc:
        parser.error(str(exc))

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    env_file = resolve_env_file()
    if env_file:
        load_dotenv(env_file)
    if args.local_dataset:
        if args.mode not in {"fixed-candidate", "live-agent", "multi-branch"}:
            parser.error("--local-dataset 需要 --mode fixed-candidate、live-agent 或 multi-branch")
        if not args.report:
            parser.error("--local-dataset 需要 --report")
        if args.compare and args.mode != "multi-branch":
            parser.error("--compare 只用于 --mode multi-branch")
        from worker.evaluation.local import run_local

        summary = Path(args.summary) if args.summary else None
        return asyncio.run(
            run_local(
                dataset=Path(args.local_dataset),
                mode=args.mode,
                report=Path(args.report),
                summary=summary,
                compare=Path(args.compare) if args.compare else None,
            )
        )
    return asyncio.run(_run_langsmith_eval(args, parser))


async def _run_langsmith_eval(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    settings = load_settings()
    gateway = ModelGateway(settings)
    async with abuild_runtime(settings, gateway) as (runtime, embedder):
        evaluators: list[Any] = [
            answered_eval,
            refused_eval,
            clarified_eval,
            has_citation_eval,
            validation_passed_eval,
        ]
        if not args.no_judge:
            evaluators.append(make_correctness(gateway.chat(args.judge_model or None)))
        if not args.no_ragas:
            metrics = build_ragas_metrics(gateway.chat(args.judge_model or None), embedder)
            evaluators.extend(make_ragas_eval(name, metric) for name, metric in metrics.items())
        client = Client()
        data: Any = args.dataset
        sliced = args.offset or args.limit or args.shards is not None
        if sliced:
            examples = list(client.list_examples(dataset_name=args.dataset))
            data = select_examples(
                examples,
                offset=args.offset,
                limit=args.limit,
                shard=args.shard,
                shards=args.shards,
            )
            if not data:
                parser.error("当前分片没有可评测的样本")
        experiment = client.read_project(project_name=args.experiment) if args.experiment else None
        results = await aevaluate(
            make_target(runtime, keep_sessions=args.keep_sessions),
            data=data,
            evaluators=evaluators,
            experiment_prefix=None if experiment is not None else args.prefix,
            experiment=experiment,
            max_concurrency=args.concurrency,
            client=client,
            metadata={
                "chat_model": settings.chat_model,
                "rewrite_model": settings.rewrite_model,
                "agent_rerank": settings.agent_rerank,
                "ragas": not args.no_ragas,
                "shard": args.shard,
                "shards": args.shards,
            },
        )
        print(f"实验：{results.experiment_name}，到 LangSmith → Datasets & Experiments 查看。")
        if isinstance(data, list):
            print(f"本进程评测 {len(data)} 条。")
    return 0
