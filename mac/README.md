# 在 macOS 上运行 WeiboChatDesk https://github.com/jerrywang95/weiboChatDesk

原项目只提供 Windows 的 `.bat` 启动脚本。本目录记录让它在 Mac 上跑起来所做的修复，
以及菜单栏启动器、滚动保留（只留最近 N 天）、Cookie 主站扫码 + 自动续签。问题 1–3 没有修改
项目源码；问题 4（北京时间）、第三节（滚动保留）、第四节（Cookie 续签）修改了项目源码，
改动清单见第八节。

代码与运行目录：`/Users/liuxue/Documents/GitHub/WeiboChatDesk`（分支 `mac-support`）。

---

## 一、日常使用（菜单栏启动器）

双击 **`mac/WeiboChatDesk.app`**，屏幕右上角菜单栏出现「微博 ○」，点开即可操作：

| 菜单项 | 作用 |
|---|---|
| 状态：… | 未运行 / 等待端口释放 / 启动中 / 运行中 · 实时推送已连接 / 已退出（代码 N） |
| 启动服务 | 拉起后台服务，服务会自动打开浏览器（装了 Edge 就用 Edge）；端口未释放时自动等待（最长 90 秒） |
| 停止服务 | 发送 Ctrl+C 信号，让服务正常收尾 |
| 打开界面 | 用 **Edge** 打开 `http://127.0.0.1:8766/`；没装 Edge 就用系统默认浏览器 |
| 扫码登录… | 弹出浏览器窗口，用微博 App 扫码，保存长期登录态（见第四节） |
| 立即续签 Cookie | 用保存的登录态马上续签一次 |
| 粘贴新 Cookie… | 兜底：弹窗粘贴 Cookie，验证通过才保存；不用重启，实时连接会立即重连 |
| 查看日志 | 用「控制台」打开 `data/logs/server.log` |
| 退出（并停止服务） | 先停服务，再退出菜单栏图标 |

图标含义：

- `●` 运行中，实时推送已连接
- `⚠` Cookie 已过期（正在自动续签），或需要扫码登录；同时弹系统通知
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
  cd /Users/liuxue/Documents/GitHub/WeiboChatDesk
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

### 5. 停机补抓后页面中间缺一段（数据其实在库里）

- **现象**（2026-12-08）：Mac 夜里睡眠，服务停了约 15 小时。早上重启后补抓了 370 条，
  但页面上昨天 18:30 之后直接跳到今天 05:00，中间那段没显示，刷新页面后才出来。
- **原因**：页面先加载（只拿到截至 18:30 的消息），2 秒后补抓开始，按「从新往旧」
  一页 50 条通过实时通道推给页面。前端收到推送后**一律接在列表末尾**，所以较旧的页
  排到了较新的页后面。补抓结束后虽然会再核对一次窗口（`resyncWindow`），但这些消息
  已经在列表里了，被当成「不缺」，不会再排序。
- **修复**（`frontend/app.js`）：
  - 新增 `cmpMsg`（按时间、id 比较）和 `canAppend`（这批能否直接接在末尾：整批升序且
    不早于当前最后一条）。
  - 实时推送如果不能直接追加，就调用 `mergeIntoWindow` 按时间插回列表并重绘，保持视口位置
    （这段归并、重绘代码原来写在 `resyncWindow` 里，现在两处共用）。
  - 群列表预览只在推来的消息比现有预览更新时才更新，补抓的旧页不再覆盖它。
  - 非当前群的缓存在乱序时也会重新排序。
- **测试**：新增 `tests/push_order.test.js`（9 项，按这次的实际时间线构造）；
  `tests/frontend_scope.test.js` 里 `resyncWindow` 用例的抽取列表加了 `cmpMsg`、`mergeIntoWindow`，44/44 通过。

  ```bash
  node tests/push_order.test.js
  ```

---

## 三、滚动保留：只留最近 N 天

日常只看最近几天的消息，不需要完整归档。原项目不清理任何数据（实测 10 天 664MB），
而且第一次启动时补抓边界为 0（空库），之后每次重启都会继续往更早补 20 页，
**重启越多存得越久**。

### 配置（`config.json`，不提交）

```json
"retention_days": 5,      // 0=全部保留（原行为）；5=保留北京时间今天在内的最近 5 天
"image_max_side": 2560,   // 0=不压缩；>0 时把长边超过它的 JPEG 原图缩小
"image_quality": 85
```

三项默认值都是关闭的，不加这几行就和原项目行为一致。修改后需要重启服务才生效。

### 做了什么

| 时机 | 动作 |
|---|---|
| 补抓（启动 / 断线重连 / 手动同步） | 早于保留期起点的消息**不入库**；翻到起点就算补完，不再往更早翻 |
| 新图片下载完成后 | JPEG 长边超过 `image_max_side`（或大于 512KB）就缩小并覆盖原文件；至少省 10% 才替换，避免已压缩过的图每天被反复有损重编码；PNG、GIF 和小图不处理 |
| 启动 90 秒后一次，之后**每天北京时间 10:00** | 删除早于起点的消息、对应的原图和文件、过期缓存；按剩余消息重算成员统计；VACUUM 回收数据库空间；压缩剩余的大 JPEG；日志超过 10MB 截断到最后 2MB |

安全约束：
- 只删除 `media_root` 和 `cache` 目录下的文件。
- 同一个文件如果还被保留期内的消息引用，就不删除。
- 先删数据库记录、再删文件：中途失败最多留下孤立文件，不会出现破图。
- 演示模式下不运行。

### 手动执行

```bash
.venv/bin/python scripts/storage_clean.py --dry-run   # 只统计会删除什么
.venv/bin/python scripts/storage_clean.py             # 真正执行
.venv/bin/python scripts/storage_clean.py --days 3    # 临时按 3 天执行
```

当前占用可以通过 `http://127.0.0.1:8766/api/storage` 查看（各部分大小、保留起点、上次清理结果、
距下次清理的秒数）。

### 首次执行结果（2026-12-03）

| | 清理前 | 清理后 |
|---|---|---|
| 消息 | 5823 条（11-24 ～ 12-03） | 2299 条（11-29 ～ 12-03） |
| 原图和文件 | 564MB | 100MB（删除 282 个 339MB，压缩 59 张省 123MB） |
| 数据库 | 25MB | 7.4MB |
| `data/` 合计 | **664MB** | **189MB** |

剩下 79MB 是图片缓存，都是 12-02 之后生成的，过了保留期会在每天 10:00 自动清掉。
按每天约 60MB 媒体计算，压缩后稳定占用大约在 150–250MB。

### 副作用

- 删除的消息和原图**无法恢复**，微博那边的原图也可能已经过期。
- 引用了已删除消息的回复，引用块里会显示找不到原消息。
- 搜索和按日期跳转只能用在保留期内。

### 测试

`tests/test_retention.py`（11 项）覆盖：北京时间起点计算、预演不删除、删除范围、共享文件不删、
`media_root` 以外的文件不删、缓存按时间清理、成员统计重算、全文索引同步、演示模式不运行、
补抓在起点停止且不再往前翻、关闭保留时补抓行为不变、JPEG 压缩、已压缩过的图不反复重新编码、PNG 和小图不处理。

```bash
.venv/bin/python -m unittest tests.test_retention -v
```

全量测试 237 项，235 项通过。失败的 2 项（`test_file_messages` 的文件名显示）在未修改的代码上
同样失败，原因是测试里写死了 Windows 路径（`C:\m\files\...`），属于项目原有问题。

---

## 四、Cookie 过期：主站扫码 + 自动续签

### 问题

群聊接口（`api.weibo.com`）没有独立的 token，用的就是浏览器 Cookie（`SUB` 等）。之前的
Cookie 是从浏览器里复制的，工具和 Edge 实际上**共用同一个登录会话**（实测两边的 `SUB` 完全相同）。
Edge 那边一续期或重新登录，工具手里那份就会失效（错误码 21301），有一份只用了约 4 小时就失效了。

### 方案

给工具一个**独立的登录会话**：在微博主站扫码登录，保存长期凭证，之后自动续签。

1. **一次性扫码**：Playwright 驱动本机 Edge 打开 `weibo.com` 登录页，用微博 App 扫码。登录成功后，
   完整登录态（含 `passport.weibo.com` 下的根令牌 `SRT`/`SRF`）保存为 Playwright
   `storage_state`，存在 `data/auth/weibo_state.json`（权限 600，已被 gitignore）。
2. **取群聊 Cookie**：从登录态里挑出会发给 `api.weibo.com` 的 Cookie（`SUB`/`SUBP`/`ALF`/`SCF` 等），
   验证后写入数据库。
3. **自动续签**：无界面加载登录态，**先删掉旧的 `SUB`/`SUBP`** 再打开主站，主站会用根令牌重新签发。
   续签时根令牌也会一起刷新，所以正常情况下**不用再扫码**。
4. **根令牌也失效时**：菜单栏显示 `⚠ 需要扫码登录`，重新扫一次即可。

### 实测结果（2026-12-03）

| 凭证 | 有效期 |
|---|---|
| `SUB` / `SUBP`（`.weibo.com`，群聊用） | **1 年**（到 2027-12-03） |
| `SRT` / `SRF`（`passport.weibo.com`，根令牌） | 约 13 个月（到 2028-01-07），**每次续签都会刷新** |
| `ALF` | 30 天，每次续签都会刷新 |

- 群聊接口认主站签发的 `SUB` ✅
- 删掉 `SUB` 后无界面续签，拿到了新的 `SUB` ✅
- 续签后旧的 `SUB` 依然有效，正在跑的服务不会被挤下线 ✅
- 和日常使用的 Edge 互不影响：Playwright 用的是临时配置，不读也不改 Edge 里的 Cookie，不碰钥匙串 ✅

### 配置（`config.json`，不提交）

```json
"cookie_auto_renew": true     // 默认 false（原行为）；开启前需要先扫码登录一次
```

### 看门狗（服务内的后台任务）

| 时机 | 动作 |
|---|---|
| 每 12 小时 | 检查 Cookie 写入了多久，**满 5 天就续签**（没有写入时间记录时也续签一次） |
| 实时连接报 Cookie 过期 | 立即续签，失败的话每 30 分钟重试；菜单栏显示 `⚠` 并弹通知 |
| 续签成功 | 验证后写库，实时连接**立即重连**，重连后自动补抓断线期间的消息 |
| 根令牌失效 | 状态记为 `need_login`，菜单栏显示 `⚠ 需要扫码登录` |

### 使用

菜单栏：

| 菜单项 | 作用 |
|---|---|
| 扫码登录… | 弹出浏览器窗口扫码（服务没在跑也能用）；成功后写库，服务在跑的话会让实时连接立即重连 |
| 立即续签 Cookie | 马上用保存的登录态续签一次，弹窗显示结果 |
| 粘贴新 Cookie… | 兜底：手动粘贴 Cookie，验证通过才保存 |

命令行：

```bash
.venv/bin/python scripts/renew_cookie.py --login     # 扫码登录
.venv/bin/python scripts/renew_cookie.py --renew     # 手动续签
.venv/bin/python scripts/renew_cookie.py --status    # 查看各凭证的过期时间
```

根令牌失效需要重新扫码时，建议先备份旧的登录态：
`cp data/auth/weibo_state.json data/auth/weibo_state.json.bak`。

### 安全约束

- **先验证再写入**：用 `query_primary_info` 验证，网络错误自动重试 2 次；验证失败就保留原 Cookie。
- **账号绑定**：第一次写入时会记下 uid（`config` 表的 `cookie_uid`），之后**其他账号的 Cookie 一律拒绝写入**。
- 根令牌只保存在 `data/auth/weibo_state.json` 里，**不会写进群聊 Cookie**，也不会出现在日志和接口返回里。
- `/api/cookie` 的 GET 只返回状态（有没有登录态、根令牌什么时候过期、Cookie 用了几天、上次结果），
  不返回 Cookie 内容；三个 POST 接口拒绝跨站请求（检查 Origin）。
- 当前 Cookie 如果来自 `cookie_env_path` 外置文件，不会覆盖它。

### 依赖

`playwright`（Python 包）。直接驱动本机已安装的 **Edge**，没有 Edge 时依次尝试 Chrome 和
Playwright 自带的 Chromium，**不需要** `playwright install`。国内网络装 `pypi.org` 的包很慢，可以用镜像：

```bash
uv pip install --python .venv/bin/python -i https://pypi.tuna.tsinghua.edu.cn/simple playwright
```

### 测试

`tests/test_cookiesync.py`（16 项）覆盖：Cookie 域名匹配；根令牌和其他域的 Cookie 不进群聊 Cookie；
访客 `SUB` 不算登录；诊断输出不含 Cookie 值；读取根令牌过期时间；写库时绑定账号并记录写入时间，
换账号会被拒绝；无效 Cookie 或网络错误时保留原 Cookie；外置 Cookie 文件不被覆盖；没有登录态或根令牌失效时
状态为 `need_login`；续签成功会写库；浏览器启动失败记为 `error` 而不是 `need_login`；看门狗的
续签判断（5 天、12 小时、过期优先、限频）；跨站 POST 返回 403；GET 不返回 Cookie；更新或续签后唤醒实时连接。

Playwright 的扫码和续签本身已经人工实测（见上面的实测结果）。

### 被否掉的方案

一开始做的是「从 Edge 读取 Cookie 同步」（`browser_cookie3`）。问题有两个：工具和 Edge 仍然共用同一个会话；
而且读取需要在钥匙串里对「Microsoft Edge Safe Storage」点「始终允许」，这样任何程序都能静默解密
Edge 的全部 Cookie 和保存的密码。所以放弃了这个方案，相关代码已删除。如果之前点过「始终允许」，可以在
「钥匙串访问」→「Microsoft Edge Safe Storage」→「访问控制」里把 `security` 删掉。

---

## 五、命令行启动（不用菜单栏时）

```bash
cd /Users/liuxue/Documents/GitHub/WeiboChatDesk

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

## 六、排查

| 现象 | 处理 |
|---|---|
| 状态显示「已退出（代码 N）」 | 点「查看日志」看 `data/logs/server.log` 末尾的错误 |
| 图标为 `◑`，错误含 `CERTIFICATE_VERIFY_FAILED` | `data/certs/ca-bundle.pem` 缺失，或微博更换了证书；按第二节第 2 条重新生成（用 `openssl s_client -connect web.im.weibo.com:443 -servername web.im.weibo.com` 看当前签发者，再用 `openssl x509 -noout -ext authorityInfoAccess` 取新的下载地址） |
| 图标 `⚠`，状态「Cookie 已过期 · 正在自动续签」 | 等一下，或点「立即续签 Cookie」查看原因 |
| 图标 `⚠`，状态「需要扫码登录」 | 根令牌失效了：先备份 `data/auth/weibo_state.json`，再点「扫码登录…」 |
| 提示「属于另一个账号」 | 扫码用的不是归档账号。确实要换账号的话，重跑配置向导 |
| 续签提示找不到可用的浏览器 | 本机没有 Edge 或 Chrome；装一个，或执行 `.venv/bin/python -m playwright install chromium` |
| 长时间停在「等待端口释放」 | 有别的程序真的占用了 8766：`lsof -nP -iTCP:8766 -sTCP:LISTEN`；或改 `config.json` 的 `port` |
| 双击 `.app` 没反应 | 确认 `.venv` 存在且装了 `rumps`；终端运行 `.venv/bin/python mac/menubar.py` 查看报错 |
| 换了目录后图片走在线加载 / 清理时文件数为 0 | 数据库里存的是媒体文件的**绝对路径**，搬目录后要改前缀，见下方「搬迁目录」 |

**补抓与官方未读**：如果上次补抓没完成，每次启动会从断点继续往更早补，每次最多 20 页
（约 1000 条），日志显示 `status=partial`。开启 `retention_days` 后，翻到保留期起点就停止。
补抓走的是历史接口，**可能把该群在微博官方客户端里标成已读**。不希望这样可以把
`config.json` 的 `catchup_mode` 改成 `off`。

**搬迁目录**：`data/` 和 `config.json` 可以直接复制，`.venv` 需要用 uv 重建（里面有绝对路径）。
数据库里 `messages.media_local_path` 和 `media_files.local_path` 存的是绝对路径，复制后要改前缀
（先停服务）：

```bash
.venv/bin/python - <<'PY'
import sqlite3
OLD = "/旧目录/data/media/"
NEW = "/新目录/data/media/"
c = sqlite3.connect("data/weibo_im.db")
for t, col in (("messages", "media_local_path"), ("media_files", "local_path")):
    print(t, c.execute(f"UPDATE {t} SET {col}=?||substr({col},?) WHERE substr({col},1,?)=?",
                       (NEW, len(OLD) + 1, len(OLD), OLD)).rowcount)
c.commit()
PY
```

---

## 七、本目录与相关文件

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
| `backend/cookiesync.py`、`backend/weibologin.py` 等 | **已修改/新增**：Cookie 扫码登录与自动续签（见第四节） |
| `data/auth/weibo_state.json` | 主站登录态（含根令牌），权限 `600`，**不要分享** |

---

## 八、对项目源码的改动清单

合并上游新版本时，需要关注以下文件：

| 文件 | 改动 | 对应章节 |
|---|---|---|
| `frontend/app.js` | 新增 `bjDate`；时间显示和按天分组改为北京时间 | 二.4 |
| `tests/pubtime.test.js` / `tests/frontend_scope.test.js` | 北京时间用例；抽取列表加 `bjDate` | 二.4 |
| `frontend/app.js` | 新增 `cmpMsg` / `canAppend` / `mergeIntoWindow`：乱序推送按时间插回，不接在末尾 | 二.5 |
| `tests/push_order.test.js`（新） / `tests/frontend_scope.test.js` | 推送顺序用例；`resyncWindow` 抽取列表加 `cmpMsg`、`mergeIntoWindow` | 二.5 |
| `frontend/index.html` / `style.css` / `app.js` | 消息列表顶部浮动日期（`#day-float`）：显示已滚出顶部的最后一条日期分隔对应的日期，分隔本身还在屏幕上时隐藏；日期分隔加了 `data-ts`；合并双栏不显示（各栏本来就有吸顶日期）；页面缺这个元素时脚本自己补上 | — |
| `backend/store.py` / `main.py` / `frontend/app.js` / `style.css` | 「图片」引用可点击：微博引用图片时只复制「图片」两个字，原来少于 4 个字的引用一律不反查。现在前端把被回复人（本层作者，或回复正文开头的 @名字）作为 `to` 传给 `/api/quote_resolve`，后端取这个人 1 天内最近的一张图片（没有被回复人就不猜）；引用里的 🖼 换成缩略图，点击看大图，↩ 跳到原消息。测试见 `tests/test_quote_resolve.py` 的 `ImageQuoteTest` | — |
| `backend/store.py` / `main.py` / `frontend/app.js` / `style.css` | 「微博」引用可点击：① 网页版发的引用在 `raw_json` 的 `annotations.source_msg_id` 里带被引用消息的 mid，`enrich_row` 下发为 `quote_src`，反查时直接按 mid 精确定位（对文字引用同样生效，只用于最外层）；② 手机端发的不带，按被回复人找其 1 天内最近的微博分享（`media_type=14`），没有被回复人不猜。定位后「📰 微博」后面显示「作者：正文」，点击打开那条微博。测试见 `WeiboQuoteTest` | — |
| `frontend/app.js` / `style.css` | 定位不了的「图片」引用（没有 mid、没有被回复人，或按被回复人没找到）也能点：灯箱里列出引用前 30 分钟群里的图片（最近的在前，最多 20 张），底部写「可能引用的图片 · 谁 几点」。实测引用的往往不是最近那张，所以不自动选、交给人翻。定位不了的「微博」引用同理：弹出引用前 1 小时群里分享过的微博（最多 8 条，「作者：正文 · 谁分享于几点」），点哪条打开哪条 | — |
| `backend/main.py` / `frontend/app.js` | 本地 HTML 文件用系统浏览器打开原文件：`/media/files/` 下的 HTML 预览带沙箱 CSP（禁脚本），交互页面不能用。新增 `POST /api/open_local`，只允许媒体目录内已下载的 `.html/.htm`（`open` 遇到 `.app/.command` 会直接执行），拒绝跨站请求；有 Edge 用 Edge。前端点本地 HTML 卡片时调用它，⌘+点击仍走沙箱预览，失败时退回预览。测试见 `tests/test_open_local.py` | — |
| `backend/main.py` | 首页 `/` 也加 `Cache-Control: no-cache`。之前只有 `/assets/*` 有，浏览器会继续用缓存的旧 `index.html`，配上新 `app.js` 在初始化时报错，症状是左下角一直显示「连接中…」 | — |
| `backend/retention.py`（新） | 保留期起点、清理、压缩、占用统计 | 三 |
| `backend/settings.py` | 新增 `retention_days` / `image_max_side` / `image_quality`，默认关闭 | 三 |
| `backend/pipeline.py` | 补抓过滤过期消息、翻到起点停止（只在 `retention_days > 0` 时生效） | 三 |
| `backend/main.py` | 每天 10:00 的清理任务（`RETENTION_HOUR_BJ`）；注入下载后压缩；`/api/storage` | 三 |
| `weibo_im/media.py` | 新增 `POST_DOWNLOAD_IMAGE` 回调（默认 None，不影响原行为） | 三 |
| `scripts/storage_clean.py`（新） | 命令行清理 | 三 |
| `tests/test_retention.py`（新） | 保留期测试 | 三 |
| `backend/cookiesync.py`（新） | 验证写库、账号绑定、写入时间；`renew_now` 续签流程 | 四 |
| `backend/weibologin.py`（新） | Playwright 扫码登录、无界面续签、挑出群聊 Cookie | 四 |
| `scripts/renew_cookie.py`（新） | 命令行扫码 / 续签 / 查看状态 | 四 |
| `backend/live.py` | 新增 `wake` 事件：更新 Cookie 后跳过退避等待，立即重连 | 四 |
| `backend/main.py` | 续签看门狗（12 小时 / 满 5 天 / 过期时）；`/api/cookie`、`/api/cookie/renew`、`/api/cookie/reload` | 四 |
| `backend/settings.py` | 新增 `cookie_auto_renew`，默认 false | 四 |
| `mac/menubar.py` | 过期或需要扫码时显示 `⚠` 并通知；「扫码登录…」「立即续签」「粘贴新 Cookie…」；通知改用 osascript；打开界面优先用 Edge（启动时设置 `BROWSER` 环境变量，服务自动打开的浏览器也是 Edge） | 一、四 |
| `requirements.txt` | 新增 `playwright` | 四 |
| `tests/test_cookiesync.py`（新） | Cookie 写库 / 续签测试 | 四 |
