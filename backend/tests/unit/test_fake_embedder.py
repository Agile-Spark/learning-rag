from tests.support.fake_embedder import FakeEmbedder


def test_fake_embedder_deterministic_normalized_1024() -> None:
    embedder = FakeEmbedder()
    first = embedder.embed(["考勤管理制度第一条"])[0]
    second = embedder.embed(["考勤管理制度第一条"])[0]
    other = embedder.embed(["另一段文本"])[0]
    assert first == second
    assert first != other
    assert len(first) == 1024
    norm = sum(v * v for v in first) ** 0.5
    assert abs(norm - 1.0) < 1e-6
