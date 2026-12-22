"""读取 rag-materials/manifest.json，筛选兴化现行 64 份。"""

from __future__ import annotations

import json
from pathlib import Path

from rag_ingest.config import ALLOWED_KINDS, COMPANY_DIR, ConfigError
from rag_ingest.domain import ManifestEntry


def load_manifest(manifest_path: Path) -> list[ManifestEntry]:
    if not manifest_path.is_file():
        raise ConfigError(
            f"找不到清单文件：{manifest_path}。"
            "披露日取自 $RAG_DATA_DIR/rag-materials/manifest.json。"
        )
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    entries: list[ManifestEntry] = []
    for item in payload.get("documents", []):
        if item.get("dir") != COMPANY_DIR:
            continue
        kind = item.get("kind") or item.get("folder")
        if kind not in ALLOWED_KINDS:
            continue
        entries.append(
            ManifestEntry(
                kind=kind,
                name=item["name"],
                date=item["date"],
                title=item.get("title") or Path(item["name"]).stem,
                path=item["path"],
                url=item.get("url") or "",
                folder=item.get("folder") or kind,
            )
        )
    entries.sort(key=lambda entry: (entry.kind, entry.name))
    return entries
