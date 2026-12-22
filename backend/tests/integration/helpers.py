from __future__ import annotations

import shutil
from pathlib import Path

from rag_ingest.domain import ManifestEntry
from rag_ingest.manifest import load_manifest


def copy_sample_tree(
    tmp_path: Path, names: list[tuple[str, str]]
) -> tuple[Path, list[ManifestEntry]]:
    data_dir = Path(__import__("os").environ["RAG_DATA_DIR"])
    materials = data_dir / "rag-materials"
    entries = load_manifest(materials / "manifest.json")
    selected = [entry for entry in entries if (entry.folder, entry.name) in names]
    root = tmp_path / "xinghua-002109"
    for entry in selected:
        dest = root / entry.folder / entry.name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(materials / entry.path, dest)
    return root, selected
