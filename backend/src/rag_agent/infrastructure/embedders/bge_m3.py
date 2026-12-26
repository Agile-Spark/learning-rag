"""本地 BGE-M3 embedder（extra local：sentence-transformers）。

只从本地权重目录加载，不联网。输出 1024 维稠密向量，已 L2 归一化。
设备 auto 优先 MPS，MPS 不可用或加载、推理失败时回退 CPU 并写日志。
"""

from __future__ import annotations

import logging
import os
import threading
from pathlib import Path
from typing import Any

from rag_agent.config import EMBED_DEVICES, EMBEDDING_DIM, REAL_MODEL_NAME
from rag_agent.model_gateway.exceptions import ModelUnavailableError

logger = logging.getLogger(__name__)

_REQUIRED_FILES = ("config.json", "modules.json", "tokenizer.json", "sentencepiece.bpe.model")


class BgeM3Embedder:
    model_name = REAL_MODEL_NAME
    dim = EMBEDDING_DIM

    def __init__(self, model_path: Path, *, device: str = "auto", batch_size: int = 8) -> None:
        if device not in EMBED_DEVICES:
            raise ValueError(f"device 只能是 {EMBED_DEVICES}，收到 {device}")
        if batch_size < 1:
            raise ValueError("batch_size 必须为正整数")
        self.model_path = Path(model_path)
        self.requested_device = device
        self.batch_size = batch_size
        self.device: str | None = None  # 实际使用的设备，加载后才有
        self._model: Any = None
        self._lock = threading.Lock()

    def check_available(self) -> None:
        """不加载权重，只检查依赖与权重文件，缺失时给出清晰报错。"""
        try:
            import sentence_transformers  # noqa: F401
        except ImportError as exc:
            raise ModelUnavailableError(
                "未安装 sentence-transformers。请在 backend/ 下运行 `uv sync --extra local`。"
            ) from exc
        missing = [name for name in _REQUIRED_FILES if not (self.model_path / name).is_file()]
        if not self.model_path.is_dir() or missing:
            raise ModelUnavailableError(
                f"BGE-M3 权重目录不完整：{self.model_path}，缺少 {missing or '整个目录'}。"
                "RAG_MODEL_CACHE 应指向主检出的 models/，其下应有 BAAI/bge-m3。"
                "Orca worktree 不含被忽略的 models/。本程序不联网下载。"
            )

    def _candidate_devices(self) -> list[str]:
        import torch

        if self.requested_device == "cpu":
            return ["cpu"]
        mps_ok = bool(torch.backends.mps.is_available())
        if not mps_ok:
            if self.requested_device == "mps":
                logger.warning("RAG_EMBED_DEVICE=mps 但 MPS 不可用，回退 CPU。")
            else:
                logger.info("MPS 不可用，使用 CPU。")
            return ["cpu"]
        return ["mps", "cpu"]

    def _load_on(self, device: str) -> Any:
        os.environ.setdefault("HF_HUB_OFFLINE", "1")
        os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
        from sentence_transformers import SentenceTransformer

        return SentenceTransformer(str(self.model_path), device=device)

    def _ensure_model(self) -> Any:
        if self._model is not None:
            return self._model
        self.check_available()
        last_error: Exception | None = None
        for device in self._candidate_devices():
            try:
                self._model = self._load_on(device)
                self.device = device
                logger.info("BGE-M3 已加载，设备 %s，批大小 %d。", device, self.batch_size)
                return self._model
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                logger.warning("在 %s 上加载 BGE-M3 失败：%s", device, exc)
        raise ModelUnavailableError(f"BGE-M3 加载失败：{last_error}") from last_error

    def _encode(self, texts: list[str]) -> Any:
        return self._model.encode(
            texts,
            batch_size=self.batch_size,
            normalize_embeddings=True,
            convert_to_numpy=True,
            show_progress_bar=False,
        )

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        with self._lock:
            self._ensure_model()
            try:
                vectors = self._encode(texts)
            except Exception as exc:  # noqa: BLE001
                if self.device != "mps":
                    raise
                logger.warning("MPS 推理失败，回退 CPU：%s", exc)
                self._model = self._load_on("cpu")
                self.device = "cpu"
                vectors = self._encode(texts)
            if vectors.ndim != 2 or vectors.shape != (len(texts), self.dim):
                raise ValueError(
                    f"embedder 输出形状异常：{vectors.shape}，期望 ({len(texts)}, {self.dim})"
                )
            return vectors.astype("float32").tolist()

    def token_counts(self, texts: list[str]) -> list[int]:
        """BGE-M3 分词器下每段文本的真实 token 数（含模型加的特殊符号），不截断。"""
        with self._lock:
            self._ensure_model()
            encoded = self._model.tokenizer(texts, add_special_tokens=True, truncation=False)
            return [len(ids) for ids in encoded["input_ids"]]
