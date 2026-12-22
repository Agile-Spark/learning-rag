# 后端镜像：FastAPI 管理后台 + 入库 worker（由 API 按需 `python -m worker.ingestion` 拉起，同一镜像）。
# 构建上下文是 backend/，见 payload/docker/docker-compose.yml。
#
# TORCH_BACKEND：torch 的来源，传给 `uv pip install --torch-backend`。
#   cpu（默认）  只装 CPU 版 torch，镜像小很多，适合没有 GPU 的服务器
#   auto / cu128 等   让 uv 自行选择 / 指定 CUDA 版本，镜像会多出几 GB 的 nvidia-* 依赖
ARG PYTHON_VERSION=3.12

# ---------- builder：按 uv.lock 装依赖 ----------
FROM python:${PYTHON_VERSION}-slim AS builder

ARG TORCH_BACKEND=cpu
ENV UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN pip install --no-cache-dir uv

WORKDIR /build
COPY pyproject.toml uv.lock ./

# 与本机 `uv sync --extra local` 等价（真实 BGE-M3 需要 sentence-transformers / torch），
# 只是先导出成 requirements，才能让 CPU 构建不去拉 nvidia-* / triton。
RUN uv export --frozen --no-dev --extra local --no-emit-project --no-hashes -o requirements.txt \
    && if [ "$TORCH_BACKEND" = "cpu" ]; then \
         grep -vE '^(nvidia-|cuda-|triton)' requirements.txt > requirements.cpu.txt \
         && mv requirements.cpu.txt requirements.txt; \
       fi \
    && uv venv /opt/venv \
    && uv pip install --python /opt/venv/bin/python --torch-backend="$TORCH_BACKEND" -r requirements.txt

# ---------- runtime ----------
FROM python:${PYTHON_VERSION}-slim AS runtime

# 代码不装成包，直接放进 PYTHONPATH；backend_dir() 由包位置推导为 /app，
# API 拉起 worker 时 cwd=/app、sys.executable 即 venv 的 python，环境变量原样继承。
ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONPATH=/app/src \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HF_HUB_OFFLINE=1 \
    TRANSFORMERS_OFFLINE=1

COPY --from=builder /opt/venv /opt/venv

WORKDIR /app
COPY src ./src

# 上传文件与模型权重通过卷挂载（compose 里是 /data 与 /models），不打进镜像。
EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=5s --start-period=30s --retries=5 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)"

CMD ["uvicorn", "api.admin.app:app", "--host", "0.0.0.0", "--port", "8000"]
