# -*- coding: utf-8 -*-
"""滚动保留（backend/retention.py）+ 补抓不越过保留期起点。"""
from __future__ import annotations

import os
import sqlite3
import time
import unittest
from pathlib import Path
from unittest import mock

from . import _env
from backend import retention, settings
from .test_catchup import GID, make_pipeline

DAY = 86400000
# 2026-12-03 10:00 北京时间
NOW = 1796263200000 + 2 * 3600000


class CutoffTest(unittest.TestCase):
    def test_disabled(self):
        self.assertEqual(retention.cutoff_ms({"retention_days": 0}, NOW), 0)
        self.assertEqual(retention.cutoff_ms({}, NOW), 0)

    def test_beijing_midnight(self):
        # 保留 5 天 = 12-03、12-02、12-01、11-30、11-29 → 起点 11-29 00:00 北京 = 11-28 16:00 UTC
        cut = retention.cutoff_ms({"retention_days": 5}, NOW)
        self.assertEqual(time.strftime("%Y-%m-%d %H:%M", time.gmtime(cut / 1000)),
                         "2026-11-28 16:00")
        self.assertEqual(retention.cutoff_ms({"retention_days": 1}, NOW), cut + 4 * DAY)

    def test_raw_time(self):
        self.assertEqual(retention.raw_time_ms({"time": 1700000000}), 1700000000000)
        self.assertEqual(retention.raw_time_ms({"info": {"time": 1700000000123}}), 1700000000123)
        self.assertEqual(retention.raw_time_ms({"time": "bad"}), 0)


class PruneTest(unittest.TestCase):
    def setUp(self):
        import weibo_im.db as wdb
        self.wdb = wdb
        self.db = _env.fresh_db()
        self.root = _env.TMP / f"r_{os.urandom(3).hex()}"
        self.media = self.root / "media"
        self.cache = self.root / "cache"
        (self.media / "images").mkdir(parents=True)
        (self.cache / "proxy" / "ab").mkdir(parents=True)
        self.cfg = {"db_path": self.db, "media_root": str(self.media),
                    "cache_root": str(self.cache), "retention_days": 2}
        self.cut = retention.cutoff_ms(self.cfg, NOW)

        def f(name, data=b"x" * 100):
            p = self.media / "images" / name
            p.write_bytes(data)
            return str(p)
        self.old_only = f("old.jpg")
        self.shared = f("shared.jpg")
        self.new_only = f("new.jpg")
        self.outside = self.root / "outside.jpg"      # 不在 media_root 下：绝不能删
        self.outside.write_bytes(b"o")

        def msg(mid, ts, lp="", fid="", sender=7):
            wdb.save_message({"mid": str(mid), "gid": GID, "created_at": ts, "text": f"m{mid}",
                              "sender_id": sender, "sender_name": "u",
                              "media_local_path": lp, "fid": fid})
            if fid:
                wdb.save_media_file(fid=fid, gid=GID, mid=str(mid), media_type=1, orig_url="u")
        msg(1, self.cut - DAY, self.old_only, "f1")
        msg(2, self.cut - 1, self.shared, "f2", sender=8)
        msg(3, self.cut - 5, str(self.outside), "f3")
        msg(4, self.cut, self.shared, "f2")
        msg(5, self.cut + DAY, self.new_only, "f5")

        old_c = self.cache / "proxy" / "ab" / "old.jpg"
        new_c = self.cache / "proxy" / "ab" / "new.jpg"
        old_c.write_bytes(b"c" * 10)
        new_c.write_bytes(b"c" * 10)
        os.utime(old_c, ((self.cut - DAY) / 1000,) * 2)
        os.utime(new_c, ((self.cut + DAY) / 1000,) * 2)
        self.old_c, self.new_c = old_c, new_c

    def _q(self, sql, *a):
        c = sqlite3.connect(self.db)
        try:
            return c.execute(sql, a).fetchall()
        finally:
            c.close()

    def test_dry_run_deletes_nothing(self):
        res = retention.run(self.cfg, dry_run=True, now_ms=NOW)
        self.assertEqual(res["messages"], 3)
        self.assertEqual(res["files"], 1)          # 只有 old.jpg；shared 仍被引用，outside 不在根下
        self.assertEqual(res["cache_files"], 1)
        self.assertEqual(self._q("SELECT COUNT(*) FROM messages")[0][0], 5)
        self.assertTrue(Path(self.old_only).exists())
        self.assertTrue(self.old_c.exists())

    def test_run(self):
        res = retention.run(self.cfg, now_ms=NOW)
        self.assertEqual(res["messages"], 3)
        self.assertEqual(sorted(r[0] for r in self._q("SELECT mid FROM messages")), ["4", "5"])
        self.assertFalse(Path(self.old_only).exists())
        self.assertTrue(Path(self.shared).exists(), "仍被保留期内消息引用的文件不能删")
        self.assertTrue(Path(self.new_only).exists())
        self.assertTrue(self.outside.exists(), "media_root 以外的文件绝不能删")
        self.assertEqual(sorted(r[0] for r in self._q("SELECT fid FROM media_files")),
                         ["f2", "f5"])
        self.assertFalse(self.old_c.exists())
        self.assertTrue(self.new_c.exists())
        # 成员汇总按剩余消息重算：sender 8 只发过一条被删的消息
        self.assertEqual(self._q("SELECT sender_id, cnt FROM group_senders WHERE gid=?", GID),
                         [(7, 2)])
        # 全文索引跟着删
        self.assertEqual(self._q("SELECT COUNT(*) FROM messages_fts WHERE messages_fts MATCH 'm1'")[0][0], 0)

    def test_demo_mode_noop(self):
        res = retention.run(dict(self.cfg, demo_mode=True), now_ms=NOW)
        self.assertEqual(res["error"], "demo")
        self.assertEqual(self._q("SELECT COUNT(*) FROM messages")[0][0], 5)


class CatchupCutoffTest(unittest.TestCase):
    """补抓翻到保留期起点就停：更早的消息不入库，也不再往回翻。"""

    def test_stops_at_cutoff(self):
        db = _env.fresh_db()
        p = make_pipeline(db, range(1, 301))     # 时间 = 1700000000 + mid 秒
        p.cfg["retention_days"] = 1
        cut = (1700000000 + 180) * 1000          # 保留 mid >= 180
        with mock.patch.object(retention, "cutoff_ms", return_value=cut):
            res = p.catch_up(GID, max_pages=30)
        mids = sorted(int(r[0]) for r in sqlite3.connect(db).execute("SELECT mid FROM messages"))
        self.assertEqual(res["status"], "ok")
        self.assertEqual(mids, list(range(180, 301)))
        self.assertEqual(len(p.crawler.calls), 3, "跨过起点的那一页之后不应再翻")
        self.assertFalse(p.pending(GID))

    def test_disabled_keeps_old_behavior(self):
        db = _env.fresh_db()
        p = make_pipeline(db, range(1, 121))
        res = p.catch_up(GID, max_pages=30)
        n = sqlite3.connect(db).execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        self.assertEqual((res["status"], n), ("ok", 120))


class ShrinkTest(unittest.TestCase):
    def setUp(self):
        from PIL import Image
        self.Image = Image
        self.d = _env.TMP / f"img_{os.urandom(3).hex()}"
        self.d.mkdir()

    def _img(self, name, size, fmt):
        import random
        im = self.Image.new("RGB", size)
        im.putdata([(random.randrange(256), random.randrange(256), random.randrange(256))
                    for _ in range(size[0] * size[1])])
        p = self.d / name
        im.save(p, fmt, quality=95)
        return str(p)

    def test_large_jpeg_shrunk(self):
        p = self._img("big.jpg", (1600, 1000), "JPEG")
        before = os.path.getsize(p)
        saved = retention.shrink_jpeg(p, 800, 85)
        self.assertGreater(saved, 0)
        self.assertEqual(os.path.getsize(p), before - saved)
        with self.Image.open(p) as im:
            self.assertEqual(max(im.size), 800)
            self.assertEqual(im.format, "JPEG")
        self.assertEqual(retention.shrink_jpeg(p, 800, 85), 0, "已达标的不重复处理")

    def test_no_repeated_recompression(self):
        # 尺寸已达标但文件仍大于 min_bytes：第一次压缩后，再跑也不能反复有损重编码
        p = self._img("mid.jpg", (700, 500), "JPEG")
        retention.shrink_jpeg(p, 800, 85, min_bytes=1)
        once = Path(p).read_bytes()
        self.assertEqual(retention.shrink_jpeg(p, 800, 85, min_bytes=1), 0)
        self.assertEqual(Path(p).read_bytes(), once, "节省不到 10% 时必须保留原文件")

    def test_png_and_small_untouched(self):
        png = self._img("a.png", (1600, 1000), "PNG")
        self.assertEqual(retention.shrink_jpeg(png, 800), 0)
        small = self._img("s.jpg", (300, 200), "JPEG")
        self.assertEqual(retention.shrink_jpeg(small, 800), 0)
        self.assertEqual(retention.shrink_jpeg(small, 0), 0)


if __name__ == "__main__":
    unittest.main()
