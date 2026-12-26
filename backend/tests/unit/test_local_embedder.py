import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from rag_agent.infrastructure.embedders.bge_m3 import BgeM3Embedder
from rag_agent.model_gateway.exceptions import ModelUnavailableError


def test_constants() -> None:
    embedder = BgeM3Embedder(Path("/nonexistent"))
    assert embedder.model_name == "BAAI/bge-m3"
    assert embedder.dim == 1024
    assert embedder.device is None


def test_invalid_args() -> None:
    with pytest.raises(ValueError):
        BgeM3Embedder(Path("/nonexistent"), device="cuda")
    with pytest.raises(ValueError):
        BgeM3Embedder(Path("/nonexistent"), batch_size=0)


def test_missing_weights_gives_clear_error(tmp_path: Path) -> None:
    pytest.importorskip("sentence_transformers")
    with pytest.raises(ModelUnavailableError, match="权重目录不完整"):
        BgeM3Embedder(tmp_path / "BAAI" / "bge-m3").check_available()


def test_empty_input_does_not_load_model() -> None:
    assert BgeM3Embedder(Path("/nonexistent")).embed([]) == []


class _FakeModel:
    def __init__(self, fail: bool) -> None:
        self.fail = fail

    def encode(self, texts, **kwargs):
        import numpy as np

        if self.fail:
            raise RuntimeError("mps boom")
        return np.ones((len(texts), 1024), dtype="float32") / 32.0


def test_mps_failure_falls_back_to_cpu(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    embedder = BgeM3Embedder(Path("/nonexistent"), device="auto")
    embedder._model = _FakeModel(fail=True)
    embedder.device = "mps"
    loaded: list[str] = []

    def fake_load(device: str):
        loaded.append(device)
        return _FakeModel(fail=False)

    monkeypatch.setattr(embedder, "_load_on", fake_load)
    vectors = embedder.embed(["a", "b"])
    assert loaded == ["cpu"]
    assert embedder.device == "cpu"
    assert len(vectors) == 2 and len(vectors[0]) == 1024
    assert "回退 CPU" in caplog.text


def test_cpu_failure_is_not_swallowed() -> None:
    embedder = BgeM3Embedder(Path("/nonexistent"), device="cpu")
    embedder._model = _FakeModel(fail=True)
    embedder.device = "cpu"
    with pytest.raises(RuntimeError, match="mps boom"):
        embedder.embed(["a"])


def test_wrong_output_shape_rejected() -> None:
    import numpy as np

    class _Bad:
        def encode(self, texts, **kwargs):
            return np.ones((len(texts), 768), dtype="float32")

    embedder = BgeM3Embedder(Path("/nonexistent"))
    embedder._model = _Bad()
    embedder.device = "cpu"
    with pytest.raises(ValueError, match="形状"):
        embedder.embed(["a"])


def test_concurrent_embed_and_token_counts_are_serialized(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class ConcurrentModel(_FakeModel):
        def __init__(self) -> None:
            super().__init__(fail=False)
            self.active = 0
            self.max_active = 0
            self.calls = 0
            self.guard = threading.Lock()

        def encode(self, texts, **kwargs):
            with self.guard:
                self.active += 1
                self.max_active = max(self.max_active, self.active)
                self.calls += 1
            try:
                time.sleep(0.01)
                return super().encode(texts, **kwargs)
            finally:
                with self.guard:
                    self.active -= 1

        def tokenizer(self, texts, **kwargs):
            with self.guard:
                self.active += 1
                self.max_active = max(self.max_active, self.active)
            try:
                time.sleep(0.01)
                return {"input_ids": [[1, 2] for _ in texts]}
            finally:
                with self.guard:
                    self.active -= 1

    embedder = BgeM3Embedder(Path("/nonexistent"), device="cpu")
    model = ConcurrentModel()
    loaded: list[str] = []

    def load(device: str):
        loaded.append(device)
        return model

    monkeypatch.setattr(embedder, "_load_on", load)
    monkeypatch.setattr(embedder, "check_available", lambda: None)
    monkeypatch.setattr(embedder, "_candidate_devices", lambda: ["cpu"])
    barrier = threading.Barrier(8)

    def run(index: int):
        barrier.wait()
        return embedder.embed([str(index)]) if index % 2 else embedder.token_counts([str(index)])

    with ThreadPoolExecutor(max_workers=8) as executor:
        results = list(executor.map(run, range(8)))
    assert len(results) == 8
    assert loaded == ["cpu"]
    assert model.calls == 4
    assert model.max_active == 1


def test_concurrent_mps_failure_falls_back_once(monkeypatch: pytest.MonkeyPatch) -> None:
    class FailingMps(_FakeModel):
        def encode(self, texts, **kwargs):
            raise RuntimeError("mps boom")

    embedder = BgeM3Embedder(Path("/nonexistent"), device="auto")
    embedder._model = FailingMps(fail=True)
    embedder.device = "mps"
    loaded: list[str] = []

    def load(device: str):
        loaded.append(device)
        return _FakeModel(fail=False)

    monkeypatch.setattr(embedder, "_load_on", load)
    barrier = threading.Barrier(6)

    def run(index: int):
        barrier.wait()
        return embedder.embed([str(index)])

    with ThreadPoolExecutor(max_workers=6) as executor:
        results = list(executor.map(run, range(6)))
    assert len(results) == 6
    assert loaded == ["cpu"]
    assert embedder.device == "cpu"
