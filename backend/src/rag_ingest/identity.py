"""doc_id 与 doc_key 规则。"""

from __future__ import annotations

import re
from pathlib import Path

from rag_ingest.config import COMPANY_ID
from rag_ingest.domain import ManifestEntry

_DATE_PREFIX = re.compile(r"^(\d{4}-\d{2}-\d{2})_")
_YEAR = re.compile(r"(20\d{2}|19\d{2})")


def file_sha256(path: Path) -> str:
    import hashlib

    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def current_doc_key(filename: str) -> str:
    return Path(filename).stem


def internal_control_doc_key(filename: str, title: str, version_date: str) -> str:
    stem = Path(filename).stem
    stem = _DATE_PREFIX.sub("", stem)
    year_match = _YEAR.search(stem) or _YEAR.search(title)
    year = year_match.group(1) if year_match else version_date[:4]
    report_type = stem
    if year not in report_type:
        report_type = f"{year}年{report_type}"
    return report_type


def build_doc_key(entry: ManifestEntry) -> str:
    if entry.kind == "现行制度":
        return current_doc_key(entry.name)
    return internal_control_doc_key(entry.name, entry.title, entry.date)


def build_doc_id(kind: str, doc_key: str, version_date: str) -> str:
    return f"{COMPANY_ID}:{kind}:{doc_key}:{version_date}"
