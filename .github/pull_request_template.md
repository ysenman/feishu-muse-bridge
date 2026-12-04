## 改了什么

<!-- 简要说明这个 PR 做了什么、为什么要改 -->

## 怎么测的

<!-- 跑了哪些测试，或者在飞书里怎么验证的 -->

- [ ] `python -m unittest test_feishu_bridge test_gateway` 通过
- [ ] 改了看门狗脚本时，`bash test_watchdog.sh` 通过（需要 Muse hook runtime）

## 检查

- [ ] 没有提交 `.env`、数据库、日志或任何真实的密钥、token、open_id、chat_id
- [ ] 改了配置项或部署步骤时，已同步更新 README 和 `.env.example`
