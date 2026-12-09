# 机器人菜单（MENU.md）

- 应用：飞书 × Muse 桥（app `cli_TEST_APP_ID`，机器人“飞书用户1320JT的智能助手”）
- 菜单类型：**A 类全局菜单**（开发者后台可视化配置，无 API；仅单聊，不支持群聊）
- 展示样式：**悬浮菜单**（persistent，常驻输入框上方）
- 本文件与后台配置、worker prompt 映射表三者一致（R-F4-08）。**菜单改动只能走控制台、不能写脚本**（全文未发现配置菜单的 OpenAPI）。
- 状态：**MVP 3 项待用户在控制台配置 + 发版**（见“控制台配置步骤”）；prompt 映射表已写进 worker prompt；OQ-1 等价性实测待做（见下）。

## MVP 3 项（全部用“发文本”动作）

| # | 菜单显示名 | 预设文本（点一下发出的文本） | 含义 | 执行 |
|---|---|---|---|---|
| 1 | 查天气 | `查天气` | 查天气 | 快路径（Open-Meteo，默认上海），不唤醒 agent；回复格式：城市、日期、气温、天气状况、湿度/风速、出行提示 |
| 2 | 今日大盘 | `查今日 A 股大盘` | 查大盘 | 快路径先发 interim（“正在查今日大盘，稍等”，≤10 秒），随后 agent 调 `get_market.py` 执行（见下）；回复须含日期、来源 biga、情绪值、涨跌数、涨停数、成交额；最终结果 ≤90 秒 |
| 3 | 今日简报 | `给我一份今日简报` | 要简报 | 快路径先发 interim（“正在准备今日简报，稍等”，≤10 秒），随后 agent 执行：按晨报结构生成简报（日期、天气段、要闻段、A 股盘前段）；天气段用 Open-Meteo（与快路径同一来源、同一格式），不用 `browser.search`；最终结果 ≤90 秒 |

预设文本与快路径锚定正则精确匹配（`查天气` 命中 `^查天气([：:\s](?P<city>.+))?$`，走快路径）；大盘/简报用完整句子，快路径只发 interim、不做完整执行。

## 二期 2 项（已规划，未配置；一级菜单上限 5 个，MVP 3 项 + 二期 2 项正好顶满）

| # | 菜单显示名 | 预设文本 | 含义 | 执行 |
|---|---|---|---|---|
| 4 | 记一条 | `记一条` | 开始记笔记 | worker 追问“记什么？发给我，我记到《随手记》表”，等下一条消息；落点新建 Bitable《随手记》表，字段 `{内容, 时间, 来源}`（与 F3 的记一条同一张表） |
| 5 | 生图 | `生图` | 开始生图 | worker 追问“想生成什么图？描述一下画面”，等下一条消息；默认 Muse 内置图片生成，WebP 转 PNG 后 `send_image.py` 发到私聊（30MB 上限）；内置不可用时回落 Receler，picpi 仅作备用 |

二期入口：跨消息上下文方案（D-F4-06）+《随手记》表建好后实施。

## 容错规则（与 worker prompt 映射表一致）

- 手打近似说法也认：`天气怎么样`、`今天天气` → 查天气；`查下大盘` → 查大盘。
- 预设文本是权威映射，手打是模糊匹配，冲突时以预设文本为准。
- 歧义定义：同时命中两个及以上命令，或关键实体（城市/对象）无法解析；歧义时追问一次，仍不明确则回落 agent、不猜。
- 不要把 `[Replying to: "..."]` 引用前缀当新指令。
- 预设文本不要含 `"\n\n---\n\n"`（转发合并分隔符）和 `[图片]`/`[文件]` 这类占位写法。
- agent 执行天气查询时调 `get_weather.py`（`~/workspace/feishu-muse-bridge/get_weather.py [--city <城市>]`，默认上海），不再用 `browser.search`。
- agent 执行大盘查询时调 `get_market.py`（`~/workspace/feishu-muse-bridge/get_market.py`，无参数；BIGA_REFRESH_COOKIE 从桥的 `.env` 读，用脚本读、不要打印 cookie 或 token；脚本输出就是回复正文），不再自己拼 biga 接口、不再用 `browser.search` 查大盘。

## 已知缺口（P4 实施时发现，2026-12-08 已补）

- **今日大盘取数脚本已补**：`get_market.py`（约 330 行）+ `test_get_market.py`（12 个测试），与 `get_weather.py` 同款。字段名不是编的：对照 biga 公开前端 bundle（`https://biga.uioner.com/assets/index-*.js`，2026-12-08 拉取）核对过六个接口的解析逻辑——market-pulse 的 `sentiment{score,label,upCount,downCount,limitUpCount,limitDownCount,totalAmountYi,medianChangePct}`、overview 的 `marketSummary/indices{changePct}`、dark-flow 的 `marketSummary{stealthAccumulateCount,dualInflowCount,stealthDistributeCount,totalDarkNetYi}`、limit-board 的 `summary{sealRatePct,brokenCount}+ladder{streak,count,stocks}`、market-flow 的 `summary{netBuyYi,etfNetBuyYi,etfNetBuyCount}+nationalTeamSignal{label}`、broad-etf 的 `summary{totalNetBuyYi,buyGroups}`。刷新走 `POST /api/auth/refresh`（cookie 认证，与晨报同一套）。口径：情绪/涨跌/涨停取 market-pulse（2026-12-07 实测 61/59，overview 是 53/48）；夹具用 12-07 真实收盘值，格式化输出逐行核对过。单测 12/12、全量回归 295/295 通过；CLI 无凭证时退出码 2 并明说缺 cookie。**未做线上实测**：本会话的出口代理拒绝了 `POST /api/auth/refresh`（只读准备期策略），拿不到 access token；首次点“今日大盘”仍需实测一次。**还差一步才可用**：把 biga 的 refresh cookie（12 月 7 日那枚）写进桥的 `.env`（`BIGA_REFRESH_COOKIE=`，`.env.example` 已加占位），mode 600；没写之前 worker 调脚本会报未设置、不回数字。

## 边界（R-F4-10）

- 菜单文本最多 60 字符；悬浮式一级最多 5 个；客户端 ≥7.22（低版本该菜单项不显示，是可接受的降级）。
- 同一菜单短时间内连点两次会产生两条消息、回复两次（预期行为，不去重）。
- 预设文本是固定文本，不能带参数；需要参数的操作走两轮对话。

## 控制台配置步骤（用户操作）

1. 飞书开发者后台 → 找到本应用 → 添加应用能力 → Bot → “Bot Custom Menu”。
2. 开关 Enabled 打开；展示样式选悬浮菜单（persistent）。
3. 添加 3 个一级菜单项，全部用“发文本”动作：
   - 显示名 `查天气`，文本 `查天气`；
   - 显示名 `今日大盘`，文本 `查今日 A 股大盘`；
   - 显示名 `今日简报`，文本 `给我一份今日简报`。
4. 配置保存 → **创建新应用版本并发布**（只改配置不发版不生效）。
5. 发版后等 5 分钟再验证。

## OQ-1 等价性实测（门禁，待用户配合）

- 官方文档只说 “Send the menu text as a message”，**没有写**它是否产生 `im.message.receive_v1` 事件、机器人收到的内容是否与手打完全一致。不要按“等价于手打”来设计逻辑，必须实测。
- 做法（Phase 0）：先配一个测试菜单项（预设文本 `查天气`）点一次，对比网关收到的事件与手打同一文本的事件（看网关日志 / `messages.db` 里的 `msg_type`、`content`、`sender`）。
- 等价才按主链路继续；不等价则评估退路：菜单项改用“推事件”动作，网关新注册 `application.bot.menu_v6` 事件处理器，按 `event_key` 映射到预设文本再入队（改动面：网关新增事件注册 + 解析、队列复用、worker prompt 加映射表）。
- 状态：**待做**。P4 的代码侧工作（prompt 映射表 + 本文件）已先行完成；实测与发版验证待用户做完控制台配置后进行。
