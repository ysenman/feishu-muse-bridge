#!/usr/bin/env bash
# 沙盒测试：feishu-bridge-watchdog.sh
# 只跑真实看门狗脚本的桩替身版本，不碰真实服务：
#   - systemctl / curl / sleep 均为 export -f 的函数替身（替身只引用已 export 的变量）
#   - HATCH_HOOK_STATE_DIR / BRIDGE / SYSTEMD_DIR 均指到临时目录
#   - 单元缺失场景用临时 BRIDGE/systemd 模板验证拷贝逻辑，不写 /etc
#
# 注意：hook runtime 在 HATCH_HOOK_DRY_RUN=1 时跳过 hook_state_set 写盘，
# 所以需要断言 state 跨轮持久化的场景（③④⑤，以及 ② 的 episode 落盘）
# 用 HATCH_HOOK_DRY_RUN=0 跑；state 目录仍是临时的，不影响真实 hook 状态。
# 其余场景用 DRY_RUN=1。
# 依赖：bash、jq、GNU date，以及 Muse 的 hook runtime（默认
# ~/hooks/runtime/hatch_hook_runtime.sh，可用 HATCH_HOOK_RUNTIME 覆盖）。
# 用法：bash test_watchdog.sh（测的是本仓库里的 hooks/feishu-bridge-watchdog.sh，
# 想测已安装的副本就设 WATCHDOG=<脚本路径>）。
set -euo pipefail

REAL_BRIDGE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WATCHDOG="${WATCHDOG:-$REAL_BRIDGE/hooks/feishu-bridge-watchdog.sh}"
RUNTIME="${HATCH_HOOK_RUNTIME:-$HOME/hooks/runtime/hatch_hook_runtime.sh}"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
STATE_DIR="$TMP/state"
BRIDGE="$TMP/bridge"
SYSTEMD_DIR="$TMP/systemd"
STUB_LOG="$TMP/stub.log"
RUN_OUT="$TMP/run.out"
mkdir -p "$STATE_DIR" "$BRIDGE/systemd" "$SYSTEMD_DIR"
cp "$REAL_BRIDGE/systemd/feishu-gateway.service" "$REAL_BRIDGE/systemd/feishu-queue-api.service" "$BRIDGE/systemd/"

export HATCH_HOOK_RUNTIME="$RUNTIME"
export HATCH_HOOK_ID="feishu-bridge-watchdog"
export HATCH_HOOK_STATE_DIR="$STATE_DIR"
export BRIDGE SYSTEMD_DIR STUB_LOG
export STUB_GATEWAY_ACTIVE=1 STUB_QUEUE_ACTIVE=1
export STUB_CURL_OK=1 STUB_START_FAIL=0 STUB_RESTART_FAIL=0

# ---- 替身（只引用已 export 的变量；调用记录写到 $STUB_LOG 供断言）----
systemctl() {
  printf 'systemctl %s\n' "$*" >> "$STUB_LOG"
  local sub="${1:-}" unit=""
  if [[ $# -gt 0 ]]; then unit="${@: -1}"; fi
  case "$sub" in
    is-active)
      if [[ "$unit" == "feishu-gateway.service" ]]; then
        [[ "${STUB_GATEWAY_ACTIVE:-1}" == "1" ]]
      else
        [[ "${STUB_QUEUE_ACTIVE:-1}" == "1" ]]
      fi
      ;;
    start)   [[ "${STUB_START_FAIL:-0}" != "1" ]] ;;
    restart) [[ "${STUB_RESTART_FAIL:-0}" != "1" ]] ;;
    *) return 0 ;;
  esac
}
curl() {
  printf 'curl %s\n' "$*" >> "$STUB_LOG"
  [[ "${STUB_CURL_OK:-1}" == "1" ]]
}
sleep() { :; }
export -f systemctl curl sleep

# ---- 断言与运行辅助 ----
PASS=0; FAIL=0
ok()  { PASS=$((PASS+1)); printf 'PASS: %s\n' "$1"; }
bad() { FAIL=$((FAIL+1)); printf 'FAIL: %s\n' "$1"; }
assert_eq() {
  if [[ "$2" == "$3" ]]; then ok "$1"; else bad "$1 (got='$2' want='$3')"; fi
}
assert_contains() {
  if [[ "$2" == *"$3"* ]]; then ok "$1"; else bad "$1 (missing '$3' in '$2')"; fi
}
assert_not_contains() {
  if [[ "$2" != *"$3"* ]]; then ok "$1"; else bad "$1 (unexpected '$3' in '$2')"; fi
}
assert_range() {
  if [[ -n "$2" && "$2" -ge "$3" && "$2" -le "$4" ]]; then ok "$1"; else bad "$1 (got='$2' want $3..$4)"; fi
}
assert_file() {
  if [[ -f "$1" ]]; then ok "$2"; else bad "$2 (missing $1)"; fi
}
assert_files_equal() {
  if cmp -s "$1" "$2"; then ok "$3"; else bad "$3 ($1 != $2)"; fi
}

setup_units_present() {
  cp "$REAL_BRIDGE/systemd/feishu-gateway.service" "$REAL_BRIDGE/systemd/feishu-queue-api.service" "$SYSTEMD_DIR/"
}
setup_units_absent() { rm -f "$SYSTEMD_DIR"/*.service; }

reset_env() {
  : > "$STUB_LOG"
  rm -f "$STATE_DIR/$HATCH_HOOK_ID.json" "$BRIDGE/wss_status.json"
  export STUB_GATEWAY_ACTIVE=1 STUB_QUEUE_ACTIVE=1 STUB_CURL_OK=1 STUB_START_FAIL=0 STUB_RESTART_FAIL=0
  setup_units_present
}

run_watchdog() { # run_watchdog <dry_run 1|0>
  : > "$RUN_OUT"
  set +e
  HATCH_HOOK_DRY_RUN="$1" bash "$WATCHDOG" >"$RUN_OUT" 2>&1
  RUN_CODE=$?
  set -e
}
result_json() { grep '^HATCH_HOOK_RESULT:' "$RUN_OUT" | head -n 1 | sed 's/^HATCH_HOOK_RESULT://'; }
decision() { result_json | jq -r '.decision'; }
reason()   { result_json | jq -r '.reason'; }
pfield()   { result_json | jq -r --arg k "$1" '.payload | if has($k) then .[$k] | tostring else empty end'; }
state_json() { if [[ -f "$STATE_DIR/$HATCH_HOOK_ID.json" ]]; then cat "$STATE_DIR/$HATCH_HOOK_ID.json"; else echo '{}'; fi; }
sfield()   { state_json | jq -r ".$1 // empty"; }
seed_state() { printf '%s\n' "$1" > "$STATE_DIR/$HATCH_HOOK_ID.json"; }

now_ms() { date +%s%3N; }
write_wss() { # write_wss <connected true|false> <last_heartbeat_ms> <backfill_json|null>
  jq -cn --argjson c "$1" --argjson hb "$2" --argjson bf "$3" \
    '{connected:$c,conn_id:"test-conn",connected_at:$hb,last_heartbeat_at:$hb,last_event_at:$hb,last_backfill:$bf}' \
    > "$BRIDGE/wss_status.json"
}
write_wss_fresh() {
  local hb; hb=$(now_ms)
  write_wss true "$hb" "{\"at\":$hb,\"window_minutes\":60,\"found\":3,\"enqueued\":2}"
}
write_wss_stale() {
  local hb; hb=$(( $(now_ms) - 200000 ))
  write_wss true "$hb" null
}

# ---- 场景 ①：全部正常 → silent healthy ----
scenario_1_healthy() {
  echo "--- ① 全部正常 → silent healthy"
  reset_env; write_wss_fresh
  run_watchdog 1
  assert_eq "① decision=silent" "$(decision)" "silent"
  assert_contains "① reason healthy" "$(reason)" "healthy"
  assert_eq "① exit=0" "$RUN_CODE" "0"
  assert_not_contains "① 未 restart 网关" "$(cat "$STUB_LOG")" "restart feishu-gateway.service"
}

# ---- 场景 ②：wss 心跳过期 → restart 网关并打开 episode；缺失文件同样处理 ----
scenario_2_wss_stale() {
  echo "--- ② wss 心跳过期 → restart 网关并打开 episode"
  reset_env; write_wss_stale
  run_watchdog 1
  assert_eq "② decision=wake" "$(decision)" "wake"
  assert_contains "② stub 记录 restart gateway" "$(cat "$STUB_LOG")" "restart feishu-gateway.service"
  assert_contains "② failed 含 wss-stale" "$(pfield failed)" "gateway:wss-stale"
  assert_eq "② recovered=false" "$(pfield recovered)" "false"
  assert_eq "② cause=wss-stale" "$(pfield cause)" "wss-stale"
  # dry-run 下 state 不落盘：同一场景用 DRY_RUN=0 再跑一次，断言 episode 写盘
  reset_env; write_wss_stale
  run_watchdog 0
  assert_eq "②b state cause=wss-stale" "$(sfield cause)" "wss-stale"
  assert_eq "②b state notified=true" "$(sfield notified)" "true"
  assert_range "②b outage_since≈now" "$(sfield outage_since)" "$(( $(date +%s) - 10 ))" "$(( $(date +%s) + 5 ))"
  # wss 文件缺失也按失联处理
  reset_env; rm -f "$BRIDGE/wss_status.json"
  run_watchdog 1
  assert_contains "②c 缺失 wss 文件也 restart" "$(cat "$STUB_LOG")" "restart feishu-gateway.service"
  assert_contains "②c failed 含 wss-stale" "$(pfield failed)" "gateway:wss-stale"
}

# ---- 场景 ③：episode 打开后全部恢复且 downtime>60 → wake recovered:true ----
scenario_3_recovery_long() {
  echo "--- ③ episode 打开后恢复且 downtime>60 → wake recovered:true"
  reset_env; write_wss_fresh
  local since=$(( $(date +%s) - 120 ))
  seed_state "$(jq -cn --argjson s "$since" '{outage_since:$s,cause:"wss-stale",notified:false,last_wake_at:0}')"
  run_watchdog 0
  assert_eq "③ decision=wake" "$(decision)" "wake"
  assert_eq "③ recovered=true" "$(pfield recovered)" "true"
  assert_range "③ downtime_seconds≈120" "$(pfield downtime_seconds)" 110 180
  assert_eq "③ cause=wss-stale" "$(pfield cause)" "wss-stale"
  assert_eq "③ backfill.found=3" "$(result_json | jq -r '.payload.backfill.found')" "3"
  assert_eq "③ backfill.enqueued=2" "$(result_json | jq -r '.payload.backfill.enqueued')" "2"
  assert_eq "③ backfill.window_minutes=60" "$(result_json | jq -r '.payload.backfill.window_minutes')" "60"
  assert_eq "③ episode 已清除" "$(sfield outage_since)" ""
}

# ---- 场景 ④：downtime<=60 的恢复 → 静默 ----
scenario_4_recovery_short() {
  echo "--- ④ downtime<=60 的恢复 → 静默"
  reset_env; write_wss_fresh
  local since=$(( $(date +%s) - 30 ))
  seed_state "$(jq -cn --argjson s "$since" '{outage_since:$s,cause:"start-failed",notified:false,last_wake_at:0}')"
  run_watchdog 0
  assert_eq "④ decision=silent" "$(decision)" "silent"
  assert_eq "④ episode 已清除" "$(sfield outage_since)" ""
}

# ---- 场景 ⑤：持续失败 → 10 分钟内只 wake 一次（节流）----
scenario_5_throttle() {
  echo "--- ⑤ 持续失败 → 10 分钟内只 wake 一次"
  reset_env; write_wss_fresh
  export STUB_GATEWAY_ACTIVE=0 STUB_START_FAIL=1
  local now; now=$(date +%s)
  local since=$(( now - 300 ))
  seed_state "$(jq -cn --argjson s "$since" --argjson l "$now" '{outage_since:$s,cause:"start-failed",notified:true,last_wake_at:$l}')"
  run_watchdog 0
  assert_eq "⑤a 10分钟内 decision=silent" "$(decision)" "silent"
  assert_eq "⑤a recovered=false" "$(pfield recovered)" "false"
  assert_eq "⑤a cause 保持 start-failed" "$(pfield cause)" "start-failed"
  assert_range "⑤a downtime_seconds≈300" "$(pfield downtime_seconds)" 290 360
  assert_contains "⑤a failed 含 start-failed" "$(pfield failed)" "gateway:start-failed"
  # 节流过期（last_wake_at 超过 10 分钟前）后应 wake，且 last_wake_at 被更新
  seed_state "$(jq -cn --argjson s "$since" --argjson l "$(( now - 700 ))" '{outage_since:$s,cause:"start-failed",notified:true,last_wake_at:$l}')"
  run_watchdog 0
  assert_eq "⑤b 节流过期 decision=wake" "$(decision)" "wake"
  assert_eq "⑤b recovered=false" "$(pfield recovered)" "false"
  assert_range "⑤b last_wake_at 已更新≈now" "$(sfield last_wake_at)" "$(( $(date +%s) - 10 ))" "$(( $(date +%s) + 5 ))"
}

# ---- 场景 ⑥：单元缺失 → 从模板拷回（临时 SYSTEMD_DIR，不写 /etc）----
scenario_6_unit_missing() {
  echo "--- ⑥ 单元缺失 → 从模板拷回"
  reset_env; setup_units_absent; write_wss_fresh
  run_watchdog 1
  assert_eq "⑥ decision=silent" "$(decision)" "silent"
  assert_file "$SYSTEMD_DIR/feishu-gateway.service" "⑥ gateway unit 已拷回"
  assert_file "$SYSTEMD_DIR/feishu-queue-api.service" "⑥ queue_api unit 已拷回"
  # unit 是模板：拷回的内容应等于把 @BRIDGE_DIR@ 换成 BRIDGE 后的模板
  local u
  for u in feishu-gateway.service feishu-queue-api.service; do
    sed "s|@BRIDGE_DIR@|$BRIDGE|g" "$REAL_BRIDGE/systemd/$u" > "$TMP/expected-$u"
  done
  assert_files_equal "$SYSTEMD_DIR/feishu-gateway.service" "$TMP/expected-feishu-gateway.service" "⑥ gateway unit 已按模板渲染"
  assert_files_equal "$SYSTEMD_DIR/feishu-queue-api.service" "$TMP/expected-feishu-queue-api.service" "⑥ queue_api unit 已按模板渲染"
  assert_not_contains "⑥ 渲染后无占位符" "$(cat "$SYSTEMD_DIR/feishu-gateway.service")" "@BRIDGE_DIR@"
  assert_contains "⑥ stub 记录 daemon-reload" "$(cat "$STUB_LOG")" "daemon-reload"
}

scenario_1_healthy
scenario_2_wss_stale
scenario_3_recovery_long
scenario_4_recovery_short
scenario_5_throttle
scenario_6_unit_missing

echo
echo "test_watchdog: PASS=$PASS FAIL=$FAIL"
[[ "$FAIL" -eq 0 ]]
