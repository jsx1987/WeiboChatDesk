# -*- coding: utf-8 -*-
"""Cookie 维护：验证写库 + 用主站登录态自动续签。

群聊接口（api.weibo.com）只认浏览器 Cookie，没有独立 token。做法：
  * 一次性扫码（scripts/renew_cookie.py --login）：在主站登录，Playwright 保存完整登录态
    （data/auth/weibo_state.json，含 passport 域根令牌 SRT/SRF，约 13 个月）；
  * 自动续签（renew_now）：用保存的登录态无界面访问主站，换出新的 SUB/SUBP（约 1 年），
    验证后写库；续签时根令牌也会滚动刷新，正常情况下不用再扫码；
  * 根令牌也失效时状态为 need_login，需要重新扫码。

账号绑定：首次写入时记下 uid（数据库 config 表 cookie_uid），之后不同账号的 Cookie 一律拒绝
（手动粘贴可显式 allow_switch）。写入时间记在 cookie_updated_at，供看门狗判断 Cookie 用了多久。
"""
from __future__ import annotations

import logging
import threading
import time

import requests

from . import settings

log = logging.getLogger("weibochatdesk.cookiesync")

API = "https://api.weibo.com"

_lock = threading.Lock()
LAST: dict = {}          # 最近一次更新/续签结果（给 /api/cookie 展示）


class CookieInvalid(Exception):
    """Cookie 本身无效（21301 / 没有账号信息）——区别于网络错误。"""


def _sub(cookie: str) -> str:
    for part in (cookie or "").split(";"):
        k, _, v = part.strip().partition("=")
        if k == "SUB":
            return v
    return ""


def check(cookie: str) -> tuple[str, str]:
    """用微博接口验证 Cookie，返回 (uid, 昵称)。无效抛 CookieInvalid，网络问题抛 RuntimeError。"""
    from .live import UA
    d = None
    for attempt in range(3):            # 偶发的连接中断（SSL EOF 等）重试两次
        try:
            r = requests.get(f"{API}/webim/query_primary_info.json",
                             params={"source": "209678993", "t": int(time.time() * 1000)},
                             headers={"User-Agent": UA, "Origin": API,
                                      "Referer": f"{API}/chat", "Cookie": cookie},
                             timeout=15, allow_redirects=False, verify=settings.tls_verify())
            d = r.json()
            break
        except requests.exceptions.RequestException as e:
            if attempt == 2:
                raise RuntimeError(f"验证请求失败：{type(e).__name__}: {e}")
            time.sleep(2 * (attempt + 1))
        except ValueError as e:
            raise RuntimeError(f"验证接口返回的不是 JSON：{e}")
    if not isinstance(d, dict):
        raise RuntimeError("验证接口返回格式异常")
    if d.get("error_code") == 21301:
        raise CookieInvalid("Cookie 已失效（21301）")
    if d.get("error_code"):
        raise RuntimeError(f"验证接口返回错误 error_code={d.get('error_code')}")
    prof = d.get("profile") or {}
    uid = str(prof.get("id") or "") if isinstance(prof, dict) else ""
    if not uid:
        raise CookieInvalid("接口没有返回账号信息")
    return uid, str(prof.get("screen_name") or "")


def _record(**kw) -> dict:
    LAST.clear()
    LAST.update(kw, at=int(time.time() * 1000))
    lvl = logging.INFO if kw.get("status") in ("updated", "skipped") else logging.WARNING
    log.log(lvl, "Cookie %s（%s）：%s", kw.get("status"), kw.get("source"), kw.get("message"))
    return dict(LAST)


def cookie_age_s(now: float | None = None) -> float | None:
    """当前 Cookie 写入至今的秒数；没有记录（旧版本 / 配置向导写入）返回 None。"""
    try:
        ts = int(settings.import_weibo().get_config("cookie_updated_at", "") or 0)
    except (TypeError, ValueError):
        ts = 0
    if not ts:
        return None
    return (now if now is not None else time.time()) - ts / 1000


def apply(cookie: str, source: str, allow_switch: bool = False) -> dict:
    """验证并保存 Cookie。返回 {status, message, ...}；status=updated 表示已写入。"""
    cookie = (cookie or "").strip()
    if not _sub(cookie):
        return _record(status="invalid", source=source, message="Cookie 里没有 SUB 字段")
    _cur, cur_src = settings.read_cookie()
    if cur_src == "env":
        return _record(status="env_source", source=source,
                       message="当前 Cookie 来自 cookie_env_path 外置文件，请直接更新那个文件")
    try:
        uid, name = check(cookie)
    except CookieInvalid as e:
        return _record(status="invalid", source=source, message=str(e))
    except RuntimeError as e:
        return _record(status="error", source=source, message=str(e))
    wdb = settings.import_weibo()
    bound = wdb.get_config("cookie_uid", "")
    if bound and bound != uid and not allow_switch:
        return _record(status="account_mismatch", source=source,
                       message=f"Cookie 属于另一个账号（{name or uid}），与当前归档账号不一致，未更新")
    wdb.set_cookie(cookie)
    wdb.set_config("cookie_uid", uid)
    wdb.set_config("cookie_updated_at", str(int(time.time() * 1000)))
    return _record(status="updated", source=source, uid=uid,
                   message=f"已更新为 {name or uid} 的 Cookie")


def renew_now(cfg: dict, reason: str = "manual") -> dict:
    """用保存的主站登录态续签并写库。reason：age / expired / manual。"""
    from . import weibologin
    src = f"自动续签·{reason}"
    if not weibologin.state_path(cfg).is_file():
        return _record(status="need_login", source=src,
                       message="还没有扫码登录：运行 scripts/renew_cookie.py --login 或点菜单「扫码登录…」")
    if not _lock.acquire(blocking=False):
        return {"status": "busy", "source": src, "message": "续签进行中"}
    try:
        try:
            res = weibologin.renew(weibologin.state_path(cfg))
        except weibologin.RootExpired as e:
            return _record(status="need_login", source=src, message=f"{e}")
        except Exception as e:
            return _record(status="error", source=src, message=f"{type(e).__name__}: {e}")
        return apply(res["cookie"], src)
    finally:
        _lock.release()
