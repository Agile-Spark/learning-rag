"""受控初始化首位管理员：隐藏输入密码，不接受命令行密码或环境变量密码。"""

from __future__ import annotations

import argparse
import getpass
import sys

from rag_agent.config import ConfigError, load_settings
from rag_agent.identity.bootstrap import bootstrap_admin
from rag_agent.identity.errors import ConflictError
from rag_agent.infrastructure.db.connect import connect
from rag_agent.infrastructure.db.migrate import migrate


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m rag_agent.identity",
        description="交互式创建首位系统管理员。密码只从隐藏输入读取。",
    )
    parser.add_argument("--username", help="首位管理员登录名；缺省时交互输入")
    args = parser.parse_args(argv)
    try:
        settings = load_settings()
    except ConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    username = (args.username or input("首位管理员登录名：")).strip()
    password = getpass.getpass("首位管理员密码：")
    confirm = getpass.getpass("再次输入密码：")
    if password != confirm:
        print("两次输入的密码不一致。", file=sys.stderr)
        return 1
    conn = connect(settings.database_url)
    try:
        migrate(conn, settings.schema)
    finally:
        conn.close()
    try:
        user_id = bootstrap_admin(
            settings.database_url, settings.schema, username=username, password=password
        )
    except ConflictError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(f"已创建首位管理员 {username}（{user_id}）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
