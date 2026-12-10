#!/usr/bin/env bash
# afterFileEdit: 记录本轮 Agent 改过的文件，供 stop lint 使用。
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
STATE_DIR="$ROOT/.cursor/hooks/state"
EDITED_FILE="$STATE_DIR/edited-files.txt"

mkdir -p "$STATE_DIR"

input="$(cat)"
file_path="$(printf '%s' "$input" | jq -r '.file_path // empty')"

if [[ -n "$file_path" ]]; then
  printf '%s\n' "$file_path" >>"$EDITED_FILE"
fi

# afterFileEdit 无需结构化输出
exit 0
