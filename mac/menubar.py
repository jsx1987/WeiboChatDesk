"""macOS 菜单栏启动器：启动 / 停止 WeiboChatDesk 服务。

不改项目源码，只是替代 start.bat：带上 Mac 需要的环境变量把 backend.main 作为子进程拉起。
"""
import json
import os
import signal
import socket
import subprocess
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

import rumps

ROOT = Path(__file__).resolve().parent.parent
PY = ROOT / ".venv" / "bin" / "python"
CONFIG = ROOT / "config.json"
CA_BUNDLE = ROOT / "data" / "certs" / "ca-bundle.pem"
LOG = ROOT / "data" / "logs" / "server.log"


def _port() -> int:
    try:
        return int(json.loads(CONFIG.read_text("utf-8")).get("port") or 8766)
    except Exception:
        return 8766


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
        self.menu = [
            self.status_item, None,
            self.start_item, self.stop_item, None,
            rumps.MenuItem("打开界面", callback=lambda _: webbrowser.open(self.url)),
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
            rumps.notification("WeiboChatDesk", "启动失败", f"端口 {self.port} 一直被占用")
            return
        env = dict(os.environ, PYTHONUTF8="1", WEIBOCHATDESK_CONFIG=str(CONFIG))
        env.pop("WEIBOCHATDESK_DEMO", None)
        if CA_BUNDLE.exists():
            env["SSL_CERT_FILE"] = str(CA_BUNDLE)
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
        if live.get("connected"):
            return "运行中 · 实时推送已连接", "●"
        err = live.get("last_error") or live.get("state") or ""
        return f"运行中 · 实时推送未连接 {err[:40]}", "◑"


if __name__ == "__main__":
    App().run()
