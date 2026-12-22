"""日志初始化。后续的追踪与指标也放在 observability 下。"""

from __future__ import annotations

import logging
import sys


def setup_logging(level: int = logging.INFO) -> None:
    logging.basicConfig(level=level, stream=sys.stderr, format="%(levelname)s %(message)s")
