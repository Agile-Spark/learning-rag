# 前端镜像：构建静态资源，由 nginx 托管并把 /api 反代到后端（见 nginx.conf）。
# 构建上下文是 frontend/，见 payload/docker/docker-compose.yml。

# ---------- build ----------
FROM node:22-alpine AS build
WORKDIR /app

# 仓库统一使用 npm（pnpm-lock.yaml 不使用）
COPY package.json package-lock.json ./
RUN npm ci

COPY . .
RUN npm run build

# ---------- runtime ----------
FROM nginx:1.27-alpine AS runtime

COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html

EXPOSE 80
HEALTHCHECK --interval=15s --timeout=3s --retries=3 \
    CMD wget -q --spider http://127.0.0.1/ || exit 1
