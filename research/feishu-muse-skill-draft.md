# feishu-muse-skill（v2，2026-12-03）

状态：v2 草稿。v1 基于本桥自有已验证脚本；v2 并入了用户提供的 m1heng/clawdbot-feishu 仓库包（只读分析，见 `research/clawdbot-feishu-extraction-2026-12-03.md`）中与 Muse 桥兼容的条目——权限表、文档块规则、Wiki/Drive/Bitable/任务扩展、正在输入指示、@ 格式、去重与过期规则、99991672 处理。**没有复制插件代码**；凡是依赖 OpenClaw 本地 agent loop 的东西（动态 agent 创建、流式卡片、多账号、配对流程）均未引入。

供 hook worker（`feishu-new-message` 唤醒的 worker）在飞书消息里直接照着用；也可作为正式 skill 的底稿。
工作目录：`~/workspace/feishu-muse-bridge/`，Python 一律用 `.venv/bin/python`。
凭证：只从 `.env` 读（脚本内部读），**绝不打印、不写进聊天记录、不提交**。

## 能力清单

| 能力 | 触发说法（示例） | 背后脚本 / 接口 | 状态 |
|------|------------------|-----------------|------|
| 文字回复 | 任意文字消息 | `POST /queue/<id>/reply`（`queue_api.py`，需 `X-Api-Key: QUEUE_API_KEY`） | 已验证 |
| 看图片 / 富文本 | 发图片、带图的富文本 | 网关已解析 post（标题、正文、image_key）；图片用飞书 API 下载到 `downloads/` 后查看 | 已验证 |
| 收 PDF 并读文字 | 发 PDF 文件 | `fetch_resource.py` 下载 → `extract_pdf.py` 抽文字 | 已验证 |
| 收视频并看画面 | 发视频 | `fetch_resource.py` 下载 → `extract_video.py` 抽最多 8 帧查看 | 已验证（下载通路待真实他人视频再验） |
| 发图片 | “生成一张猫的图片” | 生成图后转 PNG，再用 `send_image.py <chat_id> <png路径>` | 已验证 |
| 发文件 / 视频 | “把这个 PDF / 视频发我” | `send_file.py <chat_id> <文件路径>`（PDF 等用 `msg_type "file"`，mp4/mov 用 `"media"`） | 已验证 |
| 任务提醒 | “提醒我明天下午 3 点开会” | `create_task.py --summary … --due "YYYY-MM-DD HH:MM" --remind-minutes-before 30` | 已验证 |
| 创建文档 | “帮我建个文档叫周报，写三点内容” | `create_doc.py --title … --content "…"`，回文档 URL | 已验证 |
| 正在输入指示 | worker 被唤醒后自动做 | 给原消息加 `Typing` 表情，`im.messageReaction.create`；回完后删掉 | 已验证（`typing_indicator.py`，表情权限实测已有，无需另开） |
| 读消息历史 | “我们之前聊过什么” | `read_history.py`（`get` / `list`，page_size ≤50） | 已验证 |
| 查/改/删任务、子任务、清单、评论、附件 | “把那个任务改到后天”、“列一下我的任务” | `task.py`（task v2 全套：get/list/update/complete/reopen/subtasks） | 已验证（list 的服务端搜索只认 user_access_token） |
| 知识库 Wiki | “帮我在知识库新建一页” | `wiki.py`（spaces/nodes/get/create/move/rename） | 已建（机器人须先被加为空间成员才可见空间；search 只认 user_access_token） |
| 云盘文件夹 | “在云盘建个文件夹” | `drive.py`（list/info/create_folder/move/delete） | 已验证 |
| 多维表格 | “往那张表加一行” | `bitable.py`（meta/字段/记录增删改查） | 已验证 |
| 文档评论 | “看看那篇文档的评论” | `doc_comments.py`（list/get/create/update/replies；无删评论接口） | 已验证 |
| 长回复走卡片 | 长报告、含代码/表格的回复 | `send_card.py`（`auto` 模式：含代码围栏或表格才用卡片） | 已验证 |
| 群公告 / 群管理 | 群聊场景 | `chat.py`（公告读写、建群/加人/解散） | 已建，待权限开通后实测（建群需 `im:chat:create`） |
| 转发消息 | “把这条转发给我” | `forward.py`（forward / merge-forward / recall） | 已验证 |
| @ 与回复处理 | 群聊 @ 转发、私聊 @ | `mention.py` + `feishu_util.py`（分块/链接规范化/目标解析） | 已验证（单测 42 个） |

## 调用流程

### 收到新消息（worker 被唤醒后）

1. **先给原消息加 `Typing` 表情**（正在输入指示，见“正在输入指示”一节）；加不上也不阻塞，继续往下做。
2. 读 `messages.db`（表 `messages`，`status='new'`）或跑 `muse_poll.py`，取待处理消息。一次处理全部新消息。
3. 按 `message_type` 分流：
   - `text`：直接按内容回复。
   - `post` / `image`：队列里已有正文和 `image_key`；需要看图时用飞书 API 按 `image_key` 下载到 `downloads/` 再查看。
   - `file` / `video`：**先** `GET /open-apis/im/v1/messages/<message_id>` 读消息体，取消息体里的 `file_key`（不要用其他来源的 key），再 `fetch_resource.py <message_id> <file_key> --type file` 下载；PDF 跑 `extract_pdf.py` 读文字，视频跑 `extract_video.py` 看抽帧。
   - 转发/合并转发消息：先调 `getMessageFeishu` 取完整内容，1.5 秒窗口内把跟随消息合并（内容用 `\n\n---\n\n` 连接），只回一次。
4. 需要新建任务或文档时，跑对应的 `create_*.py`，把返回的 id / URL 告诉用户。
5. 回复：`POST http://127.0.0.1:8765/queue/<id>/reply`，body `{"reply_text": "…"}`，带 `X-Api-Key` 头；确认返回里 `sent_to_feishu` 为 `true`。
6. 回完后删掉 `Typing` 表情。
7. 回复语言：默认中文，消息是英文则用英文。

### 发文件 / 图片回飞书

- 图片：生成图若为 WebP，**必须先转 PNG**（飞书图片上传不接受 WebP），再跑 `send_image.py`。
- 文件/视频：跑 `send_file.py`；发完后用 `/queue/<id>/reply` 再发一句文字确认（只发文字确认，不要把文件再发一遍）。
- 发媒体失败时降级：只发 `📎 {mediaUrl}` 文本链接，不要静默失败。

### 正在输入指示（已实施，`typing_indicator.py`）

- 给原消息加表情：`client.im.messageReaction.create({message_id}, {reaction_type:{emoji_type:"Typing"}})`，返回 `{messageId, reactionId}`；回完后调 `im.messageReaction.delete({message_id, reaction_id})` 删掉。
- 规则：无 `replyToMessageId` 不启动；消息创建时间超过 2 分钟视为重放、直接跳过；已有 `reactionId` 时跳过重复添加（飞书表情会持久保留，重复加会每次触发一次推送通知）。
- 熔断：命中 `99991400`（限流）、`99991403`（月 quota）、`429` 时停止重试；其他错误静默失败（记日志、返回空），不影响主流程。
- 需要权限：`im:message.reactions:write_only`（2026-12-03 实测已有，无需另开）。

## 脚本索引

| 脚本 | 用法 | 状态 |
|------|------|------|
| `gateway.py` | 飞书 wss 长连接收消息进队列；发文字用其中 `send_text` | 已验证 |
| `queue_api.py` | 本机 `http://127.0.0.1:8765`；`GET /queue/new`，`POST /queue/<id>/reply` | 已验证 |
| `muse_poll.py` | 看队列里待处理消息（演示/检查用） | 已验证 |
| `send_image.py` | `send_image.py <chat_id> <图片路径>` | 已验证 |
| `send_file.py` | `send_file.py <chat_id> <文件路径>` | 已验证 |
| `fetch_resource.py` | `fetch_resource.py <message_id> <file_key> --type file\|image\|video\|audio [--out 路径]` | 已验证 |
| `extract_pdf.py` | `extract_pdf.py <pdf路径>`，打印前约 8000 字，同目录存 `.txt` | 已验证 |
| `extract_video.py` | `extract_video.py <视频路径>`，抽最多 8 帧到 `downloads/<文件名>_frames/` | 已验证 |
| `create_task.py` | `create_task.py --summary "标题" [--description …] [--due "YYYY-MM-DD HH:MM"] [--remind-minutes-before 30]` | 已验证 |
| `create_doc.py` | `create_doc.py --title "标题" [--content-file 文件 \| --content "多行文本"]` | 已验证（v2 待升级：见下） |
| `start.sh` | 启动 `gateway.py` + `queue_api.py`（VM 重启/替换后需重跑） | 已验证 |
| `check_scopes.py` | 调 `application/v6/scopes`，分已授权/待授权两组返回（93 项：90 已开通、0 未开通、3 未测） | 已验证 |
| `read_history.py` | 读单条 / 列聊天记录 | 已验证 |
| `task.py` | 任务查/改/删、子任务、清单、评论、附件 | 已验证 |
| `wiki.py` / `drive.py` / `bitable.py` | 知识库 / 云盘 / 多维表格 | 已验证（wiki 待机器人进空间成员后全测） |
| `send_card.py` | 长回复走 `interactive` 卡片（auto/text/card） | 已验证 |
| `doc_comments.py` | 文档评论 list/get/create/update/replies | 已验证 |
| `forward.py` | 转发单条 / 合并转发 / recall | 已验证 |
| `chat.py` | 群公告与群管理 | 已建，待权限开通后实测 |
| `feishu_api.py` | 共用模块：token、统一错误格式、白名单重试 | 已验证 |
| `mention.py` / `feishu_util.py` | @ 规则 / 分块、链接规范化、目标解析 | 已验证 |
| `test_feishu_bridge.py` / `test_gateway.py` | 单测（42 + 17 = 59 个，全部通过） | 已验证 |

## 权限清单

### 已开通（本桥在用）

| 权限 | 用途 |
|---|---|
| `im:message` | 收发消息 |
| `im:message.p2p_msg:readonly` | 读私聊 |
| `im:message.group_at_msg:readonly` | 收群 @ 消息 |
| `im:message:send_as_bot` | 以机器人发消息 |
| `im:resource` | 上传下载图片/文件 |
| `task:task:write` | 创建/更新/删除任务 |
| `docx:document` | 创建/编辑文档 |

### 按需开通（每开一批都要在飞书后台创建版本并发布，否则报 99991672）

| 权限 | 用途 | 对应能力 |
|---|---|---|
| `contact:user.base:readonly` | 取用户信息，区分说话人 | 说话人识别 |
| `im:message:readonly` | 读历史消息 | 读消息历史 |
| `im:message:update` / `im:message:recall` | 编辑/撤回已发消息 | 编辑已发消息（24 小时内可编辑） |
| `im:message.reactions:read` / `im:message.reactions:write_only` | 看/加表情 | 正在输入指示、表情回复 |
| `docx:document.block:convert` | Markdown 转 blocks，写文档必需 | `create_doc.py` v2 |
| `docx:document:readonly` | 读文档 | 读文档 |
| `docx:document.comment:read` / `docx:document.comment` | 文档评论读写 | 文档评论 |
| `drive:drive:readonly` / `drive:drive` | 云盘读/写 | 云盘、文档插图、文档分享 |
| `drive:permission` | 管理协作者权限（敏感） | 文档创建后自动分享给发送者 |
| `wiki:wiki:readonly` / `wiki:wiki` | 知识库读/写 | Wiki |
| `bitable:app:readonly` / `bitable:app` | 多维表格读/写 | Bitable |
| `task:task:read` | 取任务详情 | 查任务 |
| `task:tasklist:read` / `task:tasklist:write` | 任务清单读/写 | 任务清单 |
| `task:comment:read` / `task:comment:write` | 任务评论读/写 | 任务评论 |
| `task:attachment:read` / `task:attachment:write` | 任务附件读/写 | 任务附件 |
| `im:chat:readonly` / `im:chat` / `im:chat.members` | 群信息/建删群/加人 | 群管理 |
| `im:chat:create`（或 `im:chat:create_by_user`） | 建群（`im:chat:update` 不能代替） | 建群 |
| `im:chat.announcement:read` / `im:chat.announcement` | 群公告读/写 | 群公告 |
| `im:message.group_msg` | 读全部群消息（敏感） | 群聊免 @ |
| `im:message.urgent`（另有 `:sms`、`:phone` 变体） | 加急通知 | 加急（短信/电话可能收费） |

## 文档块参考（飞书 docx）

常用块类型：1 Page（根节点，不可编辑）、2 Text（正文）、3–11 Heading1–9、12 Bullet、13 Ordered、14 Code、15 Quote、16 Equation、17 Todo、18 Bitable、19 Callout、22 Divider、27 Image、30 Sheet、31 Table、32 TableCell。

编辑规则（都是飞书 API 的客观限制）：
- 文本类块（2–17、19）用 update 改文本；图片块（27）不能直接更新，要追加新图。
- **表格块（31）无法通过 `documentBlockChildren.create` 创建（报错 1770029），Markdown 表格会被跳过并告警，只能读表和改单个单元格（32）**；表格的合并信息（`merge_info`）在插入前会被剥离，即合并单元格信息会丢失。
- 容器块（24 Grid、25 GridColumn、35 QuoteContainer）改其子块；删块须逐个删，先删子块再删父容器。
- API 只支持追加到文末，指定位置插入需先读全文再删块重写。

### create_doc.py v2（已实施，2026-12-03）

- 走飞书官方转换接口 `docx.document.convert`（`content_type: "markdown"`）转 Markdown，而不是手拼块；拿到块数组 + `first_level_block_ids` 后按顶层顺序重排。
- 插入前清洗只读字段；每批最多 50 个块插入，整批失败则逐个重试；可重试错误（429、`1254290` 限流、`1254291` 写冲突、`1255040` 超时，或消息含 rate/frequency/limit/qps/频率/限流）最多 4 次，指数退避（基数 250ms、上限 2500ms、±20% 抖动）；内容超 50KB 只警告不截断；最终插入 0 个块时直接抛错。
- 图片处理：从 Markdown 提取远程图片 URL 下载（受 30MB 限制），再用 `drive.media.uploadAll`（`parent_type: "docx_image"`）上传拿 `file_token`，最后 patch 该块 `replace_image`；单张失败只记日志、不中断全文。
- 表格：先插表格空壳，再按转换结果的 `table.cells` 与新建后返回的 `cells` 按下标一一对应，把每格内容作为子块插进目标格；目标格为空或格数不一致时只给警告、继续执行。
- 创建后自动分享：调 `drive.permissionMember.create` 把文档以 `edit` 权限分享给发送者（需 `drive:permission`），失败只记警告不报错。
- 保留现有的手拼逻辑作降级（convert 失败时回退）；支持 `create_and_write` 原子组合（创建+写入一次完成）。

## 任务与文档的注意事项（已验证 + 新增）

### 任务（task v2）

- 建任务**唯一必填是 `summary`**；可选 `description`、`due`/`start`（`{timestamp: 13位毫秒时间戳字符串, is_all_day?}`）、`extra`、`members`（`{id, type?, role: assignee}`）、`repeat_rule`、`tasklists`、`mode`、`is_milestone`。
- **提醒是我们按飞书 task v2 API 自己实现的**：`reminders=[{"relative_fire_minute": int}]`，一个任务最多 1 个提醒，且必须先设截止时间。注意：clawdbot 的任务代码里没有提醒字段，不要到它那里去找。
- 默认执行人是用户本人（open_id 在 `create_task.py` 默认值里）；未指定负责人时默认把发起用户设为 assignee，避免建出用户看不见的无负责人任务。
- 可见性规则是飞书服务端行为：用户只有被设为 assignee 才能看到任务；机器人只能给自己创建的任务建子任务。我们的脚本不做前置校验，直接透传、把服务端报错原样返回。
- 清单：owner 保持为机器人、用户只加为成员，否则机器人可能丢权限；任务换清单须用专用的 add/remove 工具，不得用任务更新接口。
- 附件上传二选一：本地 `file_path`（校验存在、为普通文件、≤30MB）或远程 `file_url`（下载到临时文件，上传后删除）。

### 文档（docx v1）

- 创建时只能给标题，内容靠块接口追加；当前手拼写法：`# ` 一级标题、`## ` 二级标题、`- ` 无序列表、其余为正文段落（v2 见上）。
- 评论只针对 docx：`list_comments` 默认 page_size 50，`page_token` 分页，`is_whole` 区分全文/块级评论；SDK 1.9.0 已暴露评论回复的创建/更新/删除/查询接口（`doc_comments.py`），但全文评论不支持回复（1069302），只有人工在 UI 里建的局部评论才能被回复；没有删除单条评论的接口，清理用 `update --solved` 或删掉评论的唯一一条 reply。
- Wiki 工作流：`get` 拿 `obj_token` → 读内容 → 写内容，依赖文档工具；**光有 API 权限不够，还要把机器人加为每个知识库空间的成员，否则返回空结果**。

### 云盘与多维表格的坑

- 机器人用 `tenant_access_token`、没有自己的“我的空间”，无 `folder_token` 的 `create_folder` 会 400 失败；只能操作被分享给它的文件/夹，要用户先手动建文件夹并分享给机器人。
- `drive.file.info` 没有直接按 token 查的接口，实现是翻页遍历找 token 匹配。
- Bitable 链接两种格式：`/base/<token>?table=<id>` 和 `/wiki/<token>?table=<id>`（wiki 链接需先调 `wiki.space.getNode` 换成真正的 `app_token`，并校验节点类型确为 `bitable`）；URL 无 `table` 参数时调 `bitable.appTable.list` 返回全部表供选择。
- Bitable 字段类型用数字 id：1 文本、2 数字、3 单选、4 多选、5 日期时间、7 复选框、11 人员、13 电话、15 URL、17 附件、18 单向关联、19 查找引用、20 公式、21 双向关联、22 位置、23 群组、1001 创建时间、1002 修改时间、1003 创建人、1004 修改人、1005 自动编号。记录字段值：文本=`"字符串"`、数字=`123`、单选=`"选项"`、多选=`["A","B"]`、日期时间=毫秒时间戳、人员=`[{id:"ou_xxx"}]`、URL=`{text, link}`。重试码：`1254607`（数据未就绪）、`1255040`、`1254290`、`1254291`，退避 350/900/1800ms。
- Bitable 没有按条件筛选/排序记录、批量新建/批量更新的工具，`list_records` 只有分页参数（page_size 1–500，默认 100）。

## 消息 / 媒体 / 卡片处理规则

### 消息接收

- 飞书事件 3 秒超时会重试：网关回调只做入队、立即返回，不要在回调里同步调大模型 / 等回复，并用 `message_id` 去重（SQLite `INSERT OR IGNORE`，持久化、重启不丢）。
- **过期丢弃（已加到网关，2026-12-03）**：`create_time` 超过 5 分钟的消息直接丢弃并记日志，防网关重启后重放旧消息。
- 同群保序、不同群并发；单条失败不阻塞同群下一条（2026-12-03 已在网关实现逐群串行队列）。
- 引用上下文：`parentId` 存在时取被引内容拼 `[Replying to: "…"]`，并去重已包含的引用；被跳过的群消息仍记入群待处理历史，供下一条被 @ 的消息作上下文。
- 回复分块：`chunkMode` 为 `length|newline`，`textChunkLimit` 约 4000；`mentions` 只挂首块。
- 发送前统一规范化 Markdown 链接；表格转 ASCII 或卡片（见卡片一节）。

### 媒体

- 下载正路：消息附件（图片/文件/音视频）用 `GET /im/v1/messages/{message_id}/resources/{file_key}?type=image|file`；**不要用图片接口下消息图片**（那个接口只用于经 `im/v1/images` 上传的图片）。
- 落盘与类型：先嗅探 MIME，`application/octet-stream` 或缺失时按类型 fallback（音频 `audio/ogg; codecs=opus`、视频 `video/mp4`、图片/post `image/jpeg`）；上限默认 30MB。
- 上传 `file_type` 限 `opus|mp4|pdf|doc|xls|ppt|stream`，**音视频需传 `duration`（毫秒）**；`msg_type` 映射：图片 `image`、音频 `audio`、视频 **`media`**（不是 `video`）、文档 `file`。
- 文件名：下载时用 `decodeURIComponent` 解码，失败保留原名；上传中文/混合脚本文件名时不做百分号编码，直接传原名给 `file_name`；下载侧不返回文件名，只从消息 JSON 的 `file_name` 取，服务端不给时不做推断。
- 时长读取：`mp4` 找 `moov` 盒内 `mvhd` 按 version 0/1 换算；`opus` 按 `music-metadata → Ogg granule → mp4 → wav` 依次 fallback，全部失败返回空（不阻塞上传）。我们的 `extract_video.py` 已有 ffprobe，够用。

### 卡片渲染（已建 `send_card.py`）

- 三种模式：`auto`（默认：仅当文本含 ``` 代码围栏或 Markdown 表格时用卡片，否则纯文本）、`raw`（永远纯文本；实现是用 `msg_type:"post"` 的富文本消息，内容为 `{"zh_cn":{"content":[[{"tag":"md","text":…}]]}}`）、`card`（永远交互卡片，支持语法高亮、表格、可点击链接）。
- 非流式卡片 JSON：`{schema:"2.0", config:{wide_screen_mode:true}, body:{elements:[{tag:"markdown", content}]}}`，以 `msg_type:"interactive"` 发送；`im.message.patch` 可更新卡片；仅 24 小时内可编辑（走 `im.message.update`）。
- **流式卡片不适用**：Muse 经队列唤醒后是一次性完整回复，没有流式增量可推；且飞书 API 有频率限制，流式更新易触发限流。不要实现 CardKit 流式那套（sequence/uuid 状态机）。

### @ 处理（群聊备用，私聊可忽略）

- 解析 `@` 时过滤掉机器人自身，保留 `{openId, name, key}`（`key` 为原文占位符如 `@_user_1`）；群聊需同时 @机器人 + 至少一个其他人才算转发请求，DM 只要 @了任一非机器人用户即成立。
- 命中转发请求时，把目标存入上下文，去 @ 后的正文作为处理内容，并在发给 agent 的正文末尾追加系统提示“你的回复会自动 @ 这些人，你自己不要再写 @”。
- 格式差异（不可混用）：文本消息 `<at user_id="{openId}">{name}</at>`、`@所有人` 为 `<at user_id="all">Everyone</at>`；卡片消息 `<at id={openId}></at>`、`<at id=all></at>`；`mentions` 只挂首块。

### 群聊策略（群聊启动时配）

- `groupPolicy` 默认 `allowlist`（`open` 会触发安全告警）；`groupAllowFrom` 里比的是**群 ID**（`chat_id`，如 `oc_xxx`），不是发送者 ID；逐群可覆盖 `enabled/allowFrom/requireMention/tools/systemPrompt/topicSessionMode`。
- `requireMention`：DM 恒 `false`；群默认 `true`。`groupCommandMentionBypass` 默认 `single_bot`：`never` 从不放行；`single_bot` 仅当控制命令且群内机器人数量 `bot_count<=1` 时放行无 @ 命令；`always` 恒放行。机器人数量经 `im.chat.get` 取 `bot_count`，10 分钟缓存，查不到时默认关闭放行（fail-closed）。
- `delete_chat` 要求机器人是群主或有管理员权限，删群不可逆。

## 错误处理与重试规则

- 统一错误格式：`<context> failed: <msg>, code=<n>, log_id=<id>`，并把 `code`/`log_id` 记下来；从多种形态里抠 code/msg/log_id（SDK 嵌套数组从后往前找、axios 风格的 `response.data`）。
- **99991672 权限错误**：不是 HTTP 403。处理是——从错误消息文本里找第一个 URL，或从 `error.permission_violations[].uri` 里取授权链接；同一应用 5 分钟内只通知一次；把缺失的 scope 和授权链接一起告诉用户，让用户找管理员授权。不要反复重试。
- 重试只在白名单码上做，不要全局重试：doc 写入（429、`1254290`、`1254291`、`1255040`，最多 4 次，指数退避 250ms→2500ms ±20% 抖动）；bitable（`1254607`、`1255040`、`1254290`、`1254291`，退避 350/900/1800ms）。
- `check_bot_in_chat` 出错且消息含 `90003` 时返回 `in_chat: false` 而非抛错，其他错误照常抛出。
- 加急用量超限报错 `230024`，需去管理后台成本中心查配额。

## 注意事项（都是已踩过的坑）

- **时间一律按 Asia/Shanghai 解析**，`--due` 转毫秒时间戳。
- **任务最多 1 个提醒，且必须先设截止时间**；默认执行人是用户本人（open_id 在 `create_task.py` 默认值里）。
- **文档创建时只能给标题**，内容靠块接口追加；内容写法：`# ` 一级标题、`## ` 二级标题、`- ` 无序列表、其余为正文段落（v2 走 convert 接口后支持表格、代码块、引用、待办、图片，但表格新建仍受限，见上）。
- **视频消息类型是 `"media"`，不是 `"video"`**；上传与下载用的 `file_key` 可能不同，下载必须用消息体里的那个。
- **收到的文件不会自动下载**，网关只把 `file_key` 存进队列，下载与提取由 worker 手动调脚本。
- **不要重复唤醒**：同一条消息 10 分钟内已唤醒过就不再处理；机器人自己发的消息网关会跳过，不进队列。
- **权限**：开通权限后必须在飞书后台**创建版本并发布**才生效，否则接口报 `99991672`。
- **访问控制**：`gateway.py` 的 `ALLOWED_OPEN_IDS` 应填用户本人的 open_id（单用户 allowlist），不要长期留空。
- **不要照抄的两个占位**：clawdbot 里 `feishu_wiki` 的 `search` 直接返回错误（未实现）；`feishu_drive` 的 `import_document` 的 `doc_type` 参数被忽略、恒为 docx。
- **敏感操作默认关闭**：权限管理（`feishu_perm`）在原仓库默认关闭；我们的文档自动分享应做成按次显式授权，不要 blanket 开启。

## 已知限制

- 视频只能看抽帧，**听不懂视频里的说话声**（无语音转文字）；想理解语音需另接 ASR。
- 扫描版图片型 PDF 抽不出文字，需 OCR。
- 收到视频的下载通路尚未用真实他人视频验证过（之前飞书对刚发的 media 消息返回过内部错误）。
- 回复延迟主要来自 worker 启动（几十秒），轮询间隔只占几秒；轮询目前固定 **5 秒**（用户 2026-12-03 选定）。
- 网关与队列 API 跑在 Muse VM 上，VM 重启/替换后进程会停，需重跑 `start.sh`（2026-12-03 中途就发生过一次疑似 VM 重启，双进程掉线后已分别重起）；`ALLOWED_OPEN_IDS` 已填用户 open_id（仅他一人可用）。
- 本 skill 不覆盖：动态 agent 创建、流式卡片、多账号、webhook、配对审批流程（均依赖 OpenClaw 本地 loop，不适用于 Muse）。
