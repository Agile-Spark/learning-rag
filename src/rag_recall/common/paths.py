"""rag_recall 目录与默认资源路径。"""

from __future__ import annotations

from pathlib import Path

RECALL_ROOT = Path(__file__).resolve().parents[1]
ASSETS_DIR = RECALL_ROOT / "assets"
DATA_DIR = RECALL_ROOT / "data"
MODELS_DIR = RECALL_ROOT / "models"
DEFAULT_PDF_PATH = ASSETS_DIR / "客户经理考核办法.pdf"
VECTOR_DB_DIR = DATA_DIR / "vector_db"
VECTOR_DB_HYBRID_DIR = DATA_DIR / "vector_db_hybrid"
