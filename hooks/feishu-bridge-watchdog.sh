#!/usr/bin/env bash
# 看门狗：飞书网关 + 队列 API 掉线或丢 unit 时自己恢复，恢复不了才叫醒 agent。
# 每 60 秒跑一次。只在修不好时 wake，平时 silent，不消耗 token。
# 另有 wss 心跳检查（$BRIDGE/wss_status.json）与断线 episode 跟踪（hook state）。
# 注意：传给 log / wake / silent 的第二个参数必须是 JSON（jq -cn 构造），
# 否则 runtime 校验失败、set -e 下脚本直接退出。
# 仓库位置：默认 ~/workspace/feishu-muse-bridge，换了地方就设 FEISHU_BRIDGE_DIR。
# BRIDGE / SYSTEMD_DIR 可用环境变量覆盖（沙盒测试用），默认是真实路径。
set -euo pipefail
source "$HATCH_HOOK_RUNTIME"

BRIDGE="${BRIDGE:-${FEISHU_BRIDGE_DIR:-$HOME/workspace/feishu-muse-bridge}}"
SYSTEMD_DIR="${SYSTEMD_DIR:-/etc/systemd/system}"
FAILED=""
UNIT_WAS_MISSING=0
UNIT_REINSTALLED=0
VM_REPLACED_EPISODE=0

# ---- 重启前快照（虚拟机被替换的判断依据）----
# 网关启动时会先把 wss_status.json 写成未连接（last_heartbeat_at=0），
# 所以必须在 fix_unit 启动服务之前把旧心跳记下来；否则断线时长无从估计。
# PRE_HB_MS：旧 last_heartbeat_at（毫秒，0=缺失/被清零）；
# PRE_HB_MTIME：旧心跳文件的最后修改时间（秒，0=文件不存在）。
PRE_HB_MS="0"
PRE_HB_MTIME="0"
if [[ -f "$BRIDGE/wss_status.json" ]]; then
  PRE_HB_MS=$(jq -r '.last_heartbeat_at // 0' "$BRIDGE/wss_status.json" 2>/dev/null || echo "0")
  PRE_HB_MTIME=$(stat -c %Y "$BRIDGE/wss_status.json" 2>/dev/null || echo "0")
fi
case "$PRE_HB_MS" in ''|*[!0-9-]*) PRE_HB_MS="0" ;; esac
case "$PRE_HB_MTIME" in ''|*[!0-9-]*) PRE_HB_MTIME="0" ;; esac

# 估计断线开始的秒时间戳：优先用重启前的心跳（网关每 30 秒刷新一次，
# 误差在 30 秒内）；心跳被清零/缺失时退到文件的最后修改时间（网关断线
# 或退出前最后一次写文件的时间）；都拿不到返回 0（无法估计，不编数字）。
estimate_disconnect_epoch() {
  if [[ "$PRE_HB_MS" -gt 0 ]]; then
    echo $((PRE_HB_MS / 1000))
    return
  fi
  if [[ "$PRE_HB_MTIME" -gt 0 ]]; then
    echo "$PRE_HB_MTIME"
    return
  fi
  echo 0
}

fix_unit() {
  local unit="$1" svc="$2"
  if [[ ! -f "$SYSTEMD_DIR/$unit" ]]; then
    # /etc 下的 unit 文件只会在虚拟机被替换时消失：这就是断线发生在
    # 看门狗停跑期间的信号（本轮之前没有任何 FAILED 轮询能观测到它）。
    UNIT_WAS_MISSING=1
    if [[ -f "$BRIDGE/systemd/$unit" ]]; then
      # unit 是模板（@BRIDGE_DIR@ 占位符），先渲染再安装，不要直接 cp
      sed "s|@BRIDGE_DIR@|$BRIDGE|g" "$BRIDGE/systemd/$unit" > "/tmp/$unit" 2>/dev/null || { FAILED="$FAILED $svc:unit-render-failed"; return; }
      cp "/tmp/$unit" "$SYSTEMD_DIR/$unit" 2>/dev/null || { FAILED="$FAILED $svc:unit-copy-failed"; return; }
      systemctl daemon-reload 2>/dev/null || { FAILED="$FAILED $svc:daemon-reload-failed"; return; }
      systemctl enable "$unit" >/dev/null 2>&1 || true
      UNIT_REINSTALLED=1
      log "feishu watchdog: reinstalled missing unit $unit"
    else
      FAILED="$FAILED $svc:unit-missing-no-canonical-copy"
      return
    fi
  fi
  if ! systemctl is-active --quiet "$unit" 2>/dev/null; then
    systemctl start "$unit" 2>/dev/null || { FAILED="$FAILED $svc:start-failed"; return; }
    log "feishu watchdog: restarted $svc"
  fi
}

fix_unit "feishu-gateway.service" "gateway"
fix_unit "feishu-queue-api.service" "queue_api"

# 队列接口健康检查（刚起的服务要等几秒才监听端口，重试几次再判失败）
HEALTH_OK=0
for _ in 1 2 3 4 5; do
  if curl -fsS --max-time 5 http://127.0.0.1:8765/health >/dev/null 2>&1; then
    HEALTH_OK=1
    break
  fi
  sleep 2
done
if [[ "$HEALTH_OK" != "1" ]]; then
  FAILED="$FAILED queue_api:health-check-failed"
fi

# wss 心跳检查：网关进程活着不代表 wss 还连着。
# wss_status.json 由网关写；缺失或解析失败按失联处理。
# 失联时只 restart 已 active 的网关；restart 后不立刻判恢复，等下次心跳确认。
WSS_STALE=0
WSS_CONNECTED="false"
WSS_LAST_HB="0"
if [[ -f "$BRIDGE/wss_status.json" ]]; then
  WSS_CONNECTED=$(jq -r '.connected // false' "$BRIDGE/wss_status.json" 2>/dev/null || echo "false")
  WSS_LAST_HB=$(jq -r '.last_heartbeat_at // 0' "$BRIDGE/wss_status.json" 2>/dev/null || echo "0")
fi
case "$WSS_LAST_HB" in ''|*[!0-9-]*) WSS_LAST_HB="0" ;; esac
NOW_MS=$(date +%s%3N)
if [[ "$WSS_CONNECTED" != "true" ]]; then
  WSS_STALE=1
elif [[ $((NOW_MS - WSS_LAST_HB)) -gt 180000 ]]; then
  WSS_STALE=1
fi
if [[ "$WSS_STALE" == "1" ]]; then
  FAILED="$FAILED gateway:wss-stale"
  if systemctl is-active --quiet feishu-gateway.service 2>/dev/null; then
    if systemctl restart feishu-gateway.service 2>/dev/null; then
      log "feishu watchdog: restarted gateway (wss stale)"
    else
      FAILED="$FAILED gateway:wss-restart-failed"
    fi
  fi
fi

# ---- 断线 episode 跟踪（hook state）----
# 状态字段：outage_since（断线开始的秒时间戳，0 = 无 open episode）、
# cause（首次失败原因）、notified（断线期间是否已 wake 通知过）、
# last_wake_at（上次 wake 的秒时间戳，10 分钟节流用）。
STATE=$(hook_state_get)
OUTAGE_SINCE=$(printf '%s' "$STATE" | jq -r '.outage_since // 0')
EP_CAUSE=$(printf '%s' "$STATE" | jq -r '.cause // ""')
NOTIFIED=$(printf '%s' "$STATE" | jq -r '.notified // false')
LAST=$(printf '%s' "$STATE" | jq -r '.last_wake_at // 0')
NOW=$(date +%s)

save_episode() {
  # $1=outage_since $2=cause $3=notified(true/false) $4=last_wake_at
  hook_state_set "$(jq -cn --argjson outage_since "$1" --arg cause "$2" --argjson notified "$3" --argjson last_wake_at "$4" \
    '{outage_since: $outage_since, cause: $cause, notified: $notified, last_wake_at: $last_wake_at}')"
}

clear_episode() {
  # 只保留 last_wake_at（节流仍需要），清除 episode 字段。
  hook_state_set "$(jq -cn --argjson last_wake_at "$1" '{last_wake_at: $last_wake_at}')"
}

read_backfill() {
  if [[ -f "$BRIDGE/wss_status.json" ]]; then
    jq -c '.last_backfill // null' "$BRIDGE/wss_status.json" 2>/dev/null || echo "null"
  else
    echo "null"
  fi
}

if [[ -n "$FAILED" ]]; then
  # 从 FAILED 里取失败原因：每段 "svc:reason" 取第一个冒号后的 reason，
  # 第一段的 reason 即本次断线的首次失败原因。
  FIRST_CAUSE=""
  for _token in $FAILED; do
    _reason="${_token#*:}"
    if [[ -z "$FIRST_CAUSE" ]]; then
      FIRST_CAUSE="$_reason"
    fi
  done
  if [[ "$OUTAGE_SINCE" == "0" ]]; then
    OUTAGE_SINCE="$NOW"
    EP_CAUSE="$FIRST_CAUSE"
    NOTIFIED="false"
    if [[ "$UNIT_WAS_MISSING" == "1" ]]; then
      # 本轮重装过 unit：虚拟机被替换过，断线早在本轮之前就开始了。
      # 把 episode 起点回拨到最后一次心跳，避免把几十分钟的断线算成几十秒；
      # 原因也如实记为 vm-replaced（不是本轮才观测到的 wss-stale）。
      EST_START=$(estimate_disconnect_epoch)
      if [[ "$EST_START" -gt 0 && "$EST_START" -lt "$NOW" ]]; then
        OUTAGE_SINCE="$EST_START"
        EP_CAUSE="vm-replaced"
        if [[ $((NOW - EST_START)) -gt 60 ]]; then
          VM_REPLACED_EPISODE=1
        fi
      fi
    fi
  fi
  DOWNTIME=$((NOW - OUTAGE_SINCE))
  if [[ $((NOW - LAST)) -lt 600 ]]; then
    save_episode "$OUTAGE_SINCE" "$EP_CAUSE" "$NOTIFIED" "$LAST"
    silent "feishu watchdog still failing (throttled)" "$(jq -cn --arg failed "$FAILED" --argjson downtime "$DOWNTIME" --arg cause "$EP_CAUSE" \
      '{failed: $failed, recovered: false, downtime_seconds: $downtime, cause: $cause}')"
  fi
  if [[ "$VM_REPLACED_EPISODE" == "1" ]]; then
    # 虚拟机被替换、断线早已超过 60 秒：仍 wake still-down 让 agent 检查，
    # 但 NOTIFIED 保持 false——still-down worker 按规则不打扰用户，
    # 下一轮确认恢复后由恢复分支补发一次通知，用户只会收到恢复那一条。
    save_episode "$OUTAGE_SINCE" "$EP_CAUSE" "false" "$NOW"
  else
    save_episode "$OUTAGE_SINCE" "$EP_CAUSE" "true" "$NOW"
  fi
  wake "feishu bridge watchdog: recovery failed" "$(jq -cn --arg failed "$FAILED" --argjson downtime "$DOWNTIME" --arg cause "$EP_CAUSE" \
    '{failed: $failed, recovered: false, downtime_seconds: $downtime, cause: $cause}')"
fi

if [[ "$OUTAGE_SINCE" != "0" ]]; then
  # 本轮无失败，断线结束。
  DOWNTIME=$((NOW - OUTAGE_SINCE))
  if [[ "$DOWNTIME" -gt 60 && "$NOTIFIED" == "false" ]]; then
    # 断线超过 60 秒且期间没通知过：wake 一次告知恢复情况，再清除 episode。
    # 注意：先清 state 再 wake（wake 会直接 exit，后面的清 state 跑不到）。
    BACKFILL_JSON=$(read_backfill)
    clear_episode "$LAST"
    wake "feishu bridge recovered" "$(jq -cn --argjson downtime "$DOWNTIME" --arg cause "$EP_CAUSE" --argjson backfill "$BACKFILL_JSON" \
      '{recovered: true, downtime_seconds: $downtime, cause: $cause, backfill: $backfill}')"
  fi
  # downtime <= 60，或断线期间已通知过：静默恢复，不打扰用户。
  clear_episode "$LAST"
  silent "feishu bridge recovered" "$(jq -cn --argjson downtime "$DOWNTIME" --arg cause "$EP_CAUSE" \
    '{recovered: true, downtime_seconds: $downtime, cause: $cause}')"
fi

# 虚拟机被替换、但本轮检查已全部通过（网关已重连）：断线发生在看门狗
# 停跑期间，没有任何 FAILED 轮询打开过 episode，上面恢复分支跑不到。
# 用重启前的心跳估计断线时长，超过 60 秒就补发一次恢复通知（附回补结果）；
# 不超过 60 秒，或估计不出来（心跳与文件时间都拿不到），则静默，不编数字。
if [[ "$UNIT_REINSTALLED" == "1" && "$OUTAGE_SINCE" == "0" ]]; then
  EST_START=$(estimate_disconnect_epoch)
  if [[ "$EST_START" -gt 0 && "$EST_START" -lt "$NOW" ]]; then
    DOWNTIME=$((NOW - EST_START))
    if [[ "$DOWNTIME" -gt 60 ]]; then
      BACKFILL_JSON=$(read_backfill)
      clear_episode "$LAST"
      wake "feishu bridge recovered" "$(jq -cn --argjson downtime "$DOWNTIME" --arg cause "vm-replaced" --argjson backfill "$BACKFILL_JSON" \
        '{recovered: true, downtime_seconds: $downtime, cause: $cause, backfill: $backfill}')"
    fi
  fi
fi

silent "feishu bridge healthy"
