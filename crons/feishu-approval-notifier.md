---
id: feishu-approval-notifier
title: 飞书审批提醒
enabled: true
mode: task
schedule:
  kind: interval
  timezone: Asia/Shanghai
  every: 10m
delivery:
  - chat_id: <你的主聊天 chat_id>
---

每 10 分钟检查一次有没有等你批的后台审批，有的话在飞书私聊里提醒你。批的动作还是在 Muse 应用里点，飞书这里点不了。

> 模板说明：把下面所有的 `<BRIDGE_DIR>` 换成你部署的桥目录绝对路径（例如 `/home/xxx/feishu-muse-bridge`）；`delivery` 里的 chat_id 换成你自己的主聊天 id。其余字段（owner、metadata、首次执行锚点等）由 Muse 在创建任务时自动补全。

步骤：
1. 调用 permissions.list_pending，看当前待审批列表。
2. 只处理 attention_mode 为 background 的审批（这类不阻塞当前对话，你在应用里可能看不到，最容易被漏掉）。前台（主聊天里）的审批你自己在应用里能看到，不用提醒。
3. 状态文件：`<BRIDGE_DIR>/approval_notices.json`，内容是一个 JSON 对象，key 是 approval_id，value 是 {first_seen, notified_at, reminders}，时间都用 ISO 8601（Asia/Shanghai）。文件不存在就当作空对象。
4. 对每个后台待审批：
   - 如果 approval_id 不在状态文件里：发一条飞书提醒，然后记入状态文件（first_seen=现在，notified_at=现在，reminders=0）。
   - 如果已经在状态文件里、且还在 pending、且 first_seen 至今已满 60 分钟、且 reminders==0：再发一条提醒（只提醒一次），把 reminders 改成 1，notified_at 更新为现在。
   - 每个 approval_id 最多发 2 条提醒，不再多发。
5. 状态文件里有、但已不在待审批列表里的 approval_id：从状态文件删掉（已处理或已过期，不用再发消息）。
6. 没有需要提醒的后台审批时保持安静，不发飞书消息，也不在聊天里汇报。
7. 发了飞书提醒时，在聊天里简短说一句发了什么审批的提醒（审批事项 + 请求时间），让用户知道提醒已发出。

飞书提醒的发送方式：
- 用桥的 .venv python：`<BRIDGE_DIR>/.venv/bin/python -m feishu_bridge.send.send_card <chat_id> --title "有个审批等你处理" --content "…"`
- chat_id 从桥的 .env 里取 FEISHU_DM_CHAT_ID（用 grep 从 `<BRIDGE_DIR>/.env` 里读），不要写死，也不要把它的值打印到回复或日志里。
- 卡片内容要写清楚：审批是做什么的（purpose）、会放行什么权限或访问（scope）、什么时候请求的、来自哪项工作（origin，能看到就写），最后加一句：“请在 Muse 应用里打开审批点批准或拒绝，飞书这里点不了。”
- 卡片里可以写 approval_id（用来在应用里对照），不要放密钥、token 等敏感信息。

红线：
- 绝不要批准或拒绝任何审批，你没有这个权限，也不要尝试调用任何批准接口。
- 不要给非 background 的审批发提醒。
- 不要改动桥的代码、.env、hook 或其他定时任务。
