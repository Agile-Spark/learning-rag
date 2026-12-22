"""入库 worker：python -m worker.ingestion。

由管理后台 API 在触发「处理」后按需启动；处理完所有 queued 文档后退出。全局同一时刻只会有一个在跑。
"""
