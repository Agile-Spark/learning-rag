import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src" / "rag_ingest"


def test_runtime_never_creates_vector_extension() -> None:
    """vector 扩展由 DBA 创建，程序只检查：不得出现以 CREATE EXTENSION 开头的 SQL 字符串。"""
    for path in SRC.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                assert not node.value.lstrip().upper().startswith("CREATE EXTENSION"), path
