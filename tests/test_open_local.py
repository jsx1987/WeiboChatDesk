# -*- coding: utf-8 -*-
"""「用系统浏览器打开原文件」接口：只允许媒体目录内的 .html/.htm，拒绝越界和跨站。"""
from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import quote

from . import _env
from backend import main as m


class _Req:
    def __init__(self, body=None, origin=""):
        self._body = body if body is not None else {}
        self.headers = {"origin": origin} if origin else {}

    async def json(self):
        return self._body


class OpenLocalTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(dir=_env.TMP)) / "media"
        (self.root / "files").mkdir(parents=True)
        self._old = m.CFG["media_root"]
        m.CFG["media_root"] = str(self.root)
        self.html = self.root / "files" / "十万个为什么·动物1.html"
        self.html.write_text("<script>1</script>", encoding="utf-8")
        (self.root / "files" / "evil.command").write_text("echo hi")
        (self.root.parent / "outside.html").write_text("x")

    def tearDown(self):
        m.CFG["media_root"] = self._old

    def url(self, rel, name=None):
        u = "/media/" + quote(rel)
        return u + ("?name=" + quote(name) if name else "")

    def call(self, url, origin=""):
        with mock.patch.object(m, "_open_with_browser", return_value="Microsoft Edge") as op:
            resp = asyncio.run(m.api_open_local(_Req({"url": url}, origin)))
        return resp.status_code, json.loads(bytes(resp.body).decode("utf-8")), op

    def test_opens_html_with_chinese_name_and_query(self):
        code, body, op = self.call(self.url("files/十万个为什么·动物1.html", "十万个为什么·动物1.html"))
        self.assertEqual(200, code)
        self.assertTrue(body["ok"])
        op.assert_called_once_with(self.html.resolve())

    def test_rejects_non_html(self):
        code, _, op = self.call(self.url("files/evil.command"))
        self.assertEqual(400, code)
        op.assert_not_called()

    def test_rejects_path_traversal(self):
        code, _, op = self.call("/media/files/..%2F..%2Foutside.html")
        self.assertEqual(400, code)
        op.assert_not_called()

    def test_rejects_missing_and_non_media_urls(self):
        for u in (self.url("files/nope.html"), "/assets/index.html", "file:///etc/passwd.html", ""):
            code, _, op = self.call(u)
            self.assertEqual(400, code, u)
            op.assert_not_called()

    def test_rejects_cross_site_origin(self):
        code, _, op = self.call(self.url("files/十万个为什么·动物1.html"), origin="https://evil.example")
        self.assertEqual(403, code)
        op.assert_not_called()

    def test_allows_local_origin(self):
        code, _, _ = self.call(self.url("files/十万个为什么·动物1.html"), origin="http://127.0.0.1:8766")
        self.assertEqual(200, code)


if __name__ == "__main__":
    unittest.main()
