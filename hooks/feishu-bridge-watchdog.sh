#!/usr/bin/env bash
# 看门狗：飞书网关 + 队列 API 掉线或丢 unit 时自己恢复，恢复不了才叫醒 agent。
# 每 60 秒跑一次。只在修不好时 wake，平时 silent，不消耗 token。
set -euo pipefail
source "$HATCH_HOOK_RUNTIME"

# 仓库位置：默认 ~/workspace/feishu-muse-bridge，换了地方就设 FEISHU_BRIDGE_DIR
BRIDGE="${FEISHU_BRIDGE_DIR:-$HOME/workspace/feishu-muse-bridge}"
FAILED=""

fix_unit() {
  local unit="$1" svc="$2"
  if [[ ! -f "/etc/systemd/system/$unit" ]]; then
    if [[ -f "$BRIDGE/systemd/$unit" ]]; then
      # unit 是模板（@BRIDGE_DIR@ 占位符），先渲染再安装，不要直接 cp
      sed "s|@BRIDGE_DIR@|$BRIDGE|g" "$BRIDGE/systemd/$unit" > "/tmp/$unit" 2>/dev/null || { FAILED="$FAILED $svc:unit-render-failed"; return; }
      cp "/tmp/$unit" "/etc/systemd/system/$unit" 2>/dev/null || { FAILED="$FAILED $svc:unit-copy-failed"; return; }
      systemctl daemon-reload 2>/dev/null || { FAILED="$FAILED $svc:daemon-reload-failed"; return; }
      systemctl enable "$unit" >/dev/null 2>&1 || true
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

if [[ -n "$FAILED" ]]; then
  LAST=$(hook_state_get | jq -r '.last_wake_at // 0')
  NOW=$(date +%s)
  if [[ $((NOW - LAST)) -lt 600 ]]; then
    silent "feishu watchdog still failing (throttled)" "$(jq -cn --arg failed "$FAILED" '{failed: $failed}')"
  fi
  hook_state_set "$(jq -cn --argjson at "$NOW" '{last_wake_at: $at}')"
  wake "feishu bridge watchdog: recovery failed" "$(jq -cn --arg failed "$FAILED" '{failed: $failed}')"
fi

silent "feishu bridge healthy"
