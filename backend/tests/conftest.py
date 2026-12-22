from __future__ import annotations

import pytest
from tests.support.fake_embedder import FakeEmbedder


@pytest.fixture
def fake_embedder() -> FakeEmbedder:
    """测试夹具：确定性 FakeEmbedder。只能配合 ingest_test_* 临时 schema 使用。"""
    return FakeEmbedder()
