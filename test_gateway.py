"""gateway.py 逐群串行队列、引用上下文、wss 心跳与启动回补的单测。

只用标准库 unittest。运行方法（cwd 任意，测试自己隔离数据库）：
    cd ~/workspace/feishu-muse-bridge && ./.venv/bin/python -m unittest test_gateway -v

隔离说明：导入 gateway 前把 QUEUE_DB 指到临时文件、ALLOWED_OPEN_IDS
清空，绝不写真实 messages.db，也不向飞书发任何请求、不伪造消息
进真实队列；被引用消息一律用注入的 fetch_parent 替身提供。
"""
import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace

# --- 导入 gateway 之前先隔离环境 -------------------------------------------
_TMPDIR = tempfile.mkdtemp(prefix="gw-test-")
os.environ["QUEUE_DB"] = os.path.join(_TMPDIR, "test-messages.db")
# 心跳文件也要隔离：on_message 会写 WSS_STATUS，不隔离会覆盖线上真实文件、
# 把 connected 写成 false，误触发看门狗重启网关。
os.environ["WSS_STATUS_FILE"] = os.path.join(_TMPDIR, "wss_status.json")
os.environ["ALLOWED_OPEN_IDS"] = ""
os.environ["FEISHU_APP_ID"] = "test-app-id"
os.environ["FEISHU_APP_SECRET"] = "test-app-secret"
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import gateway  # noqa: E402


def fake_event(message_id, chat_id, text, parent_id=None, msg_type="text",
               create_time=None):
    msg = SimpleNamespace(
        message_id=message_id,
        chat_id=chat_id,
        message_type=msg_type,
        content=json.dumps({"text": text}, ensure_ascii=False),
        create_time=create_time if create_time is not None
        else int(time.time() * 1000),
        parent_id=parent_id,
    )
    sender = SimpleNamespace(
        sender_type="user",
        sender_id=SimpleNamespace(open_id="ou_test"),
    )
    return SimpleNamespace(event=SimpleNamespace(message=msg, sender=sender))


def db_rows():
    cur = gateway.DB.execute(
        "SELECT message_id, chat_id, content FROM messages ORDER BY id ASC")
    return cur.fetchall()


class TestAttachReplyContext(unittest.TestCase):
    def test_basic_prefix(self):
        out = gateway.attach_reply_context("同意", "先开会再决定")
        self.assertEqual(out, '[Replying to: "先开会再决定"]\n同意')

    def test_empty_quote_unchanged(self):
        self.assertEqual(gateway.attach_reply_context("你好", ""), "你好")
        self.assertEqual(gateway.attach_reply_context("你好", "   "), "你好")

    def test_already_contains_quote_not_duplicated(self):
        text = '[Replying to: "先开会"]\n同意，先开会'
        self.assertEqual(gateway.attach_reply_context(text, "先开会"), text)

    def test_long_quote_truncated(self):
        quoted = "x" * 500
        out = gateway.attach_reply_context("ok", quoted)
        self.assertTrue(out.startswith('[Replying to: "'))
        self.assertIn("…", out)
        inner = out.split('"')[1]
        self.assertLessEqual(len(inner), gateway.REPLY_QUOTE_MAX_LEN + 1)


class TestFetchParentText(unittest.TestCase):
    def test_text_parent(self):
        fake = lambda pid: ("text", json.dumps({"text": "  原消息\n第二行 "}))
        self.assertEqual(
            gateway.fetch_parent_text("om_parent", fake), "原消息 第二行")

    def test_post_and_image_parent(self):
        fake_post = lambda pid: ("post", json.dumps(
            {"title": "标题", "content": [[{"tag": "text", "text": "正文"}]]}))
        self.assertEqual(gateway.fetch_parent_text("om_p", fake_post), "标题 正文")
        fake_img = lambda pid: ("image", json.dumps({"image_key": "img_1"}))
        self.assertEqual(gateway.fetch_parent_text("om_p", fake_img), "[图片]")

    def test_fetch_failure_returns_empty_never_raises(self):
        def boom(pid):
            raise RuntimeError("404 not found")
        self.assertEqual(gateway.fetch_parent_text("om_missing", boom), "")

    def test_empty_parent_id(self):
        self.assertEqual(gateway.fetch_parent_text("", lambda pid: ("text", "{}")), "")


class TestSerialPerChat(unittest.TestCase):
    def test_same_chat_runs_in_order(self):
        order = []
        dones = []
        for i in range(3):
            def fn(i=i):
                time.sleep(0.01)
                order.append(i)
            dones.append(gateway.run_serial_per_chat("chat-order", fn))
        for d in dones:
            self.assertTrue(d.wait(5))
        self.assertEqual(order, [0, 1, 2])

    def test_failure_does_not_block_next(self):
        order = []

        def boom():
            order.append("bad")
            raise ValueError("boom")

        d1 = gateway.run_serial_per_chat("chat-fail", lambda: order.append("first"))
        d2 = gateway.run_serial_per_chat("chat-fail", boom)
        d3 = gateway.run_serial_per_chat("chat-fail", lambda: order.append("third"))
        for d in (d1, d2, d3):
            self.assertTrue(d.wait(5))
        self.assertEqual(order, ["first", "bad", "third"])

    def test_different_chats_run_concurrently(self):
        started_a = threading.Event()
        release_a = threading.Event()
        order = []

        def fa():
            started_a.set()
            release_a.wait(5)
            order.append("A")

        def fb():
            order.append("B")

        da = gateway.run_serial_per_chat("chat-A", fa)
        db = gateway.run_serial_per_chat("chat-B", fb)
        self.assertTrue(started_a.wait(5), "chat-A task should have started")
        self.assertTrue(db.wait(5), "chat-B task must finish while A is blocked")
        self.assertEqual(order, ["B"])
        release_a.set()
        self.assertTrue(da.wait(5))
        self.assertEqual(order, ["B", "A"])


class TestProcessMessage(unittest.TestCase):
    def setUp(self):
        gateway.DB.execute("DELETE FROM messages")
        gateway.DB.commit()

    def test_reply_context_prefixed_in_queue(self):
        fake = lambda pid: ("text", json.dumps({"text": "周五前交报告"}))
        ev = fake_event("om_new1", "oc_chat1", "好的，收到", parent_id="om_parent1")
        gateway._process_message(ev, fetch_parent=fake)
        rows = db_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][2], '[Replying to: "周五前交报告"]\n好的，收到')

    def test_parent_fetch_failure_still_enqueues_plain_text(self):
        def boom(pid):
            raise RuntimeError("no permission")
        ev = fake_event("om_new2", "oc_chat1", "明白", parent_id="om_gone")
        gateway._process_message(ev, fetch_parent=boom)
        rows = db_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][2], "明白")

    def test_no_parent_id_no_prefix(self):
        ev = fake_event("om_new3", "oc_chat1", "你好")
        gateway._process_message(ev, fetch_parent=lambda pid: ("text", "{}"))
        self.assertEqual(db_rows()[0][2], "你好")

    def test_duplicate_message_id_still_ignored(self):
        ev = fake_event("om_dup", "oc_chat1", "你好")
        gateway._process_message(ev)
        gateway._process_message(ev)
        self.assertEqual(len(db_rows()), 1)

    def test_stale_message_still_dropped(self):
        old = int(time.time() * 1000) - 10 * 60 * 1000
        ev = fake_event("om_old", "oc_chat1", "旧消息", create_time=old)
        gateway._process_message(ev)
        self.assertEqual(db_rows(), [])

    def test_on_message_same_chat_keeps_order(self):
        for i in range(3):
            gateway.on_message(fake_event(f"om_ord{i}", "oc_ord", f"第{i}条"))
        deadline = time.time() + 5
        while len(db_rows()) < 3 and time.time() < deadline:
            time.sleep(0.05)
        rows = db_rows()
        self.assertEqual([r[0] for r in rows], ["om_ord0", "om_ord1", "om_ord2"])
        self.assertEqual([r[2] for r in rows], ["第0条", "第1条", "第2条"])


class TestForwardedHelpers(unittest.TestCase):
    def test_is_forwarded_message_type(self):
        for t in ("forwarded", "merged_forwarded", "merge_forward"):
            self.assertTrue(gateway.is_forwarded_message_type(t))
        for t in ("text", "post", "image", "file", "", None):
            self.assertFalse(gateway.is_forwarded_message_type(t))

    def test_merge_forwarded_content_join(self):
        self.assertEqual(
            gateway.merge_forwarded_content("转发原文", "补充说明"),
            "转发原文\n\n---\n\n补充说明")

    def test_merge_forwarded_content_dedup(self):
        self.assertEqual(
            gateway.merge_forwarded_content("转发原文\n\n---\n\n补充说明", "补充说明"),
            "转发原文\n\n---\n\n补充说明")
        self.assertEqual(
            gateway.merge_forwarded_content("转发原文", "转发原文\n\n---\n\n补充说明"),
            "转发原文\n\n---\n\n补充说明")
        self.assertEqual(gateway.merge_forwarded_content("", "补充"), "补充")
        self.assertEqual(gateway.merge_forwarded_content("原文", ""), "原文")
        self.assertEqual(gateway.merge_forwarded_content("", ""), "")

    def test_parse_forwarded_fallback(self):
        text, fk, fn = gateway.parse_content(
            "merge_forward", json.dumps({"text": "占位文本"}))
        self.assertEqual((text, fk, fn), ("占位文本", "", ""))
        text, _, _ = gateway.parse_content("forwarded", json.dumps({}))
        self.assertEqual(text, "[转发消息]")

    def test_fetch_forwarded_text_failure_returns_empty(self):
        def boom(mid):
            raise RuntimeError("api down")
        self.assertEqual(gateway.fetch_forwarded_text("om_x", boom), ("", "", ""))
        self.assertEqual(gateway.fetch_forwarded_text("", boom), ("", "", ""))


class TestForwardedCoalescer(unittest.TestCase):
    def setUp(self):
        self.enqueued = []
        self.coal = gateway.ForwardedCoalescer(
            window_ms=50,
            enqueue_fn=lambda *a: self.enqueued.append(a) or True,
            submit_serial=lambda chat_id, fn: fn())

    def tearDown(self):
        self.coal.reset()

    def test_single_forwarded_flushes_after_window(self):
        self.coal.register("oc_c1", "om_fwd1", "ou_u", "转发全文")
        deadline = time.time() + 5
        while not self.enqueued and time.time() < deadline:
            time.sleep(0.02)
        self.assertEqual(len(self.enqueued), 1)
        mid, chat, oid, mtype, content, fk, fn = self.enqueued[0]
        self.assertTrue(mid.startswith("om_fwd1:forwarded-flush:"))
        self.assertEqual((chat, oid, mtype, content),
                         ("oc_c1", "ou_u", "text", "转发全文"))

    def test_companion_merges_and_cancels_flush(self):
        self.coal.register("oc_c1", "om_fwd2", "ou_u", "转发全文")
        merged = self.coal.try_merge_companion("oc_c1", "om_fwd2", "这是我的补充")
        self.assertEqual(merged, "转发全文\n\n---\n\n这是我的补充")
        time.sleep(0.3)
        self.assertEqual(self.enqueued, [])

    def test_companion_without_pending_returns_none(self):
        self.assertIsNone(self.coal.try_merge_companion("oc_c1", "om_none", "跟随"))
        self.coal.register("oc_c1", "om_fwd3", "ou_u", "全文")
        # 不同 chat 的挂起不参与合并
        self.assertIsNone(self.coal.try_merge_companion("oc_other", "om_fwd3", "跟随"))

    def test_companion_mark_consume_once_and_expiry(self):
        coal = gateway.ForwardedCoalescer(
            window_ms=50, companion_ttl_ms=100,
            enqueue_fn=lambda *a: True, submit_serial=lambda c, f: f())
        coal.mark_companion("oc_c1", "om_fwd4")
        self.assertTrue(coal.consume_companion("oc_c1", "om_fwd4"))
        self.assertFalse(coal.consume_companion("oc_c1", "om_fwd4"))
        coal.mark_companion("oc_c1", "om_fwd5")
        time.sleep(0.15)
        self.assertFalse(coal.consume_companion("oc_c1", "om_fwd5"))
        coal.reset()

    def test_window_expiry_then_no_merge(self):
        self.coal.register("oc_c1", "om_fwd6", "ou_u", "全文")
        deadline = time.time() + 5
        while not self.enqueued and time.time() < deadline:
            time.sleep(0.02)
        self.assertEqual(len(self.enqueued), 1)
        self.assertIsNone(
            self.coal.try_merge_companion("oc_c1", "om_fwd6", "迟到的跟随"))


class TestForwardedProcessMessage(unittest.TestCase):
    def setUp(self):
        gateway.DB.execute("DELETE FROM messages")
        gateway.DB.commit()
        gateway.FORWARD_COALESCE.reset()
        self._orig_window = gateway.FORWARD_COALESCE.window_s
        gateway.FORWARD_COALESCE.window_s = 0.05

    def tearDown(self):
        gateway.FORWARD_COALESCE.reset()
        gateway.FORWARD_COALESCE.window_s = self._orig_window
        gateway.DB.execute("DELETE FROM messages")
        gateway.DB.commit()

    def _wait_rows(self, n, timeout=5):
        deadline = time.time() + timeout
        while time.time() < deadline:
            rows = db_rows()
            if len(rows) >= n:
                return rows
            time.sleep(0.05)
        return db_rows()

    def _full_rows(self):
        cur = gateway.DB.execute(
            "SELECT message_id, chat_id, message_type, content "
            "FROM messages ORDER BY id ASC")
        return cur.fetchall()

    def test_forwarded_flushes_synthetic_text(self):
        fetch_fwd = lambda mid: ("子消息A\n\n---\n\n子消息B", "", "")
        ev = fake_event("om_fwd10", "oc_fw", "占位", msg_type="merge_forward")
        gateway._process_message(ev, fetch_forwarded=fetch_fwd)
        self.assertEqual(db_rows(), [])  # 转发消息不立即入队
        self._wait_rows(1)
        full = self._full_rows()
        self.assertEqual(len(full), 1)
        self.assertTrue(full[0][0].startswith("om_fwd10:forwarded-flush:"))
        self.assertEqual(full[0][2], "text")
        self.assertEqual(full[0][3], "子消息A\n\n---\n\n子消息B")

    def test_companion_merges_with_forwarded(self):
        gateway.FORWARD_COALESCE.window_s = 0.5
        fetch_fwd = lambda mid: ("转发原文", "", "")
        gateway._process_message(
            fake_event("om_fwd11", "oc_fw", "占位", msg_type="merge_forward"),
            fetch_forwarded=fetch_fwd)
        gateway._process_message(
            fake_event("om_cmp11", "oc_fw", "补充说明", parent_id="om_fwd11"),
            fetch_parent=lambda pid: ("text", json.dumps({"text": "不应出现"})))
        rows = self._full_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], "om_cmp11")
        self.assertEqual(rows[0][3], "转发原文\n\n---\n\n补充说明")
        time.sleep(0.7)
        self.assertEqual(len(self._full_rows()), 1)  # flush 已取消，不再多一条

    def test_quote_reply_to_normal_message_uses_prefix_not_window(self):
        fake = lambda pid: ("text", json.dumps({"text": "原消息"}))
        gateway._process_message(
            fake_event("om_q1", "oc_fw", "同意", parent_id="om_orig"),
            fetch_parent=fake)
        rows = self._full_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][3], '[Replying to: "原消息"]\n同意')
        time.sleep(0.3)
        self.assertEqual(len(self._full_rows()), 1)

    def test_companion_first_skips_later_forwarded(self):
        fake = lambda pid: ("text", json.dumps({"text": "被转发的原消息"}))
        gateway._process_message(
            fake_event("om_cmp12", "oc_fw", "看这个", parent_id="om_fwd12"),
            fetch_parent=fake)
        gateway._process_message(
            fake_event("om_fwd12", "oc_fw", "占位", msg_type="merge_forward"),
            fetch_forwarded=lambda mid: ("转发原文", "", ""))
        rows = self._full_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], "om_cmp12")
        self.assertEqual(rows[0][3], '[Replying to: "被转发的原消息"]\n看这个')
        time.sleep(0.3)
        self.assertEqual(len(self._full_rows()), 1)  # 转发被跳过，无 flush

    def test_forwarded_fetch_failure_falls_back_to_event_content(self):
        def boom(mid):
            raise RuntimeError("api down")
        ev = fake_event("om_fwd13", "oc_fw", "占位文本", msg_type="merge_forward")
        gateway._process_message(ev, fetch_forwarded=boom)
        self._wait_rows(1)
        full = self._full_rows()
        self.assertEqual(len(full), 1)
        self.assertEqual(full[0][3], "占位文本")


class TestWssStatus(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="wss-test-")
        self.path = os.path.join(self.tmp, "wss_status.json")
        self.st = gateway.WssStatus(self.path)

    def _read(self):
        with open(self.path, encoding="utf-8") as f:
            return json.load(f)

    def test_initial_file_not_connected(self):
        self.assertFalse(self.st.data["connected"])
        self.st.update(connected=False)
        self.assertFalse(self._read()["connected"])

    def test_mark_connected_sets_fields_and_writes(self):
        self.st.mark_connected("conn_123")
        d = self._read()
        self.assertTrue(d["connected"])
        self.assertEqual(d["conn_id"], "conn_123")
        self.assertGreater(d["connected_at"], 0)
        self.assertEqual(d["last_heartbeat_at"], d["connected_at"])

    def test_heartbeat_only_when_connected(self):
        self.st.heartbeat()  # 未连接：不写心跳
        self.assertFalse(os.path.exists(self.path))
        self.st.mark_connected("c1")
        before = self._read()["last_heartbeat_at"]
        time.sleep(0.01)
        self.st.heartbeat()
        self.assertGreaterEqual(self._read()["last_heartbeat_at"], before)

    def test_mark_disconnected_clears_connected(self):
        self.st.mark_connected("c1")
        self.st.mark_disconnected()
        self.assertFalse(self._read()["connected"])

    def test_is_wss_stale(self):
        now = int(time.time() * 1000)
        self.assertTrue(gateway.is_wss_stale(None, now))
        self.assertTrue(gateway.is_wss_stale({}, now))
        self.assertTrue(gateway.is_wss_stale({"connected": False}, now))
        self.assertTrue(gateway.is_wss_stale(
            {"connected": True, "last_heartbeat_at": now - 181_000}, now))
        self.assertFalse(gateway.is_wss_stale(
            {"connected": True, "last_heartbeat_at": now - 30_000}, now))
        self.assertTrue(gateway.is_wss_stale(
            {"connected": True, "last_heartbeat_at": "not-a-number"}, now))


def _backfill_item(message_id, text, create_ms, open_id="ou_owner",
                   sender_type="user", msg_type="text", id_as_dict=False):
    # 真实列表接口里 sender.id 是纯字符串 open_id（id_type=open_id）；
    # id_as_dict=True 覆盖旧的 {"open_id": ...} 形态，两种都要认。
    sid = {"open_id": open_id} if id_as_dict else open_id
    return {"message_id": message_id,
            "msg_type": msg_type,
            "create_time": create_ms,
            "body": {"content": json.dumps({"text": text}, ensure_ascii=False)},
            "sender": {"sender_type": sender_type, "id": sid},
            "parent_id": ""}


class TestBackfill(unittest.TestCase):
    def setUp(self):
        gateway.DB.execute("DELETE FROM messages")
        gateway.DB.commit()
        self.now = int(time.time() * 1000)

    def _run(self, items, allowed=None):
        def list_fn(page_token):
            return items, False, ""
        return gateway.run_backfill(
            gateway.DB, "oc_dm", list_fn, self.now,
            allowed_open_ids=allowed or {"ou_owner"},
            fetch_parent=lambda pid: ("text", json.dumps({"text": ""})))

    def test_window_and_max_create_time(self):
        # 库里已有一条 create_time_ms=now-10 分钟的消息
        gateway.enqueue("om_old", "oc_dm", "ou_owner", "text", "旧消息",
                        create_time_ms=self.now - 10 * 60 * 1000)
        items = [
            _backfill_item("om_a", "窗口内新消息", self.now - 5 * 60 * 1000),
            _backfill_item("om_b", "比库里旧", self.now - 20 * 60 * 1000),
            _backfill_item("om_c", "超出 60 分钟窗口", self.now - 61 * 60 * 1000),
            _backfill_item("om_d", "未来的消息", self.now + 60 * 1000),
        ]
        summary = self._run(items)
        self.assertEqual(summary["found"], 1)
        self.assertEqual(summary["enqueued"], 1)
        self.assertEqual([r[0] for r in db_rows()], ["om_old", "om_a"])

    def test_sender_and_allowlist_filter(self):
        items = [
            _backfill_item("om_bot", "机器人回显", self.now - 1000,
                           open_id="ou_bot", sender_type="app"),
            _backfill_item("om_other", "别人发的", self.now - 1000,
                           open_id="ou_other"),
            _backfill_item("om_mine", "我发的", self.now - 1000),
        ]
        summary = self._run(items)
        self.assertEqual(summary["enqueued"], 1)
        self.assertEqual(db_rows()[0][0], "om_mine")

    def test_message_id_dup_not_reenqueued(self):
        items = [_backfill_item("om_x", "同一条", self.now - 1000)]
        self.assertEqual(self._run(items)["enqueued"], 1)
        self.assertEqual(self._run(items)["enqueued"], 0)  # 第二次被去重

    def test_same_text_within_2h_skipped(self):
        gateway.enqueue("om_first", "oc_dm", "ou_owner", "text", "你好")
        items = [_backfill_item("om_second", "你好", self.now - 1000)]
        summary = self._run(items)
        self.assertEqual(summary["found"], 1)
        self.assertEqual(summary["enqueued"], 0)
        self.assertEqual(summary["skipped_dup_text"], 1)

    def test_same_text_older_than_2h_not_skipped(self):
        gateway.enqueue("om_first", "oc_dm", "ou_owner", "text", "你好")
        gateway.DB.execute(
            "UPDATE messages SET created_at = datetime('now', '-3 hours') "
            "WHERE message_id = 'om_first'")
        gateway.DB.commit()
        items = [_backfill_item("om_second", "你好", self.now - 1000)]
        summary = self._run(items)
        self.assertEqual(summary["enqueued"], 1)
        self.assertEqual(summary["skipped_dup_text"], 0)

    def test_no_chat_id_skips(self):
        def list_fn(page_token):
            self.fail("无 chat_id 时不应调列表接口")
        summary = gateway.run_backfill(gateway.DB, "", list_fn, self.now)
        self.assertEqual(summary["enqueued"], 0)

    def test_list_failure_never_raises(self):
        def boom(page_token):
            raise RuntimeError("api down")
        summary = gateway.run_backfill(gateway.DB, "oc_dm", boom, self.now)
        self.assertEqual(summary["found"], 0)
        self.assertEqual(summary["enqueued"], 0)

    def test_sender_id_string_and_dict_forms(self):
        # sender.id 是字符串 open_id 时不崩；dict 形态也认
        items = [
            _backfill_item("om_str", "字符串 id", self.now - 1000),
            _backfill_item("om_dict", "字典 id", self.now - 2000,
                           open_id="ou_owner", id_as_dict=True),
        ]
        summary = self._run(items)
        self.assertEqual(summary["enqueued"], 2)

    def test_enqueue_stores_create_time_ms(self):
        gateway.enqueue("om_ct", "oc_dm", "ou_owner", "text", "带时间",
                        create_time_ms=123456789)
        row = gateway.DB.execute(
            "SELECT create_time_ms FROM messages WHERE message_id='om_ct'"
        ).fetchone()
        self.assertEqual(row[0], 123456789)


if __name__ == "__main__":
    unittest.main()
