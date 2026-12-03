# -*- coding: utf-8 -*-
"""微博登录态维护（主站扫码 + 自动续签）。

  python scripts/renew_cookie.py --login        弹出浏览器窗口，用微博 App 扫码登录
  python scripts/renew_cookie.py --renew        用保存的登录态无界面续签（看门狗做的事）
  python scripts/renew_cookie.py --status       查看保存的登录态里各凭证的过期时间

成功后验证 Cookie 并写入工具数据库（账号必须与已绑定的归档账号一致）。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import cookiesync, settings, weibologin  # noqa: E402


def _print_desc(desc):
    for d in desc:
        print(f"  {d['name']:<14} {d['domain']:<24} 过期 {d['expires']}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--login", action="store_true", help="扫码登录")
    g.add_argument("--renew", action="store_true", help="用保存的登录态续签")
    g.add_argument("--status", action="store_true", help="查看登录态")
    ap.add_argument("--no-save", action="store_true", help="只验证，不写入数据库")
    args = ap.parse_args()
    cfg = settings.load_config()
    settings._config = cfg
    path = weibologin.state_path(cfg)

    if args.status:
        if not path.is_file():
            print("还没有保存的登录态：先运行 --login")
            return 1
        import json
        st = json.loads(path.read_text(encoding="utf-8"))
        _print_desc(weibologin.describe(st.get("cookies") or []))
        return 0

    try:
        if args.login:
            print("正在打开浏览器窗口：请用微博 App 扫描页面上的二维码（5 分钟内）…")
            res = weibologin.login(path)
        else:
            res = weibologin.renew(path)
    except weibologin.RootExpired as e:
        print(f"✗ {e}")
        return 2
    except Exception as e:
        print(f"✗ 失败：{type(e).__name__}: {e}")
        return 1

    print(f"登录态已保存：{path}")
    _print_desc(res["cookies_desc"])
    if "renewed" in res:
        print("SUB 是否换新：", "是" if res["renewed"] else "否（主站沿用了原会话）")
    try:
        uid, name = cookiesync.check(res["cookie"])
        print(f"群聊接口验证通过：uid 尾号 {uid[-4:]}")
    except Exception as e:
        print(f"✗ 群聊接口验证失败：{e}")
        return 1
    if args.no_save:
        return 0
    r = cookiesync.apply(res["cookie"], "扫码登录" if args.login else "自动续签")
    print(f"写入数据库：{r['status']} — {r['message']}")
    return 0 if r["status"] == "updated" else 1


if __name__ == "__main__":
    sys.exit(main())
