# 参与贡献

欢迎提 issue 和 Pull Request。

## 提交流程

1. Fork 本仓库，从 `main` 拉一个新分支。
2. 修改代码，保持和周围代码一致的风格。
3. 本地做一遍语法检查，并在飞书里实际验证改动：
   ```bash
   python -m compileall -q .
   for f in start.sh hooks/*.sh systemd/*.sh; do bash -n "$f"; done
   ```
4. 提交 PR 到 `main`，按模板写清楚改了什么、为什么改、怎么测的。

PR 合并前需要满足：

- CI 通过（Python 3.10 和 3.12 下的编译检查，以及 shell 脚本语法检查）
- 维护者审核通过

外部贡献者的 PR 第一次触发 CI 时，需要维护者批准后才会运行，这是 GitHub 的安全设置，不用担心。

## 注意事项

- 不要提交 `.env`、`messages.db`、`downloads/`、日志，以及任何 App Secret、token、open_id、chat_id 等真实数据。示例里请用 `ou_xxx` 这类假值。
- 改了配置项、脚本参数或部署步骤，请同步更新三份 README（`README.md` 英文、`README.zh-CN.md` 中文、`README.ja.md` 日文）和 `.env.example`。只会一种语言时，先改自己会的那份，并在 PR 里说明，其他语言由维护者补。
- 安全问题请不要公开发 issue，按 [SECURITY.md](SECURITY.md) 私下报告。
