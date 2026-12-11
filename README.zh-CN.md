<div align="center">

# feishu-muse-bridge

[English](README.md) · **简体中文** · [日本語](README.ja.md)

把飞书机器人接到 Muse 上，在飞书里私聊或 @ 机器人，由 Muse 回复

[![CI](https://github.com/ysenman/feishu-muse-bridge/actions/workflows/ci.yml/badge.svg)](https://github.com/ysenman/feishu-muse-bridge/actions/workflows/ci.yml)
[![版本](https://img.shields.io/github/v/release/ysenman/feishu-muse-bridge?label=%E7%89%88%E6%9C%AC)](https://github.com/ysenman/feishu-muse-bridge/releases)
[![许可证](https://img.shields.io/badge/%E8%AE%B8%E5%8F%AF%E8%AF%81-MIT-blue)](LICENSE)
![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)

[截图](#截图) · [功能](#功能) · [Muse 能力与飞书功能的结合](#muse-能力与飞书功能的结合) · [工作方式和限制](#工作方式和限制) · [部署](#部署) · [工作原理](#工作原理) · [常见问题](#常见问题) · [参与贡献](#参与贡献) · [反馈问题](https://github.com/ysenman/feishu-muse-bridge/issues/new/choose)

</div>

---

除了聊天，它还能收发文件、识别 PDF 内容、发送语音消息、读写云文档和多维表格、建任务和提醒、管理群公告、转发消息。

## 截图

下面是在飞书里实际使用的截图：

<table>
  <tr>
    <td align="center" valign="top"><img src="image/0769c84491d7c42eca50c49aede615da7a2a0808_2_545x500.jpg" alt="生图" width="360"><br>生图：Muse 生成图片后直接发到飞书</td>
    <td align="center" valign="top"><img src="image/902a585ff6fa8fa44612fed0c85fb956c215a8e5_2_545x500.png" alt="生成视频" width="360"><br>生成视频：10 秒视频直接发到飞书，原文件也能打包成 zip 发送</td>
  </tr>
  <tr>
    <td align="center" valign="top"><img src="image/d8b040b23dac7e8827fe557ab44f129908ea40ab_2_552x500.jpg" alt="图片理解" width="360"><br>图片理解：发一张图，Muse 读懂并讲解内容</td>
    <td align="center" valign="top"><img src="image/image1.png" alt="PDF 识别" width="360"><br>PDF 识别：发一份约 9MB 的 PDF，Muse 总结内容</td>
  </tr>
  <tr>
    <td align="center" valign="top"><img src="image/image.png" alt="语音消息" width="360"><br>语音消息：Muse 发出语音，飞书里能直接播放</td>
    <td align="center" valign="top"><img src="image/fe6a2e071eb257ef8e50b970a456e4f310fd674f_2_545x500.png" alt="云文档" width="360"><br>云文档：Muse 写好报告，生成飞书在线文档并发出链接</td>
  </tr>
  <tr>
    <td align="center" valign="top"><img src="image/cb73ce9612cc2a60da5f0c1b99ef92f9c7945684_2_545x500.png" alt="卡片和撤回" width="360"><br>卡片和撤回：<code>send_card.py</code> 发卡片，短文本自动改发普通消息；机器人也能撤回自己的消息</td>
    <td align="center" valign="top"><img src="image/68f60839d621e99069be3345c37d7868d1b7fc2d_2_545x500.jpg" alt="断线恢复" width="360"><br>断线恢复：服务断线约 59 分钟后自动恢复，补回断线期间的 /stop、/new 并逐条处理；输入框上方是快捷指令菜单</td>
  </tr>
  <tr>
    <td align="center" valign="top" colspan="2"><img src="image/ab00764b8d87a927ef46d937533f999d73275b27_2_690x410.jpg" alt="后台审批" width="560"><br>后台审批：Muse 需要你批准的操作（这里是创建公开链接），飞书里会收到提醒，到 Muse 应用里批准或拒绝</td>
  </tr>
</table>

## 功能

| 功能 | 说明 |
|---|---|
| 私聊和群聊 | 私聊直接回复；群里需要 @ 机器人。可以用 `ALLOWED_OPEN_IDS` 限制使用者 |
| 断线恢复 | 心跳检测、自动重启网关、启动时回补最近 24 小时的消息，见[断线恢复](#断线恢复) |
| 消息队列 | 按 `message_id` 去重，丢弃 5 分钟前的消息（防止网关重启后重放），同一个群按顺序处理。回复前先认领，发送失败会标记并重试，见[队列可靠性](#队列可靠性) |
| 转发消息 | 先读出转发的完整内容，1.5 秒内跟着发来的消息合并处理，只回复一次 |
| 引用回复 | 回复某条消息时，会把被引用的内容一起交给 worker |
| 正在处理提示 | 消息入队时给原消息加一个 Typing 表情（回补的消息也加），回复后删掉 |
| 停止与新对话 | `/stop` 取消该会话里正在处理的任务（它们之后的回复会被拒绝，不会再发出）；`/new` 开始一段新对话：之前的消息不再作为上下文读取，但 Muse 自己的记忆不会被清空。两个命令都由脚本直接处理，不唤醒 Muse |
| 进度与失败提示 | 长任务运行时，worker 会发简短的进度消息（约 2 分钟时发第一条，之后最多每 5 分钟一条，每条消息最多 6 条）。同一条消息唤醒 3 次仍没处理完，或回复重试用尽仍发不出去，桥会自己在会话里发一条提示 |
| 白名单之外的人 | 不在 `ALLOWED_OPEN_IDS` 里的人，私聊或在群里 @ 机器人时，每天会收到一条固定说明；群里其他消息照旧静默忽略 |
| 长回复 | 超过 4000 字自动分段，@ 只放在第一段；短回复发文本，长回复发卡片 |
| 图片、文件、音视频 | 可以收也可以发，单个文件上限 30MB，发送失败时改发文字提示 |
| PDF | 收到的 PDF 下载后交给 Muse 识别内容。实测 8MB 左右的 PDF 能正常识别 |
| 语音消息 | Muse 可以发送语音消息，飞书里能正常收到和播放 |
| 文档 | 用飞书官方接口把 Markdown 转成文档，建好后自动分享给你；支持文档评论 |
| 任务 | 新建（可带一个提醒，需要先设截止时间）、查询、修改、完成、子任务 |
| 群聊 | 建群、拉人、解散群、读写群公告 |
| 知识库、云盘、多维表格 | 知识库需要把机器人加为空间成员；知识库搜索只能用 user_access_token |
| 聊天记录 | 读取单条消息或列出最近的消息 |
| 权限自查 | `check_scopes.py` 按功能列出已开通和未开通的权限 |
| 错误处理 | 统一错误格式（带 code 和 log_id），只对明确可以重试的错误码重试 |
| 定时任务模板 | `crons/` 里有两个可直接用的 Muse 定时任务：后台审批提醒，以及只在出问题时才给你发消息的每日自检 |

## Muse 能力与飞书功能的结合

这个项目只负责搬运消息和调用飞书接口，真正“动脑”的是 Muse。两边的分工是：飞书提供入口和落点（聊天、文档、任务、多维表格、群），Muse 提供理解、阅读、生成和判断的能力。下面是已经能用的组合：

| 你在飞书里做的事 | Muse 做什么 | 结果落在飞书的哪里 |
|---|---|---|
| 发一份 PDF | 下载后抽取文字层，读懂内容，按你的要求总结或回答问题 | 私聊里的文字回复，长内容自动发成卡片 |
| 发一张图或截图 | 打开图片看内容，识别文字、描述画面 | 文字回复 |
| 发一段视频 | 抽最多 8 帧，描述画面（听不到声音） | 文字回复 |
| 说“提醒我明天下午 3 点开会” | 理解时间（按东八区），拆出标题、截止时间和提前提醒 | 飞书任务，带提醒，默认指派给你 |
| 说“帮我建个文档，写……” | 按要求写出 Markdown 正文，不做表格时会提醒你表格建不了 | 飞书文档，自动分享给你，回复里带链接 |
| 要求读最近的聊天记录 | 读取消息后自己归纳要点 | 文字回复；需要的话再写进文档 |
| 转发一条或几条消息 | 先读出完整内容，1.5 秒内的后续消息合并成一次处理 | 只回复一次 |
| 要一份文件、一张图或一段语音 | Muse 生成内容（图片、音频、文档等），调用 `send_image.py`、`send_file.py` 发出 | 私聊里的图片、文件或语音消息（WebP 要先转 PNG，单个文件不超过 30MB） |
| 让它整理资料或记录信息 | 读写多维表格、知识库和云盘 | 对应的表格、知识库节点或云盘文件 |
| 让它建群、发公告 | 建群、拉人、写公告（删群必须加 `--confirm`） | 飞书群 |
| 权限报错（99991672） | 读错误信息，告诉你缺哪项权限、去哪里开通，同一问题 5 分钟内只提示一次 | 私聊里的文字提示 |

### 结合方式

- **按需唤醒**：hook 平时只跑一个很轻的脚本，不消耗 token。有新消息才唤醒 Muse，所以可以长期挂着。
- **一个 prompt，多种工具**：`hooks/feishu-new-message.prompt.md` 把消息类型和对应脚本写成规则，Muse 自己判断该用哪个。想加一个新能力，通常是写一个脚本再在 prompt 里补一句。
- **读和写分开**：读消息、下载文件走本地脚本；写回飞书统一经过 `queue_api.py`，先认领、先发后标，失败可重试。prompt 里要求 Muse 读取凭证时不得打印出来。
- **自愈**：看门狗发现断线会先自己重启服务，修不好才唤醒 Muse 去排查，恢复后只通知你一次。
- **Muse 自己的定时任务也能用**：这些脚本是独立的命令行工具。Muse 里已有的定时任务（比如每天早上的简报），可以直接调用 `send_card.py`、`send_image.py` 把结果推到飞书。

### 边界

- 回复是异步的，一般不超过 1 分钟，不适合需要秒回的场景。
- 收到的语音消息听不懂内容，视频听不到声音，详见[工作方式和限制](#工作方式和限制)。
- 机器人默认只处理 `ALLOWED_OPEN_IDS` 里的人，群里需要 @ 机器人。其他人每天只会收到一条说明，消息不会入队。
- Muse 的判断不一定对。涉及删除、对外发送的操作，建议先让它复述再确认。

## 工作方式和限制

Muse 没有给外部程序推送消息的聊天接口，也没有飞书连接器，所以这个项目走的是异步队列：

1. `gateway.py` 通过飞书长连接收到消息，存进本地 SQLite。
2. Muse 的 hook 每 5 秒查一次队列，有新消息就唤醒一个 worker。
3. worker 写好回复，调用本机的 `queue_api.py`，由网关发回飞书。

从发消息到收到回复一般不超过 1 分钟，大部分时间花在 worker 启动上。如果你需要秒回，这个方案不合适。

另外几个限制：

- 不支持 Muse 打电话，也不支持实时语音通话。飞书没有给机器人开放通话和推流接口。
- Muse 可以发送语音消息，飞书里能正常收到和播放。收到的语音消息目前没有转文字，Muse 听不懂内容。需要的话可以自己接一个 STT，比如 faster-whisper。
- 视频只能看抽出来的画面（最多 8 帧），听不到声音。
- 目前只支持飞书国内版。`.env` 里的 `FEISHU_DOMAIN` 是预留项，代码还没有读取它。

## 环境要求

- Python 3.10 或更高（开发时用的是 3.12）
- `ffmpeg` 和 `ffprobe`，用于视频抽帧和读取音视频时长。用系统包管理器装，比如 `sudo apt install ffmpeg`
- 一个能创建并发布企业自建应用的飞书账号。长连接只支持企业自建应用，商店应用不行
- 一台长期开机的机器，自己的电脑、VPS 或 Muse 的 VM 都可以。Muse 的 worker 要和网关在同一台机器上，因为 `queue_api.py` 只监听本机

## 部署

### 1. 配置飞书应用

1. 在 [飞书开放平台](https://open.feishu.cn) 创建企业自建应用，添加“机器人”能力。
2. 在“权限管理”里开通需要的权限。完整清单按功能分组写在 `check_scopes.py` 里：
   - 收发消息（必需）：`im:message`、`im:message.p2p_msg:readonly`、`im:message.group_at_msg:readonly`、`im:message:send_as_bot`、`im:resource`、`im:message:readonly`、`im:message:recall`、`im:message.reactions:read`、`im:message.reactions:write_only`、`contact:user.base:readonly`
   - 文档：`docx:document`、`docx:document:create`、`docx:document:readonly`、`docx:document.block:convert`、`drive:drive`、`drive:drive:readonly`、`drive:permission`、`docs:document.comment:read/create/update`
   - 任务：`task:task:read`、`task:task:write`（或 `task:task:writeonly`）
   - 群聊：`im:chat:create`、`im:chat`、`im:chat:readonly`、`im:chat:read`、`im:chat:update`、`im:chat.members:read`、`im:chat.announcement:read`、`im:chat.announcement:write_only`
   - 知识库和多维表格：`wiki:wiki` 相关权限、`bitable:app`（新名称是 `base:*`）。知识库还要把机器人加为空间成员才能访问。
3. 在“事件与回调”里选择“使用长连接接收事件”，添加 `im.message.receive_v1`。`im.message.message_read_v1` 可选。
4. 在“版本管理与发布”里创建版本并发布。每次改了权限或事件都要重新发版，管理员审核通过后才会生效。只开权限不发版，接口会一直报 99991672。
5. 在“凭证与基础信息”里复制 App ID 和 App Secret，下一步要用。

### 2. 安装

```bash
git clone https://github.com/ysenman/feishu-muse-bridge.git
cd feishu-muse-bridge
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

然后编辑 `.env`：

| 变量 | 说明 |
|---|---|
| `FEISHU_APP_ID` / `FEISHU_APP_SECRET` | 飞书应用凭证 |
| `ALLOWED_OPEN_IDS` | 允许使用机器人的 open_id，多个用逗号分隔。留空表示谁都能用，不建议这样上线 |
| `FEISHU_OWNER_OPEN_ID` | 你自己的 open_id。新建的文档默认分享给它，任务和子任务默认指派给它 |
| `FEISHU_DM_CHAT_ID` | 你和机器人私聊的 chat_id。网关启动时靠它回补漏掉的消息，`forward.py` 和 `read_history.py` 默认用它，`chat.py` 也靠它防止误删私聊。不填就不做回补 |
| `QUEUE_API_KEY` | 队列接口的密钥，换成一串足够长的随机字符。留空时 `queue_api.py` 会拒绝启动；只在本机调试时才设 `QUEUE_API_ALLOW_NO_AUTH=1` 放行 |
| `QUEUE_DB` / `QUEUE_API_HOST` / `QUEUE_API_PORT` | 默认 `messages.db`、`127.0.0.1`、`8765`，一般不用改 |
| `DOWNLOAD_DIR` | 下载文件存放的目录，默认 `./downloads` |
| `FEISHU_BOT_OPEN_ID`（可选） | 机器人自己的 open_id，解析 @ 时用来排除机器人。不填也能用 |
| `FEISHU_USER_ACCESS_TOKEN`（可选） | 只有知识库搜索和任务搜索需要，要走 OAuth 获取 |

open_id 和 chat_id 最简单的拿法：先启动网关，在飞书里给机器人发一条消息，然后去 `messages.db` 的 `open_id` 和 `chat_id` 字段里找。也可以用飞书通讯录接口查 open_id。

### 3. 启动和验证

```bash
bash start.sh
curl -s http://127.0.0.1:8765/health   # 返回 {"ok": true}
```

在飞书里给机器人发一句“你好”。网关日志里应该能看到 `im.message.receive_v1`，`messages.db` 里会多一条 `status=new` 的记录。也可以用 `muse_poll` 直接看队列：

```bash
export PYTHONPATH="$(pwd)"
./.venv/bin/python -m feishu_bridge.tools.muse_poll
./.venv/bin/python -m feishu_bridge.core.check_scopes   # 顺便检查权限
./.venv/bin/python -m feishu_bridge.core.doctor        # 只读自检：配置、服务、hook、权限
```

这时机器人还不会回复，要等第 5 步配好 hook 才行。

### 4. 用 systemd 托管（推荐）

`start.sh` 启动的进程在机器重启后就没了。长期运行建议交给 systemd：

```bash
bash systemd/install.sh   # 需要 root 或 sudo
systemctl status feishu-gateway feishu-queue-api
```

安装脚本会把模板里的 `@BRIDGE_DIR@` 换成仓库的实际路径，所以仓库放在哪里都行。服务配置了 `Restart=always`，进程崩溃或机器重启后会自动拉起。换了机器的话，重新 clone 仓库再跑一次安装脚本就行。

### 5. 注册 hook

Muse 的 hook 是一个定时运行的轻量脚本，平时不消耗 token，满足条件时才唤醒 worker。这个项目用到两个：

| hook | 脚本 | prompt | 间隔 |
|---|---|---|---|
| `feishu-new-message` | `hooks/feishu-new-message.sh` | `hooks/feishu-new-message.prompt.md` | 5 秒 |
| `feishu-bridge-watchdog` | `hooks/feishu-bridge-watchdog.sh` | `hooks/feishu-bridge-watchdog.prompt.md` | 30 秒 |

让你的 Muse 按下面的步骤注册：

1. 把两个 `.sh` 脚本放到 Muse 的 hook 脚本目录，默认是 `~/hooks/scripts/`。脚本默认仓库在 `~/workspace/feishu-muse-bridge`，放在别处的话设置环境变量 `FEISHU_BRIDGE_DIR`。
2. 用 hook 注册接口新建两个 hook，id、脚本路径和间隔按上表填写，worker prompt 用对应 `.prompt.md` 文件的完整内容。
3. 新建的 hook 默认是关闭的。先 dry run 一次，看到返回 silent（理由是 "feishu bridge healthy" 或 "no new feishu message"）就说明脚本没问题，然后再启用。

`feishu-new-message` 的 prompt 已经覆盖了各类消息的处理方法，包括文件、任务、文档、评论、转发、群聊、卡片、知识库和多维表格，以及权限不足时怎么提示用户。

如果你的环境没有 hook，也可以用定时任务代替：每 3 到 5 分钟调一次 `GET /queue/new`，写好回复后调 `POST /queue/<id>/reply`，请求头带上 `X-Api-Key: <QUEUE_API_KEY>`。效果一样，只是回复更慢。

### 6. 定时任务模板（可选）

`crons/` 目录里有两个 Muse 定时任务的模板。它们不是桥的服务：你需要在 Muse 里新建定时任务，把模板内容贴进去。详见 [`crons/README.md`](crons/README.md)。

- `feishu-approval-notifier.md`：每 10 分钟查一次有没有等你批的后台审批，有就给你的飞书私聊发一张提醒卡片。批准和拒绝仍要在 Muse 应用里点。每个审批最多提醒 2 次（第一次，以及 60 分钟后再一次）。
- `feishu-doctor-daily.md`：每天运行一次 `python -m feishu_bridge.tools.doctor_daily`，它会跑只读自检，只有出现 FAIL 时才给 `FEISHU_DM_CHAT_ID` 发消息，没有 FAIL 就保持安静。

## 工作原理

### 架构

```
飞书客户端
  → 飞书云端
  → gateway.py（lark-oapi 长连接，订阅 im.message.receive_v1）
  → messages.db（SQLite 队列：去重、丢弃 5 分钟前的旧消息、同一个群按顺序处理）
  → hook feishu-new-message（每 5 秒查队列，有新消息才唤醒 worker）
  → Muse worker：读消息、写回复、POST /queue/<id>/reply
  → queue_api.py（127.0.0.1:8765）→ gateway.py 发消息
  → 飞书云端 → 用户
```

还有一个看门狗 hook `feishu-bridge-watchdog`，每 30 秒检查一次服务和长连接心跳。服务挂了它会自己重启，重启不了才唤醒 agent 处理。见下面的[断线恢复](#断线恢复)。

### 断线恢复

网关进程还在，不代表长连接还连着。所以除了检查进程，还有一套心跳和回补机制：

- **心跳**：网关把连接状态写进 `wss_status.json`，包括是否在线、最近一次心跳和收到事件的时间，以及最近一次回补的结果。在线时每 30 秒刷新一次心跳。
- **看门狗**：每轮检查 unit 文件、服务状态和队列接口的 `/health`，再看心跳。心跳超过 180 秒没更新，或者文件不存在，就当作断线，重启网关。
- **断线记录**：看门狗用 hook state 记下每次断线的开始时间和原因。恢复后，只有断线确实影响了你的消息，才会唤醒一次 worker 通知你：补回了消息、有消息没能找回、某个会话回补失败或没扫完、回补结果未知，或断了超过 24 小时（回补窗口的长度）。回补结果干净、也没找回消息，或断线不到 60 秒，就静默恢复，不打扰你。通知先说你的消息怎么样了，时长放在后面；1 小时内再次通知时，会说明服务又中断了。有消息被找回或丢失的群，还会在该群里单独发一条简短通知。一直修不好时，10 分钟内最多唤醒一次，而且修复期间不发通知，等恢复后只发一条。
- **积压检查**：`new` 或 `send_failed` 的消息超过 10 分钟没人处理、且最近 10 分钟内没被唤醒过，看门狗会唤醒一次 worker 去处理，10 分钟内最多一次。这是新消息 hook 停摆时的兜底。
- **只留最新一条通知**：恢复通知由 `send_outage_notice.py` 发送。它会先发新通知，发成功后再撤回上一条。上一条的 message_id 记在 `last_outage_notice.json`（运行时状态，已在 `.gitignore` 里）；撤回失败的会留在待撤回清单里，下次运行时重试。这样一天断好几次，飞书里也只留最新一条，最坏情况是新旧两条暂时并存。飞书只能撤回 24 小时内发的消息，超过的旧通知会留着，不再重试。
- **机器被替换**：机器被替换期间看门狗也停了，恢复后看不到断线过程。这时它会发现 unit 文件不见了，重装 unit 并启动服务，再按心跳文件里最后一次心跳估算断线时长。超过 60 秒时同样按上面的规则判断：回补显示影响了你的消息才发恢复通知，原因记为 `vm-replaced`。
- **启动回补**：网关每次启动时，会通过 HTTP 接口拉取最近 24 小时的消息，把断线期间漏掉的放进队列。按 `message_id` 去重；队列里 24 小时内有相同文字的消息会跳过，避免你重发过之后又回答一遍。私聊需要先设置 `FEISHU_DM_CHAT_ID`；群聊里只补 @ 了机器人的消息。每个会话最多补最近 5 条，更早的补不回来。

这套机制有两个限制：超过 24 小时的消息、以及每个会话 5 条以外的更早消息补不回来，需要重发；看门狗和网关跑在同一台机器上，机器本身宕机或被替换时，看门狗也会停，只能等机器恢复后再补，断线时长也只能按最后一次心跳估算。

### 队列可靠性

- **认领**：worker 回复前先调用 `POST /queue/<id>/claim`，把消息标为 `processing`。重复认领同一条返回 409，避免两个 worker 各回一次。认领后 5 分钟没有回复，hook 会把它放回 `new`。
- **同一会话并行处理**：同一个会话里的多条消息可以被不同 worker 同时认领，一个长任务不会堵住整个会话；代价是回复顺序不保证和消息顺序一致。
- **先发后标**：`POST /queue/<id>/reply` 先把回复发到飞书，全部成功才标 `done`。发送失败时标 `send_failed`、把原因记进 `send_error` 列，并返回 502。hook 会重新唤醒 `send_failed` 的消息，让 worker 重试。
- **断点续发**：长回复分块发送，已发出的块数记在 `sent_chunks`。重试时从没发出的块接着发，不会从头重发。
- **卡住提示**：同一条消息连续唤醒 3 次还没处理完，hook 的 payload 里会带 `stuck: true`，同时桥自己会给用户发一条“处理卡住了”的提示（每条消息只发一次）。worker 应先跳过它处理后面的消息，再去处理这条，处理不了就说明原因。
- **进度提示**：长任务运行时，worker 调用 `fast_path progress <row_id> "<文字>"` 发一条简短的进展。它自带限流（5 分钟内最多一条，每条消息最多 6 条），也不会认领这条消息。
- **失败提示**：发送失败的回复，`queue_api` 会按递增的间隔自动重试。重试用尽时（8 次、从第一次失败起满 1 小时，或权限不足这类重试也没用的错误），桥会在会话里发一条提示，带上回复开头的几个字，请你重发。每条消息只发一次（`failure_notified`）。
- **输入校验**：`reply_text` 不是字符串、为空或超过 20000 字符，`id` 不是纯数字，都返回 400。
- **转发去重**：10 分钟内重复推送的同一条转发会被跳过。记录存在 `forwarded_flushed` 表里，网关重启后仍然有效。
- **并发写入**：`messages.db` 使用 WAL 模式，设了 10 秒 busy_timeout，入队遇到锁冲突会重试 3 次。WAL 会多出 `messages.db-wal` 和 `messages.db-shm` 两个文件（已在 `.gitignore` 里）。备份时先执行 `PRAGMA wal_checkpoint(TRUNCATE)`，或把这两个文件一起拷走。
- **自动清理**：网关每次启动时，会删除 30 天前已 `done` 的消息（`new`、`send_failed`、`processing` 不动），并清理 7 天前的视频抽帧目录（名字形如 `<文件名>_frames_*`，1 小时内改动过的不删）。抽帧目录也可以手动清理：`python -m feishu_bridge.tools.prune_old_frames [--days 7] [--dry-run]`。清理消息是不可恢复的删除，需要留档的话请先备份 `messages.db`。

### 目录

所有 Python 模块都在 `feishu_bridge/` 包里，按 `python -m feishu_bridge.<包>.<模块>` 运行，运行前设置 `PYTHONPATH` 为仓库根目录（`start.sh`、systemd 和 hook 已经设好）。

| 模块 | 用途 |
|---|---|
| `core/gateway.py` | 飞书长连接，收消息入队，发文本、文件、卡片；启动时迁移数据库、清理旧数据、回补漏掉的消息 |
| `core/queue_api.py` | 本机队列接口：`GET /queue/new`、`POST /queue/<id>/claim`、`/renew`、`/reply`、`/health` |
| `core/feishu_api.py` | 公共模块：tenant token、统一错误格式、按错误码重试 |
| `core/feishu_util.py` | 回复分段、Markdown 链接处理、目标 ID 解析 |
| `core/path_guard.py` | 外发文件路径白名单：只允许 `outgoing/`、下载目录和系统临时目录，`.env`、数据库等一律拒绝 |
| `core/maintenance.py` | 后台维护：日志轮转、清理残留的 Typing 表情 |
| `core/doctor.py` | 只读自检，逐项输出 OK / WARN / FAIL，不改文件、不发消息、不打印密钥 |
| `core/check_scopes.py` | 检查应用开了哪些权限 |
| `send/send_file.py` / `send/send_image.py` | 发文件、视频、音频、图片（WebP 要先转 PNG） |
| `send/send_card.py` | 发卡片消息，短回复发文本，长回复发卡片 |
| `send/typing_indicator.py` | 在原消息上加或删 Typing 表情，表示正在处理 |
| `send/recall_message.py` | 撤回机器人自己发的消息（24 小时内） |
| `send/send_outage_notice.py` | 发断线恢复通知，发成功后再撤回上一条，飞书里只留最新一条 |
| `tools/muse_poll.py` | 打印队列里的消息，调试用，不调用 Muse |
| `tools/mention.py` | @ 的格式处理（文本和卡片两种写法） |
| `tools/fetch_resource.py` | 下载消息里的图片、文件、视频、音频，边下边计数，超过 30MB 立即中止、不写盘 |
| `tools/extract_pdf.py` / `tools/extract_video.py` | 抽取 PDF 的文字层、视频抽帧（PDF 内容识别由 Muse 完成）。视频抽帧的 ffprobe 限时 30 秒、ffmpeg 限时 300 秒，超时会报错退出 |
| `tools/prune_old_frames.py` | 清理视频抽帧产生的旧目录，网关启动时自动运行一次，也可手动运行 |
| `tools/create_task.py` / `tools/task.py` | 建任务（可带一个提醒）；查询、修改、完成任务，管理子任务 |
| `tools/create_doc.py` | 新建文档并写入 Markdown，默认分享给你 |
| `tools/doc_comments.py` | 文档评论 |
| `tools/chat.py` | 建群、拉人、解散群、读写群公告 |
| `tools/forward.py` | 转发、合并转发、撤回 |
| `tools/read_history.py` / `tools/read_context.py` | 读聊天记录；读同一会话的近期消息作上下文，`/clear` 可截断 |
| `tools/wiki.py` / `tools/drive.py` / `tools/bitable.py` | 知识库、云盘、多维表格 |
| `tools/group_assistant.py` | 群聊助手：@ 机器人提任务、生成群纪要时用的取数和本地压缩 |
| `tools/intent_classifier.py` | 给每条消息打意图标签（只记录，不改变路由） |
| `tools/fast_path.py` | 快路径：查天气等固定命令，以及 `/stop`、`/new`，不唤醒 Muse，由脚本直接处理；也负责执行卡片确认动作，并发送进度和卡住提示 |
| `tools/doctor_daily.py` | 跑一次自检，只有出现 FAIL 时才给 `FEISHU_DM_CHAT_ID` 发消息，供每日定时任务调用 |
| `tools/get_weather.py` / `tools/get_market.py` | 菜单用的天气和大盘取数脚本 |
| `hooks/` | 两个 hook 的脚本和 worker prompt |
| `crons/` | Muse 定时任务的模板：后台审批提醒、每日自检 |
| `systemd/` | systemd 服务模板和安装脚本 |
| `MENU.md` | 机器人菜单和预设文本的对应关系 |
| `research/feishu-muse-skill-draft.md` | 给 worker 用的操作手册草稿，包括脚本用法和飞书接口的各种坑 |

## 安全

- `.env` 已经在 `.gitignore` 里，不要提交。App Secret、token 和 `QUEUE_API_KEY` 只放在 `.env` 或服务器的环境变量里。
- `ALLOWED_OPEN_IDS` 先只填你自己。
- `messages.db` 和 `downloads/` 里是飞书消息原文和文件，只放在自己的机器上，定期清理。
- 删群、删文件、删记录都必须加 `--confirm` 才会执行。`chat.py` 不会删除 `FEISHU_DM_CHAT_ID` 对应的私聊；没设置这个变量时，脚本分不清哪个是私聊，所以默认拒绝删群。确认要删的不是私聊时，可以再加 `--allow-unprotected` 放行。

## 参与贡献

欢迎提 issue 和 Pull Request，流程和要求见 [CONTRIBUTING.md](CONTRIBUTING.md)。安全问题请按 [SECURITY.md](SECURITY.md) 私下报告，不要公开发 issue。

## 常见问题

### 接口报 99991672

缺权限。先跑 `check_scopes.py` 看缺了哪项，到飞书后台开通，然后创建版本并发布。不要反复重试同一个调用。

### 长连接连不上，报 `SSL: WRONG_VERSION_NUMBER` 之类的错误

说明机器出网需要走 HTTPS 代理。`gateway.py` 会读取环境变量里的代理设置。用 systemd 运行时，要把 `HTTPS_PROXY` 写进 `/etc/environment`，服务从这里读环境变量。

### 知识库搜索或任务搜索报 99991663 / 99991672

这两个接口只接受 `user_access_token`。用 tenant token 调用，就算权限开了也会被拒，需要通过 OAuth 拿到用户 token，填到 `FEISHU_USER_ACCESS_TOKEN`。

### `check_scopes.py` 显示某个权限“仅 user 身份”

同一个权限可能分别授权给 tenant 身份和 user 身份。这个项目用 tenant token 调接口，所以原则上需要 tenant 身份的授权。不过“仅 user 身份”不代表 tenant 调用一定失败，最终以实际调用结果为准。

### 回复被拆成了好几条

回复超过 4000 字会分段发送，这是正常的，@ 只出现在第一段。

### `queue_api.py` 一启动就退出

多半是 `.env` 里的 `QUEUE_API_KEY` 是空的。接口没有密钥就等于没有鉴权，所以默认拒绝启动。填上密钥即可；只在本机调试时，才用 `QUEUE_API_ALLOW_NO_AUTH=1` 临时放行。

### 回复显示发送失败（接口返回 502）

飞书那边没发出去，消息被标成 `send_failed`，原因在 `messages.db` 的 `send_error` 列。hook 会再次唤醒 worker 重试，已发出的分块不会重发。多次重试仍失败时，先看原因，常见的是权限不足或机器人不在群里。自动重试用尽后，桥还会在会话里发一条失败提示。

### 升级后多出 `messages.db-wal` 和 `messages.db-shm`

这是 WAL 模式的正常附加文件，不要单独删除或只拷贝 `messages.db`。备份方法见[队列可靠性](#队列可靠性)。旧库里缺的列和索引，网关或 `queue_api.py` 启动时会自动补上，不需要手工迁移。

### 服务挂了

先看 `systemctl status feishu-gateway feishu-queue-api`，再看 `wss_status.json` 里的 `connected` 和 `last_heartbeat_at`。看门狗 hook 每 30 秒会检查一次并尝试恢复，恢复不了才唤醒 agent。网关重启后会自动补回最近 24 小时漏掉的消息（私聊，以及群里 @ 机器人的），更早的需要重发。

## 免责声明

- 这是个人开发的非官方项目，与飞书、北京飞书科技有限公司、字节跳动以及 Muse 都没有任何关联，也没有得到它们的认可或支持。“飞书”“Lark”“Muse”等名称和商标归各自的所有者。
- 使用这个项目需要你自己申请飞书应用，并遵守 [飞书开放平台](https://open.feishu.cn) 的相关协议、你所在组织的规定，以及当地的法律法规。
- 机器人会读取和保存聊天内容和文件。部署之前，请确认你有权处理这些数据，并告知群里的其他成员。
- 软件按“现状”提供，不做任何担保。因使用它造成的数据丢失、账号受限、产生费用或其他损失，由使用者自行承担。详见 [LICENSE](LICENSE)。

## 致谢

- [m1heng/clawdbot-feishu](https://github.com/m1heng/clawdbot-feishu)（MIT）：权限清单、去重和过期规则、@ 格式、正在处理提示、错误重试策略等设计参考了这个项目，没有复制它的代码。
- 腾讯云开发者社区文章[《OpenClaw 接入飞书十步法》](https://cloud.tencent.com/developer/article/2649054)：网关的长连接写法参考了这篇文章。
- [lark-oapi](https://github.com/larksuite/oapi-sdk-python)：飞书官方 Python SDK。

## 许可证

[MIT](LICENSE) © 2026 ysenman

## LINUX DO社区

感谢[Linux.do](https://linux.do/)社区的支持。

## NodeLoc社区

感谢[NodeLoc](https://www.nodeloc.com/)社区的支持。
