"""macOS 菜单栏启动器：启动 / 停止 WeiboChatDesk 服务，Cookie 过期提醒与更新。

替代 start.bat：带上 Mac 需要的环境变量把 backend.main 作为子进程拉起。
Cookie：扫码登录跑 scripts/renew_cookie.py --login；续签 / 粘贴走本地接口
/api/cookie/renew、/api/cookie（逻辑在 backend/cookiesync.py、weibologin.py）。
"""
import json
import os
import signal
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

import rumps

ROOT = Path(__file__).resolve().parent.parent
PY = ROOT / ".venv" / "bin" / "python"
CONFIG = ROOT / "config.json"
CA_BUNDLE = ROOT / "data" / "certs" / "ca-bundle.pem"
LOG = ROOT / "data" / "logs" / "server.log"


def _config() -> dict:
    try:
        return json.loads(CONFIG.read_text("utf-8"))
    except Exception:
        return {}


def _port() -> int:
    return int(_config().get("port") or 8766)


RENEW_SCRIPT = ROOT / "scripts" / "renew_cookie.py"


def _notify(title: str, msg: str) -> None:
    """系统通知。rumps.notification 在未签名的 .app 里会因缺 CFBundleIdentifier 报错，改用 osascript。"""
    subprocess.Popen(["osascript", "-e", "on run argv",
                      "-e", "display notification (item 2 of argv) with title (item 1 of argv)",
                      "-e", "end run", title, msg],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


EDGE_APP = "Microsoft Edge"


def _edge_installed() -> bool:
    """按应用名查 LaunchServices（装在 /Applications 或 ~/Applications 都能找到）。"""
    return subprocess.run(["open", "-Ra", EDGE_APP], stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL).returncode == 0


def _open_ui(url: str) -> None:
    """优先用 Edge 打开界面，没装 Edge 就用系统默认浏览器。"""
    if _edge_installed():
        subprocess.Popen(["open", "-a", EDGE_APP, url])
    else:
        webbrowser.open(url)


def _port_free(port: int) -> bool:
    # 与 backend.main.probe_bind 相同：不设 SO_REUSEADDR，TIME_WAIT 期间也算占用
    s = socket.socket()
    try:
        s.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False
    finally:
        s.close()


class App(rumps.App):
    def __init__(self):
        super().__init__("微博 ○", quit_button=None)
        self.proc = None
        self.busy = ""  # 非空时显示进行中的动作
        self.port = _port()
        self.url = f"http://127.0.0.1:{self.port}/"
        self.status_item = rumps.MenuItem("状态：未运行")
        self.start_item = rumps.MenuItem("启动服务", callback=self.start)
        self.stop_item = rumps.MenuItem("停止服务", callback=self.stop)
        self.warned = False          # 已为当前这次 Cookie 问题发过通知
        self.cookie_info: dict = {}  # /api/cookie 的缓存（每 30 秒刷新）
        self.cookie_polled = 0.0
        self.login_item = rumps.MenuItem("扫码登录…", callback=self.qr_login)
        self.menu = [
            self.status_item, None,
            self.start_item, self.stop_item, None,
            self.login_item,
            rumps.MenuItem("立即续签 Cookie", callback=self.renew_cookie),
            rumps.MenuItem("粘贴新 Cookie…", callback=self.paste_cookie), None,
            rumps.MenuItem("打开界面", callback=lambda _: _open_ui(self.url)),
            rumps.MenuItem("查看日志", callback=lambda _: subprocess.run(["open", "-a", "Console", str(LOG)])),
            None,
            rumps.MenuItem("退出（并停止服务）", callback=self.quit),
        ]
        rumps.Timer(self.refresh, 2).start()

    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    # ---- 启动 / 停止（后台线程里做，避免卡住菜单） ----
    def start(self, _=None):
        if self.running() or self.busy:
            return
        self.busy = "等待端口释放…"
        threading.Thread(target=self._start, daemon=True).start()

    def _start(self):
        for _ in range(90):
            if _port_free(self.port):
                break
            time.sleep(1)
        else:
            self.busy = ""
            _notify("WeiboChatDesk 启动失败", f"端口 {self.port} 一直被占用")
            return
        env = dict(os.environ, PYTHONUTF8="1", WEIBOCHATDESK_CONFIG=str(CONFIG))
        env.pop("WEIBOCHATDESK_DEMO", None)
        if CA_BUNDLE.exists():
            env["SSL_CERT_FILE"] = str(CA_BUNDLE)
        if _edge_installed():
            # 服务启动后自动打开的浏览器（Python webbrowser 认 BROWSER 环境变量）也用 Edge
            env["BROWSER"] = f'open -a "{EDGE_APP}" %s'
        LOG.parent.mkdir(parents=True, exist_ok=True)
        log = open(LOG, "ab")
        self.busy = "启动中…"
        self.proc = subprocess.Popen([str(PY), "-u", "-m", "backend.main"], cwd=ROOT,
                                     env=env, stdout=log, stderr=subprocess.STDOUT)
        self.busy = ""

    def stop(self, _=None):
        if not self.running() or self.busy:
            return
        self.busy = "停止中…"
        threading.Thread(target=self._stop, daemon=True).start()

    def _stop(self):
        self.proc.send_signal(signal.SIGINT)  # 等同 Ctrl+C，让服务正常收尾
        try:
            self.proc.wait(15)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        self.busy = ""

    def quit(self, _=None):
        if self.running():
            self.proc.send_signal(signal.SIGINT)
            try:
                self.proc.wait(15)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        rumps.quit_application()

    # ---- Cookie（请求本地服务；在主线程同步执行，结果用弹窗显示） ----
    def _post(self, path: str, body: dict | None = None, timeout: int = 30):
        data = json.dumps(body or {}).encode()
        req = urllib.request.Request(self.url + path, data=data, method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            try:
                return json.load(e)
            except Exception:
                return {"status": "error", "message": f"HTTP {e.code}"}
        except Exception as e:
            return {"status": "error", "message": f"服务未运行或无响应：{type(e).__name__}"}

    def renew_cookie(self, _=None):
        res = self._post("api/cookie/renew", timeout=120)
        self.cookie_polled = 0
        rumps.alert(title="续签 Cookie", message=res.get("message") or res.get("status") or "")

    def qr_login(self, _=None):
        """弹出浏览器窗口扫码（子进程，不依赖服务是否在运行）；结果用通知告知。"""
        self.login_item.set_callback(None)
        self.login_item.title = "扫码登录…（等待扫码）"
        _notify("WeiboChatDesk 扫码登录", "已打开浏览器窗口，请用微博 App 扫码（5 分钟内）")
        threading.Thread(target=self._qr_login, daemon=True).start()

    def _qr_login(self):
        env = dict(os.environ, PYTHONUTF8="1", WEIBOCHATDESK_CONFIG=str(CONFIG))
        if CA_BUNDLE.exists():
            env["SSL_CERT_FILE"] = str(CA_BUNDLE)
        try:
            p = subprocess.run([str(PY), str(RENEW_SCRIPT), "--login"], cwd=ROOT, env=env,
                               capture_output=True, text=True, timeout=420)
            lines = [ln for ln in (p.stdout + p.stderr).splitlines() if ln.strip()]
            if p.returncode == 0:
                self._post("api/cookie/reload", timeout=5)     # 服务在跑就让实时连接立即重连
                _notify("WeiboChatDesk 扫码登录成功", "登录态已保存，之后会自动续签")
            else:
                _notify("WeiboChatDesk 扫码登录失败", (lines[-1] if lines else f"退出码 {p.returncode}")[:120])
        except subprocess.TimeoutExpired:
            _notify("WeiboChatDesk 扫码登录失败", "超时未完成")
        finally:
            self.cookie_polled = 0
            self.login_item.title = "扫码登录…"
            self.login_item.set_callback(self.qr_login)

    def paste_cookie(self, _=None):
        w = rumps.Window(message="在浏览器登录 api.weibo.com/chat，F12 → 网络 → 任一请求的 Cookie 请求头，"
                                 "整段粘贴到下面（会先验证再保存）：",
                         title="更新微博 Cookie", ok="验证并保存", cancel="取消",
                         dimensions=(420, 120))
        r = w.run()
        if not r.clicked or not r.text.strip():
            return
        res = self._post("api/cookie", {"cookie": r.text.strip()})
        rumps.alert(title="更新 Cookie", message=res.get("message") or res.get("status") or "")

    # ---- 状态刷新 ----
    def refresh(self, _):
        if self.busy:
            text, icon = self.busy, "◐"
        elif not self.running():
            code = self.proc.returncode if self.proc else None
            text = "未运行" if code in (None, 0, -2) else f"已退出（代码 {code}，见日志）"
            icon = "○"
        else:
            text, icon = self._live_state()
        self.title = f"微博 {icon}"
        self.status_item.title = f"状态：{text}"
        on = self.running()
        self.start_item.set_callback(None if on or self.busy else self.start)
        self.stop_item.set_callback(self.stop if on and not self.busy else None)

    def _live_state(self):
        try:
            with urllib.request.urlopen(self.url + "api/status", timeout=1) as r:
                live = json.load(r).get("live", {})
        except Exception:
            return "服务启动中…", "◐"
        if time.time() - self.cookie_polled >= 30:
            self.cookie_polled = time.time()
            try:
                with urllib.request.urlopen(self.url + "api/cookie", timeout=2) as r:
                    self.cookie_info = json.load(r)
            except Exception:
                pass
        need_login = bool(self.cookie_info.get("need_login"))
        expired = live.get("state") == "cookie_expired"
        if (need_login or expired) and not self.warned:
            _notify("WeiboChatDesk：需要扫码登录" if need_login else "WeiboChatDesk：Cookie 已过期",
                    "保存的登录态已失效，请在菜单栏点「扫码登录…」" if need_login
                    else "正在用保存的登录态自动续签；失败时会提示扫码")
        self.warned = need_login or expired
        if need_login:
            return "需要扫码登录（菜单「扫码登录…」）", "⚠"
        if expired:
            return "Cookie 已过期 · 正在自动续签", "⚠"
        if live.get("connected"):
            return "运行中 · 实时推送已连接", "●"
        err = live.get("last_error") or live.get("state") or ""
        return f"运行中 · 实时推送未连接 {err[:40]}", "◑"


if __name__ == "__main__":
    App().run()
