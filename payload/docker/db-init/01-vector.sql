-- 仅在数据库卷第一次初始化时由 postgres 镜像执行（POSTGRES_DB 已由镜像创建）。
-- 应用本身不创建扩展，只检查；这一步相当于文档里"由人执行 CREATE EXTENSION vector"。
CREATE EXTENSION IF NOT EXISTS vector;
