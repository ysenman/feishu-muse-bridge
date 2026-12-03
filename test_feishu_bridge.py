"""桥共用模块与改造脚本的单元测试（不发真实消息、不传真实大文件）。

跑法（在桥目录下）：
    .venv/bin/python -m unittest test_feishu_bridge -v

覆盖：mention 格式 / 分块 / 链接规范化 / 目标解析 / 30MB 上限校验 /
错误格式与白名单重试 / duration 读取 / send_file 分类与降级文本 /
send_card 与 queue_api 回复路径的 @ 只挂首块。
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# 测试用机器人 open_id：mention.py 在 import 时从环境变量读默认值，
# 先在这里定死（与下面的 BOT 常量一致），覆盖“默认取值”与“过滤机器人自身”的用例。
os.environ["FEISHU_BOT_OPEN_ID"] = "ou_test_bot_001"

import feishu_api
import feishu_util
import mention
from feishu_api import (FeishuError, MediaTooLargeError, check_media_bytes,
                        check_media_size, format_error, get_media_duration_ms,
                        permission_scopes)
from feishu_util import (chunk_text, convert_markdown_tables,
                         normalize_markdown_links, parse_target)
from mention import (BOT_OPEN_ID, MentionTarget,
                     attach_mentions_first_chunk_only,
                     build_mentioned_card_content, build_mentioned_message,
                     extract_mention_targets, extract_message_body,
                     format_mention_all_for_card,
                     format_mention_all_for_text, format_mention_for_card,
                     format_mention_for_text, is_mention_forward_request,
                     parse_at_tags_from_text)

USER = "ou_test_user_001"
BOT = "ou_test_bot_001"
CHAT = "oc_test_chat_001"


class MentionTests(unittest.TestCase):
    def test_text_format(self):
        t = MentionTarget(open_id=USER, name="ysenman")
        self.assertEqual(format_mention_for_text(t),
                         '<at user_id="ou_test_user_001">ysenman</at>')

    def test_text_format_all(self):
        self.assertEqual(format_mention_all_for_text(),
                         '<at user_id="all">Everyone</at>')

    def test_card_format(self):
        t = MentionTarget(open_id=USER, name="ysenman")
        self.assertEqual(format_mention_for_card(t),
                         f"<at id={USER}></at>")
        self.assertEqual(format_mention_all_for_card(), "<at id=all></at>")

    def test_text_and_card_formats_differ(self):
        t = MentionTarget(open_id=USER, name="ysenman")
        self.assertNotEqual(format_mention_for_text(t),
                            format_mention_for_card(t))

    def test_extract_filters_bot_self(self):
        raw = [
            {"key": "@_user_1", "id": {"open_id": BOT}, "name": "机器人"},
            {"key": "@_user_2", "id": {"open_id": USER}, "name": "ysenman"},
            {"key": "@_user_3", "id": {}, "name": "无id"},
        ]
        targets = extract_mention_targets(raw, bot_open_id=BOT)
        self.assertEqual([(t.open_id, t.name, t.key) for t in targets],
                         [(USER, "ysenman", "@_user_2")])

    def test_forward_request_dm(self):
        m = [{"id": {"open_id": USER}, "name": "ysenman"}]
        self.assertTrue(is_mention_forward_request(m, "p2p", BOT))
        self.assertFalse(is_mention_forward_request(
            [{"id": {"open_id": BOT}}], "p2p", BOT))
        self.assertFalse(is_mention_forward_request([], "p2p", BOT))

    def test_forward_request_group_needs_bot_and_other(self):
        other = {"id": {"open_id": USER}}
        bot = {"id": {"open_id": BOT}}
        self.assertTrue(is_mention_forward_request([bot, other], "group", BOT))
        self.assertFalse(is_mention_forward_request([other], "group", BOT))
        self.assertFalse(is_mention_forward_request([bot], "group", BOT))

    def test_extract_message_body(self):
        self.assertEqual(
            extract_message_body("帮我 @_user_1 查 @_user_2 一下",
                                 ["@_user_1", "@_user_2"]),
            "帮我 查 一下")

    def test_build_mentioned_message(self):
        t = MentionTarget(open_id=USER, name="ysenman")
        self.assertEqual(build_mentioned_message([t], "你好"),
                         f'<at user_id="{USER}">ysenman</at> 你好')
        self.assertEqual(build_mentioned_message([], "你好"), "你好")
        self.assertEqual(build_mentioned_card_content([t], "你好"),
                         f"<at id={USER}></at> 你好")

    def test_parse_at_tags_from_text(self):
        text = f'hi <at user_id="{USER}">ysenman</at> ok'
        self.assertEqual([(t.open_id, t.name)
                          for t in parse_at_tags_from_text(text)],
                         [(USER, "ysenman")])

    def test_attach_only_first_chunk(self):
        t = MentionTarget(open_id=USER, name="ysenman")
        out = attach_mentions_first_chunk_only(["a", "b", "c"], [t])
        self.assertTrue(out[0].startswith("<at "))
        self.assertEqual(out[1:], ["b", "c"])
        self.assertEqual(attach_mentions_first_chunk_only(["a"], []), ["a"])
        self.assertEqual(attach_mentions_first_chunk_only([], [t]), [])

    def test_bot_open_id_default(self):
        self.assertEqual(BOT_OPEN_ID, BOT)
        self.assertEqual(mention.BOT_OPEN_ID, BOT)


class ChunkTests(unittest.TestCase):
    def test_length_mode_caps_and_roundtrip(self):
        text = "a" * 100 + "\n" + "b" * 100 + "\n" + "c" * 50
        chunks = chunk_text(text, limit=100, mode="length")
        self.assertTrue(all(len(c) <= 100 for c in chunks))
        self.assertEqual("".join(chunks), text)

    def test_newline_mode_caps_and_roundtrip(self):
        text = ("第一段\n第二行\n\n第二段很长" + "x" * 5000 +
                "\n\n第三段\n")
        chunks = chunk_text(text, limit=1000, mode="newline")
        self.assertTrue(all(len(c) <= 1000 for c in chunks))
        self.assertEqual("".join(chunks), text)

    def test_default_limit_is_4000(self):
        text = "字" * 9000
        chunks = chunk_text(text)
        self.assertEqual(len(chunks), 3)
        self.assertTrue(all(len(c) <= 4000 for c in chunks))

    def test_empty_and_bad_limit(self):
        self.assertEqual(chunk_text(""), [])
        self.assertEqual(chunk_text("abc", limit=0), ["abc"])
        with self.assertRaises(ValueError):
            chunk_text("abc", mode="weird")


class LinkTests(unittest.TestCase):
    def test_bare_url_becomes_markdown_link(self):
        out = normalize_markdown_links("看 https://example.com/a_b 吧")
        self.assertEqual(
            out,
            "看 [https://example.com/a%5Fb](https://example.com/a%5Fb) 吧")

    def test_autolink_and_trailing_punctuation(self):
        out = normalize_markdown_links("见 <https://example.com/x>，还有 https://example.com/y。")
        self.assertIn("[https://example.com/x](https://example.com/x)", out)
        self.assertIn("[https://example.com/y](https://example.com/y)。", out)
        self.assertNotIn("<https://", out)

    def test_fenced_code_untouched(self):
        text = "```\nhttps://example.com/secret_a\n```\n正文 https://example.com/b_c"
        out = normalize_markdown_links(text)
        self.assertIn("https://example.com/secret_a", out)
        self.assertNotIn("[https://example.com/secret_a]", out)
        self.assertIn("[https://example.com/b%5Fc](https://example.com/b%5Fc)", out)

    def test_inline_code_untouched(self):
        out = normalize_markdown_links("运行 `curl https://example.com/a_b` 即可")
        self.assertIn("`curl https://example.com/a_b`", out)
        self.assertNotIn("[https://example.com/a_b]", out)

    def test_existing_markdown_link_not_rewrapped(self):
        out = normalize_markdown_links("点[这里](https://example.com/a_b)看")
        self.assertEqual(out.count("]("), 1)
        self.assertIn("[这里](https://example.com/a%5Fb)", out)

    def test_bare_url_with_parens_ts_parity(self):
        # 与 clawdbot markdown-links.test.ts 首个用例一致
        out = normalize_markdown_links("Visit https://example.com/a_b(c).")
        self.assertEqual(
            out,
            "Visit [https://example.com/a%5Fb%28c%29](https://example.com/a%5Fb%28c%29).")

    def test_trailing_paren_and_period_outside_link(self):
        # 与原文 "See https://example.com/path)." 用例一致
        out = normalize_markdown_links("See https://example.com/path).")
        self.assertEqual(
            out, "See [https://example.com/path](https://example.com/path)).")

    def test_no_http_unchanged(self):
        self.assertEqual(normalize_markdown_links("纯文本，无链接"), "纯文本，无链接")
        self.assertEqual(normalize_markdown_links(""), "")

    def test_table_simple_mode_drops_separator(self):
        text = "| a | b |\n|---|---|\n| 1 | 2 |"
        self.assertEqual(convert_markdown_tables(text, "native"), text)
        self.assertEqual(convert_markdown_tables(text, "simple"),
                         "| a | b |\n| 1 | 2 |")


class TargetTests(unittest.TestCase):
    def test_parse_target(self):
        self.assertEqual(parse_target(CHAT), ("chat_id", CHAT))
        self.assertEqual(parse_target(USER), ("open_id", USER))
        self.assertEqual(parse_target("123456"), ("user_id", "123456"))
        self.assertEqual(parse_target("chat:oc_abc"), ("chat_id", "oc_abc"))
        self.assertEqual(parse_target("user:ou_xyz"), ("open_id", "ou_xyz"))
        self.assertEqual(parse_target("open_id:ou_xyz"), ("open_id", "ou_xyz"))
        self.assertEqual(parse_target("  oc_abc  "), ("chat_id", "oc_abc"))
        self.assertEqual(parse_target(""), (None, None))
        self.assertEqual(parse_target("chat:"), (None, None))

    def test_detect_and_format(self):
        self.assertEqual(feishu_util.detect_id_type(CHAT), "chat_id")
        self.assertEqual(feishu_util.detect_id_type(USER), "open_id")
        self.assertEqual(feishu_util.detect_id_type("abc-1"), "user_id")
        self.assertIsNone(feishu_util.detect_id_type("a b"))
        self.assertEqual(feishu_util.format_feishu_target(CHAT), f"chat:{CHAT}")
        self.assertEqual(feishu_util.format_feishu_target(USER), f"user:{USER}")
        self.assertTrue(feishu_util.looks_like_feishu_id("chat:oc_abc"))
        self.assertFalse(feishu_util.looks_like_feishu_id("hello world"))


class ErrorFormatTests(unittest.TestCase):
    def test_format_error(self):
        err = FeishuError(msg="权限不足", code=99991672, log_id="abc123")
        self.assertEqual(
            format_error("list spaces", err),
            "list spaces failed: 权限不足 code=99991672 log_id=abc123")

    def test_permission_scopes_both_shapes(self):
        data = {"code": 99991672, "msg": "x",
                "permission_violations": [{"scope": "wiki:wiki"}]}
        self.assertEqual(permission_scopes(data), ["wiki:wiki"])
        data2 = {"code": 99991672, "msg": "x",
                 "error": {"permission_violations": [{"permission": "bitable:app"}]}}
        self.assertEqual(permission_scopes(data2), ["bitable:app"])
        self.assertEqual(permission_scopes({"code": 0}), [])

    def test_api_request_retries_only_whitelist(self):
        calls = {"n": 0}

        def fake_request(method, url, **kwargs):
            calls["n"] += 1
            resp = mock.Mock()
            if calls["n"] < 3:
                resp.json.return_value = {"code": 1254290, "msg": "限流",
                                          "log_id": "L1"}
            else:
                resp.json.return_value = {"code": 0, "data": {"ok": 1}}
            return resp

        with mock.patch("feishu_api.requests.request", fake_request):
            data = feishu_api.api_request(
                "GET", "/wiki/v2/spaces", "tok", "list spaces",
                sleep=lambda _: None)
        self.assertEqual(data, {"ok": 1})
        self.assertEqual(calls["n"], 3)

    def test_api_request_no_retry_on_permission_error(self):
        calls = {"n": 0}

        def fake_request(method, url, **kwargs):
            calls["n"] += 1
            resp = mock.Mock()
            resp.json.return_value = {"code": 99991672, "msg": "无权限",
                                      "log_id": "L2"}
            return resp

        with mock.patch("feishu_api.requests.request", fake_request):
            with self.assertRaises(FeishuError) as ctx:
                feishu_api.api_request("GET", "/wiki/v2/spaces", "tok",
                                       "list spaces", sleep=lambda _: None)
        self.assertEqual(ctx.exception.code, 99991672)
        self.assertEqual(calls["n"], 1)

    def test_get_token_success(self):
        def fake_post(url, **kwargs):
            resp = mock.Mock()
            resp.json.return_value = {"code": 0, "tenant_access_token": "t123"}
            return resp

        with mock.patch("feishu_api.requests.post", fake_post):
            self.assertEqual(feishu_api.get_tenant_access_token(), "t123")


class SizeTests(unittest.TestCase):
    def test_check_media_bytes(self):
        self.assertEqual(check_media_bytes(30 * 1024 * 1024), 30 * 1024 * 1024)
        with self.assertRaises(MediaTooLargeError):
            check_media_bytes(30 * 1024 * 1024 + 1)

    def test_check_media_size_sparse_file(self):
        # 稀疏文件：占 31MB 逻辑大小但几乎不占磁盘，不真传 30MB 文件。
        with tempfile.NamedTemporaryFile(delete=False) as f:
            path = f.name
        try:
            with open(path, "wb") as f:
                f.truncate(31 * 1024 * 1024)
            with self.assertRaises(MediaTooLargeError):
                check_media_size(path)
            with open(path, "wb") as f:
                f.truncate(1024)
            self.assertEqual(check_media_size(path), 1024)
        finally:
            os.unlink(path)


class DurationTests(unittest.TestCase):
    def test_ffprobe_duration_small_video(self):
        import shutil
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            self.skipTest("ffmpeg/ffprobe 不可用")
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "t.mp4")
            proc = subprocess.run(
                ["ffmpeg", "-y", "-v", "error", "-f", "lavfi",
                 "-i", "testsrc=duration=2:size=64x64:rate=10",
                 "-c:v", "libx264", "-pix_fmt", "yuv420p", path],
                capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            ms = get_media_duration_ms(path)
            self.assertIsNotNone(ms)
            self.assertTrue(1500 <= ms <= 2500, ms)

    def test_duration_missing_or_non_media(self):
        self.assertIsNone(get_media_duration_ms("/tmp/不存在的文件.mp4"))
        with tempfile.NamedTemporaryFile(suffix=".txt", mode="w",
                                         delete=False) as f:
            f.write("hello")
            path = f.name
        try:
            self.assertIsNone(get_media_duration_ms(path))
        finally:
            os.unlink(path)


class SendFileTests(unittest.TestCase):
    def test_classify_media(self):
        import send_file
        self.assertEqual(send_file.classify_media("a.mp4"),
                         ("mp4", "media", True))
        self.assertEqual(send_file.classify_media("a.MOV"),
                         ("mp4", "media", True))
        self.assertEqual(send_file.classify_media("a.opus"),
                         ("opus", "audio", True))
        self.assertEqual(send_file.classify_media("a.pdf"),
                         ("pdf", "file", False))
        self.assertEqual(send_file.classify_media("a.docx"),
                         ("docx", "file", False))

    def test_fallback_text(self):
        import send_file
        text = send_file.build_fallback_text("a.mp4", 12345,
                                             "code=1 msg=失败")
        self.assertIn("📎 a.mp4", text)
        self.assertIn("code=1 msg=失败", text)
        self.assertIn("未发出", text)


class SendCardTests(unittest.TestCase):
    def test_build_card_mentions_first_element_only(self):
        import send_card
        t = MentionTarget(open_id=USER, name="ysenman")
        card = send_card.build_card(
            "标题", "a" * 3000 + "\n\n" + "b" * 100, targets=[t])
        elements = card["body"]["elements"]
        self.assertEqual(len(elements), 2)
        self.assertTrue(elements[0]["content"].startswith("<at id="))
        self.assertNotIn("<at id=", elements[1]["content"])

    def test_parse_mention_args(self):
        import send_card
        targets = send_card.parse_mention_args([USER, "ou_x:小明"])
        self.assertEqual(targets[0].open_id, USER)
        self.assertEqual(targets[0].name, "")
        self.assertEqual((targets[1].open_id, targets[1].name),
                         ("ou_x", "小明"))


class QueueApiTests(unittest.TestCase):
    def test_build_reply_chunks_mentions_first_only(self):
        import queue_api
        long_text = "见 https://example.com/a_b\n\n" + "正文\n" * 3000
        chunks = queue_api.build_reply_chunks(
            long_text, [MentionTarget(open_id=USER, name="ysenman")])
        self.assertTrue(len(chunks) >= 2)
        self.assertIn(f'<at user_id="{USER}">ysenman</at>', chunks[0])
        self.assertTrue(all(f'<at user_id="{USER}">' not in c
                            for c in chunks[1:]))
        self.assertIn("[https://example.com/a%5Fb](https://example.com/a%5Fb)",
                      chunks[0])
        self.assertTrue(all(len(c) <= 4000 for c in chunks))

    def test_parse_reply_mentions_filters_bot(self):
        import queue_api
        targets = queue_api.parse_reply_mentions(
            {"mentions": [{"open_id": BOT, "name": "机器人"},
                          {"open_id": USER, "name": "ysenman"}]})
        self.assertEqual([t.open_id for t in targets], [USER])
        self.assertEqual(queue_api.parse_reply_mentions({}), [])


if __name__ == "__main__":
    unittest.main()
