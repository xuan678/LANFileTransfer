# LanChat · 局域网聊天与文件传输

同一个局域网内，**无需安装任何客户端**：服务启动后（默认监听 80 端口），其他电脑、手机、平板直接用浏览器打开 `http://lanchat.local`（或 `http://本机局域网IP`），就能在一个类似聊天软件的界面里互发文本和文件。

- 后端：Python + FastAPI + WebSocket（实时文本、在线设备、系统通知）
- 前端：原生 HTML / CSS / JavaScript，无 Node.js、无构建步骤、无外部 CDN
- 文件：HTTP 上传（XHR 带进度）/ 流式落盘 / 点击下载；**图片、视频、音频在气泡内直接预览**（图片缩略图 + 灯箱、视频首帧缩略图 + 内联播放、音频播放器）
- 扫码加入：页面右上角**“扫码加入”按钮**与弹窗展示**可被手机相机直接识别的二维码**（局域网 IP 与 `lanchat.local` 域名可切换、可复制链接），交互式终端启动时也会打印二维码；侧栏不再放二维码卡片
- 地址：默认监听 HTTP 80 端口，`http://lanchat.local` / `http://本机局域网IP` 单域名免端口直接访问（80 被占用时自动降级为随机空闲端口，地址自动带端口）
- 域名：`python-zeroconf` 广播 `lanchat.local`（A 记录 + `_http._tcp.local.` 服务记录）
- 缓存：固定在工作目录的 `lanchat_cache/`，JSONL 追加写入、加锁、启动回放、一键清除并多端同步
- 打包：`build.bat` 一键构建校验，`package.bat` 通过 PyInstaller 生成单文件 `dist\LanChat.exe`（内嵌前端、图标、版本信息与 `qrcode` 运行时）

> 开发与验证环境：Windows 11、Python 3.13、PyInstaller 6.22、Edge（Chromium）。代码使用的都是跨平台 API，macOS / Linux 应可同样运行，但未在当前机器实测。

---

## 1. 项目目录结构

```text
LANFileTransfer/
├── server.py              # 后端：FastAPI、WebSocket、mDNS、缓存、文件上传下载、启动入口
├── build.bat              # 构建脚本：.venv + 依赖安装 + 语法检查 + 冒烟测试
├── package.bat            # 打包脚本：调用 packaging/build_exe.py 生成 exe
├── requirements.txt       # 运行依赖（含 qrcode 二维码生成）
├── requirements-dev.txt   # 测试依赖（httpx）
├── requirements-build.txt # 打包依赖（PyInstaller）
├── README.md
├── .gitignore
├── packaging/
│   ├── build_exe.py       # 跨平台打包驱动：依赖检查 -> 源码测试 -> PyInstaller -> exe 自检
│   ├── LanChat.spec       # PyInstaller 配置（单文件/目录模式、内嵌 static 与图标）
│   ├── make_icon.py       # 纯标准库生成 lanchat.ico（无需 Pillow）
│   ├── lanchat.ico        # Windows 图标（16~256px，7 个尺寸）
│   └── version_info.txt   # exe 文件属性/版本信息资源
├── static/
│   ├── index.html         # 页面结构 + 内联 SVG 图标库
│   ├── styles.css         # 响应式样式（桌面侧栏 / 移动端抽屉 / 弹窗 / Toast）
│   ├── app.js             # WebSocket 重连、消息渲染、队列上传、媒体预览、扫码弹窗、清除缓存
│   └── favicon.svg        # 浏览器标签页图标
├── tests/
│   └── test_smoke.py      # 端到端冒烟测试（真实子进程 + WebSocket + HTTP，可指向 exe）
├── dist/
│   └── LanChat.exe        # 打包产物（已忽略，可单独复制分发）
├── build/                 # PyInstaller 中间产物（已忽略，可删除）
└── lanchat_cache/         # 运行时自动生成（已在 .gitignore 中）
    ├── messages.jsonl     # 聊天记录，每行一条 JSON
    ├── uploads/           # 已上传文件
    └── .incoming/         # 上传中的临时分片，启动时自动清理残留
```

---

## 2. 快速开始

要求：Python 3.10+（已在 3.13 验证）、pip。

```bash
# 1. 进入项目目录并创建虚拟环境
python -m venv .venv

# 2. 激活虚拟环境
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# Windows CMD:
.venv\Scripts\activate.bat
# macOS / Linux:
source .venv/bin/activate

# 3. 安装依赖
pip install -r requirements.txt

# 4. 启动（在项目根目录执行，确保缓存位于项目下的 lanchat_cache/）
python server.py
```

如果 PyPI 访问较慢，可临时使用国内镜像：

```bash
pip install -r requirements.txt -i https://mirrors.aliyun.com/pypi/simple/
```

> 不想激活虚拟环境也可以直接运行：`.venv\Scripts\python.exe server.py`（Windows）或 `.venv/bin/python server.py`（macOS / Linux）。

### 启动日志示例

默认优先监听 HTTP 标准端口 **80**，这样 `http://lanchat.local`、`http://本机局域网IP`、`http://localhost` 都可以**不带端口**直接访问；如果 80 已被 IIS / 其他 Web 服务占用而无权限复用，会自动降级为系统分配的空闲端口，并在日志开头给出提示（此时访问地址会带上端口）。启动日志类似下面内容：

```text
========================================================================
  LanChat 局域网聊天与文件传输服务已启动
------------------------------------------------------------------------
  本机访问地址    : http://localhost
  局域网域名地址  : http://lanchat.local
  本机局域网 IP   : 192.168.1.2
  备用访问地址    : http://192.168.1.2
  mDNS 广播       : 已启用（lanchat.local -> 192.168.1.2；_http._tcp.local. 端口 80）
------------------------------------------------------------------------
  缓存目录        : D:\LANFileTransfer\lanchat_cache
  消息缓存文件    : D:\LANFileTransfer\lanchat_cache\messages.jsonl
  上传文件目录    : D:\LANFileTransfer\lanchat_cache\uploads
  历史回放        : 已启用，新设备连接时回放最近 500 条
  单文件上限      : 2.0 GB
========================================================================
```

- 当检测到可用的局域网 IP 且输出是交互式终端（TTY）时，启动日志的最后一个分隔区还会多出一段 **“扫码加入 : http://192.168.x.x”** 以及用半块字符实时生成的二维码；手机相机对准终端即可直接扫码打开。重定向日志、服务以非交互方式启动、或使用 `--no-console-qr` / `LANCHAT_CONSOLE_QR=0` 时不会打印。终端二维码内容与页面中“局域网 IP”二维码完全一致。
- 若 80 被占用而自动降级，日志开头会提示 `端口 80 不可用（…），已自动改用空闲端口 xxxxx`，3 个地址与二维码也会自动带 `:xxxxx`；需要固定端口时传 `--port 8080`，传 `--port 0` 则强制跳过 80 直接随机选空闲端口（与原行为一致）。

### 局域网内如何访问

| 场景 | 地址（监听 80 时） | 80 被占用降级后 |
| --- | --- | --- |
| 服务所在电脑自己访问 | `http://localhost` | `http://localhost:端口` |
| 其他设备首选（mDNS 可用时） | `http://lanchat.local` | `http://lanchat.local:端口` |
| mDNS 不可用时的兜底 | `http://本机局域网IP`（日志里的“备用访问地址”） | `http://本机局域网IP:端口` |

- 所有设备需连接到**同一个局域网 / Wi-Fi**（关闭路由器的“AP 隔离 / 访客网络隔离”，关闭设备上的 VPN 代理后再试）。
- 第一次启动时 Windows 防火墙可能弹窗：请允许 Python 在**专用网络**通信。局域网设备连不上时，先检查 Windows 防火墙是否放行 Python 的 TCP 监听端口（80 或降级后的端口）；使用 mDNS 域名时还需放行 UDP 5353。
- **端口**：程序先绑定监听 socket（默认优先 80，被占用时改为系统分配的空闲端口 `0`），再把同一个 socket 交给 uvicorn，不存在“检测后被占用”的竞态。显式传 `--port 8080` 时若被占用会给出明确提示。

### 2.1 一键构建与打包 exe（Windows）

根目录提供两个脚本，双击或在终端执行均可（脚本本身只用 ASCII 输出，中文提示由 Python 打印）：

| 脚本 | 作用 |
| --- | --- |
| `build.bat` | 构建校验：无 `.venv` 时自动创建，安装运行/测试/打包依赖，执行 `py_compile` 语法检查并运行 `tests/test_smoke.py` |
| `package.bat` | 打包：调用 `packaging/build_exe.py`，依次完成依赖检查 → 源码测试 → PyInstaller 打包 → 启动 exe 做端到端自检；参数原样透传 |

```bat
:: 可选：pip 较慢时先切换国内镜像（build.bat 与 package.bat 都会读取）
set PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple/

:: 1) 构建校验（创建 .venv、安装依赖、语法检查、冒烟测试）
build.bat

:: 2) 打包单文件 exe（默认输出 dist\LanChat.exe）
package.bat

:: 常用参数
package.bat --clean        :: 清理 PyInstaller 缓存与旧产物后重打
package.bat --onedir       :: 目录模式 dist\LanChat\LanChat.exe（启动更快）
package.bat --skip-tests   :: 跳过源码冒烟测试（仍会自检 exe）
package.bat --skip-verify  :: 跳过打包后的 exe 自检
package.bat --no-install   :: 缺依赖时不自动 pip install
```

也可以直接用虚拟环境里的 Python 调用（跨平台入口，Linux/macOS 同样可用，产物名不带 `.exe`）：

```bash
.venv\Scripts\python.exe packaging\build_exe.py
.venv\Scripts\python.exe packaging\build_exe.py --onedir --clean
```

**产物**

| 模式 | 产物 | 本机实测大小 | 说明 |
| --- | --- | --- | --- |
| 单文件（默认） | `dist\LanChat.exe` | 17.7 MB | 仅分发这一个文件；启动时自解压到 `%TEMP%\_MEI*`，首次启动约 1~3 秒 |
| 目录模式 `--onedir` | `dist\LanChat\LanChat.exe` + `_internal\` | 7.3 MB（exe） | 启动更快、便于排查；需复制整个 `dist\LanChat\` 文件夹 |

**运行 exe**

- 双击 `LanChat.exe` 会弹出控制台窗口，打印的访问地址、mDNS 状态与缓存目录与 `python server.py` 完全一致；关闭窗口即停止服务（关闭控制台会同时结束后台服务）。控制台是交互式终端且检测到局域网 IP 时，启动信息末尾还会打印可直接用手机扫描的字符二维码（`--no-console-qr` 可关闭）。
- exe 默认同样优先监听 **80** 端口：双击启动后，同一 Wi-Fi 下直接用浏览器打开 `http://lanchat.local`（或窗口里打印的 `http://本机局域网IP`）即可，无需输入端口；若 80 被占用会自动改用空闲端口并在窗口开头提示，此时地址会带 `:端口`。
- `static/` 前端资源、`packaging/lanchat.ico` 图标与版本信息已内嵌在 exe 中：**不需要**在 exe 旁边放 `static/`，目标电脑也**不需要**安装 Python。
- 命令行参数与环境变量完全兼容：`LanChat.exe --port 8080 --no-mdns`、`LanChat.exe --max-upload-mb 4096`、`LanChat.exe --lan-ip 192.168.1.20` 等（见第 5 节）。
- **缓存目录仍由 `Path.cwd()` 决定**（沿用项目约束）：在资源管理器双击 exe 时工作目录就是 exe 所在目录，缓存生成在 `exe 同级\lanchat_cache\`；从快捷方式或其它目录启动时缓存跟随启动时的工作目录，以窗口日志打印的“缓存目录”为准。想固定缓存位置时，从目标目录用命令行启动，例如 `cd /d D:\LanChat && D:\LanChat\LanChat.exe`。
- 首次运行若 Windows 防火墙弹窗，请允许“专用网络”通信；mDNS 域名打不开时使用日志里的局域网 IP 地址（同第 6 节）。
- exe 未做代码签名，SmartScreen 可能提示“Windows 已保护你的电脑”，点击“更多信息 → 仍要运行”；若杀毒软件误报，可对 `dist\LanChat.exe` 加白名单或改用 `--onedir` 模式。

**打包流程做了什么**

1. `check_assets()`：确认 `static/` 必需文件与 `packaging/lanchat.ico` 存在（图标缺失时自动运行 `make_icon.py` 生成）；
2. `ensure_dependencies()`：检查运行/测试/打包依赖，缺失时自动 `pip install -r requirements-build.txt -r requirements-dev.txt`（可用 `--index-url` 或 `PIP_INDEX_URL` 指定镜像）；
3. 运行 `tests/test_smoke.py` 做源码级端到端测试；
4. 调用 PyInstaller + `packaging/LanChat.spec`：入口 `server.py`，内嵌 `static/`、图标与版本信息，显式收集 `uvicorn` / `zeroconf` / `websockets` / `python_multipart` 以及 `qrcode`（`qrcode.main`、`qrcode.constants`、`qrcode.util`、`qrcode.base`）等运行时动态导入的子模块；
5. `verify_exe()`：在独立临时工作目录启动打包后的 exe（`--no-mdns --lan-ip 127.0.0.1 --port 0`），验证 `/api/health`、首页与静态资源、`/api/join` 地址字段、`/api/join/qr.svg`（`image/svg+xml`、`<path d=` 内容、lan/domain 两种二维码不同、非法 target 返回 400，借此确认 `qrcode` 已内嵌）、中文文件名上传下载、`?inline=1` 内联下载与 Range、WebSocket `init`/文本广播/`cache_cleared`、清除缓存后的磁盘状态，以及“缓存目录位于启动时工作目录”，最后按进程树结束 exe 并清理临时目录。

> 打包后同样可以跑完整冒烟测试（覆盖并发写 JSONL、重启回放、`scope` 语义等全部用例）：

```bat
set LANCHAT_TEST_EXE=D:\LANFileTransfer\dist\LanChat.exe
.venv\Scripts\python.exe tests\test_smoke.py
```

> 图标由 `packaging/make_icon.py` 用纯标准库绘制（青绿渐变圆角方块 + 白色纸飞机，与 `static/favicon.svg` 一致）；修改图形后执行 `.venv\Scripts\python.exe packaging\make_icon.py` 重新生成 `packaging/lanchat.ico`。PyInstaller 打包时会提示 `Hidden import "tzdata" not found!`，属于可选时区数据，不影响运行。

---

## 3. 使用界面

1. 打开页面后会自动生成设备名（如 `电脑-3F2A` / `手机-B81C`）并保存在浏览器 `localStorage`；在左侧（手机端点击左上角菜单）**“本机设备”**卡片里可以直接改名，按 Enter、点对勾或失焦即保存，所有在线设备会同步看到新名字。
2. **文本消息**：桌面端 `Enter` 发送、`Shift+Enter` 换行（中文输入法组词时的 Enter 不会误发）；触屏设备回车换行，点“发送”按钮提交。自己的气泡在右侧（绿色），他人气泡在左侧（白色），连续同一人 5 分钟内的消息会自动合并头像与昵称。
3. **文件发送**：
   - 点击输入框左下角的回形针选择文件（可多选）；
   - 或把文件**拖进输入框**（输入框会出现虚线投放提示）；
   - 或直接粘贴剪贴板里的文件 / 截图。
   
   文件先进入输入框上方的**发送队列**，可看到文件名、大小、图片缩略图；点击右侧 `×` 可移除，确认无误后点“发送”逐个上传并显示进度。单个文件上限默认 2 GB，一次最多 30 个文件。
4. **文件接收与媒体预览**：文件消息气泡显示扩展名标识、文件名、大小和下载按钮，点击即可下载，下载文件名保持原始名称（包括中文）。图片、视频、音频会自动在气泡内显示预览（见 3.2），普通文件（txt / zip / pdf / office 等）保持文件卡片样式不变。
5. **在线设备**：左侧列表实时显示本机与其他在线设备，本机带“本机”标签；同一设备多开窗口会显示窗口数量，只占一个设备条目。
6. **清除缓存**：左侧底部“本地缓存”卡片显示当前缓存目录绝对路径与“历史记录已启用”状态。点击红色“清除缓存”按钮后，弹窗会列清明细并二次确认：
   - 输入框弹出二次确认后，默认动作是“取消”，点击“确认清除”才会执行；
   - 成功后后端广播 `cache_cleared`，**当前页面和其他所有在线设备**的消息区立即清空并回到空状态，同时提示“缓存已清除：…”；
   - 服务不会停止，WebSocket 不会断开，程序代码与 `lanchat_cache/` 目录本身不会被删除；
   - 手机端从左上角菜单进入侧栏即可看到缓存目录并执行清除。
   - 清除时正在播放的视频/音频会暂停并释放资源、已打开的图片灯箱/弹窗会关闭；之后新设备或刷新页面都不会再回放已清除的媒体消息。

### 3.1 扫码加入对话（二维码）

- **入口**：
  - 顶部标题栏右侧“扫码加入”按钮（带二维码图标；窄屏只保留图标）；
  - 启动终端（TTY 且检测到局域网 IP 时）直接打印的字符二维码。
  - 左侧栏不展示二维码，仅保留在线设备与本地缓存卡片。
- **弹窗**：点击后弹出“扫码加入对话”，展示大二维码、当前地址与复制按钮，可在两种地址间切换：
  | 选项 | 内容 | 说明 |
  | --- | --- | --- |
  | 局域网 IP（推荐） | `http://<本机局域网IP>`（监听 80 时；降级后为 `http://<本机局域网IP>:<端口>`） | 不依赖 mDNS 解析，手机/平板相机扫码即可直接打开并加入对话；检测不到局域网 IP 时给出提示 |
  | mDNS 域名 | `http://<--domain 域名>`（默认 `http://lanchat.local`；降级后带 `:<端口>`） | 单域名免端口直达；需要访问端支持 `.local` 解析且 mDNS 已启用；`--no-mdns` 时该选项禁用 |
- 二维码由后端用 [`qrcode`](https://pypi.org/project/qrcode/)（纯 Python，M 级纠错 + 4 模块白边静区）生成 SVG：`GET /api/join/qr.svg?target=lan|domain`，不依赖外网/CDN，也不调用第三方图片接口；扫码内容与弹窗显示的 URL 完全一致。
- **复制链接**：把当前选中的 URL 复制到剪贴板（安全上下文用 `navigator.clipboard`，非 HTTPS 环境自动降级为 `textarea + execCommand`），并弹出成功提示。
- 二维码不包含任何鉴权信息；同一 Wi-Fi 下能访问该地址的设备扫码即可进入同一个公共频道（见第 10 节安全提醒）。如果手机扫码后打不开，先确认手机与电脑在同一网段、Windows 防火墙已允许该端口（专用网络），或改用 `--lan-ip` 指定正确网卡后重启。

### 3.2 媒体预览与缩略图

上传或收到的媒体文件会在文件卡片上方显示预览，文件卡片（名称、大小、下载按钮）仍然保留：

| 类型 | 识别方式 | 气泡内预览 | 交互 |
| --- | --- | --- | --- |
| 图片 | `mime` 以 `image/` 开头或常见图片扩展名（png/jpg/jpeg/gif/webp/bmp/svg/avif 等） | `<img>` 缩略图（懒加载，限制在气泡宽度内、最高 260px，按原比例完整显示不裁剪） | 点击缩略图打开全屏**灯箱**查看大图（含文件名、大小与下载按钮）；`Esc`、点击遮罩或关闭按钮退出 |
| 视频 | `mime` 以 `video/` 开头或 mp4/webm/ogv/mov/m4v 等扩展名 | 进入视口后懒加载元数据，自动跳到开头（约 0.2 秒）用 `<canvas>` 截取一帧生成 `poster` 缩略图，按视频真实宽高比占位（未加载前 16:9 深色占位） | 点击缩略图中央播放按钮（或原生控件）在气泡内联播放，首次播放后隐藏中央按钮 |
| 音频 | `mime` 以 `audio/` 开头或 mp3/wav/ogg/m4a/flac/aac/opus 等扩展名 | 音乐图标 + 原生 `<audio controls>` 播放器（`preload="metadata"` 显示时长） | 直接播放/暂停/拖动进度 |
| 普通文件 | 其他类型（txt/zip/pdf/docx/exe 等） | 无预览，保持文件卡片 | 点击下载（`Content-Disposition: attachment`） |

- 预览请求走 `GET /api/files/{file_id}?inline=1`：与下载相同的字节流，但 `Content-Disposition: inline`，并带 `X-Content-Type-Options: nosniff` 与 `Content-Security-Policy: sandbox`，避免上传的 HTML/SVG 等在本站上下文执行脚本；不带 `?inline=1` 时始终按附件下载。视频/音频支持 Range（206），可拖动进度。
- 上传时若浏览器声明的 MIME 为空或 `application/octet-stream`（Windows 注册表缺少扩展名映射时常见），后端会按扩展名补全为正确的 `image/*`、`video/*`、`audio/*` 后再写入消息缓存，因此「扫码/换设备/重启回放」后仍能正确识别并预览。
- 无法解码的媒体会显示文字提示（如“当前浏览器无法播放该视频，请下载后查看”）而不是裂图；视频首次进入视口才加载，避免一次回放大量媒体时同时占用带宽和解码资源。
- 重渲染全部消息、清除缓存或刷新回放时会统一暂停并释放旧的 `<video>/<audio>` 节点，重新建立懒加载观察器。
- 媒体前缀与扩展名映射在 `server.py` 的 `EXTRA_MIME_TYPES` 与 `static/app.js` 的 `MEDIA_EXTENSIONS` 中维护，可按需补充。

---

## 4. 缓存设计（重点）

### 4.1 缓存位置

```python
CACHE_DIR = Path.cwd() / "lanchat_cache"   # 严格使用“当前工作目录”，不是脚本目录/用户目录/临时目录
```

- 启动时自动创建 `lanchat_cache/`、`lanchat_cache/uploads/`、`lanchat_cache/.incoming/` 与空的 `messages.jsonl`，并在启动日志打印**绝对路径**。
- 因此请在项目根目录运行 `python server.py`；如果你在别的目录执行（例如 `cd D:\ && python D:\LANFileTransfer\server.py`），缓存会创建在 `D:\lanchat_cache\`。日志里的“缓存目录”一项始终是实际生效的位置。
- `server.py`、`static/` 按脚本自身位置加载，不受工作目录影响；打包成 exe 后，静态资源从内嵌的解压目录（`sys._MEIPASS`）加载，同样不受工作目录影响；只有缓存按工作目录定位。

### 4.2 文件与格式

`lanchat_cache/messages.jsonl` 每行一条消息，UTF-8、`ensure_ascii=False`、紧凑 JSON：

```json
{"id":"…","type":"text","from":"<client_id>","from_name":"客厅电脑","to":"all","content":"你好","timestamp":"2026-12-17T07:00:00Z"}
{"id":"…","type":"file","from":"<client_id>","from_name":"客厅电脑","to":"all","content":"产品说明.txt","file_id":"<32位hex>","file_name":"产品说明.txt","size":82,"mime":"text/plain","stored_name":"<32位hex>.txt","download_url":"/api/files/<32位hex>","timestamp":"2026-12-17T07:00:05Z"}
```

- 文本写入与文件元数据提交都在同一把 `asyncio.Lock` 内串行执行，并发发送不会导致 JSONL 行交错。
- 文件保存为 `lanchat_cache/uploads/<file_id><安全扩展名>`：`file_id` 由服务端生成，原始文件名只用于展示与下载响应头，**不参与磁盘路径**，因此 `../../evil.txt` 这类文件名不会穿越目录，同名上传也不会互相覆盖。
- 启动时会读取并校验 `messages.jsonl`：损坏行跳过并记录警告；如果上次异常退出导致末尾缺少换行，会先补换行再继续追加。随后用全部有效消息重建“下载索引”，所以历史文件消息在重启后仍可下载。
- 新 WebSocket 连接收到 `init` 时，回放**最近 `--replay-limit` 条（默认 500）**消息。文件下载索引基于完整 JSONL 重建，不受回放条数限制。
- JSONL 只追加、不自动轮转；消息特别多时请定期清理或自行归档。默认不存 SQLite，只依赖标准库 JSON 与文件系统。

### 4.3 清除缓存接口与范围

```http
POST /api/cache/clear
Content-Type: application/json

{"scope": "all"}          # 可省略请求体，或使用 ?scope=files 查询参数；默认 all
```

`scope` 支持三种值：

| scope | `messages.jsonl` | `uploads/` 文件 | 下载索引 | 返回计数 | 说明 |
| --- | --- | --- | --- | --- | --- |
| `all`（默认，界面按钮用此值） | 截断为空 | 全部删除 | 清空 | 被清空的消息数 + 删除的文件数 | 界面“清除缓存”按钮的作用范围 |
| `messages` | 截断为空 | **保留**（成为无引用的磁盘文件） | 清空 | 消息数 + `0` | 之后执行 `files` 或 `all` 时会一并删除这些残留文件 |
| `files` | **保留** | 全部删除 | 清空 | `0` + 删除的文件数 | 聊天记录仍在，但文件消息的下载链接变为 404 |

响应示例：

```json
{
  "ok": true,
  "event_id": "0d1f…",
  "scope": "all",
  "messages_removed": 12,
  "files_removed": 3,
  "cache_dir": "D:\\LANFileTransfer\\lanchat_cache",
  "timestamp": "2026-12-17T07:10:00Z"
}
```

随后服务端通过 WebSocket 向所有在线客户端广播：

```json
{"type":"cache_cleared","event_id":"0d1f…","scope":"all","messages_removed":12,"files_removed":3,"timestamp":"2026-12-17T07:10:00Z"}
```

- 清空 JSONL 采用截断写入，文件本身和 `lanchat_cache/` 目录保留；只删除 `uploads/` 下的文件，不删除目录；`.incoming/` 中正在上传的临时分片不会被删除，但会因“代际号（generation）变化”在提交时被拒绝（HTTP 409，提示“缓存刚刚被清除，请重新发送该文件”），不会在清空后悄悄冒出来。
- 广播与清除完成之间没有 `await`，保证同一连接看到的顺序是“清空前的消息 → `cache_cleared` → 清空后的新消息”，不会与新连接的 `init` 历史快照重复或遗漏。
- 前端收到 `cache_cleared` 后无条件清空当前消息展示区并提示“缓存已清除”；`event_id` 用于对“本机 HTTP 响应”和“WebSocket 广播”去重。
- 注意：当通过 API 手动指定 `scope="files"` 时，服务端仍保留消息历史（这是该 scope 的语义），但已打开的页面收到 `cache_cleared` 后仍会按设计清空展示区；刷新页面会重新回放到保留的文字/文件消息，其中文件下载会 404。若要保持两端完全一致，请使用界面按钮或 `scope="all"`。
- **服务不会停止、WebSocket 不会断开、代码与缓存目录不会被删除**；清除后可立即继续聊天与上传。

### 4.4 手动删除缓存

- **推荐先停止服务**（`Ctrl+C`），再在文件管理器中删除整个 `lanchat_cache/` 文件夹，或只删除 `lanchat_cache/messages.jsonl`、`lanchat_cache/uploads/` 中的内容；下次启动会自动重建目录和空文件。
- Windows 上服务运行期间不建议手动删除 `uploads/` 中的文件：若文件正被下载占用，可能出现删除失败或被跳过（清除接口会跳过并记录警告，不中断其余文件清理）。
- 也可以直接调用接口：`POST http://localhost/api/cache/clear`（默认 80 端口；降级或自定义端口时加上 `:端口`），请求体 `{"scope":"all"}`。

---

## 5. 配置项

命令行参数优先于同名环境变量：

| 命令行参数 | 环境变量 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `--host` | `LANCHAT_HOST` | `0.0.0.0` | 监听地址（IPv4） |
| `--port` | `LANCHAT_PORT` | 优先 `80`，被占用时自动选空闲端口 | 监听端口；不传时优先 80（`http://lanchat.local` 免端口直达），80 被占用/无权限则自动改用随机空闲端口；`0` = 强制随机空闲端口；其他值必须可绑定 |
| `--domain` | `LANCHAT_DOMAIN` | `lanchat.local` | mDNS 域名，自动确保以 `.local` 结尾；不合法时回退默认值 |
| `--lan-ip` | `LANCHAT_LAN_IP` | 自动检测 | 手动指定广播/显示的局域网 IPv4（多网卡、VPN、虚拟机网卡时使用） |
| `--replay-limit` | `LANCHAT_REPLAY_LIMIT` | `500` | 新设备连接时回放最近多少条历史 |
| `--max-upload-mb` | `LANCHAT_MAX_UPLOAD_MB` | `2048` | 单文件大小上限（MB） |
| `--no-mdns` | — | 关闭 | 禁用 mDNS 广播，仅用 IP 访问（排查 mDNS 冲突时有用）；此时扫码弹窗的“mDNS 域名”选项被禁用，二维码使用局域网 IP |
| `--no-console-qr` | `LANCHAT_CONSOLE_QR` | 开启 | 不在交互式启动终端打印扫码字符二维码（设为环境变量 `0`/`false` 同样关闭）；页面内的二维码不受影响 |

示例：

```bash
python server.py --port 8080 --domain mychat.local
python server.py --lan-ip 192.168.1.20 --max-upload-mb 4096
python server.py --port 0          # 跳过 80，直接随机空闲端口（旧行为）
python server.py --no-mdns
```

---

## 6. mDNS 与 Windows / 手机访问说明

服务端广播使用纯 Python 的 [`python-zeroconf`](https://pypi.org/project/zeroconf/)，通过 `ServiceInfo` 同时注册：

- 主机记录：`lanchat.local.` → 本机局域网 IPv4 的 **A 记录**（本项目按 IPv4 广播，故不写 AAAA；zeroconf 的 `addresses` 同时支持 IPv6 时会写 AAAA）；
- 服务记录：`LanChat._http._tcp.local.` 的 PTR / SRV / TXT（端口、`path=/`、`app=lanchat`）。

启动日志中的“mDNS 广播：已启用”表示注册调用成功；若端口 5353 被占用、主机名冲突或缺少依赖，会自动降级为“未启用（原因）”，服务照常运行并继续打印 `http://局域网IP`（默认 80 端口时免端口）备用地址。

**访问端解析 `.local` 的注意事项（重要）：**

- **服务端不需要 Bonjour**：`python-zeroconf` 不依赖 Bonjour，在本机 Windows 11 + Python 3.13 上已实测注册和解析成功（mDNS 服务记录与 `lanchat.local` 的 A 记录均能正确返回 `192.168.x.x`）。
- **访问端**能否把 `lanchat.local` 解析成 IP，取决于它的操作系统/浏览器的 mDNS 支持：
  - iOS / iPadOS / macOS 通常可直接解析 `.local`；
  - Windows 10/11 较新版本内置 mDNS 解析，通常可用；**较旧的 Windows** 若打不开域名，可安装 Apple Bonjour（随 iTunes / Bonjour Print Services 提供），或直接用 IP 地址访问；
  - 部分 Android 机型、旧版浏览器、企业 Wi-Fi 或开启了客户端隔离/组播过滤的网络可能无法解析 `.local` 或收不到 mDNS 组播；
  - 某些 VPN、代理（包括系统代理）、多网卡/虚拟机网卡环境会让“自动检测到的局域网 IP”不是手机能访问的那张网卡。
- **统一兜底方案**：其他设备直接打开日志里的“备用访问地址” `http://本机局域网IP`（默认监听 80 时免端口），功能与域名访问完全一致。如果本机 80 被其他 Web 服务占用导致自动降级为随机端口，地址会自动带上 `:端口`，二维码与弹窗地址也会同步带端口；想恢复单域名免端口访问，请先停止占用 80 端口的服务后重启 LanChat。
- 找不到域名时按顺序排查：① 用 IP 能否打开；② 防火墙是否放行 TCP 监听端口与 UDP 5353；③ 手机与电脑是否同一子网、是否开启 AP 隔离；④ 多网卡时用 `--lan-ip` 指定正确地址；⑤ 用 `--domain mychat.local` 换一个不冲突的域名。

---

## 7. 接口与 WebSocket 协议

### HTTP

| 方法与路径 | 说明 |
| --- | --- |
| `GET /`、`/styles.css`、`/app.js`、`/favicon.svg` | 静态前端 |
| `GET /api/health` | 运行状态：域名、端口、局域网 IP、mDNS 状态、在线设备数、缓存目录与上限；`join` 字段与 `/api/join`（去掉 `ok`）一致 |
| `GET /api/join` | 扫码加入信息：`ok`、`lan_url`、`domain_url`、`local_url`、`lan_ip`、`port`、`hostname`、`lan_available`、`mdns_enabled`、`recommended_url`（规则：有可用局域网 IP → `lan_url`；否则 mDNS 已启用 → `domain_url`；否则 `local_url`）。实际监听 80 端口时三个 URL 均省略 `:80`，分别形如 `http://192.168.1.2`、`http://lanchat.local`、`http://localhost`；非 80 端口时带 `:端口` |
| `GET /api/join/qr.svg?target=lan\|domain` | 返回 `image/svg+xml` 二维码（带 4 模块静区、`Cache-Control: no-cache`、`X-Content-Type-Options: nosniff`）；`target` 默认 `lan`，其他值返回 400；编码内容与 `/api/join` 对应 URL 完全一致（监听 80 时 `domain` 即单域名 `http://lanchat.local`） |
| `POST /api/upload` | `multipart/form-data`：`file`（必填）、`from_id`（必填，4–64 位字母/数字/`_`/`-`）、`from_name`、`to=all`。成功返回 `{"ok":true,"message":{…文件消息…}}`，并把该消息广播给所有在线客户端；超过大小上限返回 413，上传途中缓存被清除返回 409。`mime` 在声明为空或 `application/octet-stream` 时按扩展名补全 |
| `GET /api/files/{file_id}` | 下载文件，默认 `Content-Disposition: attachment`（保留原始文件名），`X-Content-Type-Options: nosniff`；消息已被清除或文件不存在返回 404 |
| `GET /api/files/{file_id}?inline=1` | 同字节流的内联预览响应：`Content-Disposition: inline`、`Content-Security-Policy: sandbox`、`Cache-Control: private, max-age=300`；支持 `Range`（返回 206 与 `Accept-Ranges: bytes`），供图片/视频/音频在页面内预览与拖动播放 |
| `POST /api/cache/clear` | 清除缓存，见第 4.3 节 |

### WebSocket `GET /ws?client_id=<id>&name=<设备名>`

连接后服务端先入队 `init`，再广播在线状态：

| 方向 | `type` | 说明 |
| --- | --- | --- |
| 服务端 → 客户端 | `init` | `{type, you:{id,name}, online:[{id,name,connections}], history:[最近 N 条消息], cache:{dir, messages_file, uploads_dir, history_enabled, replay_limit, max_upload_bytes}, join:{lan_url, domain_url, local_url, lan_ip, port, hostname, lan_available, mdns_enabled, recommended_url}}` |
| 服务端 → 客户端 | `presence` | `{type:"presence", online:[…]}`，连接/断开/改名时广播 |
| 服务端 → 客户端 | `message` | `{type:"message", message:{…}}`，文本或文件消息（发送者也会收到自己的回显） |
| 服务端 → 客户端 | `cache_cleared` | 清除缓存后的广播，带 `event_id`、`scope` 与计数 |
| 服务端 → 客户端 | `error` | `{type:"error", code, message}`，仅发给触发方，如空文本、文本过长、非法改名 |
| 服务端 → 客户端 | `pong` | 对客户端 `ping` 的响应 |
| 客户端 → 服务端 | `text` | `{type:"text", content:"…", to:"all"}`；服务端会 `strip`、统一换行为 `\n`，最长 4000 字符，`from`/`from_name` 由连接身份决定，不信任客户端传入 |
| 客户端 → 服务端 | `rename` | `{type:"rename", name:"新名字"}`，最长 20 字符，空白压缩 |
| 客户端 → 服务端 | `ping` | 应用层心跳（前端每 25 秒发送一次） |

消息结构（与需求中的 `{type, from, to, content, timestamp}` 对齐，并附加字段）：

```json
{"id":"…","type":"text","from":"alice-0001","from_name":"小艾","to":"all","content":"你好","timestamp":"2026-12-17T07:00:00Z"}
{"id":"…","type":"file","from":"bob-0002","from_name":"阿博","to":"all","content":"报告.pdf","file_id":"…","file_name":"报告.pdf","size":102400,"mime":"application/pdf","stored_name":"….pdf","download_url":"/api/files/…","timestamp":"2026-12-17T07:00:05Z"}
```

当前版本是公共频道：`to` 固定为 `"all"`，`text` 消息传其他 `to` 会返回 `unsupported_target`。

---

## 8. 并发与一致性要点

- **缓存锁**：`ChatCache.lock`（`asyncio.Lock`）保护 JSONL 追加、文件元数据提交、清除缓存；每行写完即 `flush`。文件先流式写入 `.incoming/<file_id>.part`，再在锁内 `os.replace` 到 `uploads/` 并追加 JSONL，避免半截文件被当成完整文件。
- **上传与清除竞态**：上传开始时记录 `cache.generation`；`files`/`all` 清除会递增 `generation` 并删除 `uploads/` 文件。提交时在锁内比对代际号，不一致则丢弃本次上传并返回 409。
- **WebSocket 有序发送**：每个连接有独立发送队列与写协程，`init` 作为第一帧入队，后续广播只入队不直接并发写 socket，避免并发发送交错或历史快照与实时消息重复/丢失。
- **在线聚合**：同一 `client_id` 多个窗口合并为一个在线设备；改名会同步到该设备的全部窗口并广播 `presence`。

---

## 9. 自动化测试

```bash
pip install -r requirements-dev.txt
python tests/test_smoke.py
```

`tests/test_smoke.py` 共 5 项用例，会在独立临时工作目录中启动真实的 `server.py` 子进程（`--no-mdns --max-upload-mb 1 --port 0`），覆盖：

- 静态资源、健康检查、缓存目录随工作目录创建；
- WebSocket `init` / `presence` / 文本广播 / 改名 / 非法输入错误；
- 多客户端并发发送 60 条消息后 JSONL 每行均为合法 JSON、无重复 ID；
- 文件上传（中文/带路径穿越文件名、同名不覆盖、下载字节一致、下载响应头）、超限 413、不存在 404；
- 清除缓存 `all` 的计数、广播、文件截断/删除、目录保留、旧链接失效、连接保持、清除后新消息继续收发；
- `scope=messages` / `scope=files` / 无 body 默认 `all` 的差异；
- 重启后从 JSONL 重建索引，按 `--replay-limit` 回放，历史文件仍可下载；
- **扫码加入与媒体内联预览**（`test_join_qr_and_media_inline_preview`）：`/api/join` 字段与 `/api/health["join"]` / WebSocket `init["join"]` 一致性；`/api/join/qr.svg` 的 SVG 结构（`<svg>`、`viewBox`、`<path d=`）、`domain` 与 `lan` 内容不同、非法 `target` 400；上传 PNG/MP4/MP3/WAV/BIN 后 MIME 按扩展名补全并持久化到 JSONL；`?inline=1` 的 `inline` 响应头、CSP `sandbox`、字节一致、Range 206、默认下载仍为 `attachment`、不存在的文件 404 且不产生额外消息；
- **免端口地址生成**（`test_domain_without_port_urls`）：`format_http_url()` 在端口 80 时输出 `http://lanchat.local` / `http://192.168.1.2` / `http://localhost`（不带 `:80`），非 80 时带端口；`build_join_info()` 在 `port=80` 与非 80 下的 `lan_url` / `domain_url` / `local_url` / `recommended_url`；`parse_args()` 未传 `--port` 时为 `None`（走“优先 80、失败自动降级”），`--port 0` / `--port 8080` 保持显式值。

对打包后的 exe 运行同一套用例（已实测 5 项全部通过）：

```bat
set LANCHAT_TEST_EXE=D:\LANFileTransfer\dist\LanChat.exe
.venv\Scripts\python.exe -m unittest tests.test_smoke -v
```

`package.bat` 每次打包后还会额外运行 `verify_exe()` 自检（与上面的完整用例相互独立）；打包完成后已在实机额外验证过 exe 的 mDNS 与默认端口：`LanChat._http._tcp.local. -> lanchat.local.`、`lanchat.local -> 192.168.1.2`、端口 80；双击/无参数启动后直接访问 `http://lanchat.local/api/health`、`http://lanchat.local/api/join` 与 `http://lanchat.local/` 均成功，`/api/join` 返回 `http://lanchat.local`（无端口）。另用“占住 80 端口”的方式验证了源码启动的自动降级：改为随机空闲端口并在日志开头打印提示，所有 URL 自动带端口。

**浏览器 UI 实测**：此前在 Windows 11 + Edge（Chromium headless）下用 Playwright 对真实页面做过交互验收：用 OpenCV `QRCodeDetector` 成功解码弹窗中的两种二维码并核对 URL 与剪贴板内容；上传真实 PNG/MP4/WAV/TXT 后校验图片缩略图、视频 poster 首帧（`data:image/jpeg`）与 480×270 宽高比、音频时长、点击播放、灯箱大图、刷新回放恢复；清除缓存后 DOM 与磁盘均清空；390×844 与 320×568 视口无横向溢出。移除侧栏二维码卡片、默认 80 端口与单域名访问改造后，又用 Edge 无头模式截图复查了 1440 宽桌面端（侧栏仅剩设备列表 + 本地缓存卡片，顶部“扫码加入”按钮正常）并通过 `http://lanchat.local` 成功加载首页（页面中已无侧栏二维码节点 `joinCard`）。验收用的临时脚本与依赖未随项目提交。

---

## 10. 已知边界与安全提醒

- **仅面向可信局域网**：没有账号、密码、权限控制，也不对 HTTP/WebSocket 加密；同一网络内知道地址的人都可以读写消息、上传文件或清除缓存。不要直接暴露到公网。
- **公共频道**：当前没有点对点私聊；`to` 仅支持 `"all"`。
- **浏览器本地身份**：设备 ID/名称存于 `localStorage`，清除站点数据后会生成新身份；服务端不做持久化账号。
- **JSONL 不自动轮转**：历史很多时文件会持续增长；请定期用界面清除或手动归档。
- **大文件**：当前默认上限 2 GB，上传采用浏览器 XHR + 服务端流式转存；超大文件会占用系统临时目录（Multipart 解析）与 `lanchat_cache/.incoming` 的额外磁盘空间。
- **`scope=messages` 的物理残留**：只清消息不会删除 `uploads/` 中的旧文件，需要再执行 `files` 或 `all` 才能释放磁盘（见 4.3 表格）。
- **mDNS 解析依赖访问端**：浏览器/系统解析 `.local` 的能力因设备而异，且 Windows 自带的 mDNS 解析偶有失败重试即可；最可靠的兜底始终是日志中的 `http://局域网IP`（默认 80 端口时同样免端口）。
- **80 端口被占用时会自动降级**：若本机已有 IIS、Apache、Nginx、Skype 等占用 80，LanChat 会自动改用随机空闲端口并在日志开头提示，此时访问地址、二维码与弹窗都会带 `:端口`；需要单域名免端口访问时请先停止占用 80 的服务（释放后重启 LanChat）。显式 `--port 8080` 时不会自动降级，被占用会直接报错。
- **80 端口与防火墙/权限**：默认监听 80 在 Windows 上通常无需管理员权限；若系统开启了“HTTP 服务”或其他程序独占 80，或公司策略禁止绑定 80，会自动降级或需改用 `--port` 指定其他端口。换用非 80 端口后需在防火墙放行对应端口。
- **二维码地址取决于检测到的局域网 IP**：扫码打开的是 `--lan-ip` / 自动检测到的网卡地址；多网卡、VPN 或虚拟网卡环境如果手机打不开，请用 `--lan-ip` 指定与手机同网段的地址后重启，二维码与页面会自动更新。二维码本身不会被服务端记录或限制扫描次数。
- **媒体预览依赖访问端浏览器解码能力**：图片/音频常见格式（PNG/JPEG/GIF/WebP、MP3/WAV/OGG 等）主流浏览器均可直接预览；视频能否播放取决于浏览器对封装与编码的支持（如 MP4/H.264 支持最广，部分编解码器如 HEVC、MPEG-4 Part 2 在个别浏览器可能无法播放），失败时会提示下载后查看；缩略图采用进入视口后懒加载并截取首帧的方式，因此超大视频或超长列表的首次预览会稍慢，视频原始文件仍可通过下载按钮获取。
- **预览响应已做隔离**：`?inline=1` 响应带 `Content-Security-Policy: sandbox` 与 `nosniff`，上传的 HTML/SVG 等不会在本站上下文执行脚本；但用户主动下载后在本地打开这些文件的风险仍由访问者自行承担，请只在可信局域网内使用。
- **exe 的缓存位置**：缓存目录基于启动时的工作目录（`Path.cwd()`），不是 exe 所在目录；通过快捷方式、计划任务或其它目录启动时请以日志打印的缓存路径为准（详见 2.1）。
- **exe 未签名**：SmartScreen 或杀毒软件可能对 PyInstaller 单文件 exe 给出提示；内网使用可加白名单，或改用 `--onedir` 模式降低误报概率。
- **单文件 exe 临时目录**：运行时自解压到 `%TEMP%\_MEI*`，正常退出会自动清理；若异常强制结束可能残留少量临时文件，可在关闭服务后手动清理 `%TEMP%\_MEI*` 中属于 LanChat 的目录。
