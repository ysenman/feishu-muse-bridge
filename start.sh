#!/bin/bash
# 手动启动飞书网关 + 队列 API（前台 nohup 方式，适合先跑通再上 systemd）。
# 长期运行建议用 systemd 托管：bash systemd/install.sh
# 用法：bash start.sh
set -e
cd "$(dirname "$0")"
mkdir -p logs downloads
# 队列 API（本机 127.0.0.1:8765，供 Muse 的 hook worker 调用）
PYTHONPATH="$(pwd)" nohup ./.venv/bin/python -u -m feishu_bridge.core.queue_api > logs/queue_api.log 2>&1 &
echo "queue_api pid $!"
# 飞书长连接网关（wss；若本机出站需走 HTTPS 代理，gateway.py 里已打补丁，见 README 排错）
PYTHONPATH="$(pwd)" nohup ./.venv/bin/python -u -m feishu_bridge.core.gateway > logs/gateway.log 2>&1 &
echo "gateway pid $!"
sleep 3
curl -s http://127.0.0.1:8765/health || echo "queue_api health check failed"
tail -5 logs/gateway.log
