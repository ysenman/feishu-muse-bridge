# 参与贡献

欢迎提 issue 和 Pull Request。

## 提交流程

1. Fork 本仓库，从 `main` 拉一个新分支。
2. 修改代码，保持和周围代码一致的风格。新功能或修 bug 时请补上对应的单元测试。
3. 本地跑测试：
   ```bash
   python -m unittest test_feishu_bridge test_gateway
   ```
   如果改了 `hooks/feishu-bridge-watchdog.sh`，请在装有 Muse hook runtime 的机器上再跑一次 `bash test_watchdog.sh`。
4. 提交 PR 到 `main`，按模板写清楚改了什么、为什么改、怎么测的。

PR 合并前需要满足：

- CI 通过（Python 3.10 和 3.12 的单元测试，以及 shell 脚本语法检查）
- 维护者审核通过

外部贡献者的 PR 第一次触发 CI 时，需要维护者批准后才会运行，这是 GitHub 的安全设置，不用担心。

## 注意事项

- 不要提交 `.env`、`messages.db`、`downloads/`、日志，以及任何 App Secret、token、open_id、chat_id 等真实数据。测试里请用 `ou_test_user_001` 这类假值。
- 单元测试不能调用真实的飞书接口。需要接口返回值时，请用替身函数。
- 改了配置项、脚本参数或部署步骤，请同步更新 README 和 `.env.example`。
- 安全问题请不要公开发 issue，按 [SECURITY.md](SECURITY.md) 私下报告。
