#!/usr/bin/env bash
set -euo pipefail
source "$HATCH_HOOK_RUNTIME"

# 部署顺序红线（2026-12-09 盲区事故教训）：
#   先迁移 DB（重启服务使新列生效），再发布引用新列的 hook 脚本。
#   顺序反了会导致 hook 每轮查询失败、消息无人唤醒（2026-12-09 09:34–09:48
#   共 171 次失败，用户消息等了约 12 分钟）。
#   本脚本的查询已做列容错（缺列时用默认值代替：needs_agent 默认 1，
#   其余 0），顺序反了不再致命，但仍以“先迁移、后发布”为部署顺序。
#   唤醒记录的写入依赖 last_wake_at / wake_attempts 两列存在，旧结构库
#   上写入会失败（只记日志、不阻塞唤醒），退避退化为不生效——所以
#   迁移先行仍是硬性要求，doctor.py 也会为缺列报 FAIL。
DB="$HOME/workspace/feishu-muse-bridge/messages.db"
BRIDGE_DIR="$HOME/workspace/feishu-muse-bridge"
if [[ ! -f "$DB" ]]; then
  silent "feishu queue db not found"
fi

# J（防两轮重叠）：hook 每 5 秒一轮，快路径耗时超 5 秒时两轮可能重叠、
# 同时看到 last_wake_at=0 而重复唤醒同一行（目前靠认领 409 兜底）。
# 锁文件只归本 hook 用，不与 watchdog 或其它 hook 共用；拿不到锁就
# silent 退出、等下一轮。fd 9 随进程退出自动释放。
LOCK_FILE="$BRIDGE_DIR/feishu-new-message.lock"
exec 9>"$LOCK_FILE"
if ! flock -n 9; then
  silent "hook already running"
fi

# B1 健康信号不在此处写：见下方查询成功后的写入。查询失败时 hook_last_run
# 必须停在旧值，否则 doctor.py 会误判 hook 健康（2026-12-09 盲区事故中
# hook_last_run 每轮照写，doctor 全程报 hook 正常）。

# P3a（R-F3-01）：每轮扫描所有未处理行，不只看最旧一行。
# - 查询 status IN ('new','send_failed')：#2 的重试入口，发送失败的行会被重新唤醒。
# - 先把认领超时（processing 且 claimed_at 超过 5 分钟，worker 已崩溃）的行放回 new（#3）。
#   观测最长正常处理 237 秒，300 秒有余量；更长的任务由 worker 调 /renew 续认领。
# - P3：DB 路径经 sys.argv 传入，不插进 Python 源码（路径含单引号也不出错）；
#   查询失败不再 2>/dev/null 静默成 null，而是记一条错误日志再 silent。
# - 行数上限 50：防回补洪水时一次轮询扫全库。
PY_ERR_FILE="$(mktemp)"
if ! ROWS_JSON=$(python3 -c "
import sqlite3, json, sys, time
c = sqlite3.connect(sys.argv[1])
now = int(time.time())
c.execute(\"UPDATE messages SET status='new', claimed_at=0 WHERE status='processing' AND claimed_at > 0 AND claimed_at < ?\", (now - 300,))
c.commit()
# 列容错（2026-12-09 盲区事故）：A3 四列与每行退避两列可能尚未迁移进
# DB；先读 PRAGMA table_info，只选已存在的列，缺失的列用默认值代替，
# 保证旧结构 DB 也能正常返回行、绝不因缺列整轮失败。
# 缺列默认值：needs_agent 默认 1（退回 A3 之前行为——send_failed 行
# 交给 agent 处理，不静默丢行）；其余列默认 0。
cols = {r[1] for r in c.execute(\"PRAGMA table_info(messages)\").fetchall()}
opt = ((\"send_attempts\", \"0\"), (\"retry_at\", \"0\"), (\"first_attempt_at\", \"0\"), (\"needs_agent\", \"1\"), (\"last_wake_at\", \"0\"), (\"wake_attempts\", \"0\"))
sel = \", \".join(cn if cn in cols else dflt + \" AS \" + cn for cn, dflt in opt)
rows = c.execute(\"SELECT id, message_id, message_type, content, source, fast_path_failed_at, status, \" + sel + \" FROM messages WHERE status IN ('new', 'send_failed') ORDER BY CASE WHEN trim(content) LIKE '/stop%' OR trim(content) LIKE '/new%' THEN 0 ELSE 1 END, id ASC LIMIT 50\").fetchall()
print(json.dumps([{'id': r[0], 'message_id': r[1], 'message_type': r[2], 'content': r[3], 'source': r[4], 'fast_path_failed_at': r[5], 'status': r[6], 'send_attempts': r[7] or 0, 'retry_at': r[8] or 0, 'first_attempt_at': r[9] or 0, 'needs_agent': r[10] or 0, 'last_wake_at': r[11] or 0, 'wake_attempts': r[12] or 0} for r in rows], ensure_ascii=False))
" "$DB" 2>"$PY_ERR_FILE"); then
  PY_ERR="$(head -c 500 "$PY_ERR_FILE")"
  rm -f "$PY_ERR_FILE"
  log "feishu new-message db query failed" "$(jq -cn --arg error "$PY_ERR" '{error: $error}')"
  # 查询失败时不碰 hook_last_run（否则 doctor 误判 hook 健康），改写
  # hook_last_error（首行时间戳 + 错误信息）供 doctor 比对；
  # 写失败不阻塞 silent。
  { date +%s; printf '%s\n' "$PY_ERR"; } > "$BRIDGE_DIR/hook_last_error" || true
  silent "feishu queue db query failed"
fi
rm -f "$PY_ERR_FILE"

# B1：健康信号只在查询成功后写。doctor.py 以此判断 hook 是否还在跑
# （30 秒内未更新 = hook 停了）；写失败不阻塞轮询。
date +%s > "$BRIDGE_DIR/hook_last_run" || true

if [[ "$ROWS_JSON" == "null" ]] || [[ "$ROWS_JSON" == "[]" ]] || [[ -z "$ROWS_JSON" ]]; then
  silent "no new feishu message"
fi

DM_CHAT_ID=""
if [[ -f "$BRIDGE_DIR/.env" ]]; then
  DM_CHAT_ID="$(grep -m1 '^FEISHU_DM_CHAT_ID=' "$BRIDGE_DIR/.env" | cut -d= -f2- || true)"
fi

NOW=$(date +%s)

FP_PY="$BRIDGE_DIR/.venv/bin/python"
# 单轮快路径调用（handle / card-action）上限 3 次，防一次轮询耗时过长；
# 命中上限且无待唤醒行时 silent，剩余行下轮（5 秒后）再处理。
MAX_FP_CALLS=3
FP_CALLS=0
# 本轮被快路径处理掉的行数与首个被退避挡住的行 id（用于结尾的 silent 文案，
# 与改前行为一致：无事可做且全被退避挡住时报 already woke）。
HANDLED=0
THROTTLED_ID=""

# 每行唤醒退避（2026-12-09 审计，替代旧的全局单槽节流）：
# 旧节流只有一个 last_woken_id 槽，A、B 两条新消息同时在时 B 一来就把
# 槽占了，A 下一轮又能被唤醒——重复的 worker 认领拿 409 退出，白烧
# 一次启动；stuck 计数也一插队就清零。现在按行记账：每行在库里记
# last_wake_at（上次唤醒时间）与 wake_attempts（已唤醒次数），退避按
# 次数阶梯：唤过 1 次等 90 秒、2 次等 180 秒、3 次等 360 秒、4 次及
# 以上等 600 秒封顶。正常 worker 15–25 秒就认领，90 秒门槛盖住启动
# 期；真卡住的行第一次重唤醒最多等 90 秒，不再是 10 分钟。
backoff_secs() { # backoff_secs <wake_attempts>
  case "$1" in
    0) echo 0 ;;
    1) echo 90 ;;
    2) echo 180 ;;
    3) echo 360 ;;
    *) echo 600 ;;
  esac
}

# 行是否在退避期内：从未唤醒（last_wake_at=0）立即唤；否则看距离上次
# 唤醒是否满了该次数对应的退避。返回 0 = 在期内（别唤），1 = 可唤。
in_backoff() { # in_backoff <row_json>
  local last attempts wait
  last=$(printf '%s' "$1" | jq -r '.last_wake_at // 0')
  attempts=$(printf '%s' "$1" | jq -r '.wake_attempts // 0')
  if [[ "$last" -eq 0 ]]; then return 1; fi
  wait=$(backoff_secs "$attempts")
  [[ $((NOW - last)) -lt "$wait" ]]
}

row_json_for() {
  local row_id="$1"
  printf '%s' "$ROWS_JSON" | jq -c --argjson id "$row_id" '.[] | select(.id == $id)'
}

# 唤醒某一行：先写库再唤醒——记下本次唤醒时间与次数（每行记账的退避
# 依据），写完再调用 wake()。stuck 按本次唤醒的序号判：attempts（本次
# 是第几次唤醒）>=3 时 payload 加 stuck: true，与旧语义一致（第三次
# 唤醒仍未离开 new/send_failed），按行记账、插队清不掉。
# 写库失败只记日志、不阻塞唤醒（旧结构库无此两列时写失败是预期的退
# 化：退避不生效，但绝不能把 hook 弄瞎）。
wake_row() {
  local row_id="$1" row_json="$2"
  local prev_attempts attempts stuck=false
  prev_attempts=$(printf '%s' "$row_json" | jq -r '.wake_attempts // 0')
  attempts=$((prev_attempts + 1))
  if [[ "$attempts" -ge 3 ]]; then
    stuck=true
  fi
  local wake_err
  wake_err="$(mktemp)"
  if ! python3 -c "
import sqlite3, sys
c = sqlite3.connect(sys.argv[1])
c.execute(\"UPDATE messages SET last_wake_at=?, wake_attempts=wake_attempts+1 WHERE id=?\", (int(sys.argv[2]), int(sys.argv[3])))
c.commit()
" "$DB" "$NOW" "$row_id" 2>"$wake_err"; then
    log "feishu wake record failed" "$(jq -cn --arg error "$(head -c 300 "$wake_err")" --argjson id "$row_id" '{id: $id, error: $error}')" || true
  fi
  rm -f "$wake_err"
  # 第三次及以上唤醒仍未解决——确定性卡死告知。
  # fast_path stuck 每行只发一次（stuck_sent 表），worker 收到
  # stuck:true 的 payload 后不再重复告知，只处理/汇报。发送失败不
  # 阻塞唤醒（worker 的 stuck 汇报仍是兜底）。
  if [[ "$stuck" == "true" ]] && executor_available; then
    if ! PYTHONPATH="$BRIDGE_DIR" "$FP_PY" -m feishu_bridge.tools.fast_path stuck "$row_id" >/dev/null 2>&1; then
      log "feishu stuck notice failed" "$(jq -cn --argjson id "$row_id" '{id: $id}')" || true
    fi
  fi
  local payload
  payload=$(printf '%s' "$row_json" | jq -c --argjson stuck "$stuck" '. + {stuck: $stuck}')
  log "new feishu message" "$payload"
  wake "new feishu message $row_id" "$payload"
}

# P3b：确定性执行器可用性守卫（D-F3-10）：.venv 或 fast_path.py 缺失时
# 不走执行器分支，直接回落唤醒（防执行器本身跑不起来时行被静默吞掉）。
executor_available() {
  [[ -x "$FP_PY" ]] && [[ -f "$BRIDGE_DIR/feishu_bridge/tools/fast_path.py" ]]
}

# --- 1) card_action 行优先（P3b 执行器；send_failed 的卡片行也走执行器重试） ---
while IFS= read -r row_id; do
  [[ -z "$row_id" ]] && continue
  if [[ "$FP_CALLS" -ge "$MAX_FP_CALLS" ]]; then
    break
  fi
  if ! executor_available; then
    log "card action executor unavailable, falling back to worker" "$(jq -cn --argjson id "$row_id" '{id: $id}')" || true
    if in_backoff "$(row_json_for "$row_id")"; then
      [[ -z "$THROTTLED_ID" ]] && THROTTLED_ID="$row_id"
      continue
    fi
    wake_row "$row_id" "$(row_json_for "$row_id")"
  fi
  FP_CALLS=$((FP_CALLS + 1))
  set +e
  PYTHONPATH="$BRIDGE_DIR" "$FP_PY" -m feishu_bridge.tools.fast_path card-action "$row_id" >/dev/null 2>&1
  FP_RC=$?
  set -e
  if [[ "$FP_RC" -eq 2 ]]; then
    if in_backoff "$(row_json_for "$row_id")"; then
      [[ -z "$THROTTLED_ID" ]] && THROTTLED_ID="$row_id"
      continue
    fi
    log "card action executor fallback" "$(jq -cn --argjson id "$row_id" '{id: $id}')" || true
    wake_row "$row_id" "$(row_json_for "$row_id")"
  fi
  # rc 0/1：已处理或已写失败态，不唤醒；继续扫下一行。
  HANDLED=$((HANDLED + 1))
done <<< "$(printf '%s' "$ROWS_JSON" | jq -r '.[] | select(.message_type == "card_action") | .id')"

# --- 2) 非卡片动作的 new 行（text/post/image/file/video/audio）：interim → 快路径 handle → 唤醒 ---
# 2026-12-09 修：原来只选 text 行，post/图片/文件/视频/audio 行 status=new 时
# 永远唤不醒 worker（队列 34 行“[图片] 翻译一下”卡了 10 分钟就是这么来的）。
# handle 内部只对 new/text 走快路径（其它类型直接返回 2 唤醒），interim
# 不匹配内容时不发，所以放宽选择器是安全的；send_failed 行仍走第 3 段。
while IFS= read -r row_id; do
  [[ -z "$row_id" ]] && continue
  row_json=$(row_json_for "$row_id")
  if in_backoff "$row_json"; then
    [[ -z "$THROTTLED_ID" ]] && THROTTLED_ID="$row_id"
    continue
  fi
  # P0 意图分类（只读，M1 度量复核用）：只写 intent 列与日志，不改变路由。
  if ! FEISHU_DM_CHAT_ID="$DM_CHAT_ID" PYTHONPATH="$BRIDGE_DIR" python3 -m feishu_bridge.tools.intent_classifier "$DB" "$row_id" >/dev/null 2>&1; then
    log "feishu intent classify failed" "$(jq -cn --argjson id "$row_id" '{id: $id}')" || true
  fi
  # P3b interim：不 claim 行，发送与否不影响后续唤醒。
  if executor_available; then
    set +e
    PYTHONPATH="$BRIDGE_DIR" "$FP_PY" -m feishu_bridge.tools.fast_path interim "$row_id" >/dev/null 2>&1
    set -e
  fi
  if [[ "$FP_CALLS" -ge "$MAX_FP_CALLS" ]]; then
    break
  fi
  FP_CALLS=$((FP_CALLS + 1))
  set +e
  PYTHONPATH="$BRIDGE_DIR" "$FP_PY" -m feishu_bridge.tools.fast_path handle "$row_id" >/dev/null 2>&1
  FP_RC=$?
  set -e
  if [[ "$FP_RC" -ne 0 ]]; then
    # rc 2：未命中快路径；其它 rc：执行器不可用/出错——都回落唤醒 worker，
    # 不静默吞行（handle 内部失败时已先 release，worker 的 claim 不会 409）。
    wake_row "$row_id" "$row_json"
  fi
  # rc 0：快路径已回复，不唤醒；继续扫下一行。
  HANDLED=$((HANDLED + 1))
done <<< "$(printf '%s' "$ROWS_JSON" | jq -r '.[] | select(.message_type != "card_action" and .status == "new") | .id')"

# --- 3) send_failed 的非卡片行：只在“不可重试（needs_agent=1）”或
# “自动重试已用完（send_attempts>=8）”时唤醒 agent；其余由 queue_api
# 的重试线程自己处理（A3）。needs_agent 由 /reply 失败分类或重试线程
# 在 1 小时/8 次耗尽时写列，hook 不解析 send_error 文本。
# 注意：第 2 段（非卡片 new 行都唤醒，2026-12-09 修）原样保留。
while IFS= read -r row_id; do
  [[ -z "$row_id" ]] && continue
  row_json=$(row_json_for "$row_id")
  if in_backoff "$row_json"; then
    [[ -z "$THROTTLED_ID" ]] && THROTTLED_ID="$row_id"
    continue
  fi
  wake_row "$row_id" "$row_json"
done <<< "$(printf '%s' "$ROWS_JSON" | jq -r '.[] | select(.status == "send_failed" and .message_type != "card_action" and (.needs_agent == 1 or .send_attempts >= 8)) | .id')"

if [[ "$HANDLED" -eq 0 ]] && [[ -n "$THROTTLED_ID" ]]; then
  silent "already woke for feishu message $THROTTLED_ID"
fi
silent "no feishu message needs a worker"
