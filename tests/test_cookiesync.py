# -*- coding: utf-8 -*-
"""Cookie 写库 / 自动续签（cookiesync、weibologin）与 /api/cookie 接口。

不联网、不启浏览器：Playwright 部分（login/renew 本身）靠手动实测，这里测周边逻辑。
"""
from __future__ import annotations

import asyncio
import json
import time
import unittest
from pathlib import Path
from unittest import mock

from . import _env
import weibo_im.db as wdb
from backend import cookiesync, settings, weibologin


class CookiePickTest(unittest.TestCase):
    def test_domain_match(self):
        m = weibologin._domain_match
        self.assertTrue(m(".weibo.com"))
        self.assertTrue(m("api.weibo.com"))
        self.assertFalse(m("weibo.com"), "无前导点的只发给 weibo.com 本身")
        self.assertFalse(m(".passport.weibo.com"))
        self.assertFalse(m(".sina.com.cn"))

    def test_api_cookie_filters(self):
        now = time.time()
        cookies = [
            {"domain": ".weibo.com", "name": "SUB", "value": "s1", "expires": now + 999},
            {"domain": ".sina.com.cn", "name": "SUB", "value": "sina", "expires": now + 999},
            {"domain": ".passport.weibo.com", "name": "SRT", "value": "root", "expires": now + 999},
            {"domain": ".weibo.com", "name": "OLD", "value": "o", "expires": now - 5},
            {"domain": ".weibo.com", "name": "ALF", "value": "a", "expires": -1},
        ]
        kv = dict(p.split("=", 1) for p in weibologin.api_cookie(cookies).split("; "))
        self.assertEqual(kv, {"SUB": "s1", "ALF": "a"}, "根令牌和其它域的 Cookie 不能进群聊 Cookie")

    def test_logged_in_needs_alf(self):
        visitor = [{"domain": ".weibo.com", "name": "SUB", "value": "_2Ak_visitor"}]
        self.assertFalse(weibologin._logged_in(visitor), "访客也有 SUB，不能算登录")
        self.assertTrue(weibologin._logged_in(visitor + [{"domain": ".weibo.com", "name": "ALF",
                                                         "value": "1"}]))

    def test_describe_has_no_values(self):
        d = weibologin.describe([{"domain": ".passport.weibo.com", "name": "SRT",
                                  "value": "SECRET", "expires": 1830000000}])
        self.assertNotIn("SECRET", json.dumps(d))
        self.assertEqual(d[0]["name"], "SRT")

    def test_root_expiry(self):
        p = _env.TMP / "state_root.json"
        p.write_text(json.dumps({"cookies": [
            {"domain": ".passport.weibo.com", "name": "SRT", "value": "x", "expires": 1830000000},
            {"domain": ".weibo.com", "name": "SUB", "value": "y", "expires": 1900000000}]}))
        self.assertEqual(weibologin.root_expiry(p), 1830000000)
        self.assertIsNone(weibologin.root_expiry(_env.TMP / "missing.json"))


class ApplyAndRenewTest(unittest.TestCase):
    def setUp(self):
        _env.fresh_db()
        wdb.set_cookie("SUB=old; SUBP=a")
        wdb.set_config("cookie_uid", "")
        wdb.set_config("cookie_updated_at", "")
        self.root = _env.TMP / f"auth_{time.time_ns()}"
        # 用库里的 Cookie（测试夹具默认配了 cookie_env_path，会优先读外置文件）
        self.cfg = dict(settings.get(), cookie_env_path="",
                        cache_root=str(self.root / "cache"))
        self._p = mock.patch.object(settings, "_config", self.cfg)
        self._p.start()

    def tearDown(self):
        self._p.stop()

    def _state(self):
        p = weibologin.state_path(self.cfg)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("{}")
        return p

    def test_apply_binds_account_records_time_and_rejects_switch(self):
        self.assertIsNone(cookiesync.cookie_age_s())
        with mock.patch.object(cookiesync, "check", return_value=("111", "me")):
            self.assertEqual(cookiesync.apply("SUB=new1", "t")["status"], "updated")
        self.assertEqual(wdb.get_cookie(), "SUB=new1")
        self.assertEqual(wdb.get_config("cookie_uid"), "111")
        self.assertLess(cookiesync.cookie_age_s(), 5)
        with mock.patch.object(cookiesync, "check", return_value=("222", "other")):
            self.assertEqual(cookiesync.apply("SUB=new2", "t")["status"], "account_mismatch")
        self.assertEqual(wdb.get_cookie(), "SUB=new1", "换了账号的 Cookie 不能写入")
        with mock.patch.object(cookiesync, "check", return_value=("222", "other")):
            self.assertEqual(cookiesync.apply("SUB=new2", "t", allow_switch=True)["status"], "updated")

    def test_apply_invalid_or_network_error_keeps_old(self):
        with mock.patch.object(cookiesync, "check", side_effect=cookiesync.CookieInvalid("21301")):
            self.assertEqual(cookiesync.apply("SUB=bad", "t")["status"], "invalid")
        with mock.patch.object(cookiesync, "check", side_effect=RuntimeError("timeout")):
            self.assertEqual(cookiesync.apply("SUB=x", "t")["status"], "error")
        self.assertEqual(cookiesync.apply("SUBP=only", "t")["status"], "invalid")
        self.assertEqual(wdb.get_cookie(), "SUB=old; SUBP=a")

    def test_env_source_not_overwritten(self):
        with mock.patch.object(settings, "read_cookie", return_value=("SUB=e", "env")):
            self.assertEqual(cookiesync.apply("SUB=x", "t")["status"], "env_source")

    def test_renew_without_login_state(self):
        self.assertEqual(cookiesync.renew_now(self.cfg)["status"], "need_login")

    def test_renew_root_expired(self):
        self._state()
        with mock.patch.object(weibologin, "renew", side_effect=weibologin.RootExpired("需要重新扫码")):
            res = cookiesync.renew_now(self.cfg, "age")
        self.assertEqual(res["status"], "need_login")
        self.assertEqual(wdb.get_cookie(), "SUB=old; SUBP=a")

    def test_renew_success_writes(self):
        self._state()
        with mock.patch.object(weibologin, "renew", return_value={"cookie": "SUB=fresh; ALF=1"}), \
             mock.patch.object(cookiesync, "check", return_value=("111", "me")):
            res = cookiesync.renew_now(self.cfg, "expired")
        self.assertEqual(res["status"], "updated")
        self.assertEqual(wdb.get_cookie(), "SUB=fresh; ALF=1")

    def test_renew_browser_crash_is_error_not_need_login(self):
        self._state()
        with mock.patch.object(weibologin, "renew", side_effect=RuntimeError("找不到可用的浏览器")):
            self.assertEqual(cookiesync.renew_now(self.cfg)["status"], "error")


class RenewReasonTest(unittest.TestCase):
    def test_table(self):
        from backend.main import _renew_reason, COOKIE_CHECK_S as C, COOKIE_RENEW_AGE_S as A
        now = 10 ** 7
        day = 86400
        # (age, expired, last_check, last_expired_try) → 期望
        cases = [
            ((1 * day, False, now - C, 0), None),               # 到点检查，但才 1 天
            ((A, False, now - C, 0), "age"),                    # 到点检查，满 5 天
            ((A, False, now - 60, 0), None),                    # 满 5 天但还没到 12 小时检查点
            ((None, False, now - C, 0), "age"),                 # 不知道年龄（向导写入）→ 续签一次
            ((1 * day, True, now - 60, now - 1800), "expired"), # 过期优先
            ((1 * day, True, now - 60, now - 60), None),        # 过期但刚试过，限频
        ]
        for args, want in cases:
            self.assertEqual(_renew_reason(now, *args), want, args)


class _Req:
    def __init__(self, body=None, origin="", method="POST"):
        self.method = method
        self.headers = {"origin": origin} if origin else {}
        self._body = body or {}
        self.query_params = {}

    async def json(self):
        return self._body


class ApiTest(unittest.TestCase):
    def setUp(self):
        _env.fresh_db()
        from backend import main
        self.main = main

    def test_cross_site_post_rejected(self):
        for h in (self.main.api_cookie, self.main.api_cookie_renew, self.main.api_cookie_reload):
            with mock.patch.object(cookiesync, "apply") as ap, \
                 mock.patch.object(cookiesync, "renew_now") as rn:
                resp = asyncio.run(h(_Req({"cookie": "SUB=x"}, origin="https://evil.example")))
            self.assertEqual(resp.status_code, 403, h.__name__)
            ap.assert_not_called()
            rn.assert_not_called()

    def test_get_never_returns_cookie(self):
        wdb.set_cookie("SUB=secretvalue")
        resp = asyncio.run(self.main.api_cookie(_Req(method="GET")))
        body = bytes(resp.body).decode()
        self.assertNotIn("secretvalue", body)
        self.assertIn("has_login_state", json.loads(body))

    def test_update_and_renew_wake_live(self):
        for call in (lambda: self.main.api_cookie(_Req({"cookie": "SUB=x"}, origin="http://127.0.0.1:8766")),
                     lambda: self.main.api_cookie_renew(_Req())):
            live = mock.Mock()
            with mock.patch.object(self.main, "LIVE", live), \
                 mock.patch.object(cookiesync, "apply", return_value={"status": "updated"}), \
                 mock.patch.object(cookiesync, "renew_now", return_value={"status": "updated"}):
                resp = asyncio.run(call())
            self.assertEqual(resp.status_code, 200)
            live.wake.set.assert_called_once()


if __name__ == "__main__":
    unittest.main()
