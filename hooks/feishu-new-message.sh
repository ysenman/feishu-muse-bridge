#!/usr/bin/env bash
set -euo pipefail
source "$HATCH_HOOK_RUNTIME"

# 仓库位置：默认 ~/workspace/feishu-muse-bridge，换了地方就设 FEISHU_BRIDGE_DIR
DB="${FEISHU_BRIDGE_DIR:-$HOME/workspace/feishu-muse-bridge}/messages.db"
if [[ ! -f "$DB" ]]; then
  silent "feishu queue db not found"
fi

# Latest unreplied Feishu message, as JSON: {"id":2,"message_id":"om_...","content":"...","message_type":"text"} or null
# - 查询 status IN ('new','send_failed')：#2 的重试入口，发送失败的行会被重新唤醒。
# - 先把认领超时（processing 且 claimed_at 超过 10 分钟，worker 已崩溃）的行放回 new（#3）。
# P3：DB 路径经 sys.argv 传入，不插进 Python 源码（路径含单引号也不出错）；
# 查询失败不再 2>/dev/null 静默成 null，而是记一条错误日志再 silent。
PY_ERR_FILE="$(mktemp)"
if ! NEW_JSON=$(python3 -c "
import sqlite3, json, sys, time
c = sqlite3.connect(sys.argv[1])
now = int(time.time())
c.execute(\"UPDATE messages SET status='new', claimed_at=0 WHERE status='processing' AND claimed_at > 0 AND claimed_at < ?\", (now - 600,))
c.commit()
row = c.execute(\"SELECT id, message_id, message_type, content FROM messages WHERE status IN ('new', 'send_failed') ORDER BY id ASC LIMIT 1\").fetchone()
if row:
    print(json.dumps({'id': row[0], 'message_id': row[1], 'message_type': row[2], 'content': row[3]}, ensure_ascii=False))
else:
    print('null')
" "$DB" 2>"$PY_ERR_FILE"); then
  PY_ERR="$(head -c 500 "$PY_ERR_FILE")"
  rm -f "$PY_ERR_FILE"
  log "feishu new-message db query failed" "$(jq -cn --arg error "$PY_ERR" '{error: $error}')"
  silent "feishu queue db query failed"
fi
rm -f "$PY_ERR_FILE"

if [[ "$NEW_JSON" == "null" ]] || [[ -z "$NEW_JSON" ]]; then
  silent "no new feishu message"
fi

NEW_ID=$(printf '%s' "$NEW_JSON" | jq -r '.id')
# P3：一次 hook_state_get 存变量、一次 jq 取全部三个字段（原来 3 次 state 读 + 4 次 jq）。
STATE_JSON=$(hook_state_get)
IFS=$'\t' read -r LAST_ID LAST_AT LAST_ATTEMPTS <<< "$(printf '%s' "$STATE_JSON" | jq -r '[.last_woken_id // 0, .last_woken_at // 0, .attempts // 0] | @tsv')"
NOW=$(date +%s)

# If we already woke for this message less than 10 minutes ago, the worker is probably still working. Stay silent.
if [[ "$NEW_ID" == "$LAST_ID" ]] && [[ $((NOW - LAST_AT)) -lt 600 ]]; then
  silent "already woke for feishu message $NEW_ID"
fi

# L7（方案 a：attempts 计数 + stuck 标记，不改行状态）：
# 同一 id 第三次唤醒仍未离开 new/send_failed 时，payload 加 stuck: true，
# worker 见到先跳过它、处理后面的消息，再把卡住原因报给用户。
if [[ "$NEW_ID" == "$LAST_ID" ]]; then
  ATTEMPTS=$((LAST_ATTEMPTS + 1))
else
  ATTEMPTS=1
fi
STUCK=false
if [[ "$ATTEMPTS" -ge 3 ]]; then
  STUCK=true
fi
PAYLOAD=$(printf '%s' "$NEW_JSON" | jq -c --argjson stuck "$STUCK" '. + {stuck: $stuck}')

log "new feishu message" "$PAYLOAD"
hook_state_set "$(jq -cn --argjson id "$NEW_ID" --argjson at "$NOW" --argjson attempts "$ATTEMPTS" '{last_woken_id: $id, last_woken_at: $at, attempts: $attempts}')"
wake "new feishu message $NEW_ID" "$PAYLOAD"
