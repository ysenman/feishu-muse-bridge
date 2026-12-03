#!/usr/bin/env bash
set -euo pipefail
source "$HATCH_HOOK_RUNTIME"

# 仓库位置：默认 ~/workspace/feishu-muse-bridge，换了地方就设 FEISHU_BRIDGE_DIR
DB="${FEISHU_BRIDGE_DIR:-$HOME/workspace/feishu-muse-bridge}/messages.db"
if [[ ! -f "$DB" ]]; then
  silent "feishu queue db not found"
fi

# Latest unreplied Feishu message, as JSON: {"id":2,"message_id":"om_...","content":"...","message_type":"text"} or null
NEW_JSON=$(python3 -c "
import sqlite3, json, sys
c = sqlite3.connect('$DB')
row = c.execute(\"SELECT id, message_id, message_type, content FROM messages WHERE status='new' ORDER BY id ASC LIMIT 1\").fetchone()
if row:
    print(json.dumps({'id': row[0], 'message_id': row[1], 'message_type': row[2], 'content': row[3]}, ensure_ascii=False))
else:
    print('null')
" 2>/dev/null || echo "null")

if [[ "$NEW_JSON" == "null" ]] || [[ -z "$NEW_JSON" ]]; then
  silent "no new feishu message"
fi

NEW_ID=$(printf '%s' "$NEW_JSON" | jq -r '.id')
LAST_ID=$(hook_state_get | jq -r '.last_woken_id // 0')
LAST_AT=$(hook_state_get | jq -r '.last_woken_at // 0')
NOW=$(date +%s)

# If we already woke for this message less than 10 minutes ago, the worker is probably still working. Stay silent.
if [[ "$NEW_ID" == "$LAST_ID" ]] && [[ $((NOW - LAST_AT)) -lt 600 ]]; then
  silent "already woke for feishu message $NEW_ID"
fi

log "new feishu message" "$NEW_JSON"
hook_state_set "$(jq -cn --argjson id "$NEW_ID" --argjson at "$NOW" '{last_woken_id: $id, last_woken_at: $at}')"
wake "new feishu message $NEW_ID" "$NEW_JSON"
