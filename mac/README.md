# 在 macOS 上运行 WeiboChatDesk https://github.com/jerrywang95/weiboChatDesk

原项目只提供 Windows 的 `.bat` 启动脚本。本目录记录让它在 Mac 上跑起来所做的修复，
以及一个菜单栏启动器。问题 1–3 没有修改项目源码；问题 4（时间显示改为北京时间）
修改了 `frontend/app.js` 和两个测试文件。

---

## 一、日常使用（菜单栏启动器）

双击 **`mac/WeiboChatDesk.app`**，屏幕右上角菜单栏出现「微博 ○」，点开即可操作：

| 菜单项 | 作用 |
|---|---|
| 状态：… | 未运行 / 等待端口释放 / 启动中 / 运行中 · 实时推送已连接 / 已退出（代码 N） |
| 启动服务 | 拉起后台服务，服务会自动打开浏览器；端口未释放时自动等待（最长 90 秒） |
| 停止服务 | 发送 Ctrl+C 信号，让服务正常收尾 |
| 打开界面 | 浏览器打开 `http://127.0.0.1:8766/` |
| 查看日志 | 用「控制台」打开 `data/logs/server.log` |
| 退出（并停止服务） | 先停服务，再退出菜单栏图标 |

图标含义：

- `●` 运行中，实时推送已连接
- `◑` 运行中，但实时推送未连接（状态行会显示错误原因）
- `◐` 正在启动 / 停止 / 等待端口
- `○` 未运行

使用建议：

- **放进程序坞或「应用程序」**：按住 `⌘⌥` 拖动，放一个替身。不要直接移动 `.app` 本身，
  它靠自身位置（`<项目>/mac/WeiboChatDesk.app`）找到项目目录。
- **开机自动运行**：系统设置 → 通用 → 登录项，添加 `WeiboChatDesk.app`。
- 启动器本身不自动启动服务，需要手动点「启动服务」。

---

## 二、遇到的问题与修复

### 1. 本机 Python 版本过低

- **现象**：系统 Python 为 3.9.7，项目要求 3.10+；且缺少 `websocket-client` 等依赖，
  部分测试无法导入。
- **修复**：用 `uv` 建独立虚拟环境（自动下载 Python 3.12，不影响系统 Python）：

  ```bash
  cd WeiboChatDesk-main
  uv venv --python 3.12 .venv
  uv pip install --python .venv/bin/python -r requirements.txt
  uv pip install --python .venv/bin/python rumps     # 仅菜单栏启动器需要
  ```

### 2. 实时推送连不上：`SSL: CERTIFICATE_VERIFY_FAILED`

- **现象**：服务能启动、历史补抓正常，但 `/api/status` 中 `live.state = error`，日志反复出现：

  ```
  live loop error: SSLCertVerificationError: [SSL: CERTIFICATE_VERIFY_FAILED]
  certificate verify failed: unable to get local issuer certificate
  ```

- **根因**：实时推送服务器 `web.im.weibo.com` 在 TLS 握手时**只下发了站点证书，
  漏发了中间证书**（`GeoTrust G2 TLS CN RSA4096 SHA256 2022 CA1`）。
  - 浏览器会按证书里的 AIA 地址自动补全中间证书；Windows 会缓存见过的中间证书，
    所以原作者在 Windows 上没遇到。
  - Python / OpenSSL 不做自动补全，因此校验失败。
  - HTTP 补抓不受影响，因为它访问的 `api.weibo.com` 证书链是完整的。
  - 单纯设置 `SSL_CERT_FILE` 指向 certifi **无效**，因为缺的不是根证书。
- **修复**：下载缺失的中间证书，与 certifi 根证书合并成一个 CA 文件，启动时用
  `SSL_CERT_FILE` 指定。**证书校验始终开启**，没有用 `tls_verify: false` 绕过。

  ```bash
  mkdir -p data/certs
  curl -sS -o data/certs/geotrust_g2_cn.crt \
    http://cacerts.digicert.cn/GeoTrustG2TLSCNRSA4096SHA2562022CA1.crt
  openssl x509 -inform DER -in data/certs/geotrust_g2_cn.crt -out data/certs/geotrust_g2_cn.pem
  cat "$(.venv/bin/python -m certifi)" data/certs/geotrust_g2_cn.pem > data/certs/ca-bundle.pem
  ```

  - 中间证书虽然经 http 下载，但它由 `DigiCert Global Root G2` 签发，而这个根证书本就在
    certifi 中；OpenSSL 会验证整条链，被篡改的证书无法通过校验。
  - 中间证书有效期至 **2032-12-14**。

  验证命令（输出 `verify OK` 即可）：

  ```bash
  .venv/bin/python -c "
  import ssl,socket
  ctx=ssl.create_default_context(cafile='data/certs/ca-bundle.pem')
  s=ctx.wrap_socket(socket.create_connection(('web.im.weibo.com',443)),server_hostname='web.im.weibo.com')
  print('verify OK', s.version())"
  ```

### 3. 重启后误报「端口 8766 已被占用」

- **现象**：停止服务后立刻再启动，报端口占用，但 `lsof` 查不到任何进程在监听。
- **根因**：旧进程的连接处于 TCP `TIME_WAIT` 状态（实测约 40 秒）。项目的启动预检
  `backend/main.py: probe_bind()` 绑定时没有设置 `SO_REUSEADDR`，在 macOS 上会把这种状态
  判成「被占用」。uvicorn 自己绑定时会设置这个选项，所以真正启动并不会冲突，只是预检过严。
- **处理**：没有改源码。菜单栏启动器在启动前按同样的方式探测端口，等端口能绑定后再启动；
  手动启动时，等几十秒再试即可。

### 4. 消息时间按本机时区显示（纽约时间），而不是北京时间

- **现象**：系统时区为 `America/New_York`，消息右侧的时间比北京时间慢 13 小时；凌晨的消息
  会被分到前一天的日期分隔线下。
- **根因**：前后端用的时区不一致。

  | 位置 | 时区 |
  |---|---|
  | 后端 `backend/store.py`（`TZ = timezone(timedelta(hours=8))`）：按日期跳转、统计 | 固定东八区 |
  | 前端搜索日期过滤（`new Date(from + "T00:00:00+08:00")`） | 固定东八区 |
  | **前端时间显示与按天分组**（`getHours()` / `getDate()` 等） | **浏览器本地时区** |

  原作者在国内，本地时区就是东八区，所以看不出差别；换到其他时区就错开了。
- **修复**（`frontend/app.js`）：新增 `bjDate(ts)`，返回 `new Date(ts + 8 小时)`，之后统一用
  `getUTC*` 读取字段。中国没有夏令时，所以这种换算是精确的。以下位置全部改为北京时间：

  | 函数 / 位置 | 影响 |
  |---|---|
  | `fmtTime` / `fmtTimeSec` | 消息右侧时间 |
  | `dayKey` | 按天分组、日期分隔线切在哪里 |
  | `fmtDay` | 分隔线文字「今天 · 12月3日 星期四」 |
  | `fmtShort` | 左侧群列表的时间、「昨天」 |
  | `fullTime` / `fullTimeSec` | 悬停显示的完整时间、撤回记录时间 |
  | `pubTimeText` | 微博卡片发布时间；另外把 m.weibo.cn 返回的 `"YYYY-MM-DD HH:MM:SS"` 改为按东八区解析（原来按本机时区解析，也是 bug） |
  | `dayStartMs` | 合并双栏中日期分隔线的位置（北京时间当天 00:00） |
  | 长截图 `dayTxt`、`shareFname` | 长截图里的日期范围、导出文件名 |

  只改 `fmtTime` 是不够的：那样凌晨 01:00 的消息会显示在前一天的分隔线下，日期和时间互相矛盾，
  所以按天分组和日期分隔线必须一起改。
- **测试**：
  - `tests/pubtime.test.js`：改动前在 `TZ=America/New_York` 下就会失败（13:06 显示成 01:06）。
    新增 8 条用例，覆盖消息时间、凌晨消息不串到前一天、北京午夜切日、分隔线的日期与星期、
    `dayStartMs`、m.weibo.cn 的凌晨时间。
  - `tests/frontend_scope.test.js`：这个测试把函数单独抽出来运行，所以要把 `bjDate`
    加进抽取列表，否则会报 `bjDate is not defined`。
  - 结果：`pubtime` 在纽约、上海、UTC、奥克兰四个时区下全部通过；`frontend_scope`
    44/44 通过；`card_video_click` 13/13 通过。

  ```bash
  TZ=America/New_York node tests/pubtime.test.js
  TZ=America/New_York node tests/frontend_scope.test.js
  ```

- **生效**：只改了前端，服务不用重启，浏览器按 `⌘⇧R` 强制刷新即可。
- **注意**：这次改的是项目源码。以后如果用上游的新版本覆盖 `frontend/app.js`，这处修复会丢失，
  需要重新应用（上游没修的话）。

---

## 三、命令行启动（不用菜单栏时）

```bash
cd WeiboChatDesk-main

# 正式版（需要先运行过配置向导，生成 config.json）
SSL_CERT_FILE="$PWD/data/certs/ca-bundle.pem" \
WEIBOCHATDESK_CONFIG="$PWD/config.json" \
.venv/bin/python -m backend.main          # → http://127.0.0.1:8766/ ，Ctrl+C 停止

# 首次配置 / 更新 Cookie / 换群（对应 setup.bat，交互式，需在终端运行）
.venv/bin/python scripts/first_setup.py

# 演示版（无需账号、不联网）
.venv/bin/python scripts/make_demo_db.py   # 只需一次
WEIBOCHATDESK_DEMO=1 .venv/bin/python -m backend.main   # → http://127.0.0.1:8799/
```

| Windows 脚本 | Mac 等价操作 |
|---|---|
| `setup.bat` | `.venv/bin/python scripts/first_setup.py` |
| `start.bat` | 菜单栏启动器，或上面的正式版命令 |
| `demo.bat` | 上面的演示版命令 |

---

## 四、排查

| 现象 | 处理 |
|---|---|
| 状态显示「已退出（代码 N）」 | 点「查看日志」看 `data/logs/server.log` 末尾的错误 |
| 图标为 `◑`，错误含 `CERTIFICATE_VERIFY_FAILED` | `data/certs/ca-bundle.pem` 缺失，或微博更换了证书；按第二节第 2 条重新生成（用 `openssl s_client -connect web.im.weibo.com:443 -servername web.im.weibo.com` 看当前签发者，再用 `openssl x509 -noout -ext authorityInfoAccess` 取新的下载地址） |
| 图标为 `◑`，错误与 Cookie 相关 | Cookie 过期，重跑配置向导更新 |
| 长时间停在「等待端口释放」 | 有别的程序真的占用了 8766：`lsof -nP -iTCP:8766 -sTCP:LISTEN`；或改 `config.json` 的 `port` |
| 双击 `.app` 没反应 | 确认 `.venv` 存在且装了 `rumps`；终端运行 `.venv/bin/python mac/menubar.py` 查看报错 |

**补抓与官方未读**：每次启动，如果上次补抓没完成，会从断点继续往更早补，每次最多 20 页
（约 1000 条），日志显示 `status=partial`。补抓走的是历史接口，**可能把该群在微博官方
客户端里标成已读**。不希望这样可以把 `config.json` 的 `catchup_mode` 改成 `off`。

---

## 五、本目录与相关文件

| 路径 | 说明 |
|---|---|
| `mac/README.md` | 本文档 |
| `mac/menubar.py` | 菜单栏启动器（rumps），以子进程方式运行 `backend.main` |
| `mac/WeiboChatDesk.app` | 双击用外壳（`LSUIElement`，不占程序坞），内部调用 `menubar.py` |
| `.venv/` | Python 3.12 虚拟环境 |
| `data/certs/ca-bundle.pem` | certifi 根证书 + 微博缺失的中间证书 |
| `data/logs/server.log` | 菜单栏启动的服务日志（持续追加） |
| `config.json` | 含微博 Cookie，权限 `600`，**不要分享** |
| `frontend/app.js` | **已修改**：时间显示与按天分组改为北京时间（见第二节第 4 条） |
| `tests/pubtime.test.js` | **已修改**：新增北京时间显示的用例 |
| `tests/frontend_scope.test.js` | **已修改**：函数抽取列表里加了 `bjDate` |
