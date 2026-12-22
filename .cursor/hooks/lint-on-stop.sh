#!/usr/bin/env bash
# stop: Agent 回合结束后对改动过的 Python 文件执行 ruff format/check，
# 仍有问题时通过 followup_message 让 Agent 继续修复。
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"

STATE_DIR="$ROOT/.cursor/hooks/state"
EDITED_FILE="$STATE_DIR/edited-files.txt"
mkdir -p "$STATE_DIR"

input="$(cat)"
status="$(printf '%s' "$input" | jq -r '.status // "completed"')"

# 用户中止或错误时不触发自动修复循环
if [[ "$status" != "completed" ]]; then
  printf '%s\n' '{}'
  exit 0
fi

# ruff 配置在 backend/pyproject.toml，ruff 会按文件所在目录自动向上发现，无需显式指定路径。
# 优先 PATH 上的 ruff，否则用 uvx
if command -v ruff >/dev/null 2>&1; then
  RUFF=(ruff)
elif command -v uv >/dev/null 2>&1; then
  RUFF=(uvx ruff)
else
  echo "lint-on-stop: 未找到 ruff/uv，跳过 lint" >&2
  printf '%s\n' '{}'
  exit 0
fi

collect_py_files() {
  local f
  local -a raw=()

  if [[ -f "$EDITED_FILE" ]]; then
    while IFS= read -r f || [[ -n "$f" ]]; do
      [[ -n "$f" ]] && raw+=("$f")
    done < <(sort -u "$EDITED_FILE")
  fi

  # 无编辑记录时，回退到 git 工作区变更
  if [[ ${#raw[@]} -eq 0 ]] && command -v git >/dev/null 2>&1; then
    while IFS= read -r f || [[ -n "$f" ]]; do
      [[ -n "$f" ]] && raw+=("$ROOT/$f")
    done < <(
      {
        git -C "$ROOT" diff --name-only --diff-filter=ACMR HEAD 2>/dev/null || true
        git -C "$ROOT" ls-files --others --exclude-standard 2>/dev/null || true
      } | grep -E '\.py$' || true
    )
  fi

  local -a out=()
  for f in "${raw[@]:-}"; do
    case "$f" in
      *.py)
        if [[ -f "$f" ]]; then
          case "$f" in
            */.venv/*|*/site-packages/*|*/__pycache__/*) continue ;;
          esac
          out+=("$f")
        fi
        ;;
    esac
  done

  if [[ ${#out[@]} -gt 0 ]]; then
    printf '%s\n' "${out[@]}" | awk 'NF && !seen[$0]++'
  fi
}

PY_FILES=()
while IFS= read -r f || [[ -n "$f" ]]; do
  [[ -n "$f" ]] && PY_FILES+=("$f")
done < <(collect_py_files || true)

if [[ ${#PY_FILES[@]} -eq 0 ]]; then
  rm -f "$EDITED_FILE"
  printf '%s\n' '{}'
  exit 0
fi

echo "lint-on-stop: linting ${#PY_FILES[@]} file(s)" >&2

format_log="$STATE_DIR/last-format.log"
check_log="$STATE_DIR/last-check.log"

set +e
"${RUFF[@]}" format "${PY_FILES[@]}" >"$format_log" 2>&1
format_code=$?
"${RUFF[@]}" check --fix "${PY_FILES[@]}" >"$check_log" 2>&1
fix_code=$?
"${RUFF[@]}" check "${PY_FILES[@]}" >>"$check_log" 2>&1
remain_code=$?
set -e

rm -f "$EDITED_FILE"

if [[ $remain_code -eq 0 ]]; then
  echo "lint-on-stop: clean (format=$format_code fix=$fix_code)" >&2
  printf '%s\n' '{}'
  exit 0
fi

python3 - "$format_code" "$fix_code" "$remain_code" "$format_log" "$check_log" <<'PY'
import json
import sys
from pathlib import Path

format_code, fix_code, remain_code = map(int, sys.argv[1:4])
format_log = Path(sys.argv[4])
check_log = Path(sys.argv[5])

parts = []
if format_log.is_file():
    parts.append(
        "### ruff format\n"
        + format_log.read_text(encoding="utf-8", errors="replace")
    )
if check_log.is_file():
    parts.append(
        "### ruff check\n"
        + check_log.read_text(encoding="utf-8", errors="replace")
    )
body = "\n\n".join(parts).strip()
if len(body) > 12000:
    body = body[:12000] + "\n...[truncated]..."

msg = (
    "stop hook 已对本次改动的 Python 文件执行 `ruff format` / `ruff check --fix`，"
    f"仍有未解决的 lint 问题（exit={remain_code}）。\n\n"
    "请根据下面输出修复代码，不要只复述错误；修完后继续你原来的任务。\n\n"
    f"```text\n{body}\n```\n"
)
print(json.dumps({"followup_message": msg}, ensure_ascii=False))
PY

exit 0
