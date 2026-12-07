#!/bin/bash
# 安装飞书网关 + 队列 API 的 systemd 服务（需 root 或 sudo）。
# unit 模板在 systemd/，里面的 @BRIDGE_DIR@ 会在安装时替换成仓库实际路径，
# 所以仓库放在哪个 home 目录下都可以，不用改模板。
# 用法：bash systemd/install.sh
set -e
BRIDGE="$(cd "$(dirname "$0")/.." && pwd)"
TMPDIR="$(mktemp -d)"
trap 'rm -rf "$TMPDIR"' EXIT
# #7b：systemd 不会为 StandardOutput=append: 创建父目录，logs/ 缺失时服务
# 在 ExecStart 之前即以 209/STDOUT 失败；先建目录再启动。
mkdir -p "$BRIDGE/logs"
# L4：$BRIDGE 含 | 会破坏 s||| 分隔符，含 & 会被展开成匹配文本；
# 先把 | & \ 转义后再用于 sed 替换。
BRIDGE_ESC=$(printf '%s' "$BRIDGE" | sed 's/[|&\]/\\&/g')
for unit in feishu-gateway.service feishu-queue-api.service; do
  sed "s|@BRIDGE_DIR@|$BRIDGE_ESC|g" "$BRIDGE/systemd/$unit" > "$TMPDIR/$unit"
done
if [[ $EUID -ne 0 ]]; then SUDO=sudo; else SUDO=; fi
$SUDO cp "$TMPDIR/feishu-gateway.service" "$TMPDIR/feishu-queue-api.service" /etc/systemd/system/
$SUDO systemctl daemon-reload
$SUDO systemctl enable feishu-gateway.service feishu-queue-api.service
# #7a：崩溃循环触顶 StartLimitBurst 后 unit 进 failed，不 reset-failed
# 则 restart 会报 "Start request repeated too quickly"；先清零计数器。
$SUDO systemctl reset-failed feishu-gateway.service feishu-queue-api.service 2>/dev/null || true
$SUDO systemctl restart feishu-gateway.service feishu-queue-api.service
sleep 5
systemctl is-active feishu-gateway.service feishu-queue-api.service
curl -s http://127.0.0.1:8765/health || echo "queue_api health check failed"
