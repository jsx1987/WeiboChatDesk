# -*- coding: utf-8 -*-
"""引用反查回归：精确优先、截断、同秒、缓存标识与失效。

不启服务、不联网：临时库 + 直接调 store / api handler。
"""
from __future__ import annotations

import asyncio
import json
import time
import unittest
from unittest import mock

from . import _env
import weibo_im.db as wdb

GID = _env.DEFAULT_GID
NOW = 1795000000000          # 固定基准，避免测试用到"未来"
DAY = 86400000


class _Req:
    def __init__(self, params=None, body=None):
        self.query_params = params or {}
        self._body = body if body is not None else {}

    async def json(self):
        return self._body


def body_of(resp):
    return json.loads(bytes(resp.body).decode("utf-8"))


def insert(mid, text, ts, gid=GID, sender="u"):
    wdb.get_conn().execute(
        "INSERT OR IGNORE INTO messages(mid,gid,msg_type,sender_id,sender_name,text,created_at,saved_at)"
        " VALUES(?,?,321,?,?,?,?,?)", (str(mid), gid, sender, sender, text, ts, ts))


def commit():
    wdb.get_conn().commit()


class QuoteResolveTest(unittest.TestCase):
    def setUp(self):
        _env.fresh_db()
        from backend import store
        self.store = store
        store._QUOTE_VER.clear()

    # ── 精确优先（对方复现的"近处前缀抢原文"）──────────────
    def test_exact_older_beats_recent_prefix(self):
        exact = "今天这个问题已经确认，按方案B执行"
        near = exact + "，但还要再和法务确认一下"
        insert("exact", exact, NOW - 2 * DAY)
        insert("near", near, NOW - 3600000)
        insert("reply", "「%s」\n- - - - - - - - - - - - - - -\n同意了" % exact, NOW)
        commit()
        got = self.store.resolve_quote_origin(GID, exact, NOW, "reply", clipped=False)
        self.assertEqual("exact", got["mid"], "完整引用应先找更早的整文精确匹配")
        # 片段（被截断）时不可能有整文精确，允许取最近的前缀命中
        got2 = self.store.resolve_quote_origin(GID, exact, NOW, "reply", clipped=True)
        self.assertEqual("near", got2["mid"])

    # ── 同一秒：回复先入库、原消息后回补 ───────────────────
    def test_same_second_origin_backfilled_later(self):
        text = "同一秒到达的原消息内容"
        insert("reply", "「%s」\n- - - - - - - - - - - - - - -\n收到" % text, NOW)
        commit()
        # 原消息后回补 → 本地自增 id 比回复大
        insert("origin", text, NOW)
        commit()
        got = self.store.resolve_quote_origin(GID, text, NOW, "reply", clipped=False)
        self.assertIsNotNone(got)
        self.assertEqual("origin", got["mid"])
        self.assertTrue(got.get("same_second"), "同秒匹配应标记歧义")

    def test_same_second_only_exact(self):
        # 同秒的兄弟消息只是"同开头"，不应被当成原消息
        text = "同一秒前缀相同的原消息"
        insert("reply", "「%s」\n- - - - - - - - - - - - - - -\n收到" % text, NOW)
        insert("sib", text + "，结尾不同", NOW)
        commit()
        self.assertIsNone(self.store.resolve_quote_origin(GID, text, NOW, "reply", clipped=False))

    def test_ambiguous_same_second_not_returned_when_older_exact_exists(self):
        text = "先有旧的原消息同一秒又有一样的话"
        insert("old", text, NOW - 3 * DAY)
        insert("reply", "「%s」\n- - - - - - - - - - - - - - -\n收到" % text, NOW)
        insert("twin", text, NOW)          # 同一秒的"重复"
        commit()
        got = self.store.resolve_quote_origin(GID, text, NOW, "reply", clipped=False)
        # 同秒精确最强（它才是被引用的那条）；至少不能返回 None
        self.assertIn(got["mid"], ("twin", "old"))

    # ── 精确补查不能被"近期同前缀候选 40 条"挤掉 ─────────────
    def test_exact_not_crowded_out_by_recent_prefixes(self):
        frag = "四十一分之一前缀测试专用原文"
        insert("exact", frag, NOW - 2 * DAY)
        for i in range(45):
            insert("near%02d" % i, frag + "，追加内容%d" % i, NOW - (i + 1) * 60000)
        insert("reply", "「%s」\n- - - - - - - - - - - - - - -\n同意" % frag, NOW)
        commit()
        got = self.store.resolve_quote_origin(GID, frag, NOW, "reply", clipped=False)
        self.assertEqual("exact", got["mid"],
                         "近期 45 条同前缀消息不能把更早的整文精确挤出候选")

    # ── emoji：长度按码点算（前端 Array.from / 后端 len 同口径）──
    def test_emoji_quote_not_treated_as_clipped(self):
        frag = "这个问题😂已经确认按方案B执行"
        near = frag + "，但还要再和法务确认一下"
        insert("exact", frag, NOW - 2 * DAY)
        insert("near", near, NOW - 3600000)
        insert("reply", "「%s」\n- - - - - - - - - - - - - - -\n同意" % frag, NOW)
        commit()
        # 前端 qlen = Array.from(text).length = 码点数，和 Python len 一致
        got = self.store.resolve_quote_origin(GID, frag, NOW, "reply", clipped=False)
        self.assertEqual("exact", got["mid"])

    # ── 缓存键要覆盖完整正文（前 64 字相同、结尾不同）──────
    def test_cache_key_uses_full_text(self):
        from backend import main as m
        a = "「" + "同样的开头" * 20 + "结尾甲"
        b = "「" + "同样的开头" * 20 + "结尾乙"
        self.assertEqual(a[:64], b[:64])
        self.assertNotEqual(m.quote_cache_key(GID, a, NOW, "x", False),
                            m.quote_cache_key(GID, b, NOW, "x", False))
        self.assertNotEqual(m.quote_cache_key(GID, a, NOW, "x", False),
                            m.quote_cache_key(GID, a, NOW, "x", True))


class QuoteApiCacheFullTextTest(unittest.TestCase):
    def setUp(self):
        _env.fresh_db()
        from backend import main as m, store
        self.m, self.store = m, store
        store._QUOTE_VER.clear()
        m.QUOTE_CACHE.clear()

    def test_key_uses_full_text_beyond_300(self):
        # 两段引用前 320 字完全相同、总长度相同、只有结尾不同
        head = "同" * 320
        a, b = head + "甲", head + "乙"
        ka = self.m.quote_cache_key(GID, a, NOW, "x", False, len(a))
        kb = self.m.quote_cache_key(GID, b, NOW, "x", False, len(b))
        self.assertNotEqual(ka, kb, "完整正文 hash 不能被 300 字截取挡掉")

    def test_api_caches_two_items_by_full_text(self):
        head = "同" * 320
        a, b = head + "甲", head + "乙"
        insert("reply", "「%s」\n- - - - - - - - - - - - - - -\n同意" % head, NOW)
        commit()
        req = _Req(body={"gid": GID, "items": [
            {"qid": "q1", "text": a[:300], "full": a, "qlen": len(a), "ts": NOW,
             "gid": GID, "exclude_mid": "reply", "ell": 0},
            {"qid": "q2", "text": b[:300], "full": b, "qlen": len(b), "ts": NOW,
             "gid": GID, "exclude_mid": "reply", "ell": 0},
        ]})
        body_of(asyncio.run(self.m.api_quote_resolve(req)))
        self.assertEqual(2, len(self.m.QUOTE_CACHE), "前 300 字相同的两条引用必须是两个缓存项")


class QuoteApiCacheTest(unittest.TestCase):
    def setUp(self):
        _env.fresh_db()
        from backend import main as m, store
        self.m, self.store = m, store
        store._QUOTE_VER.clear()
        m.QUOTE_CACHE.clear()

    def resolve(self, items):
        req = _Req(body={"gid": GID, "items": items})
        return body_of(asyncio.run(self.m.api_quote_resolve(req)))["results"]

    def item(self, text, qid="q1", qlen=None, ell=0):
        return {"qid": qid, "text": text, "ts": NOW, "gid": GID,
                "exclude_mid": "reply", "qlen": len(text) if qlen is None else qlen, "ell": ell}

    def test_negative_cache_invalidated_by_version(self):
        text = "回补之后才存在的原消息"
        insert("reply", "「%s」\n- - - - - - - - - - - - - - -\n收到" % text, NOW)
        commit()
        first = self.resolve([self.item(text)])["q1"]
        self.assertIsNone(first)
        self.assertEqual(1, len(self.m.QUOTE_CACHE))
        # 回补原消息 + 管道 bump 版本 → 负结果必须失效
        insert("origin", text, NOW - 3600000)
        commit()
        self.store.bump_quote_version(GID)
        second = self.resolve([self.item(text)])["q1"]
        self.assertEqual("origin", second["mid"])

    def test_negative_cache_expires(self):
        text = "永远不会存在的原消息内容"
        insert("reply", "「%s」\n- - - - - - - - - - - - - - -\n收到" % text, NOW)
        commit()
        self.resolve([self.item(text)])
        key = next(iter(self.m.QUOTE_CACHE))
        ent = self.m.QUOTE_CACHE[key]
        self.assertTrue(ent["neg"])
        ent["at"] = time.time() - self.m.QUOTE_NEG_TTL - 1     # 模拟外部回补后的过期
        insert("origin", text, NOW - 3600000)
        commit()
        got = self.resolve([self.item(text)])["q1"]
        self.assertEqual("origin", got["mid"])

    def test_db_error_is_not_cached(self):
        text = "数据库异常不能当成未找到"
        insert("reply", "「%s」\n- - - - - - - - - - - - - - -\n收到" % text, NOW)
        commit()
        with mock.patch.object(self.store, "resolve_quote_origin",
                                        side_effect=RuntimeError("disk I/O error")):
            got = self.resolve([self.item(text)])["q1"]
        self.assertEqual({"error": "db"}, got)
        self.assertFalse(self.m.QUOTE_CACHE, "数据库异常不应写缓存")
        # 恢复后重试能正常出结果
        insert("origin", text, NOW - 1000)
        commit()
        got2 = self.resolve([self.item(text)])["q1"]
        self.assertEqual("origin", got2["mid"])

    def test_inflight_result_dropped_when_version_changes(self):
        text = "计算期间进了新消息的场景"
        insert("reply", "「%s」\n- - - - - - - - - - - - - - -\n收到" % text, NOW)
        insert("origin", text, NOW - 5000)
        commit()
        real = self.store.resolve_quote_origin

        def slow(*a, **kw):
            self.store.bump_quote_version(GID)     # 计算期间补抓写入了新消息
            return real(*a, **kw)

        with mock.patch.object(self.store, "resolve_quote_origin", side_effect=slow):
            got = self.resolve([self.item(text)])["q1"]
        self.assertEqual("origin", got["mid"])            # 本次结果照常返回
        self.assertFalse(self.m.QUOTE_CACHE, "版本已变 → 迟到的结果不得写回缓存")


def insert_image(mid, ts, sender):
    wdb.get_conn().execute(
        "INSERT OR IGNORE INTO messages(mid,gid,msg_type,media_type,sender_id,sender_name,text,"
        "media_orig_url,created_at,saved_at) VALUES(?,?,321,1,?,?,?,?,?,?)",
        (str(mid), GID, abs(hash(sender)) % 10**9, sender, "分享图片",
         "https://wx1.sinaimg.cn/large/%s.jpg" % mid, ts, ts))


class ImageQuoteTest(unittest.TestCase):
    """「图片」引用：微博只复制类型名，按回复正文开头的 @被回复人 找他最近的一张图。"""

    def setUp(self):
        _env.fresh_db()
        from backend import main as m, store
        self.m, self.store = m, store
        store._QUOTE_VER.clear()
        m.QUOTE_CACHE.clear()
        insert_image("img_old", NOW - 2 * DAY, "梦醒")          # 超过 1 天，不算
        insert_image("img_mine", NOW - 26 * 60000, "梦醒")      # 应命中
        insert_image("img_other", NOW - 5 * 60000, "路人")      # 别人更近的图，不能抢
        insert("reply", "「图片」\n- - - - - - - - - - - - - - -\n@梦醒 我刚才去看了", NOW)
        commit()

    def test_picks_latest_image_of_reply_target(self):
        got = self.store.resolve_quote_origin(GID, "图片", NOW, "reply", reply_to="梦醒")
        self.assertEqual("img_mine", got["mid"])
        self.assertTrue(got["media"])
        self.assertEqual(1, len(got["images"]))

    def test_no_reply_target_no_guess(self):
        self.assertIsNone(self.store.resolve_quote_origin(GID, "图片", NOW, "reply"))

    def test_target_without_recent_image(self):
        self.assertIsNone(self.store.resolve_quote_origin(GID, "[图片]", NOW, "reply", reply_to="路人甲"))

    def test_api_passes_reply_target_and_keys_cache_by_it(self):
        def call(to):
            item = {"qid": "q1", "text": "图片", "ts": NOW, "exclude_mid": "reply", "gid": GID, "to": to}
            resp = asyncio.run(self.m.api_quote_resolve(_Req(body={"gid": GID, "items": [item]})))
            return body_of(resp)["results"]["q1"]
        self.assertEqual("img_mine", call("梦醒")["mid"])
        self.assertEqual("img_other", call("路人")["mid"], "被回复人不同 → 不能复用缓存结果")


WEIBO_URL = "http://weibo.com/1000000001/AbCdEf"
WEIBO_OBJ = json.dumps([{"url_ori": WEIBO_URL, "status": {
    "text": "一篇讲技术问题的长微博", "user": {"screen_name": "示例作者"}}}], ensure_ascii=False)


def insert_weibo_share(mid, ts, sender, gid=GID):
    wdb.get_conn().execute(
        "INSERT OR IGNORE INTO messages(mid,gid,msg_type,media_type,sender_id,sender_name,text,"
        "url_objects,created_at,saved_at) VALUES(?,?,321,14,?,?,?,?,?,?)",
        (str(mid), gid, abs(hash(sender)) % 10**9, sender, WEIBO_URL, WEIBO_OBJ, ts, ts))


class WeiboQuoteTest(unittest.TestCase):
    """「微博」引用：网页版带 source_msg_id 时精确定位；否则按 @被回复人 找他最近的微博分享。"""

    def setUp(self):
        _env.fresh_db()
        from backend import main as m, store
        self.m, self.store = m, store
        store._QUOTE_VER.clear()
        m.QUOTE_CACHE.clear()
        insert_weibo_share("share_a", NOW - 30 * 60000, "茴字")       # 被引用的那条
        insert_weibo_share("share_b", NOW - 15 * 60000, "西瓜")       # 更近的另一条分享
        insert_weibo_share("share_other_gid", NOW - 60000, "茴字", gid=GID + 1)
        commit()

    def test_source_mid_lookup(self):
        wdb.get_conn().execute("UPDATE messages SET mid='5376391370508210' WHERE mid='share_a'")
        commit()
        got = self.store.resolve_quote_origin(GID, "微博", NOW, "reply", source_mid="5376391370508210")
        self.assertEqual("5376391370508210", got["mid"])
        self.assertTrue(got["exact"] and got["by_ref"])
        self.assertEqual(WEIBO_URL, got["link"])
        self.assertIn("一篇讲技术问题", got["link_title"])

    def test_source_mid_in_other_group_falls_back(self):
        got = self.store.resolve_quote_origin(GID, "微博", NOW, "reply",
                                              source_mid="share_other_gid")
        self.assertIsNone(got, "别的群的 mid 不能用；没有被回复人时也不猜")

    def test_reply_target_picks_their_share(self):
        got = self.store.resolve_quote_origin(GID, "微博", NOW, "reply", reply_to="茴字")
        self.assertEqual("share_a", got["mid"])
        self.assertEqual(WEIBO_URL, got["link"])

    def test_no_hint_no_guess(self):
        self.assertIsNone(self.store.resolve_quote_origin(GID, "微博", NOW, "reply"))

    def test_source_mid_also_fixes_text_quotes(self):
        insert("orig_txt", "同一句话", NOW - 2 * DAY)
        insert("5376391370500001", "同一句话", NOW - 3600000)       # 更近的同文消息
        commit()
        got = self.store.resolve_quote_origin(GID, "同一句话", NOW, "reply",
                                              source_mid="5376391370500001")
        self.assertEqual("5376391370500001", got["mid"])

    def test_api_ignores_non_numeric_src(self):
        item = {"qid": "q1", "text": "微博", "ts": NOW, "exclude_mid": "reply", "gid": GID,
                "src": "1 OR 1=1", "to": "西瓜"}
        resp = asyncio.run(self.m.api_quote_resolve(_Req(body={"gid": GID, "items": [item]})))
        self.assertEqual("share_b", body_of(resp)["results"]["q1"]["mid"])

    def test_enrich_row_exposes_quote_src(self):
        raw = {"info": {"annotations": {"send_from": "webchat", "source_msg_id": "5376391370508210"}}}
        conn = wdb.get_conn()
        conn.execute(
            "INSERT INTO messages(mid,gid,msg_type,sender_id,sender_name,text,raw_json,created_at,saved_at)"
            " VALUES('q_reply',?,321,1,'西瓜',?,?,?,?)",
            (GID, "「微博」\n- - - - - - - - - - - - - - -\ntk老师写得好", json.dumps(raw), NOW, NOW))
        commit()
        row = conn.execute(f"SELECT {self.store._COLS} FROM messages WHERE mid='q_reply'").fetchone()
        self.assertEqual("5376391370508210", self.store.enrich_row(row)["quote_src"])


if __name__ == "__main__":
    unittest.main()
