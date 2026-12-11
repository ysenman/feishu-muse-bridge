<div align="center">

# feishu-muse-bridge

**English** · [简体中文](README.zh-CN.md) · [日本語](README.ja.md)

Connect a Feishu bot to Muse: chat with the bot or @mention it in Feishu, and Muse replies.

[![CI](https://github.com/ysenman/feishu-muse-bridge/actions/workflows/ci.yml/badge.svg)](https://github.com/ysenman/feishu-muse-bridge/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/ysenman/feishu-muse-bridge)](https://github.com/ysenman/feishu-muse-bridge/releases)
[![License](https://img.shields.io/badge/license-MIT-blue)](LICENSE)
![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)

[Screenshots](#screenshots) · [Features](#features) · [How Muse and Feishu work together](#how-muse-and-feishu-work-together) · [How it works and limitations](#how-it-works-and-limitations) · [Deployment](#deployment) · [Internals](#internals) · [FAQ](#faq) · [Contributing](#contributing) · [Report an issue](https://github.com/ysenman/feishu-muse-bridge/issues/new/choose)

</div>

---

Besides chatting, it can send and receive files, read PDFs, send voice messages, read and write cloud docs and Bitable tables, create tasks and reminders, manage group announcements, and forward messages.

> Feishu is the China edition of Lark. This project currently supports the Feishu China edition only.

## Screenshots

Real conversations with the bot in Feishu:

<table>
  <tr>
    <td align="center" valign="top"><img src="image/0769c84491d7c42eca50c49aede615da7a2a0808_2_545x500.jpg" alt="Image generation" width="360"><br>Image generation: Muse creates an image and sends it to Feishu</td>
    <td align="center" valign="top"><img src="image/902a585ff6fa8fa44612fed0c85fb956c215a8e5_2_545x500.png" alt="Video generation" width="360"><br>Video generation: a 10-second video sent to Feishu; the original file can also be sent as a zip</td>
  </tr>
  <tr>
    <td align="center" valign="top"><img src="image/d8b040b23dac7e8827fe557ab44f129908ea40ab_2_552x500.jpg" alt="Image understanding" width="360"><br>Image understanding: send an image and Muse explains what it shows</td>
    <td align="center" valign="top"><img src="image/image1.png" alt="PDF reading" width="360"><br>PDF reading: send a PDF of about 9 MB and Muse summarizes it</td>
  </tr>
  <tr>
    <td align="center" valign="top"><img src="image/image.png" alt="Voice message" width="360"><br>Voice message: Muse sends a voice message that plays in Feishu</td>
    <td align="center" valign="top"><img src="image/fe6a2e071eb257ef8e50b970a456e4f310fd674f_2_545x500.png" alt="Cloud doc" width="360"><br>Cloud doc: Muse writes a report as a Feishu doc and sends the link</td>
  </tr>
  <tr>
    <td align="center" valign="top"><img src="image/cb73ce9612cc2a60da5f0c1b99ef92f9c7945684_2_545x500.png" alt="Cards and recall" width="360"><br>Cards and recall: <code>send_card.py</code> sends a card, short text goes out as a plain message, and the bot can recall its own messages</td>
    <td align="center" valign="top"><img src="image/68f60839d621e99069be3345c37d7868d1b7fc2d_2_545x500.jpg" alt="Outage recovery" width="360"><br>Outage recovery: after a 59-minute outage the bridge recovered on its own and handled the /stop and /new sent in the meantime; the quick-command menu sits above the input box</td>
  </tr>
  <tr>
    <td align="center" valign="top" colspan="2"><img src="image/ab00764b8d87a927ef46d937533f999d73275b27_2_690x410.jpg" alt="Background approval" width="560"><br>Background approval: when Muse needs your approval (here, creating a public link), Feishu shows a reminder and you approve or deny in the Muse app</td>
  </tr>
</table>

## Features

| Feature | Description |
|---|---|
| Direct and group chat | Replies directly in direct chats; in groups, @mention the bot. Use `ALLOWED_OPEN_IDS` to limit who can use it |
| Outage recovery | Heartbeat check, automatic gateway restart, and a 24-hour backfill of missed messages at startup. See [Outage recovery](#outage-recovery) |
| Message queue | De-duplicates by `message_id`, drops messages older than 5 minutes (so a gateway restart does not replay them), and handles each group in order. A reply is claimed first; failed sends are marked and retried. See [Queue reliability](#queue-reliability) |
| Forwarded messages | Reads the full forwarded content, merges messages that follow within 1.5 seconds, and replies once |
| Quoted replies | When you reply to a message, the quoted content is passed to the worker too |
| Processing indicator | Adds a Typing reaction to the original message when it is queued (backfilled messages too), and removes it after the reply |
| Stop and new conversation | `/stop` cancels the tasks being processed in that chat (their replies are then rejected, so nothing more is sent). `/new` starts a new conversation: earlier messages are no longer read as context, but Muse's own memory is not cleared. A script handles both without waking Muse |
| Progress and failure notices | While a long task runs, the worker sends a short progress message (about 2 minutes in, then at most once every 5 minutes, up to 6 per message). If a message is still not handled after 3 wake-ups, or a reply cannot be sent after all retries, the bridge sends one notice into the chat |
| People outside the allowlist | Someone who is not in `ALLOWED_OPEN_IDS` gets one fixed reply per day (in a direct chat, or when they @mention the bot in a group). Other group messages are still ignored silently |
| Long replies | Replies over 4000 characters are split automatically, with the @mention only in the first part. Short replies go out as text, long ones as a card |
| Images, files, audio and video | Can receive and send them. Up to 30 MB per file; if sending fails, a text notice is sent instead |
| PDF | A received PDF is downloaded and handed to Muse to read. PDFs of about 8 MB have been tested and work |
| Voice messages | Muse can send voice messages, and Feishu receives and plays them normally |
| Docs | Converts Markdown into a doc through Feishu's official API and shares it with you automatically. Doc comments are supported |
| Tasks | Create (with one reminder, which needs a due time first), query, update, complete, and subtasks |
| Group chat management | Create groups, add members, dissolve groups, read and write announcements |
| Wiki, Drive, Bitable | The bot must be added as a member of the wiki space. Wiki search only works with a user_access_token |
| Chat history | Read a single message or list recent messages |
| Scope check | `check_scopes.py` lists granted and missing permissions by feature |
| Error handling | A unified error format (with code and log_id). Only error codes that are clearly retryable are retried |
| Scheduled-task templates | `crons/` has two ready-to-use Muse scheduled tasks: a reminder for background approvals, and a daily self-check that messages you only when something fails |

## How Muse and Feishu work together

This project only moves messages and calls Feishu APIs. The thinking is done by Muse. Feishu provides the entry point and the place results land (chat, docs, tasks, Bitable, groups), while Muse provides understanding, reading, writing, and judgment. These combinations already work:

| What you do in Feishu | What Muse does | Where the result lands in Feishu |
|---|---|---|
| Send a PDF | Downloads it, extracts the text layer, reads it, and summarizes it or answers your questions | A text reply in the chat; long content is sent as a card |
| Send an image or screenshot | Opens the image, reads the text, and describes the picture | A text reply |
| Send a video | Extracts up to 8 frames and describes them (no audio) | A text reply |
| Say "remind me to have a meeting tomorrow at 3 pm" | Understands the time (UTC+8), and splits out the title, due time, and an advance reminder | A Feishu task with a reminder, assigned to you by default |
| Say "create a doc and write ..." | Writes the Markdown body as asked, and warns you if the content has a table, because tables cannot be created | A Feishu doc, shared with you automatically, with the link in the reply |
| Ask it to read recent chat history | Reads the messages and summarizes the key points itself | A text reply; written into a doc if you ask |
| Forward one or several messages | Reads the full content first and merges follow-up messages within 1.5 seconds into one run | A single reply |
| Ask for a file, an image, or a voice message | Muse generates the content (image, audio, doc, etc.) and sends it with `send_image.py` or `send_file.py` | An image, file, or voice message in the chat (WebP must be converted to PNG first; each file up to 30 MB) |
| Ask it to organize material or record information | Reads and writes Bitable, wiki, and Drive | The matching table, wiki node, or Drive file |
| Ask it to create a group or post an announcement | Creates the group, adds people, writes the announcement (deleting a group needs `--confirm`) | A Feishu group |
| A permission error (99991672) | Reads the error, tells you which permission is missing and where to enable it, and reports the same problem at most once per 5 minutes | A text message in the chat |

### How they connect

- **Wake on demand**: the hook normally runs only a very light script and uses no tokens. Muse is woken only when a new message arrives, so it can stay on for a long time.
- **One prompt, many tools**: `hooks/feishu-new-message.prompt.md` writes the message types and matching scripts as rules, and Muse decides which to use. To add a new capability, you usually write one script and add one line to the prompt.
- **Reads and writes are separate**: reading messages and downloading files use local scripts. Writing back to Feishu always goes through `queue_api.py`: claim first, send before marking done, retry on failure. The prompt tells Muse not to print credentials when it reads them.
- **Self-healing**: when the watchdog sees an outage, it first restarts the services itself, and wakes Muse to investigate only if that fails. After recovery it notifies you once.
- **Works with Muse's own scheduled tasks**: the scripts are standalone command-line tools. An existing Muse scheduled task (for example a morning briefing) can call `send_card.py` or `send_image.py` to push its result to Feishu.

### Boundaries

- Replies are asynchronous, usually within 1 minute. It is not suited to cases that need an instant reply.
- Received voice messages cannot be understood, and videos have no audio. See [How it works and limitations](#how-it-works-and-limitations).
- By default the bot only serves people in `ALLOWED_OPEN_IDS`, and in groups you must @mention it. Anyone else gets a one-line notice once a day, and nothing is queued.
- Muse can be wrong. For actions that delete things or send things out, ask it to restate the action and confirm first.

## How it works and limitations

Muse has no chat interface that lets an external program push messages to it, and no Feishu connector, so this project uses an asynchronous queue:

1. `gateway.py` receives messages over the Feishu long connection and stores them in a local SQLite database.
2. Muse's hook checks the queue every 5 seconds and wakes a worker when there is a new message.
3. The worker writes a reply and calls the local `queue_api.py`, and the gateway sends it back to Feishu.

From sending a message to getting a reply usually takes under 1 minute, mostly spent starting the worker. If you need instant replies, this design does not fit.

Other limitations:

- Muse cannot make phone calls or hold real-time voice calls. Feishu does not give bots call or streaming APIs.
- Muse can send voice messages, and Feishu receives and plays them normally. Received voice messages are not transcribed, so Muse cannot understand them. If you need that, add your own speech-to-text, such as faster-whisper.
- For video, Muse only sees extracted frames (up to 8) and hears nothing.
- Only the Feishu China edition is supported. `FEISHU_DOMAIN` in `.env` is reserved and is not read by the code yet.

## Requirements

- Python 3.10 or later (developed on 3.12)
- `ffmpeg` and `ffprobe`, used to extract video frames and read audio and video duration. Install them with your system package manager, for example `sudo apt install ffmpeg`
- A Feishu account that can create and publish a self-built enterprise app. The long connection only works for self-built apps, not store apps
- A machine that stays on: your own computer, a VPS, or Muse's VM. The Muse worker must run on the same machine as the gateway, because `queue_api.py` only listens on localhost

## Deployment

### 1. Configure the Feishu app

1. Create a self-built enterprise app on the [Feishu Open Platform](https://open.feishu.cn) and add the "Bot" capability.
2. Under "Permissions & Scopes", enable what you need. The full list is grouped by feature in `check_scopes.py`:
   - Messaging (required): `im:message`, `im:message.p2p_msg:readonly`, `im:message.group_at_msg:readonly`, `im:message:send_as_bot`, `im:resource`, `im:message:readonly`, `im:message:recall`, `im:message.reactions:read`, `im:message.reactions:write_only`, `contact:user.base:readonly`
   - Docs: `docx:document`, `docx:document:create`, `docx:document:readonly`, `docx:document.block:convert`, `drive:drive`, `drive:drive:readonly`, `drive:permission`, `docs:document.comment:read/create/update`
   - Tasks: `task:task:read`, `task:task:write` (or `task:task:writeonly`)
   - Groups: `im:chat:create`, `im:chat`, `im:chat:readonly`, `im:chat:read`, `im:chat:update`, `im:chat.members:read`, `im:chat.announcement:read`, `im:chat.announcement:write_only`
   - Wiki and Bitable: the `wiki:wiki` scopes and `bitable:app` (now named `base:*`). For the wiki, the bot must also be added as a space member.
3. Under "Events & Callbacks", choose "Receive events through long connection" and add `im.message.receive_v1`. `im.message.message_read_v1` is optional.
4. Under "Version Management & Release", create a version and publish it. Publish again every time you change scopes or events, and they take effect after an admin approves. If you only enable a scope without publishing, the API keeps returning 99991672.
5. Under "Credentials & Basic Info", copy the App ID and App Secret. You need them in the next step.

### 2. Install

```bash
git clone https://github.com/ysenman/feishu-muse-bridge.git
cd feishu-muse-bridge
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Then edit `.env`:

| Variable | Description |
|---|---|
| `FEISHU_APP_ID` / `FEISHU_APP_SECRET` | Feishu app credentials |
| `ALLOWED_OPEN_IDS` | open_ids allowed to use the bot, separated by commas. Empty means anyone can use it, which is not recommended in production |
| `FEISHU_OWNER_OPEN_ID` | Your own open_id. New docs are shared with it, and tasks and subtasks are assigned to it by default |
| `FEISHU_DM_CHAT_ID` | The chat_id of your direct chat with the bot. The gateway uses it to backfill missed messages at startup, `forward.py` and `read_history.py` use it by default, and `chat.py` uses it to avoid deleting the direct chat by mistake. If it is empty, no backfill is done |
| `QUEUE_API_KEY` | Secret for the queue API. Use a long random string. If empty, `queue_api.py` refuses to start; set `QUEUE_API_ALLOW_NO_AUTH=1` only for local debugging |
| `QUEUE_DB` / `QUEUE_API_HOST` / `QUEUE_API_PORT` | Default to `messages.db`, `127.0.0.1`, and `8765`. Usually no change is needed |
| `DOWNLOAD_DIR` | Where downloaded files are stored. Defaults to `./downloads` |
| `FEISHU_BOT_OPEN_ID` (optional) | The bot's own open_id, used to exclude the bot when parsing @mentions. It works without it |
| `FEISHU_USER_ACCESS_TOKEN` (optional) | Only needed for wiki search and task search, and must be obtained through OAuth |

The easiest way to get an open_id or chat_id: start the gateway, send the bot a message in Feishu, then look in the `open_id` and `chat_id` columns of `messages.db`. You can also look up an open_id with the Feishu contacts API.

### 3. Start and verify

```bash
bash start.sh
curl -s http://127.0.0.1:8765/health   # returns {"ok": true}
```

Send the bot a "hello" in Feishu. The gateway log should show `im.message.receive_v1`, and `messages.db` should get a new row with `status=new`. You can also look at the queue directly with `muse_poll`:

```bash
export PYTHONPATH="$(pwd)"
./.venv/bin/python -m feishu_bridge.tools.muse_poll
./.venv/bin/python -m feishu_bridge.core.check_scopes   # also checks permissions
./.venv/bin/python -m feishu_bridge.core.doctor        # read-only self-check: config, services, hooks, permissions
```

At this point the bot will not reply yet. That needs the hooks from step 5.

### 4. Run under systemd (recommended)

Processes started by `start.sh` are gone after a reboot. For long-term use, hand them to systemd:

```bash
bash systemd/install.sh   # needs root or sudo
systemctl status feishu-gateway feishu-queue-api
```

The install script replaces `@BRIDGE_DIR@` in the templates with the real path of the repository, so the repository can live anywhere. The services use `Restart=always`, so they come back after a crash or reboot. If you move to a new machine, clone the repository again and run the install script once more.

### 5. Register the hooks

A Muse hook is a lightweight script that runs on a schedule. It uses no tokens normally and wakes a worker only when a condition is met. This project uses two:

| Hook | Script | Prompt | Interval |
|---|---|---|---|
| `feishu-new-message` | `hooks/feishu-new-message.sh` | `hooks/feishu-new-message.prompt.md` | 5 seconds |
| `feishu-bridge-watchdog` | `hooks/feishu-bridge-watchdog.sh` | `hooks/feishu-bridge-watchdog.prompt.md` | 30 seconds |

Have your Muse register them like this:

1. Put the two `.sh` scripts in Muse's hook script directory, which is `~/hooks/scripts/` by default. The scripts assume the repository is at `~/workspace/feishu-muse-bridge`. If it is somewhere else, set the `FEISHU_BRIDGE_DIR` environment variable.
2. Create two hooks with the hook registration API. Use the ids, script paths, and intervals from the table above, and use the full content of the matching `.prompt.md` file as the worker prompt.
3. New hooks are disabled by default. Do one dry run first. If it returns silent (with the reason "feishu bridge healthy" or "no new feishu message"), the script is fine, and you can enable it.

The `feishu-new-message` prompt already covers how to handle each kind of message, including files, tasks, docs, comments, forwards, groups, cards, wiki and Bitable, and what to tell the user when a permission is missing.

If your environment has no hooks, you can use a scheduled job instead: every 3 to 5 minutes call `GET /queue/new`, and after writing a reply call `POST /queue/<id>/reply` with the header `X-Api-Key: <QUEUE_API_KEY>`. The result is the same, but replies are slower.

### 6. Scheduled-task templates (optional)

The `crons/` directory has two templates for Muse scheduled tasks. They are not bridge services: you create the scheduled task in Muse and paste the template in. See [`crons/README.md`](crons/README.md).

- `feishu-approval-notifier.md`: every 10 minutes it checks for background approvals waiting for you, and sends a card to your direct chat when there is one. Approving or rejecting still happens in the Muse app. Each approval gets at most 2 reminders (the first one, and one more after 60 minutes).
- `feishu-doctor-daily.md`: once a day it runs `python -m feishu_bridge.tools.doctor_daily`, which runs the read-only self-check and messages `FEISHU_DM_CHAT_ID` only when something is FAIL. With no FAIL it stays silent.

## Internals

### Architecture

```
Feishu client
  → Feishu cloud
  → gateway.py (lark-oapi long connection, subscribes to im.message.receive_v1)
  → messages.db (SQLite queue: de-duplication, drops messages older than 5 minutes, one group handled in order)
  → hook feishu-new-message (checks the queue every 5 seconds, wakes a worker only for new messages)
  → Muse worker: reads the message, writes a reply, POST /queue/<id>/reply
  → queue_api.py (127.0.0.1:8765) → gateway.py sends the message
  → Feishu cloud → user
```

There is also a watchdog hook, `feishu-bridge-watchdog`, which checks the services and the long-connection heartbeat every 30 seconds. If a service is down it restarts it itself, and only wakes the agent if the restart fails. See [Outage recovery](#outage-recovery) below.

### Outage recovery

A running gateway process does not mean the long connection is still up. So besides checking the process, there is a heartbeat and backfill mechanism:

- **Heartbeat**: the gateway writes the connection state to `wss_status.json`, including whether it is online, the time of the last heartbeat and last received event, and the result of the last backfill. While online, the heartbeat is refreshed every 30 seconds.
- **Watchdog**: each round it checks the unit files, service state, and the queue API's `/health`, then looks at the heartbeat. If the heartbeat has not updated for 180 seconds, or the file does not exist, it treats this as an outage and restarts the gateway.
- **Outage records**: the watchdog uses hook state to record the start time and cause of each outage. After recovery it wakes a worker once to tell you only when the outage affected your messages: messages were backfilled, some could not be recovered, a chat's backfill failed or did not finish, the backfill result is unknown, or the outage lasted over 24 hours (the length of the backfill window). If the backfill was clean and found nothing, or the outage was under 60 seconds, it recovers silently. The notice leads with what happened to your messages and puts the duration second; if another notice went out within the last hour, it says the service broke again. For each group that had messages recovered or lost, one short notice is also sent into that group. If it cannot be fixed, it wakes the agent at most once every 10 minutes, sends no notice while repairing, and sends a single notice after recovery.
- **Backlog check**: if messages have waited in `new` or `send_failed` for over 10 minutes and have not been woken in the last 10 minutes, the watchdog wakes a worker to process them, at most once every 10 minutes. It is a safety net for when the new-message hook has stopped.
- **Only the latest notice stays**: the recovery notice is sent by `send_outage_notice.py`. It sends the new notice first and recalls the previous one only after the new one is sent. The previous message_id is stored in `last_outage_notice.json` (runtime state, listed in `.gitignore`). Recalls that fail stay in a pending list and are retried on the next run. So even with several outages a day, only the latest notice stays in Feishu; in the worst case the old and new notices briefly coexist. Feishu can only recall messages sent within 24 hours, so older notices stay and are no longer retried.
- **Machine replaced**: while the machine is being replaced, the watchdog is also down, so it never sees the outage. When it comes back, it notices the unit files are missing, reinstalls them and starts the services, then estimates the outage length from the last heartbeat in the heartbeat file. If it is over 60 seconds, the same rule applies: a recovery notice is sent only when the backfill shows your messages were affected, with the cause recorded as `vm-replaced`.
- **Startup backfill**: every time the gateway starts, it fetches the last 24 hours of messages over the HTTP API and queues the ones missed during the outage. It de-duplicates by `message_id`, and skips a message if the queue has the same text within 24 hours, so you do not get a second answer after resending. For direct chat you must set `FEISHU_DM_CHAT_ID` first; in groups, only messages that @mention the bot are backfilled. At most the latest 5 messages per chat are backfilled, and earlier ones are not recovered.

Two limits apply: messages older than 24 hours, and anything beyond 5 messages per chat, are not recovered and must be resent. The watchdog runs on the same machine as the gateway, so if the machine itself goes down or is replaced, the watchdog stops too, and recovery waits until the machine is back; the outage length can only be estimated from the last heartbeat.

### Queue reliability

- **Claiming**: before replying, a worker calls `POST /queue/<id>/claim`, which marks the message `processing`. Claiming the same message twice returns 409, so two workers never reply to the same message. If there is no reply within 5 minutes of claiming, the hook puts it back to `new`.
- **Parallel work in one chat**: messages from the same chat can be claimed by different workers at the same time, so one long task does not block the chat. The cost is that replies are not guaranteed to arrive in message order.
- **Send before marking done**: `POST /queue/<id>/reply` sends the reply to Feishu first and marks the message `done` only after everything is sent. If sending fails, the message is marked `send_failed`, the reason goes into the `send_error` column, and 502 is returned. The hook wakes `send_failed` messages again so the worker can retry.
- **Resume partial sends**: a long reply is sent in chunks, and the number of chunks already sent is stored in `sent_chunks`. A retry continues from the chunks not yet sent instead of starting over.
- **Stuck notice**: if the same message is woken 3 times in a row and still not handled, the hook payload carries `stuck: true`, and the bridge sends you one "processing is stuck" notice itself (once per message). The worker should skip it, handle the later messages, and then work on it, or explain why it cannot.
- **Progress notices**: for a long task, the worker calls `fast_path progress <row_id> "<text>"` to send a short status message. It limits itself to one message per 5 minutes and 6 per message, and it does not claim the row.
- **Failure notice**: `queue_api` retries a failed send automatically, with growing delays. When the retries are used up (8 attempts, 1 hour since the first failure, or an error that retrying cannot fix, such as a missing permission), the bridge sends one notice into the chat with the start of the reply and asks you to resend. It is sent once per message (`failure_notified`).
- **Input validation**: a `reply_text` that is not a string, is empty, or is over 20000 characters, or an `id` that is not purely numeric, returns 400.
- **Forward de-duplication**: the same forward pushed again within 10 minutes is skipped. Records are stored in the `forwarded_flushed` table and survive a gateway restart.
- **Concurrent writes**: `messages.db` uses WAL mode with a 10-second busy_timeout, and enqueueing retries 3 times on a lock conflict. WAL adds two files, `messages.db-wal` and `messages.db-shm` (both in `.gitignore`). To back up, run `PRAGMA wal_checkpoint(TRUNCATE)` first, or copy both files too.
- **Automatic cleanup**: every time the gateway starts, it deletes `done` messages older than 30 days (`new`, `send_failed`, and `processing` are untouched) and cleans video frame directories older than 7 days (named like `<filename>_frames_*`; anything changed within the last hour is kept). You can also clean frame directories by hand: `python -m feishu_bridge.tools.prune_old_frames [--days 7] [--dry-run]`. Deleting messages cannot be undone, so back up `messages.db` first if you need to keep them.

### Directory layout

All Python modules are in the `feishu_bridge/` package and run as `python -m feishu_bridge.<package>.<module>`. Set `PYTHONPATH` to the repository root before running them (`start.sh`, systemd, and the hooks already do).

| Module | Purpose |
|---|---|
| `core/gateway.py` | Feishu long connection; receives messages into the queue; sends text, files, and cards; migrates the database, cleans old data, and backfills missed messages at startup |
| `core/queue_api.py` | Local queue API: `GET /queue/new`, `POST /queue/<id>/claim`, `/renew`, `/reply`, `/health` |
| `core/feishu_api.py` | Shared module: tenant token, unified error format, retries by error code |
| `core/feishu_util.py` | Reply splitting, Markdown link handling, target ID parsing |
| `core/path_guard.py` | Path allowlist for outgoing files: only `outgoing/`, the download directory, and the system temp directory are allowed; `.env`, databases, and similar are always rejected |
| `core/maintenance.py` | Background maintenance: log rotation and cleanup of leftover Typing reactions |
| `core/doctor.py` | Read-only self-check that prints OK / WARN / FAIL per item. It changes no files, sends no messages, and prints no secrets |
| `core/check_scopes.py` | Checks which permissions the app has |
| `send/send_file.py` / `send/send_image.py` | Send files, video, audio, and images (WebP must be converted to PNG first) |
| `send/send_card.py` | Send a card message; short replies go as text and long replies as cards |
| `send/typing_indicator.py` | Add or remove the Typing reaction on the original message to show it is being processed |
| `send/recall_message.py` | Recall a message the bot sent (within 24 hours) |
| `send/send_outage_notice.py` | Send the outage recovery notice and recall the previous one after the new one is sent, so only the latest stays in Feishu |
| `tools/muse_poll.py` | Print the messages in the queue, for debugging; does not call Muse |
| `tools/mention.py` | @mention formatting (both the text and the card form) |
| `tools/fetch_resource.py` | Download images, files, video, and audio from a message; counts bytes while downloading and aborts immediately over 30 MB without writing to disk |
| `tools/extract_pdf.py` / `tools/extract_video.py` | Extract a PDF's text layer and video frames (Muse itself reads the PDF content). The video frame step limits ffprobe to 30 seconds and ffmpeg to 300 seconds and exits with an error on timeout |
| `tools/prune_old_frames.py` | Clean old directories left by video frame extraction. Runs once at gateway startup and can also be run by hand |
| `tools/create_task.py` / `tools/task.py` | Create tasks (with one reminder); query, update, and complete tasks; manage subtasks |
| `tools/create_doc.py` | Create a doc and write Markdown into it, shared with you by default |
| `tools/doc_comments.py` | Doc comments |
| `tools/chat.py` | Create groups, add members, dissolve groups, read and write announcements |
| `tools/forward.py` | Forward, merge-forward, recall |
| `tools/read_history.py` / `tools/read_context.py` | Read chat history; read recent messages from the same chat as context, and `/clear` cuts it off |
| `tools/wiki.py` / `tools/drive.py` / `tools/bitable.py` | Wiki, Drive, Bitable |
| `tools/group_assistant.py` | Group assistant: data fetching and local compression for @mention task creation and group minutes |
| `tools/intent_classifier.py` | Tags each message with an intent (logging only; does not change routing) |
| `tools/fast_path.py` | Fast path: fixed commands such as the weather, `/stop`, and `/new` are handled directly by a script without waking Muse; it also runs card confirmation actions and sends the progress and stuck notices |
| `tools/doctor_daily.py` | Runs the self-check once and messages `FEISHU_DM_CHAT_ID` only when there is a FAIL; meant for a daily scheduled task |
| `tools/get_weather.py` / `tools/get_market.py` | Weather and market data scripts used by the bot menu |
| `hooks/` | The two hook scripts and the worker prompts |
| `crons/` | Templates for Muse scheduled tasks: the background approval reminder and the daily self-check |
| `systemd/` | systemd service templates and the install script |
| `MENU.md` | How the bot menu maps to preset texts |
| `research/feishu-muse-skill-draft.md` | A draft operations manual for the worker, covering script usage and Feishu API pitfalls |

## Security

- `.env` is already in `.gitignore`. Do not commit it. Keep the App Secret, tokens, and `QUEUE_API_KEY` only in `.env` or in the server's environment variables.
- Start `ALLOWED_OPEN_IDS` with only yourself.
- `messages.db` and `downloads/` hold the raw Feishu messages and files. Keep them on your own machine and clean them regularly.
- Deleting a group, a file, or a record always needs `--confirm`. `chat.py` will not delete the direct chat that `FEISHU_DM_CHAT_ID` points to. If this variable is not set, the script cannot tell which chat is the direct chat, so it refuses to delete groups by default. When you are sure the chat is not the direct chat, add `--allow-unprotected` to allow it.

## Contributing

Issues and pull requests are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md) for the process and requirements. Report security problems privately as described in [SECURITY.md](SECURITY.md), and do not open a public issue.

## FAQ

### The API returns 99991672

A permission is missing. Run `check_scopes.py` to see which one, enable it in the Feishu console, then create a version and publish it. Do not keep retrying the same call.

### The long connection fails with an error like `SSL: WRONG_VERSION_NUMBER`

Your machine needs an HTTPS proxy to reach the internet. `gateway.py` reads proxy settings from environment variables. When running under systemd, put `HTTPS_PROXY` in `/etc/environment`, because the service reads its environment from there.

### Wiki search or task search returns 99991663 / 99991672

These two APIs only accept a `user_access_token`. With a tenant token they are rejected even when the scope is enabled. Get a user token through OAuth and put it in `FEISHU_USER_ACCESS_TOKEN`.

### `check_scopes.py` shows a permission as "user identity only"

The same permission can be granted separately to the tenant identity and the user identity. This project calls the API with a tenant token, so in principle it needs the tenant grant. But "user identity only" does not mean a tenant call will definitely fail; the actual call result decides.

### A reply was split into several messages

Replies over 4000 characters are sent in parts. This is normal, and the @mention only appears in the first part.

### `queue_api.py` exits as soon as it starts

Most likely `QUEUE_API_KEY` in `.env` is empty. An API without a secret is the same as having no authentication, so it refuses to start by default. Set a secret. Use `QUEUE_API_ALLOW_NO_AUTH=1` only for temporary local debugging.

### A reply shows as failed to send (the API returned 502)

Feishu did not accept the message, and it was marked `send_failed`, with the reason in the `send_error` column of `messages.db`. The hook wakes the worker again to retry, and chunks already sent are not resent. If it still fails after several retries, check the reason first; the usual causes are missing permissions or the bot not being in the group. After the automatic retries are used up, the bridge also sends one failure notice into the chat.

### `messages.db-wal` and `messages.db-shm` appeared after an upgrade

These are normal companion files in WAL mode. Do not delete them or copy `messages.db` alone. See [Queue reliability](#queue-reliability) for how to back up. Missing columns and indexes in an old database are added automatically when the gateway or `queue_api.py` starts, so no manual migration is needed.

### A service is down

First run `systemctl status feishu-gateway feishu-queue-api`, then check `connected` and `last_heartbeat_at` in `wss_status.json`. The watchdog hook checks every 30 seconds and tries to recover, and only wakes the agent if it cannot. After the gateway restarts, it automatically backfills messages missed in the last 24 hours (direct chat, and messages that @mention the bot in groups). Anything older must be resent.

## Disclaimer

- This is an unofficial personal project. It has no affiliation with, and is not endorsed or supported by, Feishu, Beijing Feishu Technology Co., Ltd., ByteDance, or Muse. Names and trademarks such as "Feishu", "Lark", and "Muse" belong to their respective owners.
- To use this project you must create your own Feishu app and comply with the [Feishu Open Platform](https://open.feishu.cn) agreements, your organization's rules, and local laws and regulations.
- The bot reads and stores chat content and files. Before deploying, make sure you have the right to handle this data, and tell the other members of the groups it is in.
- The software is provided "as is", without warranty of any kind. You are responsible for any data loss, account restrictions, costs, or other losses caused by using it. See [LICENSE](LICENSE).

## Acknowledgements

- [m1heng/clawdbot-feishu](https://github.com/m1heng/clawdbot-feishu) (MIT): the permission list, the de-duplication and expiry rules, the @mention format, the processing indicator, and the error retry strategy were designed with reference to this project. No code was copied from it.
- The Tencent Cloud Developer Community article "OpenClaw Feishu Integration in Ten Steps" ([link](https://cloud.tencent.com/developer/article/2649054), in Chinese): the gateway's long-connection approach followed this article.
- [lark-oapi](https://github.com/larksuite/oapi-sdk-python): the official Feishu Python SDK.

## License

[MIT](LICENSE) © 2026 ysenman

## LINUX DO community

Thanks to the [Linux.do](https://linux.do/) community for its support.

## NodeLoc community

Thanks to the [NodeLoc](https://www.nodeloc.com/) community for its support.
