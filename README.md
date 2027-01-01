# TacGrid Terminal · 战雷战术小地图终端

> **非官方分支 / Unofficial fork**：本仓库是基于 [Fish-Fy/WTmonitorTerminal](https://github.com/Fish-Fy/WTmonitorTerminal) 的非官方分支，由 [GlaringMarvel](https://github.com/GlaringMarvel) 维护，原作者为 Fish-Fy。原项目署名与 PolyForm Noncommercial 1.0.0 许可均保留；程序内部名称、可执行文件和现有发布附件仍沿用上游的 `WTMonitorTerminal` 命名。本分支不代表上游官方。

Windows 桌面战术面板，汇总 War Thunder 本地 `127.0.0.1:8111` 接口提供的地图、击杀文案与飞行仪表数据，支持地图标点、手机浏览器只读显示，以及可选的独立数据链模式。

[English](#english) · [PC 端更新日志](更新日志.md) · [开发引导 AGENTS.md](AGENTS.md)

## 下载与运行

本仓库的 **Releases** 页面提供以下三个附件（请以实际 Release 为准）：

| 附件 | 内容 | 放置方式 |
|---|---|---|
| `WTMonitorTerminal.rar` | 完整程序：压缩包顶层为 `WTMonitorTerminal\`，内含 `WTMonitorTerminal.exe` 与 `_internal\` | 解压到一个可写的普通文件夹；不要直接在压缩包里双击运行 |
| `maps.zip` | 地图包：压缩包顶层为 `maps\`，内含各场景的 `base.png`、`thumb.png`、`meta.json` | 解压到程序目录的 `data\` 下，使路径成为 `data\maps\<场景>\...` |
| `dma_map_config.json` | 数据链地图配对与本地坐标范围配置 | 仅在使用数据链时放到程序根目录，与 `WTMonitorTerminal.exe` 同级 |

- 本仓库不发布自动更新包或轻量更新包；升级请下载新的 `WTMonitorTerminal.rar`，并保留自己的 `config.yaml` 与 `data`。
- 完整程序包解压后只有 `WTMonitorTerminal\` 目录。许可文本在 `_internal\LICENSE` 与 `_internal\assets\fonts\rajdhani\OFL.txt`；当前发布包不含单独的 `licenses\` 目录或 `使用说明.txt`。
- 首次启动没有 `config.yaml` 时，程序会尝试从包内复制默认配置；源码运行时也可以把 `config.example.yaml` 复制为 `config.yaml`。`data\` 会在首次运行时自动创建。
- 游戏运行且本地 `8111` 接口有数据时，程序会自动读取；没有实时数据时，可使用地图库中已缓存的地图规划。
- 程序没有受信任的代码签名，下载或首次运行可能出现 Windows 提示；请只从本仓库 Release 页面下载。Release 说明会列出三个附件的 SHA-256；校验值只用于确认文件完整性，不等同于安全认证。

## 运行时文件放在哪里

以下路径以程序根目录为基准：源码运行时是 `main.py` 所在目录，打包后是 `WTMonitorTerminal.exe` 所在目录。

| 路径 | 是否必需 | 说明 |
|---|---|---|
| `WTMonitorTerminal.exe` | 是 | 双击启动；打包版自带 Python 运行时，无需安装 Python。 |
| `_internal/` | 是 | 打包的 Python/PySide6 运行时、图标、字体、手机页静态文件和数据链资源；当前 Release 的 `WTMonitorTerminal.rar` 内含数据链图标。只读资源，不要拆散。 |
| `_internal\LICENSE`、`_internal\assets\fonts\rajdhani\OFL.txt` | 建议保留 | 项目许可与 Rajdhani 字体许可文本；当前发布包没有单独的 `licenses/` 目录。 |
| GitHub Release 说明 | 建议查看 | 当前发布包不附单独的 `使用说明.txt`；下载、解压、版本与 SHA-256 见 Release 说明。 |
| `config.yaml` | 运行配置 | 本机设置，默认由 `config.example.yaml` 复制而来；可保存游戏昵称、轮询、告警、手机显示等。 |
| `data/` | 首次运行创建 | 本机数据：`maps` 地图缓存、`schemes` 方案、`ui_state.json` 界面偏好、`statics.json` 对局静态要素缓存、`net_client.id` 客户端标识、诊断记录等。升级时保留。 |
| `data/maps/` | 可选，数据链地图需要 | 底图、缩略图和布局索引；由 Release 的 `maps.zip` 解压到 `data\` 得到，也可以运行过程中从游戏自动缓存。 |
| `dma_map_config.json` | 仅数据链 | 数据链地图配对与本地坐标范围配置；使用 Release 附件或源码根目录版本，放到程序根目录；只读，修改后需重启。 |
| `net_client.json` | 仅数据链 | 默认 Hub 的地址、密钥和连接偏好。**不要提交或公开分享**。 |
| `net_client.frp.json` | 可选 | FRP 直连的独立配置，字段与 Hub 相同。**不要提交或公开分享**。 |
| `net_client.example.json` | 示例 | 可公开的占位模板；真实密钥和服务器地址不要放进示例。当前 Release 未附，需从源码仓库复制。 |

### 可选：启用数据链

数据链模式需要一个独立的 C++ 数据链后端（不在本仓库内）。请按以下步骤准备本机配置：

> 数据链前端使用**未加密 TCP**，`client_key` 会在握手中发送；请只在可信的局域网/私网使用，不要把数据链端口暴露到公网。更新器使用的是 HTTPS，两种链路不要混为一谈。
>
> 当前 `build_share.py` 不会自动收录 `net_client.example.json`、`dma_map_config.json` 或 `assets/datalink/*.svg`；若使用该脚本生成的包，请先从源码仓库补齐这些文件。

1. 将 `net_client.example.json` 复制为 `net_client.json`；示例中的 `auto_connect` 为 `false`，`client_key` 为空。
2. 填写后端的 `heartbeat_host` / `heartbeat_port` 和 32 位十六进制 `client_key`，把 `auto_connect` 改为 `true`（或按网络状态页的提示手动重连）。
3. 将 `dma_map_config.json` 放在程序根目录；将 Release 的 `maps.zip` 解压到程序目录的 `data\`，形成 `data\maps`。
4. 每次启动默认选择 Hub。如需备用直连，再从同一模板创建 `net_client.frp.json`，填写直连地址和密钥。服务端返回的数据节点地址也须可达。进入「数据链 → 网络状态」，选「FRP 直连」并点「切换并连接」。重连只重读当前来源，断线不自动切源。
5. Hub 和 FRP 直连都需要支持 **V4 布局 2** 的服务端，心跳口和数据口均须确认该布局。旧版服务无法连接，客户端不会自动降版。心跳已连接但数据口不可用时，仍可接收仅玩家的降级流。炮口方向、瞄准与导弹告警需要正式流提供相应字段。两份网络配置和 `data/net_client.id` 都仅供本机使用。

8111 模式无需网络配置。缺少 FRP 配置不影响 Hub，切换时本地配置检查失败会保留当前连接。

## 从源码运行（换主机）

### 环境

- Windows 10/11 x64；当前本机环境为 Windows x64 + **Python 3.13.4**。`requirements.txt` 使用下界约束，不能据此保证所有 3.12+ 版本都可用。
- 可用 Git 克隆仓库，也可以下载仓库 ZIP。
- 联网安装 Python 依赖；如果只使用 8111 模式，运行时不需要联网（数据链可选）。

```powershell
git clone https://github.com/GlaringMarvel/tacgrid-terminal.git tacgrid-terminal
cd tacgrid-terminal
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item config.example.yaml config.yaml
.\.venv\Scripts\python.exe main.py
```

- 上游原项目为 [Fish-Fy/WTmonitorTerminal](https://github.com/Fish-Fy/WTmonitorTerminal)；本分支地址为 `GlaringMarvel/tacgrid-terminal`。
- `.venv` 必须位于项目根目录，`启动终端.bat` 固定调用 `.venv\Scripts\python.exe`。也可以直接运行它，出错时窗口会停住显示错误。
- 源码运行不启用内置更新入口（冻结版才会读取 `update-version.txt`）。
- 仓库不包含预缓存地图。首次运行会创建 `data/`，运行中可自动缓存遇到的底图；要直接获得完整地图库，请使用 Release 的 `maps.zip` 解压到 `data\`。
- 如需数据链，按上节创建根目录 `net_client.json`，并准备 `dma_map_config.json` 和数据链底图。

## 构建步骤

### 1. 本地开发构建

开发构建用于本机测试，不是完整发布包：

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-build.txt
.\打包.bat
```

产物在 `dist\WTMonitorTerminal\`，只有 `WTMonitorTerminal.exe` 和 `_internal\`；不会自动附带 `config.yaml`、`licenses`、`使用说明.txt`、`data\maps` 或数据链根配置。`wt_terminal.spec` 会把 `config.example.yaml`、`LICENSE`、`assets` 和 `src/web/static` 打进 `_internal`。

### 2. GitHub Release 附件（当前分支）

本分支当前的 GitHub Release 直接上传 `dist\` 下的三个文件：

- `dist\WTMonitorTerminal.rar`：完整程序包（顶层 `WTMonitorTerminal\`，内含 `WTMonitorTerminal.exe` 与 `_internal\`），不含 `data\maps`。
- `dist\maps.zip`：独立地图包（顶层 `maps\`，解压到程序目录的 `data\` 下）。
- `dist\dma_map_config.json`：数据链地图配对与坐标范围配置。

发布前请确认三个文件来自可信构建，且附件中没有真实 `net_client.json`、`net_client.frp.json`、个人 `config.yaml`、`data\`、`data\net_client.id`、诊断日志或个人方案。`.gitignore` 只影响 Git，不会阻止手动压缩。不要直接压缩整个工作目录。当前发布不包含自动更新包或轻量更新包，Release 说明需列出各附件 SHA-256。

`tools\build_share.py` 仍保留上游的隔离 ZIP 构建流程，供需要时使用；它不是当前 Release 附件的生成脚本。若使用它：

```powershell
.\.venv\Scripts\python.exe tools\build_share.py --tag YYYYMMDD
```

- 把 `YYYYMMDD` 换为 8 位日期（例如 `20261219`）；产物文件名会使用该 tag。
- 产物在 `release\`：完整程序 ZIP、同名 `.sha256`、`...-validation.json`；ZIP 顶层是 `WTMonitorTerminal\`，不含 `data/maps`。
- 不要传 `--include-maps`（那会把地图打进程序包）；不要传 `--version` / `--light-base`。`--version` 不只是写版本号：它会生成 `update-version.txt`、`install_update.ps1` 和 Update/Light 包，让冻结版启用旧在线更新流程；而 `src/updater.py` 仍指向旧发布源。当前本项目不发布更新包，地图包由发布者另行制作和上传。
- 需要 PyInstaller 6.22.3；`requirements-build.txt` 记录了当前构建环境使用的工具版本。`build_share.py` 依赖 PyInstaller 私有 API，升级 PyInstaller 前需先检查兼容性。
- **上游工具注意**：按当前 `build_share.py` 的静态检查，它的 assets 白名单只复制 `app.ico`、字体/OFL（`--version` 时还复制 `install_update.ps1`），尚未包含 `assets/datalink/*.svg`、`dma_map_config.json`、`config.example.yaml`、项目根 `LICENSE` 或 `net_client` 示例；`--include-maps` 会包含 `data/maps` 中所有合格场景，也不生成独立地图包。详见 [AGENTS.md](AGENTS.md) 的“已知坑和待核实”。

### 3. 发布前建议核对的运行文件

- `WTMonitorTerminal.rar` 解压后：`WTMonitorTerminal.exe`、`_internal\`，以及 `_internal\LICENSE`、`_internal\assets\fonts\rajdhani\OFL.txt`；当前包不含顶层 `licenses\`、`使用说明.txt`、`config.yaml`、真实 `net_client.json` 或 `data\`。
- `maps.zip`：顶层 `maps\`，解压后应与 `data\maps` 对应；个人 `data\schemes`、`data\ui_state.json` 不要被覆盖。
- 三个附件均需与 Release 说明中的 SHA-256 一致；`dma_map_config.json` 应同时与源码根目录版本一致。
- 版本信息：`assets\version_info.txt` 与程序文件属性当前为 `1.0.0.0`。发布不要使用 `build_share.py --version`，避免启用旧更新流程。

## 主要功能

- 实时战术地图、轨迹、出生点和占领区显示，以及地图缓存、地图库管理、人工命名和重复底图整理。
- 实战地图可按实际网格和距离固定裁切；地图库可预览已收录任务范围。地图坐标呼叫会闪烁提示，带方位的空袭呼叫会在地图边缘显示角度。
- 战斗提示可选翻译非中文聊天；默认关闭，开启后待翻译文本会发送给所选服务。
- 地图标点、连线和路线规划，支持离线编辑；标点方案可绑定多个任务并复制/导入分享码。
- 本局载具识别、敌友分组和击杀统计；可选高亮本局击毁过自己的玩家；含击杀流与无线电告警。
- 飞行仪表与两种姿态仪样式，含飞机倾斜/地平线保持水平样式；有告警与燃油续航提示。
- 手机浏览器只读显示地图和名单，同一局域网使用；电脑和手机可分别固定陆战图、空战图或跟随载具，手机显示默认关闭。
- 可选数据链模式支持 Hub 和 FRP 直连，可显示玩家、载具、弹药、阵亡标记、残影和组队队友。可在玩家设置中选择车体朝向、炮口朝向和瞄准告警，在弹药设置中开启导弹告警。此仓库不含后端。

## 数据、范围与许可

程序只读取本地 8111 接口及你配置的数据链；不注入、不读取游戏内存、不修改游戏文件。能显示的信息取决于数据源实际提供的内容。

个人地图、方案、偏好和昵称分别保存在 `data` 与 `config.yaml`，不在本仓库内；不同用户的这些目录互不影响。手机显示需在程序中手动开启；开启后在同一局域网内无鉴权，请只在可信网络使用。

源码采用 [PolyForm Noncommercial License 1.0.0](LICENSE)；商业使用需另行获得授权。第三方组件适用各自许可，发布包内的许可文本（`_internal/LICENSE`、`_internal/assets/fonts/rajdhani/OFL.txt`）请保留；字体为 Rajdhani（SIL OFL，见 `assets/fonts/rajdhani/OFL.txt`）。地图与任务素材有各自来源与权利声明，随独立地图包按其说明提供。

## 常见问题

**打开后没有实时数据？** 确认游戏正在运行、本机 `8111` 接口可访问，并已进入有数据的场景；敌友识别还需要设置本人游戏昵称。

**为什么 Windows 提示未知发布者？** 当前版本没有受信任的代码签名证书。Release 说明会列出附件的 SHA-256；请对照它确认下载到的压缩包完整；校验值不等同于安全认证。

**怎么升级？** 下载新的 `WTMonitorTerminal.rar`，关闭旧程序后解压到新目录，再把旧目录的 `config.yaml` 和 `data` 复制过去。本项目不发布在线更新包，请以 Release 页面为准。

**地图包是什么？** 地图库单独发布为 `maps.zip`，不在 `WTMonitorTerminal.rar` 中；将其解压到程序目录的 `data\` 下形成 `data\maps`，保留自己的 `data\schemes` 等个人数据。

**反馈问题时提供什么？** 请提供版本、复现步骤、预期结果和截图。分享配置或截图前，先检查是否包含昵称、局域网地址、`net_client.json` 的密钥或其他个人信息。

## 致谢

WTMonitorTerminal 原项目由 Fish-Fy 开发和维护；TacGrid Terminal 非官方分支由 GlaringMarvel 维护。感谢 OpenAI Codex 协助功能实现、问题排查和测试。

## English

TacGrid Terminal is an unofficial fork of WTMonitorTerminal by Fish-Fy, maintained by GlaringMarvel. It is a Windows desktop tactical panel for War Thunder that combines map data, kill messages, and flight instrument readings from the game's local interface at `127.0.0.1:8111`, supports map markers and a read-only phone view, and includes an optional separate data-link mode.

See the [PC changelog (Chinese)](更新日志.md) and the [developer guide](AGENTS.md).

### Download and run

The repository's **Releases** page provides the following three assets (see the actual Release for the current files):

| Asset | Contents | Placement |
|---|---|---|
| `WTMonitorTerminal.rar` | Full program: the archive contains a top-level `WTMonitorTerminal\` folder with `WTMonitorTerminal.exe` and `_internal\` | Extract to a normal, writable folder; do not run it from inside the archive |
| `maps.zip` | Map pack: the archive contains a top-level `maps\` folder with each scene's `base.png`, `thumb.png`, and `meta.json` | Extract into `data\` under the program folder so the result is `data\maps\<scene>\...` |
| `dma_map_config.json` | Data-link map pairing and local bounds | Only for data-link mode: place it in the program root beside `WTMonitorTerminal.exe` |

- No automatic-update or light-update packages are published. To upgrade, download the new `WTMonitorTerminal.rar` and keep your `config.yaml` and `data`.
- The program archive extracts to a single `WTMonitorTerminal\` folder. License texts are at `_internal\LICENSE` and `_internal\assets\fonts\rajdhani\OFL.txt`; the current release includes no separate `licenses\` folder or `使用说明.txt`.
- If `config.yaml` is missing on first launch, the app copies a default when available; for source runs you can also copy `config.example.yaml` to `config.yaml` yourself. `data\` is created on first launch.
- When War Thunder is running and the local interface on port 8111 has data, the panel reads it automatically. Cached maps remain usable for planning without live data.
- The program is not code-signed, so Windows may show a warning. Download only from this repository's Releases page. The Release notes list the SHA-256 of all three assets; a matching hash verifies file integrity, not publisher identity.

### Runtime files

Paths below are relative to the program root: the directory containing `main.py` when running from source, or the directory containing `WTMonitorTerminal.exe` after packaging.

| Path | Required | Purpose |
|---|---|---|
| `WTMonitorTerminal.exe` | Yes | Portable launcher; it bundles the Python runtime, so no separate Python install is needed. |
| `_internal/` | Yes | Packaged Python/PySide6 runtime, icons, fonts, phone-page static files, and data-link resources; the current Release's `WTMonitorTerminal.rar` includes the data-link icons. Keep it together and read-only. |
| `_internal\LICENSE`, `_internal\assets\fonts\rajdhani\OFL.txt` | Recommended | Project and Rajdhani font license texts; the current release has no separate `licenses/` folder. |
| GitHub Release notes | Recommended | The current release has no separate `使用说明.txt`; download, extraction, version, and SHA-256 details are in the Release notes. |
| `config.yaml` | Runtime config | Local settings such as nickname, polling, alerts, and phone display; starts from `config.example.yaml`. |
| `data/` | Created on first run | Local maps, `schemes`, `ui_state.json`, `statics.json`, `net_client.id`, diagnostics, and similar data. Preserve during upgrades. |
| `data/maps/` | Optional; needed by data-link map layouts | Base images, thumbnails, and layout metadata. Extract the Release's `maps.zip` into `data\` to install the full library; maps can also be cached while playing. |
| `dma_map_config.json` | Data-link only | Data-link map pairing and local bounds; use the Release asset or the source-tree copy and place it in the program root; read-only, restart after editing. |
| `net_client.json` | Data-link only | Default Hub address, secret key and connection preferences. **Never commit or share it.** |
| `net_client.frp.json` | Optional | Independent FRP direct profile with the same fields. **Never commit or share it.** |
| `net_client.example.json` | Example | Public placeholder template; contains no real key or server address. The current Release does not include it; copy it from the source tree. |

### Optional data-link setup

The data-link mode needs a separate C++ backend (not included in this repository).

> The data-link frontend uses **plain TCP, not TLS**, and sends `client_key` during the handshake. Use it only on a trusted LAN/private network and never expose its ports to the public Internet. The updater uses HTTPS; do not confuse the two paths.
>
> Current `build_share.py` does not automatically include `net_client.example.json`, `dma_map_config.json`, or `assets/datalink/*.svg`; add them from the source tree if you use that script's package.

1. Copy `net_client.example.json` to `net_client.json`. The example has `auto_connect: false` and an empty `client_key`.
2. Fill in the backend's `heartbeat_host` / `heartbeat_port` and a 32-character hexadecimal `client_key`, then set `auto_connect` to `true` (or use the network status page to reconnect manually).
3. Place `dma_map_config.json` at the program root; extract the Release's `maps.zip` into `data\` to create `data\maps` (maps can also come from the live cache).
4. Each launch selects Hub. For direct access, copy the template to `net_client.frp.json` and fill in its own endpoint and key. The advertised data node must also be reachable. In the data-link network status page, select **FRP direct** and click **Switch and connect**. Reconnect reloads the active profile. Switching is manual.
5. Hub and FRP direct both require **V4 layout 2** on the heartbeat and data ports. The client rejects older versions without retrying a lower version. If only the heartbeat connection is available, the client can still receive a players-only stream. Gun direction, aim warnings and missile warnings require the corresponding fields on a full stream. Keep both profiles and `data/net_client.id` private.

Normal 8111 mode needs neither profile. Hub works without an FRP profile. A failed local configuration check leaves the active connection intact.

### Run from source

Environment: Windows 10/11 x64; the current local environment uses **Python 3.13.4**. `requirements.txt` only declares lower bounds. Git is optional.

```powershell
git clone https://github.com/GlaringMarvel/tacgrid-terminal.git tacgrid-terminal
cd tacgrid-terminal
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item config.example.yaml config.yaml
.\.venv\Scripts\python.exe main.py
```

The upstream project is [Fish-Fy/WTmonitorTerminal](https://github.com/Fish-Fy/WTmonitorTerminal); this fork is `GlaringMarvel/tacgrid-terminal`.

`启动终端.bat` calls `.venv\Scripts\python.exe` and keeps the window open on errors. Source runs do not enable the updater. The repository contains no preloaded maps: extract the Release's `maps.zip` into `data\` or let maps cache during play.

### Build

Local development build (not a full release package):

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-build.txt
.\打包.bat
```

This produces `dist\WTMonitorTerminal\` with only the exe and `_internal`; it does not include `config.yaml`, `licenses`, `使用说明.txt`, maps, or data-link root configuration.

### GitHub Release assets (current fork)

The current fork uploads the following three files from `dist\` directly to its GitHub Release:

- `dist\WTMonitorTerminal.rar`: full program archive (top-level `WTMonitorTerminal\`, containing `WTMonitorTerminal.exe` and `_internal\`), without `data\maps`.
- `dist\maps.zip`: separate map pack (top-level `maps\`, to be extracted into `data\` under the program folder).
- `dist\dma_map_config.json`: data-link map pairing and bounds.

Before publishing, verify that the three files come from a trustworthy build and that they contain no real `net_client.json`, `net_client.frp.json`, personal `config.yaml`, `data\`, `data\net_client.id`, diagnostics, or personal schemes. Keep local files out of manual archives as well. This fork publishes no automatic or lightweight update packages. List each asset's SHA-256 in the Release notes.

`tools\build_share.py` still provides the upstream isolated ZIP pipeline for when it is needed; it is not the generator for the current release assets. If you use it:

```powershell
.\.venv\Scripts\python.exe tools\build_share.py --tag YYYYMMDD
```

- Replace `YYYYMMDD` with an 8-digit date (for example, `20261219`); the artifact filenames use that tag.
- The output under `release\` is a full program ZIP, matching `.sha256`, and `...-validation.json`; the ZIP has a top-level `WTMonitorTerminal\` folder and no `data/maps`.
- Do not pass `--include-maps` (it bundles maps into the program package). Do not pass `--version` / `--light-base`: `--version` also generates `update-version.txt`, `install_update.ps1`, and Update/Light packages, enabling the legacy updater whose repository constants still point to the old release source. No update packages are published; the map pack is prepared and uploaded separately.
- Requires PyInstaller 6.22.3; `requirements-build.txt` records the tool versions used by the current build environment. `build_share.py` relies on private PyInstaller APIs; check compatibility before upgrading PyInstaller.
- **Upstream tooling note:** the current `build_share.py` asset whitelist only copies `app.ico` and the font/OFL files (plus `install_update.ps1` when `--version` is used). It does not include `assets/datalink/*.svg`, `dma_map_config.json`, `config.example.yaml`, the root `LICENSE`, or the network example; `--include-maps` includes every qualifying scene under `data/maps` and does not create a standalone map pack. See [AGENTS.md](AGENTS.md) for details.

### Features

- Live tactical map with trails, spawn points, capture zones, map caching and library management, manual names, and duplicate cleanup.
- Fixed crop using live grid/distance, known mission-boundary preview, map callouts, and air-raid bearing arrows.
- Optional translation of non-Chinese chat (off by default; enabled text is sent to the selected provider).
- Markers, links, and route planning with offline editing, task-binding, share codes, areas, and import preview.
- Match roster, friendly/enemy grouping, kill statistics, optional killer highlighting, kill feed, and radio alerts.
- Flight instruments, two attitude styles, alerts, and fuel-endurance estimates.
- Read-only phone browser view over the local network; phone display is off by default.
- Optional data-link mode supports Hub and FRP direct, players, vehicles, ammunition, death markers, ghosts and squadmates. Player settings include hull and gun direction and aim warnings. Ammunition settings include missile warnings.

### Data, scope, and license

The app reads the local 8111 interface and your configured data-link backend only. It does not inject code, read game memory, or modify game files. Your nickname, maps, schemes, and preferences live in `config.yaml` and `data`, not in this repository. Phone display is off by default and has no authentication once enabled; use it only on trusted local networks.

The source is licensed under [PolyForm Noncommercial License 1.0.0](LICENSE); commercial use requires separate permission. Third-party components keep their own licenses; keep the license texts inside distributed packages (`_internal/LICENSE`, `_internal/assets/fonts/rajdhani/OFL.txt`). Rajdhani is under SIL OFL (see `assets/fonts/rajdhani/OFL.txt`). Map and mission assets have their own sources and notices, provided in the separate map pack.

### FAQ

**No live data?** Check that War Thunder is running, the local interface on port 8111 is reachable, and a data-bearing session is active. Set your in-game nickname for friend/enemy identification.

**Unknown publisher warning?** The build is not code-signed. The Release notes list SHA-256 hashes for the release assets; compare your download against them. A matching hash verifies integrity, not publisher identity.

**How do I upgrade?** Download the new `WTMonitorTerminal.rar`, close the old program, extract it to a new folder, and copy your old `config.yaml` and `data`. No online update package is published for this repository.

**What about maps?** The map library is published separately as `maps.zip`, not inside `WTMonitorTerminal.rar`. Extract it into `data\` to create `data\maps`, keeping your existing `data\schemes` and other personal data.

**Bug reports?** Include version, steps, expected behaviour, and screenshots. Check for your nickname, local network addresses, the `net_client.json` key, or other personal information before sharing configs or screenshots.
