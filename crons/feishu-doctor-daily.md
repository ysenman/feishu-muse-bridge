# 飞书桥每日自检（Muse 定时任务模板）

## 这是什么

每天早上跑一次桥的自检 `doctor.py`（服务、心跳、队列积压、权限、磁盘等），
只有出现 FAIL 时才打扰你：自检脚本直接给飞书私聊发一条列出 FAIL 项的消息；
无 FAIL 时静默，什么都不发。

## 为什么是模板而不是脚本

自检本身是桥里的 `feishu_bridge/tools/doctor_daily.py`，可独立跑；但“每天
早上定时跑”这一步要靠 Muse 的定时任务触发，所以这里只提供任务模板。

## 前置条件

- 桥已按主 README 部署完成，`.venv` 已建好。
- 桥的 `.env` 里有 `FEISHU_DM_CHAT_ID`（FAIL 提醒发到哪个飞书私聊）。

## 部署步骤

1. 在 Muse 里新建一个定时任务，每天早上 8:00 左右（精确到几点由你定），
   把下面的任务内容粘贴进去，启用。
2. 把 `<BRIDGE_DIR>` 全部换成你部署的桥目录绝对路径。

## 任务内容

```text
每天早上跑一次飞书桥自检，只在有 FAIL 时打扰用户。

1. 在桥的虚拟环境里跑：`cd <BRIDGE_DIR> && .venv/bin/python -m feishu_bridge.tools.doctor_daily`。
   这个脚本自己会跑 doctor.py 的全部检查，有 FAIL 时直接给用户的飞书私聊发一条列出 FAIL 项的消息，
   无 FAIL 时静默，本身始终返回 0。
2. 如果脚本报告有 FAIL（或私聊发送失败），把 FAIL 项和自检汇总行发到主聊天，让用户看到；
   如果无 FAIL，不要发任何消息，也不要写报告文件。
3. 如果脚本本身跑不起来（命令报错、找不到文件、超时），把报错原样发到主聊天。
```

## 验证

1. 手动跑一次：`cd <BRIDGE_DIR> && .venv/bin/python -m feishu_bridge.tools.doctor_daily`，
   应输出各检查项与 `doctor: X OK，Y WARN，Z FAIL`，无 FAIL 时最后一行是“无 FAIL，不发通知”。
2. 临时造一个 FAIL 验证提醒链路（例如把 `.env` 里一个变量改空再跑一次，验证完改回），
   飞书私聊应收到列出 FAIL 项的消息。
