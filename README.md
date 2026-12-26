# HIT Courts · 哈工大约场助手

在 Windows 或 macOS 上用 `qc` 或 Codex 查询羽毛球场、健身房、乒乓球馆和游泳馆。说「查一下明晚七点到九点哪些馆有羽毛球场」，Agent 就能读取场馆、时段、余量与价格。查询和预览不下单。

非校方应用。需要本人有权限的学校账号，请遵守场馆预约规则。**学校统一认证使用 HTTPS，场馆业务接口使用 HTTP，场馆令牌在传输中可能被截获。** 仅在可信网络操作。若不能接受此风险，请勿登录。无需部署网站、配置服务器或分享账号。

## Windows 安装

准备 64 位 Python 3.10 或更新版本（建议 3.12）、Git 和 PowerShell 5.1 或更新版本。使用本人的普通用户终端，不需要 Xcode、WSL 或管理员权限。

```powershell
git clone https://github.com/yeap531/hit-courts.git
cd hit-courts
.\install.ps1
$env:Path = "$env:LOCALAPPDATA\HIT-Courts\bin;$env:Path"
qc.cmd sports
qc.cmd login --web
```

路径只对当前窗口生效。新窗口可直接执行 `& "$env:LOCALAPPDATA\HIT-Courts\bin\qc.cmd" status`。已装多个 Python 时，用 `.\install.ps1 -Python 'C:\路径\python.exe'` 指定。若计算机策略不允许 PowerShell 脚本，请按设备管理要求处理，不必为本工具更改系统策略。

在 Windows PowerShell 中，以下示例的 `qc` 统一替换成 `qc.cmd`。如需程序化读取中文 JSON，子进程输出按 UTF-8 解码。安装器会同时安装 Codex Skill，不会自动登录或启用后台。命令已存在时会停止。

## macOS 安装

需要 macOS、Git、Xcode Command Line Tools 和可创建 `venv` 的 Python 3.10+。建议 Python 3.12。缺少编译工具时先运行 `xcode-select --install`。如系统的 `python3` 版本过低，可从 [Python 官网](https://www.python.org/downloads/macos/) 安装新版，或设置 `PYTHON` 指向已有的解释器。无需 `sudo`。

```sh
git clone https://github.com/yeap531/hit-courts.git
cd hit-courts
./install.sh
export PATH="$HOME/.local/bin:$PATH"
qc sports
qc probe
```

`export` 只对当前终端生效。其他终端可直接运行 `~/.local/bin/qc`。已装多个 Python 时可把安装行换成 `PYTHON="$(command -v python3.12)" ./install.sh`。安装器创建独立环境、编译钥匙串组件并安装 [Codex Skill](skills/hit-courts/SKILL.md)。遇到同名文件会停止。安装本身不会登录、约场或启动后台任务。

## 登录并查场

在 Codex 里说「用 `$hit-courts` 打开网页登录」，或在终端执行以下命令。

```sh
qc login --web
```

浏览器会打开 `127.0.0.1` 上的本机临时页。输入学号和密码，按需完成人工验证。若需要自动重登，勾选「同时在本机加密保存密码」。未勾选时只保存会话。页面在登录成功后或 10 分钟后停止服务。学校 Cookie 在 Windows 使用当前用户的 DPAPI 加密保存，在 macOS 使用登录钥匙串，不依赖浏览器保持打开，也不交给第三方托管。`qc login --web --no-open` 只打印地址，适合由 Agent 在同一台电脑 的内置浏览器打开。

不方便使用浏览器时可以在终端执行 `qc login`，或用 `qc login --remember` 明确允许保存密码和自动重登。不要把密码或短信发到对话中。

看到「登录成功」或 `logged_in` 后执行以下只读命令。

```sh
qc check
qc venues
qc slots 明天 19-21
qc slots 明天 --sport 羽毛球
qc slots 明天 --sport 乒乓球馆
qc slots 周三 --sport 健身房
qc slots 后天 --sport 游泳馆
qc book 明天 19-21 --sport 羽毛球    # 只预览
qc plans
```

在新的 Codex 对话里可以直接说「用 `$hit-courts` 查明天的乒乓球馆，按时间列出余量和价格」。其他支持执行命令的 Agent 可以直接读取标准输出的 JSON。网页登录先返回临时地址，完成后再返回登录结果。退出码 `0` 表示命令完成，`2` 表示出错。`qc probe` 只查公开入口，`qc status` 只看本机状态，`qc check` 才验证真实会话。

## 读懂查询和预约结果

- 日期按北京时间解析，支持今天起 14 天内的 `YYYY-MM-DD`、今天、明天、后天或周几。`19` 只选 19 点开始的一格，`19-21` 预览要求连续、完整匹配。
- 首次全馆查询需要逐馆确认项目。项目编号和名称在本机缓存 4 小时，指定场馆时重新核实。余量和价格每次实时查询。`qc venues` 返回本账号可见的 `placeId`、`sportId` 和名称。`qc slots` 按场馆和项目列出 `calendars`。`unreadable` 非空时有数据缺失，不能据此断言无场。`price` 为空不代表免费。
- `available` 表示查询时可约，`waitlist` 表示候补。羽毛球的 `scheduled` 依照历史规则估算放场时间，`template=true` 来自其他日期的时段模板。其余项目只展示学校实际返回的时段。实际开放、余量和收费以校方为准。
- 真实预约必须先核对日期、项目、馆名、时间、收费及 `blocked`。明确要下单时，在预览命令后追加 `--place-id` 和实际场馆编号、`--sport-id` 和实际项目编号，以及 `--submit`。已放场时可能立即下单。多段分开提交，可能只成功一段，不能保证同一块场地，也不锁价。用户要求这些条件时不要提交。
- `plan_created` 说明已记录。`qc plans` 只列本机创建的计划。只有 `done` 且有 `orderId` 才表示约到。`unknown`、提交后断网或进程中断时先查小程序，切勿直接重发。预约后立即在小程序核对场地和释放截止时间，按要求完成支付及添加同行人。部分免费场次也可能限时释放。

## 可选后台调度

在仓库目录执行对应命令。

| 平台 | 启用 | 关闭 |
| --- | --- | --- |
| Windows PowerShell | `.\background.ps1 enable` | `.\background.ps1 disable` |
| macOS | `./background.sh enable` | `./background.sh disable` |

用 `qc status` 确认 `scheduler` 和 `lastTick`。关闭调度会保留登录和计划。亦可使用 `qc run` 在单独终端前台运行。未启用调度时，未放场的计划会被拒绝，已放场的场次仍可尝试预约。

Windows 用户计划任务或 macOS LaunchAgent 每分钟检查本地计划。平时约每 4 小时检查一次场馆会话，计划执行前一小时内约每 10 分钟检查一次。电脑需要保持登录、唤醒、联网，且本机凭据可访问。休眠或离线可能错过放场。过期后先尝试学校会话，再按本人授权尝试密码登录。遇到额外验证会暂停，不自动发短信。请重新执行所选登录命令。不能保证永久在线。

## 文件和隐私

| 位置 | 内容 |
| --- | --- |
| `%LOCALAPPDATA%\HIT-Courts` | Windows 程序、专属 Python 环境、`bin\qc.cmd` 和 `data` 目录 |
| `%LOCALAPPDATA%\HIT-Courts\data\session.dpapi` | Windows 当前用户的加密会话与可选密码，不能直接复制给其他用户 |
| Windows 任务 `HIT-Courts-Tick` | 仅在本人启用后创建，使用交互登录用户身份 |
| `~/.local/bin/qc`、`~/.local/share/hit-qc` | 命令、程序、专属 Python 环境及钥匙串组件 |
| `${CODEX_HOME:-$HOME/.codex}/skills/hit-courts` | Agent 调用说明 |
| `~/Library/Application Support/HIT-QC` | 本地预约记录与调度状态，请勿公开 |
| macOS 登录钥匙串 `local.hit-qc.mini.v1` | 本人账号、学校会话、场馆令牌和可选密码 |
| `~/Library/LaunchAgents/local.hit-qc.tick.plist` | 仅启用后台时创建 |

一位系统用户绑定一个学校账号。重新执行 `qc login` 并成功登录后不再保存密码。本机凭据保护不能隔离同一用户权限下的不可信程序，请只授权可信的本机 Agent。分享本仓库即可，不要拷贝已安装目录或用户数据。

## 离线验证

在仓库目录运行 `~/.local/share/hit-qc/runtime/bin/python3 -IB tests/offline.py`（macOS），或 `& "$env:LOCALAPPDATA\HIT-Courts\runtime\Scripts\python.exe" -IB -X utf8 tests\offline.py`（Windows）。使用模拟学校接口、模拟钥匙串与临时目录，覆盖四项查询、会话续期、人工验证暂停、订单中断和重复提交保护。通过离线验证不代表个人账号已登录或真实订单已成功。
