#!/bin/bash
# 安装飞书网关 + 队列 API 的 systemd 服务（需 root 或 sudo）。
# unit 模板在 systemd/，里面的 @BRIDGE_DIR@ 会在安装时替换成仓库实际路径，
# 所以仓库放在哪个 home 目录下都可以，不用改模板。
# 用法：bash systemd/install.sh
set -e
BRIDGE="$(cd "$(dirname "$0")/.." && pwd)"
TMPDIR="$(mktemp -d)"
trap 'rm -rf "$TMPDIR"' EXIT
for unit in feishu-gateway.service feishu-queue-api.service; do
  sed "s|@BRIDGE_DIR@|$BRIDGE|g" "$BRIDGE/systemd/$unit" > "$TMPDIR/$unit"
done
if [[ $EUID -ne 0 ]]; then SUDO=sudo; else SUDO=; fi
$SUDO cp "$TMPDIR/feishu-gateway.service" "$TMPDIR/feishu-queue-api.service" /etc/systemd/system/
$SUDO systemctl daemon-reload
$SUDO systemctl enable feishu-gateway.service feishu-queue-api.service
$SUDO systemctl restart feishu-gateway.service feishu-queue-api.service
sleep 5
systemctl is-active feishu-gateway.service feishu-queue-api.service
curl -s http://127.0.0.1:8765/health || echo "queue_api health check failed"
