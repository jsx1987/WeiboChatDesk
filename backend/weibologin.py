# -*- coding: utf-8 -*-
"""主站扫码登录 + 用保存的登录态自动续签群聊 Cookie（Playwright 驱动本机 Edge/Chrome）。

工具拥有自己独立的登录会话（不与日常浏览器共用 SUB）：
  login()  弹出浏览器窗口打开 weibo.com 登录页，用微博 App 扫码；成功后把完整登录态
           （含 passport 域的根令牌 SRT/SRF）存成 Playwright storage_state。
  renew()  无界面加载 storage_state，去掉旧 SUB/SUBP 后访问 weibo.com，让主站用根令牌
           重新签发 SUB/SUBP；成功则更新 storage_state 并返回新 Cookie。
两者返回的 Cookie 只含会发给 api.weibo.com 的字段，由调用方验证并写库。
"""
from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path

from . import settings

log = logging.getLogger("weibochatdesk.weibologin")

LOGIN_URL = "https://weibo.com/login.php"
HOME_URL = "https://weibo.com/"
TARGET_HOST = "api.weibo.com"
CHANNELS = ("msedge", "chrome", "chromium")     # 优先用本机 Edge，免下载浏览器


def state_path(cfg: dict | None = None) -> Path:
    cfg = cfg or settings.get()
    return Path(cfg.get("cache_root") or settings.DATA_DIR / "cache").parent / "auth" / "weibo_state.json"


def _domain_match(domain: str, host: str = TARGET_HOST) -> bool:
    d = (domain or "").lower()
    if d.startswith("."):
        return host == d[1:] or host.endswith(d)
    return host == d


def api_cookie(cookies: list[dict]) -> str:
    """从浏览器 Cookie 列表里挑出会发给 api.weibo.com 的，拼成请求头。"""
    picked: dict[str, tuple[int, str]] = {}
    now = time.time()
    for c in cookies:
        if not _domain_match(c.get("domain", "")):
            continue
        exp = c.get("expires", -1)
        if exp not in (-1, None) and 0 < exp < now:
            continue
        spec = len(c["domain"].lstrip("."))
        if c["name"] not in picked or spec >= picked[c["name"]][0]:
            picked[c["name"]] = (spec, c["value"])
    return "; ".join(f"{k}={v}" for k, (_s, v) in picked.items())


def describe(cookies: list[dict]) -> list[dict]:
    """诊断用：关键 Cookie 的域名与过期时间（不含值）。"""
    keys = ("SUB", "SUBP", "ALF", "SCF", "SRT", "SRF", "SSOLoginState", "ALC", "LT", "tgc")
    out = []
    for c in cookies:
        if c["name"] in keys:
            exp = c.get("expires", -1)
            out.append({"name": c["name"], "domain": c["domain"],
                        "expires": (time.strftime("%Y-%m-%d %H:%M", time.localtime(exp))
                                    if exp and exp > 0 else "会话")})
    return sorted(out, key=lambda x: (x["name"], x["domain"]))


def root_expiry(path: Path | None = None) -> int | None:
    """保存的登录态里根令牌 SRT 的过期时间（秒级时间戳）；没有登录态返回 None。"""
    try:
        st = json.loads((path or state_path()).read_text(encoding="utf-8"))
    except Exception:
        return None
    exps = [int(c.get("expires") or 0) for c in st.get("cookies") or []
            if c.get("name") == "SRT" and "passport.weibo.com" in c.get("domain", "")]
    return max(exps) if exps and max(exps) > 0 else None


def _launch(p, headless: bool):
    last = None
    for ch in CHANNELS:
        try:
            if ch == "chromium":
                return p.chromium.launch(headless=headless)
            return p.chromium.launch(channel=ch, headless=headless)
        except Exception as e:
            last = e
    raise RuntimeError(f"找不到可用的浏览器（Edge / Chrome / Playwright Chromium）：{last}")


def _save_state(ctx, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(ctx.storage_state(), ensure_ascii=False), encoding="utf-8")
    os.chmod(tmp, 0o600)                       # 含根令牌：只允许本人读写
    os.replace(tmp, path)


def _logged_in(cookies: list[dict]) -> bool:
    # 访客也有 SUB；登录后才会出现 ALF
    return any(c["name"] == "ALF" and _domain_match(c["domain"]) for c in cookies)


def login(path: Path | None = None, timeout_s: int = 300) -> dict:
    """打开浏览器窗口等用户扫码。返回 {cookie, cookies_desc}；超时抛 RuntimeError。"""
    from playwright.sync_api import sync_playwright
    path = path or state_path()
    with sync_playwright() as p:
        browser = _launch(p, headless=False)
        try:
            ctx = browser.new_context(locale="zh-CN")
            page = ctx.new_page()
            page.goto(LOGIN_URL, wait_until="domcontentloaded")
            deadline = time.time() + timeout_s
            while time.time() < deadline:
                if _logged_in(ctx.cookies()):
                    break
                page.wait_for_timeout(2000)
            else:
                raise RuntimeError(f"{timeout_s} 秒内没有完成扫码登录")
            # 再访问一次主站，确保跨域登录流程走完、Cookie 落齐
            page.goto(HOME_URL, wait_until="domcontentloaded")
            page.wait_for_timeout(3000)
            cookies = ctx.cookies()
            _save_state(ctx, path)
            return {"cookie": api_cookie(cookies), "cookies_desc": describe(cookies)}
        finally:
            browser.close()


def renew(path: Path | None = None, drop_session: bool = True) -> dict:
    """用保存的登录态无界面续签。返回 {cookie, cookies_desc, renewed}；根令牌失效抛 RootExpired。"""
    from playwright.sync_api import sync_playwright
    path = path or state_path()
    if not path.is_file():
        raise RootExpired("还没有保存的登录态，请先扫码登录")
    with sync_playwright() as p:
        browser = _launch(p, headless=True)
        try:
            ctx = browser.new_context(storage_state=str(path), locale="zh-CN")
            old = api_cookie(ctx.cookies())
            if drop_session:
                # 去掉旧的会话 Cookie，逼主站用 passport 根令牌重新签发
                for name in ("SUB", "SUBP"):
                    ctx.clear_cookies(name=name, domain=".weibo.com")
            page = ctx.new_page()
            page.goto(HOME_URL, wait_until="domcontentloaded")
            try:
                page.wait_for_load_state("networkidle", timeout=20000)
            except Exception:
                pass
            cookies = ctx.cookies()
            if not _logged_in(cookies) or "passport.weibo.com" in page.url and "signin" in page.url:
                raise RootExpired(f"自动登录失败（停在 {page.url.split('?')[0]}），需要重新扫码")
            ck = api_cookie(cookies)
            _save_state(ctx, path)
            return {"cookie": ck, "cookies_desc": describe(cookies),
                    "renewed": _sub(ck) != _sub(old), "url": page.url.split("?")[0]}
        finally:
            browser.close()


class RootExpired(Exception):
    """保存的登录态（根令牌）已失效，需要重新扫码。"""


def _sub(cookie: str) -> str:
    for part in (cookie or "").split(";"):
        k, _, v = part.strip().partition("=")
        if k == "SUB":
            return v
    return ""
