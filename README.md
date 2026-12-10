# 哈工大（深圳）羽毛球场预约工具

使用 Python、Playwright 和 Microsoft Edge 运行的羽毛球场预约脚本。默认执行安全 Dry Run；真实预约必须同时启用配置、环境确认和 `--live` 参数。

请仅使用本人或账号持有人明确授权的账号，并遵守学校信息系统和场馆的相关规定。不要把账号、密码、浏览器资料或运行日志提交到 Git。

## 双账号测试版

两个已授权账号可分别预约同一个连续两小时窗口中的一小时。先把第二个账号的凭据和联系方式填入本机 `.env.second`（可从 `.env.example` 复制）；不要把密码发到聊天中。两账号使用独立的 Edge 登录资料与日志目录，首次运行可能都需要完成登录。默认取控制页面中第一个启用的时间窗口，也可用 `--window 14:00-16:00` 指定。

先检查配置与账号隔离，不打开浏览器：

```bash
cd /path/to/badminton_booking_live
.venv/bin/python dual_account.py --check
```

两个账号同时做安全 Dry Run（只扫描，不提交）：

```bash
.venv/bin/python dual_account.py --run-now
```

确认 Dry Run 正常后，次日定时真实预约命令为：

```bash
LIVE_BOOKING_CONFIRM=I_UNDERSTAND_THIS_CREATES_REAL_BOOKINGS .venv/bin/python dual_account.py --live
```

这只是固定时间窗口的测试版：两名预约者各负责一小时，场地按控制页面优先级各自选择。若只有一人成功、另一人明确失败，成功账号会接手未约到的一小时；提交结果可能已成功但无法确认时不自动接手，以免重复预约。每一路的上限是 **6 次普通提交失败或 120 秒扫描窗口**，登录等待最多 **60 秒**；接手任务另有相同上限。服务器“操作过于频繁”不计入 6 次，但受时间窗口限制。它尚未协调不同时间窗口之间的退让。控制页面勾选“双账号并行预约”后，一键开启也会运行这个双账号版本；取消勾选则运行原单账号版本。

## 当前策略

- 时间优先级：`15:00–17:00` → `19:00–21:00` → `20:00–22:00` → `10:00–12:00`。
- 场地优先级：`2 > 3 > 1 > 4 > 5 > 6`。 
- 优先预约同一场地连续两小时，其次允许不同场地拼成连续两小时，最后才退化为单小时。
- 连续两小时先由浏览器提交一次以取得真实请求格式，再用同一登录会话通过接口尝试未完成的小时；接口请求无响应或被拒绝时，先核对预约记录，再刷新场地状态并切换浏览器逐笔补位。
- 只成功一小时时，立即按场地优先级尝试其他场地的相邻小时；全部不可用后才选择其他时间段。
- 第一笔提交前，至少两个不同场地须出现可接受时段；第二笔不受此条件限制，优先检查第一笔所在场地。可在 `config.yaml` 的 `minimum_available_venues_before_first_booking` 调整门槛。
- 每次运行最多成功两笔；服务器“尚未开放”的临时拒绝不占用预约额度。
- 每次提交前确认申请人、学号和学院已加载；服务器明确提示当天已达两小时上限时停止重试。
- 第一笔成功后直接返回预约页，不重新绕行信息门户。
- Dry Run 会扫描全部 6 个场地的时段；即使没有符合偏好的方案，单次扫描完成也会正常结束。

提交时若出现圆形拼图滑块，程序会识别图中的两个圆形位置并拖动；未产生预约请求时最多自动尝试 5 次。学校统一认证登录使用另一种照片拼图，程序会匹配拼图缺口并分段拖动，最多自动尝试 5 次。预约请求一旦发出，程序不会因为响应超时再次拖动并重复提交。网站更换验证码样式时，图像识别可能失败；程序会记录错误，此时需要人工检查，不能把页面显示的空位当作预约成功。

排查网页提交异常时，可在原命令末尾加 `--debug-trace`。运行轨迹保存到本机 `data/traces/`，点击提交后未发出请求的截图保存到 `screenshots/`；两处均被 Git 忽略，可能包含个人信息，不要上传。

### 诊断同账号第二笔预约

在项目目录运行下列命令，先从已有日志生成两笔预约的时间线，再对当前门户进行一次只读检查：

```bash
.venv/bin/python diagnose_workflow.py --probe
```

只分析本地日志、不打开浏览器时，省略 `--probe`。只读检查会登录、检查申请人资料是否加载，并查询 6 个场地的次日空位；不会提交预约。结果保存在本机 `data/diagnostics/workflow_*.json`，其中记录接口 HTTP 状态、应用返回码和失败类别，不保存账号密码或请求正文。

需要实际复现“第一笔成功、第二笔失败”时，先确认两个指定时段都适合自己使用。以下命令**最多会创建两笔真实预约**，只测试一个账号、同一场地的两个连续小时；若接口第二笔被限流，会在原页面尝试一次，再在 10 秒后重开服务尝试一次：

```bash
LIVE_BOOKING_CONFIRM=I_UNDERSTAND_THIS_CREATES_REAL_BOOKINGS .venv/bin/python diagnose_workflow.py --live-pair --date YYYY-MM-DD --venue 6 --slots 14:00-15:00 15:00-16:00
```

日期必须是运行当天的次日，场地与时间必须明确填写。诊断报告和截图留在本机 `data/diagnostics/`，不要上传到 Git。程序只把服务器实际返回的类别和时间线作为证据；仅凭“操作过于频繁”的提示无法确定服务器内部的限流规则。

要检验“第二笔失败是否仅由 API 复用验证码造成”，可用同账号的两个独立浏览器页面做对照。程序会先从信息门户打开两次预约服务并填好各自时段；第一笔成功后，第二页立即使用**自己的新滑块验证**提交。这个命令同样最多创建两笔真实预约：

```bash
LIVE_BOOKING_CONFIRM=I_UNDERSTAND_THIS_CREATES_REAL_BOOKINGS .venv/bin/python diagnose_workflow.py --browser-pair --date YYYY-MM-DD --venue 6 --slots 14:00-15:00 15:00-16:00
```

测试后可只读核对学校“进度查询”中的两笔记录：

```bash
.venv/bin/python diagnose_workflow.py --verify-progress --date YYYY-MM-DD --venue 6 --slots 14:00-15:00 15:00-16:00
```

2026-12-10 的第一轮受控测试中，同一账号的第一笔浏览器请求成功；0.08 秒后，第二笔 API 请求收到 HTTP 200、应用码 500 和“操作过于频繁”。API 请求复用了第一笔提交模板中的 `captchaToken` 与 `captchaX`。

同日晚间取消这两笔后做了第二轮对照：第一笔在 `19:22:53` 成功；预先打开的第二个页面使用**全新的滑块验证**，在 `19:22:54` 仍收到“操作过于频繁”；`19:23:07` 从信息门户重开服务并再次做新滑块，仍被拒绝；`19:24:43` 再次提交才成功。两笔重新在“进度查询”确认。这证明**复用第一笔验证码并非短时间失败的唯一原因**，服务器对同账号连续提交确实有短期限流或相关状态限制；具体判定条件和解除时点尚未查明。历史日志中另有 4 次第二笔在首次限流后约 7–33 秒内成功，因此提示的“1 分钟”不是可直接当成固定冷却时间的精确规则。

第二轮还发现：直接复制预约服务网址打开的页面可能长期缺少申请人资料；分别通过信息门户进入的两个页面均加载完整资料。因此双页测试使用门户入口，提交前检查资料字段。

## 图形控制页面（推荐）

不想每次输入完整命令时，可以启动本机控制页面。它只监听 `127.0.0.1`，不会发布到公网，也不会在页面中显示账号或密码。

macOS / Ubuntu：

```bash
cd /path/to/badminton_booking_live
.venv/bin/python ui_server.py
```

Windows PowerShell：

```powershell
Set-Location "C:\path\to\badminton_booking_live"
.\.venv\Scripts\python.exe .\ui_server.py
```

浏览器会自动打开 `http://127.0.0.1:8765`。页面支持：

- 一键开启定时真实预约，启动前仍需确认一次；
- 勾选可接受的两小时时间段、添加 `08:00–22:00` 范围内的自定义连续两小时，并调整尝试顺序；
- 调整 1–6 号场地的优先级；
- 调整开放探测延时（默认 `0` 秒，即 `08:00:00` 开始）；
- 立即运行安全测试、查看实时日志、一键复制当前显示的日志，以及停止任务。

页面设置自动保存在 `data/ui_settings.json`，未调整时使用 `config.yaml` 的现有默认值。`data/` 已被 Git 忽略，不会上传个人偏好。控制页面运行期间请保持终端窗口开启；macOS 上从页面启动任务时会自动使用 `caffeinate -is`。

### 双击启动控制页面

- macOS：在 Finder 中双击 `start_ui.command`。首次运行如果被系统拦截，右键该文件选择“打开”，以后即可直接双击。
- Windows：双击 `start_ui.bat`。

两个启动文件都会自动定位到项目目录，因此不需要先打开终端或手动输入路径。

### 像 macOS 应用一样打开

项目内还提供了 `macos/BadmintonBooking.app`。在 Finder 中双击它会在后台启动服务并打开控制页面，不会额外显示终端窗口。可以把它拖到 Dock，以后直接点击 Dock 图标打开。

这个 `.app` 使用相对于项目的路径，因此不要单独把它移出项目文件夹；拖到 Dock 只是创建快捷入口，不会移动文件。应用和其中的启动脚本都可以正常提交到 Git。

### 可选的自动唤醒

macOS 控制页面中可以勾选“每天 07:57 自动唤醒 Mac”，然后点击“应用唤醒设置”。系统会弹出管理员密码窗口，并调用 macOS 自带的 `pmset`：

- 勾选并应用：设置每天 `07:57` 自动唤醒或开机；
- 取消勾选并应用：取消重复唤醒计划；
- 该选项会替换 macOS 当前已有的重复唤醒计划；
- 自动唤醒不能输入登录密码，也不能保证普通合盖状态下可靠唤醒。最可靠状态仍是接电、开盖、用户已登录并锁屏。

## 服务器开放时间与延时设置

网站标称每天 `08:00` 开放次日预约，但后端实际放行时间会变化，不适合再使用固定 `70` 秒延时。已观察到的时间包括：

| 日期 | 最后一次拒绝 | 第一次成功 |
|---|---:|---:|
| 2026-10-05 | 08:01:15.299 | 08:01:17.124 |
| 2026-10-06 | 08:01:15.392 | 08:01:17.173 |
| 2026-10-07 | 08:01:16.372 | 08:01:18.435 |
| 2026-11-15 | 08:00:11.937 | 08:00:12.141–08:00:12.154 |

因此当前标准设置是 `--release-delay-seconds 0`：程序在 `07:59` 预先打开并登录门户，从 `08:00:00` 开始进入预约流程。如果服务器尚未放行，程序会以短间隔继续探测，“尚未开放”不消耗两次成功预约额度。一旦服务器接受提交，两个小时会并行提交。

`--release-delay-seconds N` 表示在 `08:00:00` 之后再等待 `N` 秒。例如 `70` 代表 `08:01:10` 才开始预约流程。这个参数仅适合临时实验；为避免服务器提前开放时错过场地，建议保持 `0`。省略该参数时默认也是 `0`。

程序每次启动时会自动删除 `screenshots/` 中超过 7 天的 PNG 截图。

## 环境要求

- Python 3.11 或更高版本。
- Microsoft Edge。
- 可正常访问哈工大（深圳）信息门户的网络环境和本人账号。
- 图形桌面环境。当前脚本使用可见的 Edge，不适合没有桌面的 Linux 服务器。

## 获取代码

下面的仓库地址是占位符，请替换成实际 Git 地址。命令会统一把代码克隆到 `badminton_booking_live` 目录。

```bash
git clone https://github.com/Zeroran05/badminton_booking_live.git 
cd badminton_booking_live
```

如果代码已经下载，直接进入包含 `main.py` 和 `requirements.txt` 的项目根目录即可。

## macOS 部署

在“终端”中进入项目目录，然后运行：

```bash
python3 --version
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m playwright install msedge
cp .env.example .env
```

如果 Microsoft Edge 已安装，Playwright 的安装步骤会复用或确认对应浏览器通道。

### macOS 标准运行命令

```bash
cd /path/to/badminton_booking_live
caffeinate -is env LIVE_BOOKING_CONFIRM=I_UNDERSTAND_THIS_CREATES_REAL_BOOKINGS .venv/bin/python main.py --live --release-delay-seconds 0
```

`caffeinate -is` 会阻止空闲睡眠，并在接通电源时阻止系统睡眠。MacBook 应接通电源、保持开盖和用户登录，建议使用command+control+Q手动锁屏，但不要合盖和关机。

## Windows / Ubuntu 部署

### Windows 10/11（PowerShell）

```powershell
git clone https://github.com/YOUR_NAME/YOUR_REPOSITORY.git badminton_booking_live
Set-Location .\badminton_booking_live
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m playwright install msedge
Copy-Item .env.example .env
```

标准运行命令：

```powershell
Set-Location "C:\path\to\badminton_booking_live"
$env:LIVE_BOOKING_CONFIRM = "I_UNDERSTAND_THIS_CREATES_REAL_BOOKINGS"
.\.venv\Scripts\python.exe .\main.py --live --release-delay-seconds 0
```

运行前请在 Windows“设置 → 系统 → 电源和电池”中确保接通电源时不会自动睡眠。锁屏通常不影响已经运行的程序，但注销、关机或系统睡眠会中断浏览器自动化。

### Ubuntu 桌面版

如果系统尚未安装 Python 虚拟环境组件，先运行：

```bash
sudo apt update
sudo apt install -y python3 python3-venv
```

然后在项目目录运行：

```bash
git clone https://github.com/YOUR_NAME/YOUR_REPOSITORY.git badminton_booking_live
cd badminton_booking_live
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m playwright install --with-deps msedge
cp .env.example .env
```

标准运行命令：

```bash
cd /path/to/badminton_booking_live
systemd-inhibit --what=sleep --why="Badminton booking" env LIVE_BOOKING_CONFIRM=I_UNDERSTAND_THIS_CREATES_REAL_BOOKINGS .venv/bin/python main.py --live --release-delay-seconds 0
```

Ubuntu 必须保持图形桌面会话登录，并允许 Edge 窗口启动。若系统没有 `systemd-inhibit`，请在电源设置中手动关闭自动睡眠。

## 配置本机账号

打开刚复制出的 `.env`，填写：

```dotenv
CONTACT_PHONE="手机号"
PORTAL_USERNAME="学号或工号"
PORTAL_PASSWORD="密码"
LIVE_BOOKING_CONFIRM=I_UNDERSTAND_THIS_CREATES_REAL_BOOKINGS
```

`.env` 只应保存在本人电脑上。在 macOS Finder 中可以按 `Command + Shift + .` 显示隐藏文件。

如需调整场地、时间或最大预约数，编辑 `config.yaml`。真实运行前确认：

```yaml
booking:
  live_enabled: true
```

## 先执行安全测试

Dry Run 会扫描并选择方案，但阻止真实提交。

macOS / Ubuntu：

```bash
.venv/bin/python main.py --run-now --once
```

Windows PowerShell：

```powershell
.\.venv\Scripts\python.exe .\main.py --run-now --once
```

运行自动化测试：

```bash
.venv/bin/python -m pytest -q
```

Windows PowerShell 对应命令：

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

## 本项目作者电脑上的命令

下面的绝对路径仅适用于当前开发电脑，其他使用者不应照抄，应使用前文的通用项目路径。

推荐打开图形控制页面：

```bash
cd /Users/zhuran/badminton_booking_live
.venv/bin/python ui_server.py
```

也可以直接在 Finder 中双击项目里的 `start_ui.command`。

如需继续使用原来的命令行方式：

```bash
cd /Users/zhuran/badminton_booking_live
caffeinate -is env LIVE_BOOKING_CONFIRM=I_UNDERSTAND_THIS_CREATES_REAL_BOOKINGS .venv/bin/python main.py --live --release-delay-seconds 0
```

立即真实执行仅用于明确需要现在预约时。`--run-now` 会忽略定时等待和开放延时：

```bash
cd /Users/zhuran/badminton_booking_live
env LIVE_BOOKING_CONFIRM=I_UNDERSTAND_THIS_CREATES_REAL_BOOKINGS .venv/bin/python main.py --live --run-now
```

## macOS 定时启动（可选）

仓库内的 `launchd/com.zhuran.badminton-booking.plist` 是作者电脑的示例，包含作者本机绝对路径，并使用标准 `0` 秒延时。其他用户使用前必须把其中的 Python 路径、`main.py` 路径、工作目录和日志路径替换为自己的绝对路径。

安装、检查和卸载：

```bash
mkdir -p "$HOME/Library/LaunchAgents"
cp launchd/com.zhuran.badminton-booking.plist "$HOME/Library/LaunchAgents/"
launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/com.zhuran.badminton-booking.plist"
launchctl print "gui/$(id -u)/com.zhuran.badminton-booking"
launchctl bootout "gui/$(id -u)" "$HOME/Library/LaunchAgents/com.zhuran.badminton-booking.plist"
```

每天 `07:57` 自动唤醒：

```bash
sudo pmset repeat wakeorpoweron MTWRFSU 07:57:00
pmset -g sched
```

取消重复唤醒：

```bash
sudo pmset repeat cancel
```

自动唤醒不会输入登录密码，也不能可靠覆盖普通合盖休眠。最可靠状态仍是接电、开盖、已登录并锁屏。

## 交给 Codex 部署

可以在仓库根目录把下面这段话直接发给 Codex：

> 请检测当前操作系统，并按照 README 的 macOS、Windows 或 Ubuntu 部署步骤安装此项目。创建项目内的 `.venv`，安装 `requirements.txt` 和 Microsoft Edge Playwright 通道，复制 `.env.example` 为 `.env`，但不要读取、填写或输出任何账号密码，也不要执行 `--live`。最后运行测试并告诉我如何在本机填写 `.env`。正式命令使用 `--release-delay-seconds 0`，从 08:00:00 开始探测。

## 上传更新到 GitHub

本仓库已经连接到 `https://github.com/Zeroran05/badminton_booking_live.git`，当前分支为 `main`。确认 `git status` 中没有个人文件后，可以运行：

```bash
cd /Users/zhuran/badminton_booking_live
git status
git add .
git commit -m "Add local booking dashboard"
git push
```

`.env`、`data/`、浏览器资料、日志和截图都已加入 `.gitignore`。`start_ui.command` 的可执行权限也会由 Git 一并保存，其他 macOS 用户克隆后可以直接使用。

## 结果与排错

- `BOOKING_SUCCESS`：服务器明确返回预约成功。
- `RELEASE_NOT_OPEN`：服务器尚未真正开放，程序会继续短间隔重试。
- `logs/latest.log`：完整运行日志和毫秒级时间。
- `logs/latest_scan.json`：最近一次场地状态和选择方案。
- `screenshots/submit_result_*.png`：提交结果页面。

`.env`、`.venv`、浏览器资料、日志和截图均已写入 `.gitignore`，不会在正常的 `git add .` 中被提交。
