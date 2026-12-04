# 安全策略

## 支持的版本

只维护最新的 release 和 `main` 分支。

## 报告漏洞

请不要在公开的 issue、PR 或讨论里披露安全问题。

在仓库的 **Security** 页面点 **Report a vulnerability**，通过 GitHub 私下提交报告。请尽量写清楚：

- 受影响的文件或功能
- 复现步骤
- 可能造成的影响

收到报告后会尽快回复，确认问题后修复并发布新版本。

## 部署时的安全建议

- `.env`、`messages.db` 和 `downloads/` 只放在自己的机器上，不要提交到任何仓库。
- `ALLOWED_OPEN_IDS` 只填你信任的用户。
- `QUEUE_API_KEY` 用足够长的随机字符串，`queue_api.py` 只监听 `127.0.0.1`。
- 如果怀疑 App Secret 或 token 泄露，请立即到飞书开放平台重置。
