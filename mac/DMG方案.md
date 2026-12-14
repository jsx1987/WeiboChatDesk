# WeiboChatDesk 打包成 DMG：实现方案

> 目的：在另一台 Mac 上**不装 Python、不建虚拟环境、不用命令行**，双击 DMG → 拖进「应用程序」→ 打开就能用。
> 本文是方案，还没有实现。现状和已有的修复见同目录 `README.md`。
> 基于提交 `a27fe7d`（2026-12-08）的代码结构编写。

---

## 一、现状：为什么不能直接把 `mac/WeiboChatDesk.app` 拷过去

现在的 `.app` 只是个外壳，什么都没打包进去：

```bash
# mac/WeiboChatDesk.app/Contents/MacOS/launcher
ROOT="$(cd "$(dirname "$0")/../../../.." && pwd)"
exec "$ROOT/.venv/bin/python" "$ROOT/mac/menubar.py"
```

它依赖下面这些东西，都在项目目录里：

| 依赖 | 位置 | 打包时的问题 |
|---|---|---|
| Python 3.12 + 依赖包 | `.venv/`（261MB，其中 playwright 160MB、imageio_ffmpeg 50MB） | `.venv` 里是指向本机 uv Python 的绝对路径，换机器就失效 |
| 菜单栏依赖 `rumps`、`pyobjc` | 手动装进 `.venv`，**`requirements.txt` 里没有** | 要单独列出来 |
| 代码 | `backend/`、`weibo_im/`、`frontend/`、`scripts/`、`mac/menubar.py` | 体积很小（约 1.5MB） |
| 配置 | `config.json`（含 Cookie） | 不能打进包 |
| 数据 | `data/`（数据库、图片、缓存、日志、登录态） | 不能打进包，而且 `.app` 内部不能写 |
| CA 证书 | `data/certs/ca-bundle.pem` | 公开内容，可以随包带（见 README 第二节第 2 条） |
| 路径约定 | `backend/settings.py` 里 `TOOL_ROOT = 代码根目录`，`DATA_DIR = TOOL_ROOT/data`，配置和相对路径都按代码根目录算 | **核心问题**：代码和数据必须分开 |

---

## 二、方案选择

| 方案 | 做法 | 优点 | 缺点 |
|---|---|---|---|
| **A. 内嵌独立 Python（推荐）** | 把 uv 下载的 python-build-standalone 整个拷进 `.app`，依赖装进这个 Python | 代码几乎不用改；`backend.main`、`renew_cookie.py` 这些子进程照常用 `python -m` 启动；出问题可以直接进包里调试 | 包较大（解压后约 330MB，DMG 约 130MB） |
| B. PyInstaller / py2app | 冻结成单个可执行文件 | 包稍小 | 现在有 3 个入口（菜单栏、服务、扫码脚本）走子进程，冻结后要改成同一个可执行文件加参数分派；playwright 的 node 驱动、imageio-ffmpeg 的二进制要逐个写 hook；排查困难 |
| C. 首次启动时在线安装 | DMG 里只放代码，首次打开时用 uv 联网建环境 | 包最小 | 对方机器要能访问 PyPI（本机就访问不了 pypi.org）；首次启动慢；失败点多 |

**推荐 A**。下面都按 A 展开。

---

## 三、目标结构

### 1. `.app` 内部（只读，随版本替换）

```
WeiboChatDesk.app/Contents/
├── Info.plist                    # LSUIElement=true（只在菜单栏，不占程序坞）
├── MacOS/launcher                # 启动脚本，见第四节第 3 条
└── Resources/
    ├── python/                   # python-build-standalone 3.12 + 所有依赖
    ├── app/                      # 项目代码（从 git 已提交的版本导出）
    │   ├── backend/  weibo_im/  frontend/  scripts/
    │   ├── mac/menubar.py
    │   ├── config.example.json  demo-config.json
    │   └── RELEASE.txt           # 基于的 commit
    ├── ca-bundle.pem
    └── AppIcon.icns              # 可选
```

### 2. 用户数据目录（可写，升级时保留）

```
~/Library/Application Support/WeiboChatDesk/
├── config.json                   # 权限 600
└── data/
    ├── weibo_im.db  read_state.db
    ├── media/  cache/  logs/server.log
    └── auth/weibo_state.json     # 主站登录态，权限 600
```

升级时只替换 `.app`，数据目录不动；卸载时删掉 `.app` 再手动删这个目录。

---

## 四、需要改的代码

原则：**不设置新环境变量时，行为和现在完全一样**，开发方式（`.venv` 加项目目录）不受影响。

### 1. `backend/settings.py`：数据目录与代码目录分开

新增环境变量 `WEIBOCHATDESK_HOME`，作为「数据根目录」，默认还是代码根目录：

```python
TOOL_ROOT = Path(__file__).resolve().parent.parent          # 代码根（不变）
APP_HOME = Path(os.environ.get("WEIBOCHATDESK_HOME") or TOOL_ROOT)   # 新增：数据根
DATA_DIR = APP_HOME / "data"                                 # 原来是 TOOL_ROOT / "data"
FRONTEND_DIR = TOOL_ROOT / "frontend"                        # 不变（随包）
DEMO_CONFIG_PATH = TOOL_ROOT / "demo-config.json"            # 不变（随包）
```

`load_config` 里两处改成 `APP_HOME`：

- 默认配置路径：`TOOL_ROOT / "config.json"` → `APP_HOME / "config.json"`
- 相对路径解析：`(TOOL_ROOT / _v).resolve()` → `(APP_HOME / _v).resolve()`

这样 `config.json` 里的 `"db_path": "data/weibo_im.db"`、`"media_root": "data/media"` 都会落到数据目录。

**已确认会自动跟着走、不用改的地方**：`weibologin.state_path`（由 `cache_root` 推出）、`readstate.py`（用 `DATA_DIR`）、`main.py` 的 `CACHE_DIR`、`retention.py`（读 `cfg`）。

**要顺带检查的地方**：

- `weibo_im/media.py:31` 和 `weibo_im/links.py:32` 的默认值是「包目录/../media」，指向 `.app` 内部。已确认运行时两者都会被 `backend/pipeline.py:116/121` 用 `media_root` 覆盖（`set_media_root`），不用改；但还是加一个测试：设置 `WEIBOCHATDESK_HOME` 后，下载的文件不能写进代码目录。
- `scripts/first_setup.py`、`scripts/check_ready.py`、`scripts/storage_clean.py` 里的 `ROOT` 用来找 `config.json` 和数据时，改成用 `settings.APP_HOME`。

### 2. `mac/menubar.py`：路径从环境变量读取

```python
ROOT = Path(__file__).resolve().parent.parent                       # 代码根
HOME = Path(os.environ.get("WEIBOCHATDESK_HOME") or ROOT)            # 数据根
PY = Path(sys.executable)          # 原来写死 ROOT/.venv/bin/python；改成当前解释器，开发和打包都适用
CONFIG = HOME / "config.json"
LOG = HOME / "data" / "logs" / "server.log"
CA_BUNDLE = Path(os.environ.get("WEIBOCHATDESK_CA_BUNDLE") or HOME / "data" / "certs" / "ca-bundle.pem")
```

启动服务和扫码子进程时，`env` 里要带上 `WEIBOCHATDESK_HOME`（直接继承 `os.environ` 就有）。

**新增菜单项「首次配置…」**（或者没有 `config.json` 时自动提示）：

0. **先写一份基础配置**：把随包的 `config.example.json` 拷成 `HOME/config.json`（权限 600）。
   这一步必须在扫码之前：`settings.DEFAULTS` 里 `db_path` 默认是空的，没有配置文件时，
   扫码拿到的 Cookie 没有数据库可写。
1. 运行「扫码登录…」（已有功能：`renew_cookie.py --login`，会弹出 Edge 扫码）。
2. 在「终端」里打开 `first_setup.py` 选择要监控的群。向导是交互式的，用 osascript 打开终端：
   ```python
   cmd = f'WEIBOCHATDESK_HOME={shlex.quote(str(HOME))} {shlex.quote(str(PY))} {shlex.quote(str(ROOT/"scripts/first_setup.py"))}'
   subprocess.run(["osascript", "-e", f'tell application "Terminal" to do script {json.dumps(cmd)}'])
   ```
   已确认向导的第 2 步（`step_cookie`）会通过 `_cookie_from_db` 读到扫码写进去的 Cookie，
   显示「✓ 仍有效」，**直接回车就能保留**，不用再粘贴。
3. 向导完成后，在 `config.json` 里写入 `cookie_auto_renew: true`。

### 3. `launcher`：设置环境变量后启动

```bash
#!/bin/bash
RES="$(cd "$(dirname "$0")/../Resources" && pwd)"
export WEIBOCHATDESK_HOME="$HOME/Library/Application Support/WeiboChatDesk"
export WEIBOCHATDESK_CA_BUNDLE="$RES/ca-bundle.pem"
export PYTHONDONTWRITEBYTECODE=1          # .app 内部不可写，别生成 __pycache__
export PYTHONNOUSERSITE=1                 # 不读用户自己装的包
mkdir -p "$WEIBOCHATDESK_HOME/data/logs"
cd "$RES/app"
exec "$RES/python/bin/python3" "$RES/app/mac/menubar.py"
```

### 4. 依赖清单

新增 `mac/requirements-mac.txt`，内容是 `rumps`、`pyobjc-framework-Cocoa`（从现有 `.venv` 里 `pip freeze` 确认版本）。打包时和 `requirements.txt` 一起装。

### 5. 测试

- 设置 `WEIBOCHATDESK_HOME=临时目录` 后加载配置：`db_path`、`media_root`、`cache_root`、登录态路径都在临时目录下；不设置时和现在一样。
- 现有测试全部通过（`tests/` 下 Python 测试和 `node tests/*.test.js`）。

---

## 五、打包脚本 `mac/build_dmg.sh`（骨架）

```bash
#!/bin/bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ARCH="$(uname -m)"                         # arm64 或 x86_64，见第六节
PYVER=3.12
MIRROR=https://pypi.tuna.tsinghua.edu.cn/simple
OUT="$ROOT/dist"; APP="$OUT/WeiboChatDesk.app"; RES="$APP/Contents/Resources"
rm -rf "$OUT"; mkdir -p "$RES" "$APP/Contents/MacOS"

# 1) 独立 Python（uv 下载的 python-build-standalone，可以整体搬动）
uv python install "$PYVER"
SRC_PY="$(dirname "$(dirname "$(uv python find "$PYVER")")")"
cp -R "$SRC_PY" "$RES/python"
rm -f "$RES/python/lib/python$PYVER/EXTERNALLY-MANAGED"   # 否则 pip 拒绝安装

# 2) 依赖装进内嵌 Python
uv pip install --python "$RES/python/bin/python3" -i "$MIRROR" \
  -r "$ROOT/requirements.txt" -r "$ROOT/mac/requirements-mac.txt"

# 3) 代码：只取 git 已提交的版本，不带工作区的配置和数据
mkdir -p "$RES/app"
git -C "$ROOT" archive HEAD backend weibo_im frontend scripts mac/menubar.py \
  config.example.json demo-config.json | tar -x -C "$RES/app"
echo "commit $(git -C "$ROOT" rev-parse HEAD)  built $(date '+%F %T')" > "$RES/app/RELEASE.txt"

# 4) 证书、Info.plist、launcher
cp "$ROOT/data/certs/ca-bundle.pem" "$RES/"
cp "$ROOT/mac/WeiboChatDesk.app/Contents/Info.plist" "$APP/Contents/"   # 再补 CFBundleShortVersionString
cp "$ROOT/mac/packaging/launcher" "$APP/Contents/MacOS/launcher"        # 第四节第 3 条的内容
chmod +x "$APP/Contents/MacOS/launcher"

# 5) 瘦身（可选）：删测试、缓存、头文件
find "$RES" -name "__pycache__" -type d -prune -exec rm -rf {} +
rm -rf "$RES/python/include" "$RES/python/lib/python$PYVER/test"

# 6) 预编译字节码（.app 运行时不可写，提前编好启动更快）
"$RES/python/bin/python3" -m compileall -q "$RES/app" "$RES/python/lib" || true

# 7) 自签名（没有开发者账号，只能 ad-hoc 签名；arm64 上改过的二进制必须重签）
codesign --force --deep --sign - "$APP"

# 8) 生成 DMG（系统自带 hdiutil，不需要额外工具）
STAGE="$OUT/dmg"; mkdir -p "$STAGE"
cp -R "$APP" "$STAGE/"; ln -s /Applications "$STAGE/Applications"
hdiutil create -volname WeiboChatDesk -srcfolder "$STAGE" -ov -format UDZO \
  "$OUT/WeiboChatDesk-$(git -C "$ROOT" describe --always)-$ARCH.dmg"
```

**打包前的安全检查**（参考 `scripts/make_release.py` 的做法）：生成后列一遍 `.app` 里的文件，出现 `config.json`、`*.db`、`weibo_state.json`、`data/` 就报错退出。用 `git archive` 取代码本身已经避开了这些文件，这一步是兜底。

---

## 六、要注意的问题

| 问题 | 说明 | 处理 |
|---|---|---|
| **CPU 架构** | 内嵌 Python 和 Pillow、pillow-heif、pyobjc 的二进制包都分 arm64 / x86_64。本机是 arm64 | 先确认对方机器：  → 关于本机，显示「Apple M…」就是 arm64，「Intel」就是 x86_64。**在同架构的机器上打包最省事**。在 arm64 上给 Intel 打包，需要 `uv python install cpython-3.12-macos-x86_64`，并且安装依赖时指定 `--python-platform x86_64-apple-darwin`，Intel 机器要实测 |
| **系统版本** | python-build-standalone 和各个二进制包要求 macOS 11 及以上 | 对方机器低于 11 的话，不能用这个方案 |
| **Gatekeeper** | 没有付费开发者账号，没法公证。通过网络、AirDrop 拷过去的 DMG 会被标记隔离，打开时提示「无法验证开发者」或「已损坏」 | 对方第一次打开时：系统设置 → 隐私与安全性 → 「仍要打开」；或者执行 `xattr -dr com.apple.quarantine /Applications/WeiboChatDesk.app`。用 U 盘拷贝一般不会被标记隔离 |
| **扫码要用浏览器** | Playwright 驱动的是**本机已安装的** Edge 或 Chrome，不会自己下载浏览器 | 对方机器要装有 Edge 或 Chrome（`weibologin._launch` 依次尝试 msedge、chrome、chromium） |
| **通知** | 用 osascript 发送；第一次会请求「脚本编辑器」的通知权限 | 允许即可 |
| **睡眠断线** | 合盖或闲置睡眠时收不到实时消息，醒来后会自动补抓（见 README 第二节第 5 条） | 可选：服务运行时用 `caffeinate -i` 阻止闲置睡眠 |
| **中间证书过期** | `ca-bundle.pem` 里的中间证书 **2032-12-14** 到期 | 到期前重新生成，然后重新打包 |
| **端口** | 默认 8766 | 冲突时改 `~/Library/Application Support/WeiboChatDesk/config.json` 里的 `port` |
| **同一账号两台机器同时登录** | 两台机器各自连接实时推送、各自续签，理论上可以共存，**没有实测过** | 建议对方机器自己扫码登录，**不要拷贝 `weibo_state.json`**（里面是能长期登录的根令牌） |

---

## 七、对方机器的安装步骤（写进 DMG 里的 `安装说明.txt`）

1. 双击 `WeiboChatDesk-xxx.dmg`，把 `WeiboChatDesk` 拖进「应用程序」。
2. 打开「应用程序」里的 WeiboChatDesk。如果提示「无法验证开发者」：打开系统设置 → 隐私与安全性 → 点「仍要打开」。
3. 菜单栏出现图标后，点「首次配置…」：
   - 弹出的 Edge 窗口里用微博 App 扫码登录；
   - 在随后打开的终端窗口里，Cookie 那一步直接回车，然后选择要监控的群。
4. 点「启动服务」，再点「打开界面」。
5. 数据都在 `~/Library/Application Support/WeiboChatDesk/`，升级时直接用新的 `.app` 替换即可，数据不受影响。

### 可选：把这台机器的历史数据搬过去

只需要搬消息记录时才做；一般让对方机器从头开始收即可（保留期本来就只有 5 天）。

1. 本机先在菜单栏停止服务，然后拷贝 `data/weibo_im.db`、`data/read_state.db`、`data/media/` 到对方的 `~/Library/Application Support/WeiboChatDesk/data/`。
2. **数据库里存的是图片的绝对路径**（迁移到 GitHub 目录时就遇到过），要把路径前缀改成新位置：
   ```sql
   UPDATE messages    SET media_local_path = replace(media_local_path, '<旧 data/media 绝对路径>', '<新 data/media 绝对路径>');
   UPDATE media_files SET local_path       = replace(local_path,       '<旧前缀>', '<新前缀>');
   ```
   （列名已按当前表结构核对：`messages.media_local_path`、`media_files.local_path`。）
3. 不要拷贝 `config.json` 里的 Cookie 和 `data/auth/`：对方自己扫码登录。

---

## 八、验收清单

在一台**没装过 Python 和 uv 的** Mac 上（或者新建一个 macOS 用户来模拟）：

- [ ] 打开 DMG，拖进「应用程序」，能启动，菜单栏出现图标
- [ ] `.app` 里没有 `config.json`、`*.db`、`weibo_state.json`（`find WeiboChatDesk.app -name '*.db' -o -name 'config.json' -o -name 'weibo_state.json'` 结果为空）
- [ ] 首次配置：扫码登录成功，选群成功，`config.json` 权限是 600
- [ ] 启动服务后，`/api/status` 里实时连接状态是 connected（证明 CA 证书生效）
- [ ] 能收到新消息，图片下载到数据目录下，不在 `.app` 里
- [ ] 「立即续签 Cookie」成功
- [ ] 停止服务后再启动，端口能正常复用
- [ ] 用新的 `.app` 覆盖安装后，历史消息和登录态都还在
- [ ] 在本机开发环境（`.venv` 加项目目录，不设置 `WEIBOCHATDESK_HOME`）照常运行，测试全部通过

---

## 九、工作量估计

| 步骤 | 内容 | 预计 |
|---|---|---|
| 1 | `settings.py` 数据根目录、`menubar.py` 路径、相关脚本的 `ROOT`，加测试 | 半天 |
| 2 | 「首次配置」菜单项和向导接入 | 半天 |
| 3 | `build_dmg.sh`、launcher、安全检查 | 半天 |
| 4 | 在另一台机器上按验收清单实测和修复 | 半天到一天 |
