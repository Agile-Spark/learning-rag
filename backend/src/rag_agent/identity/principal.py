"""只读登录主体。角色每次从数据库读取，不缓存在登录记录里。"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True, slots=True)
class Principal:
    user_id: UUID
    username: str
    role: str
    csrf_token: str
    token_digest: str

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"

    @property
    def user_id_text(self) -> str:
        return str(self.user_id)
