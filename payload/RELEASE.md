# 发布文档

如何把 nexa-agent 打成镜像、发布到服务器、升级、回滚与备份。首次部署的配置说明见 [docs/docker.md](../docs/docker.md)，本文只讲"发布"这件事。

## 1. 发布物

| 内容 | 位置 | 说明 |
|---|---|---|
| 后端镜像 | `nexa-agent-backend:<tag>` | `backend/Dockerfile`，FastAPI + 入库 worker，默认 CPU 版 torch |
| 前端镜像 | `nexa-agent-web:<tag>` | `frontend/Dockerfile`，nginx + 静态资源 |
| 编排与配置 | `payload/docker/` | `docker-compose.yml`、`.env.example`、`db-init/` |
| 数据库镜像 | `pgvector/pgvector:pg17` | 官方镜像，不自行构建 |

**不在镜像里的东西**（每台服务器各自准备，不随版本发布）：

- `payload/docker/.env`：数据库密码、模型密钥、可信 Origin
- `backend/model_config.yaml`：模型接入配置
- `models/BAAI/bge-m3`：BGE-M3 权重（约 2 GB）
- `data/`：上传的 PDF
- 数据库卷 `pgdata`

版本号以 git tag 为准（如 `v0.1.0`），镜像 tag 去掉 `v`（`0.1.0`）。

## 2. 发布前检查

在发布分支（`main`）上：

```bash
# 后端（backend/ 下）
uv sync --extra local && uv run ruff check . && uv run ruff format --check . && uv run pytest

# 前端（frontend/ 下）
npm ci && npm run lint && npm run typecheck && npm run build
```

另外确认：

- [ ] `git status` 干净，没有 `.env`、`model_config.yaml`、权重被意外加入
- [ ] 如果改了数据库迁移（`infrastructure/db/migrate.py`），已确认迁移对已有数据安全；涉及删表或重置文档状态的，在发布说明里写明
- [ ] `payload/docker/.env.example` 与新增的环境变量保持同步

## 3. 构建镜像

在仓库根执行。服务器通常是 `linux/amd64`，**在 Apple Silicon 的 Mac 上构建必须显式指定平台**，否则得到 arm64 镜像，在 x86 服务器上跑不起来。

```bash
export VERSION=0.1.0
export IMAGE_REGISTRY=registry.example.com/team/     # 不推仓库可留空，注意以 / 结尾
export IMAGE_TAG=$VERSION
export DOCKER_DEFAULT_PLATFORM=linux/amd64           # 目标服务器是 arm64 时改成 linux/arm64

docker compose -f payload/docker/docker-compose.yml --env-file payload/docker/.env.example build
```

> `--env-file payload/docker/.env.example` 只是让 compose 在没有真实 `.env` 的构建机上也能解析变量（构建不读取其中的密钥）；构建机上已有 `payload/docker/.env` 时可省略。

构建后检查：

```bash
docker images | grep nexa-agent
```

GPU 版镜像：在命令前加 `TORCH_BACKEND=auto`（或 `cu128` 等），建议使用不同的 `IMAGE_TAG`（如 `0.1.0-gpu`）以免与 CPU 版混淆。

## 4. 推送与分发

### 方式 A：镜像仓库（推荐）

```bash
docker login registry.example.com
docker compose -f payload/docker/docker-compose.yml --env-file payload/docker/.env.example push backend web
git tag v$VERSION && git push origin v$VERSION
```

### 方式 B：没有仓库，直接传镜像文件

```bash
docker save nexa-agent-backend:$VERSION nexa-agent-web:$VERSION | gzip > nexa-agent-$VERSION.tar.gz
scp nexa-agent-$VERSION.tar.gz user@server:/opt/nexa-agent/
# 服务器上
gunzip -c nexa-agent-$VERSION.tar.gz | docker load
```

## 5. 服务器首次发布

服务器上准备一个目录（例如 `/opt/nexa-agent`），只需要这些文件，不需要拉全部源码：

```
/opt/nexa-agent/
├── payload/docker/docker-compose.yml
├── payload/docker/db-init/01-vector.sql
├── payload/docker/.env                 # 由 .env.example 复制并填好
├── backend/model_config.yaml           # 模型接入配置
├── models/BAAI/bge-m3/                 # 权重
└── data/
```

服务器只拉取镜像，用 `up -d --no-build` 启动，不会用到 compose 里的 `build:` 段。在 `payload/docker/.env` 里写上：

```bash
IMAGE_REGISTRY=registry.example.com/team/
IMAGE_TAG=0.1.0
```

然后启动：

```bash
cd /opt/nexa-agent
docker compose -f payload/docker/docker-compose.yml pull backend web   # 方式 B 已 docker load 则跳过
docker compose -f payload/docker/docker-compose.yml up -d --no-build
docker compose -f payload/docker/docker-compose.yml ps
docker compose -f payload/docker/docker-compose.yml logs -f backend
```

## 6. 发布验证

```bash
curl -fsS http://localhost:8080/api/health          # {"status":"ok"}
```

先在 backend 容器执行 `python -m rag_agent.identity` 初始化首位管理员，再打开 `http://<服务器>:8080` 登录，依次检查：

1. 概览页能加载（说明数据库连通、迁移成功）
2. 文档管理：上传一份小 PDF → 点击「处理」→ 状态变为 `ok`（说明 worker 能拉起、权重挂载正确）
3. 检索调试能返回结果
4. 智能问答能流式输出并带引用（说明 `model_config.yaml` 与模型密钥正确；返回 503 即未配置 chat 模型）

## 7. 升级

```bash
# 1) 升级前先备份（见第 9 节）
# 2) 修改 payload/docker/.env 里的 IMAGE_TAG，然后
docker compose -f payload/docker/docker-compose.yml pull backend web
docker compose -f payload/docker/docker-compose.yml up -d --no-build
```

说明：

- 后端启动时会自动执行数据库迁移，**迁移只向前**，没有自动回滚。
- 升级时 `backend` 重启，进行中的入库任务会被中断，文档需要重新点「处理」；升级前确认没有 `processing` 状态的文档。
- 仅改了前端时，只需 `pull web` / `up -d web`，不影响后端。
- `db` 的镜像版本（`pg17`）不要随意改大版本，PostgreSQL 大版本升级需要 dump/restore。

## 8. 回滚

把 `IMAGE_TAG` 改回上一个版本并重启：

```bash
docker compose -f payload/docker/docker-compose.yml up -d --no-build
```

**如果新版本带了数据库迁移，仅回滚镜像不够**：旧版代码可能不兼容新表结构。此时需要用升级前的备份恢复数据库（第 9 节），再启动旧版本镜像。迁移是否破坏性，以发布说明为准。

## 9. 备份与恢复

需要备份两样东西：数据库（含向量、会话、轨迹）和 `data/uploads`（原始 PDF）。

```bash
# 备份数据库
docker compose -f payload/docker/docker-compose.yml exec -T db \
  sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > backup-$(date +%F).dump

# 备份上传文件
tar czf data-uploads-$(date +%F).tar.gz data/uploads
```

恢复数据库（**会覆盖现有数据，先停掉 backend，并先确认要覆盖的对象**）：

```bash
docker compose -f payload/docker/docker-compose.yml stop backend
docker compose -f payload/docker/docker-compose.yml exec -T db \
  sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists' < backup-2026-12-22.dump
docker compose -f payload/docker/docker-compose.yml start backend
```

> 备份文件含知识库内容与会话，按敏感数据保管，不要提交仓库。

## 10. 发布记录模板

每次发布在 PR / Release 说明里写一份：

```markdown
## vX.Y.Z（YYYY-MM-DD）

- 镜像：nexa-agent-backend:X.Y.Z / nexa-agent-web:X.Y.Z（CPU | GPU）
- 变更：……
- 数据库迁移：无 | 有（vN：……；是否可回滚：是 / 否）
- 新增 / 变更的环境变量：……（已同步 .env.example）
- 升级注意：……
- 验证：已通过第 6 节检查
```
