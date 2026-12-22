"""拉起 worker 子进程。"""

from __future__ import annotations

import subprocess
import sys
import threading

from rag_agent.config import backend_dir


def spawn_ingestion_worker() -> None:
    """按需启动一个入库 worker 子进程，处理完所有 queued 文档后退出。"""
    proc = subprocess.Popen(  # noqa: S603
        [sys.executable, "-m", "worker.ingestion"],
        cwd=backend_dir(),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        start_new_session=True,
    )
    threading.Thread(target=proc.wait, daemon=True).start()  # 回收子进程，避免僵尸进程
