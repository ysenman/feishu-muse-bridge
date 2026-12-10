# 飞书审批提醒（Muse 定时任务模板）

## 这是什么

桥本身不会把 Muse 的审批弹框推到飞书。这个目录提供一个 Muse 定时任务模板：每 10 分钟检查一次有没有等你批的**后台审批**（background），有的话在飞书私聊发一张提醒卡片；批准 / 拒绝还是在 Muse 应用里点，飞书里点不了。

适用场景：后台 worker 在飞书里替你跑任务时弹出了审批（例如生成公开链接、发邮件、对外发送等），你在 Muse 应用里看不到它，这个提醒帮你别漏掉。

## 为什么不是一个独立脚本

查待审批用的是 Muse 的 `permissions.list_pending`，它只有 Muse 内部能调用，没有命令行、也没有对外 API。所以这一步写不成独立跑的脚本，必须由 Muse 的定时任务 worker 来执行。发卡片那一步复用桥里现成的 `send_card.py`，不需要新增桥代码。

## 前置条件

- 桥已按主 README 部署完成，能正常收发飞书消息（`send_card.py` 可用）。
- 桥的 `.env` 里有 `FEISHU_DM_CHAT_ID`（提醒卡片发到哪个飞书私聊）。
- 桥的 `.venv` 已建好。
- 你在用 Muse（这个模板是 Muse 的定时任务）。

## 部署步骤

1. 复制 `feishu-approval-notifier.md`，把里面的 `<BRIDGE_DIR>` 全部换成你部署的桥目录绝对路径（例如 `/home/xxx/feishu-muse-bridge`）。
2. 把 `delivery` 里的 `<你的主聊天 chat_id>` 换成你自己的主聊天 id（提醒发出后，Muse 会在那个聊天里简短说一句发了什么提醒）。
3. 在 Muse 里新建一个定时任务，周期设为每 10 分钟，把模板内容粘贴进去，启用。
4. 确认任务已启用，且状态文件路径（`<BRIDGE_DIR>/approval_notices.json`）所在目录可写。

## 验证

1. 让一个后台 worker 跑一次需要审批的操作（例如在飞书里让它生成一个临时公开链接）。
2. 10 分钟内，飞书私聊应收到一张标题为“有个审批等你处理”的卡片，写明审批事项、放行范围、请求时间、来源和 approval_id。
3. 在 Muse 应用里批准或拒绝该审批；下一轮检查时，状态文件里对应的记录会被清理，不再提醒。
4. 没有待审批时，任务保持安静：不发飞书消息，也不在聊天里汇报。

## 行为与限制

- 只提醒 `attention_mode` 为 background 的审批；前台审批（主聊天里能看到的）不提醒。
- 每个 approval_id 最多发 2 条提醒：首次发现时 1 条；若 60 分钟后仍 pending，再发 1 条；之后不再发。
- 提醒只是通知，不能在飞书里批准 / 拒绝。
- 状态文件在 `<BRIDGE_DIR>/approval_notices.json`，内容为 `{approval_id: {first_seen, notified_at, reminders}}`，时间用 ISO 8601（Asia/Shanghai）。

## 红线

- 定时任务绝不要批准或拒绝任何审批（没有这个权限，也不尝试调用任何批准接口）。
- 不要给非 background 的审批发提醒。
- 不要改动桥的代码、`.env`、hook 或其他定时任务。

---

## 每日自检模板：`feishu-doctor-daily.md`

每天早上跑一次 `doctor.py` 自检，只有 FAIL 时才在飞书私聊提醒（无 FAIL 静默）。
部署方法见 `feishu-doctor-daily.md`。
