"""确定性 FakeEmbedder，仅用于测试和 dry-run。"""

from __future__ import annotations

import hashlib
import math

from rag_ingest.config import EMBEDDING_DIM, FAKE_MODEL_NAME


class FakeEmbedder:
    model_name = FAKE_MODEL_NAME
    dim = EMBEDDING_DIM

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._embed_one(text) for text in texts]

    def _embed_one(self, text: str) -> list[float]:
        values: list[float] = []
        counter = 0
        payload = text.encode("utf-8")
        while len(values) < self.dim:
            digest = hashlib.sha256(counter.to_bytes(4, "big") + payload).digest()
            for offset in range(0, len(digest), 4):
                raw = int.from_bytes(digest[offset : offset + 4], "big")
                values.append((raw / 0xFFFFFFFF) * 2.0 - 1.0)
                if len(values) == self.dim:
                    break
            counter += 1
        norm = math.sqrt(sum(v * v for v in values)) or 1.0
        return [v / norm for v in values]
