"""兼容旧导入：检索常量改由 planning.types 提供。"""

from rag_agent.agent.planning.types import (  # noqa: F401
    CANDIDATE_K,
    FILTER_OVERSAMPLE,
    FUSION_K,
    MAX_CANDIDATES,
    RETRY_EXTRA_CANDIDATES,
    RETRY_EXTRA_TOP_K,
    TOP_K,
)
