"""文件存储。先实现本地目录，Storage 接口为以后换对象存储留口。"""

from __future__ import annotations

import os
import uuid
from pathlib import Path
from typing import Protocol


class StorageError(Exception):
    """存储键不合法等。"""


class Storage(Protocol):
    def new_temp(self) -> Path:
        """返回一个可写的临时文件路径（尚未存在）。"""

    def adopt(self, temp: Path, key: str) -> None:
        """把临时文件落为 key。"""

    def resolve(self, key: str) -> Path:
        """返回 key 对应的本地文件路径。"""

    def delete(self, key: str) -> None:
        """删除 key 对应的文件，不存在不报错。"""


class LocalStorage:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._tmp = self.root / ".tmp"
        self._tmp.mkdir(parents=True, exist_ok=True)

    def new_temp(self) -> Path:
        return self._tmp / uuid.uuid4().hex

    def resolve(self, key: str) -> Path:
        target = (self.root / key).resolve()
        if not target.is_relative_to(self.root.resolve()) or target == self.root.resolve():
            raise StorageError(f"非法存储键：{key}")
        return target

    def adopt(self, temp: Path, key: str) -> None:
        os.replace(temp, self.resolve(key))

    def delete(self, key: str) -> None:
        self.resolve(key).unlink(missing_ok=True)
