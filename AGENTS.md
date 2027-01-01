# WTMonitorTerminal — Agent 开发指南

> 本文件是本仓库唯一的开发引导。改代码前先看“硬规则”，再用“功能 → 文件 + 符号”定位。
> 快照：2027-01-01。内容按当前工作树源码核对，**不写行号**。旧 `docs/` 已合并并移除，需要历史材料时看仓库外的清理备份。
> 本仓库是 Fish-Fy/WTmonitorTerminal 的非官方分支，由 GlaringMarvel 维护；程序内部名称与 Release 附件仍沿用 `WTMonitorTerminal`。
> 环境准备、运行文件布局、源码构建和发布方式见 [README.md](README.md)；本文件负责“代码在哪、怎么改、别踩什么”。

## 0. 项目速览

War Thunder 的第三方只读战术终端：Windows x64 桌面程序，读取游戏本机 `http://127.0.0.1:8111` 的 HTTP 数据，另有可选的 Hub / FRP 直连数据链模式（TCP，V4 布局 2）和局域网手机只读页面。

- Python 3.13.4 + PySide6；本机环境为 PyInstaller 6.22.3；`requirements.txt` 给的是下界约束。
- 8111 路线和可选数据链路线**同时运行**：数据链开关不停止 8111 的采集与地图/对局逻辑。
- 不注入游戏、不读游戏内存、不改游戏文件；能显示什么取决于数据源给什么。代码许可为 PolyForm Noncommercial 1.0.0。
- C++ 数据链后端不在本仓库；本文件只描述前端能核实的协议和实现，不把外部后端内部细节当事实。
- `python -m unittest discover -s tests -v` 覆盖数据链协议、会话、切源、告警和配对地图网格。协议及告警计算不加载 Qt。网格和告警界面测试使用 Qt 离屏窗口，未安装 PySide6 时跳过。当前没有 CI。`tools/public_smoke.py` 是发布构建用的隔离自检，调用 `run()` 会改写真实 `config.yaml` 的昵称，不要在本工作树直接调用。该文件没有 `__main__` 入口，直接执行 `python tools/public_smoke.py` 不会跑自检。
- `data/maps`、`.venv`、`build`、`dist` 等是本地数据/构建产物，不随 Git 提交；见 README 的布局说明。

## 1. 硬规则（违反容易出问题）

1. **保持只读边界**：8111 接口只读；不注入、不读游戏内存、不改游戏文件。数据链前端走明文 TCP（`asyncio.open_connection`，无 TLS），`client_key` 在握手时发送；只在可信网络使用，不要把它描述成已加密。更新器的 HTTPS 约束见第 11 条。
2. **数据链开关控制界面和地图**。`DmaModeController.__init__` 创建并启动 `NetClient`，`aboutToQuit` 调用 `NetClient.stop()`。不要在开关回调里启停网络。总开关开启时，两种子模式均停用原 8111 跟随，8111 采集照常运行。`LinkMap.active` 的条件是 `win.dma_mode.enabled and not win._map_locked`。
3. **线程和快照边界**。Qt 控件与绘制只在 UI 线程。网络线程只产不可变 `DataSnapshot`，经 `NetClient` 的锁接口读取，不碰 Qt。`LinkMap.tick()` 依次执行 `get_latest_snapshot → PlayerDirectory.accept → Layer.update → PlayerLayer.sync → Layer.sync_motion → PlayerFollow.sync`。每次只取一次快照，目录、图层、本人识别和跟随共用同一帧。
4. **观看口仅支持 V4 布局 2**。Hub 和 FRP 直连共用 `Session`。`Hello`、`DataHello` 都发送 `v=4 snap_layout=2`，`Welcome`、成功的 `DataAck` 必须唯一且精确回显两项。拒绝缺布局的旧 V4、V3 和 V2，不试解、不降版。心跳初次拒版、协商字段不合规或密钥错误时等手动重连。单个数据节点不兼容可尝试其他节点，心跳合法时允许仅玩家降级。`DataStart` 后的首张正式 SNAP 必须是关键帧。

   **观看数据**只用下行 META(21) 和 SNAP(19)。不读上行前缀或 team。每路独立持有 `Decoder`、压缩许可和名称缓存。META 先暂存，随下一份合法 SNAP 提交。正式关键帧只接纳本批匹配的槽位和修订。坏帧清本批暂存，保留已提交名称。

   **昵称**从 `cfg.identity.my_nick` 读取，用 `encode_nick` 编码，空格为 `%20`，字面 `+` 保留。变化时发 Stats，显式清空发 `nick=`，读取失败保留原订阅。撤下旧画面和待提交名称，正式流等待新关键帧，降级流等关闭确认后重新订阅。
5. **连续性身份只认 `entity_id`**：`map_tracks.row_key()` 是唯一身份入口；`slot` 只用于 META 查询，`rev` 只校验静态文本。0 编号只能用当帧临时键，不跨帧、不标记、不生成残影。`DataSnapshot.stream_epoch` 先于 `seq` 判断。切源、正式关键帧、协议或模式变化、序号回退、正式与降级切换均重建动态状态，目录清 `marks` 并递增 `epoch`。同一帧对象多次刷新不能重复清理。
6. **状态和坐标语义**：`EntityRow.state == 0` 为存活，非 0 一律按死亡；有效快照里玩家行消失表示离局，不能据此补阵亡叉。`pos`/`vel`/`air_vel` 三连值的索引 1 是竖直轴；地图投影用索引 0、2。缺省值用 `None` 表示，不能用真值判断“缺失”。
7. **实时图标与残影共用 `map_tracks.drawable()`**：存活、零坐标过滤、类型缺失的判断只改这一处。残影只针对“编号仍在当前快照、存活、敌方、本帧不可绘制且有最后有效位置”的单位；编号缺席、阵亡、0 编号、友军都不生成残影。不要恢复旧文档里“行消失生成残影/全空批量保护”的口径。
8. **玩家列表只读 `frame.players`**：`PlayerDirectory` 不能从 `Tracks.rows` 取数（8111 模式下 `Tracks` 会过滤友军）。标记 `marks` 只在内存，跨局边界和 `seq` 回退清理；只有组队昵称写入 `data/ui_state.json`。数据链开关开启但 `dma_full=False` 时列表仍可显示，地图不画数据链绿色队友和手动玩家准星。导弹告警准星独立于玩家标记。
9. **落盘边界**：`config.yaml` 只能经 `save_game_nickname()` 改昵称；界面偏好经 `agent/uiprefs.py::UiPrefs`；`data/` 是可写运行数据根。`dma_map_config.json` 只读，只在 `LinkMap` 初始化时加载一次。`mapimg.atomic_write` / `synchronized` 是地图和方案落盘的安全边界；坏方案文件不能当空库覆盖。
10. **分享格式只追加**：`src/store/share_binary.py::TYPES` 的类型 id 只能追加不能重排；改编码时保留旧分享码兼容、CRC/长度/数量校验。方案模型、区域几何校验见 `src/store/`。
11. **更新器安全边界**：改 `src/updater.py` 前先读文件头的安全边界；不要放宽 HTTPS/信任域限制、下载与解压大小、路径穿越/重解析点/加密条目检查，也不要改变安装脚本来源。当前仓库的发布约定是 GitHub Release 三个附件（`WTMonitorTerminal.rar`、`maps.zip`、`dma_map_config.json`），不提供更新包（见 README）。
12. **声音和主题**：只有 `src/ui/sfx.py` 允许发声，告警判定不要直接播音。`theme.py` 只管外壳，地图内部绘制色是用户红线；QSS 是 f-string，花括号要双写。
13. **工程约束**：`src/web/static/*` 改完必须重新打包才会进 exe；`wt_terminal.spec` 和 `build_share.py` 都 exclude 了 numpy 等大件，新增依赖前先核对。`打包.bat` 是 GBK + CRLF，其余源码/文档是 UTF-8；不少文件原为 CRLF（包括 `启动终端.bat`、`requirements.txt`），不要全局格式化或统一换行/编码。`build_share.py` 依赖 PyInstaller 私有 API，升级 PyInstaller 可能直接坏。
14. **文档纪律**：本文件是唯一开发引导，不写易漂移的行号，不再新建 `docs/`。改模块、符号、配置键、硬约束或已知坑时同步更新本文件；README 只负责环境/构建/发布，不复制这里的源码索引。

## 2. 架构、线程与数据流

### 2.1 8111 路线

```text
游戏 127.0.0.1:8111
  → agent/poller.py::Poller（QThread 内跑 asyncio；client.py::WTClient/httpx）
  → Qt 信号 → ui/main_window.py::MainWindow
      ├─ MapView（实时地图、对象、轨迹、标点、区域、方案）
      ├─ RosterPanel / EventPanel（旧 HUD 名单、击杀流）
      ├─ MapOverlay / CombatOverlay / radio_overlay.paint_radio_alerts（仪表、告警）
      └─ PhoneMirror / LiveBus → web/server.py（手机只读镜像）
```

- `Poller` 按 `config.poll.*` 到期才请求各接口；换局由 `BattleWatcher` 和 `MainWindow._on_hud_events/_on_new_battle` 处理。`hud_events_changed(list, bool)` 的第二参是历史回放标记。
- `MapView` 是 8111 地图渲染与交互中枢：`load_image`、`set_map_objects`、`drawForeground`、轨迹/标点/方案方法都在这里。地图库扫描用 `ThreadPoolExecutor`，结果由 QTimer 取回。
- 底层地图缓存、身份识别、合并去重在 `agent/mapimg.py`；`data/maps/<scene>/` 保存 `base.png`、`thumb.png`、`meta.json`（公开任务布局也在这里）。

### 2.2 数据链路线

```text
Hub 或 FRP 直连（心跳口 + 数据口，V4 布局 2）
  → ui/dma_mode/net/client.py::NetClient（守护线程 + 内层 asyncio + 一把锁）
      → net/session.py::Session（鉴权、选服、正式流、降级、10 s 宽限、3 s 数据过期）
      → net/protocol.py::Decoder（META 缓存 + SNAP 解码）→ 不可变 DataSnapshot
  → LinkMap.tick（QTimer 100 ms，UI 线程）
      → PlayerDirectory.accept → Layer.update → PlayerLayer.sync → Layer.sync_motion → PlayerFollow.sync
  → MapView.drawForeground → Layer.paint（布局/残影/阵亡叉/图标/玩家信息/弹药/位置过渡）
```

- `DmaModeController` 负责总开关、四个扩展按钮和懒建页面：`dma_func_1 = MapPage`、`dma_func_2 = PlayerPage`、`dma_func_3 = AmmoPage`、`dma_func_4 = DmaPage`（网络状态）。
- `LinkMap` 选图优先级：本次运行手动选图 → 有配对目标的 `dma_side` → 当前 8111 源图。`dma_full=True` 为完全数据链模式，隐藏 8111 普通单位/动态轨迹但保留静态要素；`False` 时 8111 对象照常画，数据链层主要补敌方单位与弹药。
- 数据链活动期间 `LinkMap.resume()` 会 `enable_plans(False)` 并暂停原标点方案编辑；`pause()` 恢复。公开布局选择只在完全模式可用，且不持久化。
- 从最后一份有效帧的本机单调接收时间起算，满 3 秒失效。同流普通重复序号不续时。同序号正式关键帧能切房。网络发布空值时，目录清行并停用旧菜单，地图撤下动态图形、弹药、本人和告警，停止跟随移动和闪烁。静态布局、底图及 8111 网格独立保留。有效空帧与断流分开处理。

### 2.3 其他线程/定时器

- `UpdateButton` 后台线程只做网络/磁盘，经 `SimpleQueue` 和 QTimer 回到 UI；当前发布约定不使用在线更新包。
- `ChatTranslator(QThread)` 的翻译结果经 Qt 信号回 UI；关闭时 `MainWindow.closeEvent` 要等它退出。
- `PhoneMirror` 的后台 HTTP 服务通过 `LiveBus` 交换数据；手机路由只读，POST/PUT/DELETE/PATCH 返回 405。
- `LinkMap.timer` 每 100 ms 取帧。`Motion.timer` 在实体移动时每 33 ms 重绘，完全模式的本人跟随复用此定时器推进视角，不额外取帧。`Layer.pulse` 只在可见瞄准红圈需要重绘时安排 33 ms 单次刷新。
- `PlayerFollow.timer` 是按需启动的单次定时器，负责暂停到期及约 300 毫秒的回位。与图标和取帧回调共用 `_step`，只读已同步的快照。拖动中等松手，等待本人时不沿用失效目标。

### 2.4 数据链最小契约（前端可核实）

- TCP 帧：小端 `u32 body_len + u8 type + u8 flags + payload`；`MAX_BODY=262144`。`Wire.receive` 返回 `(kind, flags, payload)`。`DataSnapshot` 是不可变 NamedTuple，字段为 `seq / mode / mode_version / air_mode / fallback / keyframe / backend_time / received_time / players / units / rockets / bombs / version / stream_epoch / ambiguous_entity_ids / viewer_nick`。`version` 固定 4，最后三项仅用于本机连接与流代次、歧义编号和订阅昵称。
- `EntityRow` 字段为 `slot, entity_id, rev, enemy, state, flags, pos, yaw, air_vel, protect, super_time, player_id, vehicle_id, vehicle_type, observer_count, confidence_flags, gun_direction`。`ObjectRow` 字段为 `slot, entity_id, rev, pos, vel, id, observer_count, confidence_flags, tracking_flags, target_entity_id, reference_point`。四段的核心后固定读两字节观测尾。`confidence_flags` 的 `0x01=Stale`、`0x02=Extrapolated` 仅保留，不改变图标和筛选。
- SNAP 内部头 33 B，模式修订保留 u64。布局号只参与握手。实体核心 `<HII4B4fH` 为 32 B，头部 `AIR_MODE` 置位则用 `<HII4B4fH3f` 的 44 B，空速未知也读满。加观测后分别为 34 / 46 B。`state` 后直接读 `protect` 和有效位，装填无占位。`0x01 / 0x02 / 0x04 / 0x10` 分别表示空速、保护时间、朝向和保护状态已知。掩码按位校验，通常 `0x17`，仅正式地面 Players 可用 `0x37`，`0x08` 一律拒绝。`0x20` 在观测后追加 12 B 炮口方向。
- Bombs 含观测共 36 B。Rockets 再读跟踪位，仅接受 `00/01/02/04/05/06`。低两位 1 或 2 时读目标 u32，`0x04` 再读 Q 的三个 f32。拒绝错段、未知位、重复槽、截断和尾随。扩展先按原始位读满，再独立校验方向、目标和 Q。目标须在同帧 Players 与 Units 合集中唯一有效，判重含死亡及无效位置行。弹药无队伍字段，`ObjectRow.id` 是弹名，关联只用数值编号。
- `parse_handshake` 在折叠字段前检查重复、空值和裸键，协商值精确匹配。DataAck 要求 `ok=1`，可省略 `code`，提供时须为 `0`。控制文本按字面空格分词，普通扩展同名取首项。Hello 申请 `lz4=1`，HB 许可后才向各 Data 节点申请。`lz4` 只允许省略或 `0/1`，拒绝未请求的授权。`NetworkStatus.heartbeat_lz4/data_lz4` 分别记录许可。仅获准的 SNAP 可按外层 `0x80` 解压。校验原长 1–262144 B、非空裸块和实际输出长度，优先 `lz4.block`，缺包时纯 Python 兜底。
- `player_info.angle(yaw) = (90 - yaw * 360 / 65536) % 360`。普通载具图标不旋转；无人机按 yaw 旋转；弹药按水平速度方向旋转；超视野箭头按当前屏幕方向计算。`Motion` 只平滑位置（100 ms 线性），不预测、不平滑角度。
- META 按 `(section, slot)` 暂存，`rev` 仅做等值比较。降级只接收玩家。正式首张合法关键帧接管后发 `FB_OFF`，忽略确认前的迟到降级数据。心跳 5 秒无 PONG 判死，正式流宽限最多 10 秒，单帧仍仅 3 秒。兼容恢复保留原 Data 解码器，等新数据再发布。会话、身份或压缩许可变化时重探。

## 3. 源码地图

| 范围 | 内容 |
|---|---|
| 根目录 | `main.py`：`app_root()`/`resource_root()`/`ensure_config()`/`main()`（启动顺序、内置底图迁移、`MainWindow`）。`wt_terminal.spec`：本地 PyInstaller 构建；`tools/build_share.py`：上游公开发布 ZIP 构建（当前分支 Release 附件来自 `dist/`）；`config.example.yaml`、`dma_map_config.json`、`net_client.example.json`、`requirements*.txt`。 |
| `src/agent/` | `poller.py` 轮询中枢；`client.py` 8111 客户端；`mapimg.py` 底图缓存/元数据/地图库维护；`map_identity.py` 地图指纹；`live_maps.py` 实时地图登记/投影；`mapinfo.py`、`mapobj.py`、`mapstatics.py`、`task_layout.py` 地图与布局；`roster.py`、`hudmsg.py`、`events.py`、`battle.py` 名单/事件/战局；`alerts.py`、`threatwatch.py`、`radio_alerts.py`、`fuel.py`、`tickets.py`、`chat_translation.py`、`translation_services.py` 业务；`uiprefs.py` 偏好；`bundled_maps.py` 随包地图迁移。 |
| `src/ui/` | `main_window.py` 总装；`map_view.py` 主地图；`map_library.py`/`task_filter.py` 地图库；`sidebar_settings.py` 设置页；`roster_panel.py`/`event_panel.py` 名单/事件；`overlay.py`/`combat_overlay.py`/`radio_overlay.py`/`alert_panel.py` 仪表与告警；`area_editor.py`/`area_items.py`/`scheme_path_item.py`/`share_scheme.py`/`scheme_picker.py` 规划；`theme.py`/`window_chrome.py`/`windows_frame.py`/`collapsible.py` 外壳；`phone_panel.py`/`update_controls.py`/`sfx.py` 等。 |
| `src/ui/dma_mode/` | `controller.py`/`mode_switch.py`/`nav_buttons.py`/`pages.py` 开关与页面。`map_runtime.py` 数据链总控，`player_follow.py` 跟随与视角切换，`map_grid.py` 独立网格。`map_layer.py`/`map_tracks.py`/`map_overlay.py`/`map_page.py`/`map_catalog.py`/`map_hotkey.py` 地图与动态层。`player_info.py`/`player_layer.py`/`player_page.py` 玩家信息，`player_directory.py`/`player_list_panel.py` 玩家列表。`ammo_info.py`/`ammo_layer.py`/`ammo_page.py`/`map_motion.py` 弹药与平滑。`net/{config,protocol,session,client}.py` 网络。`missile_threat.py`、`gun_threat.py`、`threat_paint.py` 告警判定与绘制，`warning_options.py`、`warning_controls.py` 参数与控件。 |
| `src/store/` | `models.py` 方案/标点；`areas.py` 区域几何；`markers.py` 方案落盘；`scheme_edit.py` 编辑；`share_code.py`/`share_binary.py`/`share_text.py` 分享码。 |
| `src/web/` | `server.py` 内嵌 HTTP；`broadcaster.py::LiveBus`；`desktop.py::PhoneMirror`；`copy.py` 手机文案；`firewall.py` 热点规则；`static/{index.html,app.js,style.css}`。 |
| `tools/` | `build_share.py` 发布构建/隐私审计；`public_smoke.py`/`public_launcher.py` 自检与启动器；`import_public_maps.py`/`sync_public_maps.py`/`fetch_map_missions.py`/`audit_public_maps.py`/`check_map_crops.py` 地图维护。 |
| `assets/` | `app.ico`、Rajdhani 字体 + OFL、`version_info.txt`（本地构建 1.0.0.0）、`install_update.ps1`、`datalink/*.svg`（13 个）。 |

## 4. 功能 → 文件 + 符号

| 想查/想改 | 先看这些位置和符号 |
|---|---|
| 启动、首配、根目录 | `main.py::main/app_root/resource_root/ensure_config`；`src/config.py::load_config`；`src/agent/uiprefs.py::UiPrefs` |
| 8111 轮询/连接/端口 | `src/agent/poller.py::Poller`；`src/agent/client.py::WTClient`/`detect_port`；`MainWindow._on_connection/_on_state/_on_map/_on_map_objects/_on_hud_events` |
| 换局/战局状态 | `src/agent/battle.py::BattleWatcher.scan_hud`；`MainWindow._on_new_battle`；`poller.hud_events_changed` |
| 8111 地图显示/跨图投影 | `src/ui/map_view.py::MapView.load_image/set_map_objects/drawForeground`；`ui/main_window.py::MainWindow._render_game_objects/_render_projected_objects`；`agent/live_maps.py::LiveMaps`/`map_geometry` |
| 地图对象/静态点/地形 | `agent/mapobj.py`；`agent/mapstatics.py::remember/load/records_for`；`ui/air_target_icons.py`；`MapView.set_map_objects` |
| 轨迹、出生点、阵亡标记 | `MapView._update_player_track/_update_teammate_tracks/_expire_trails/mark_my_death`；`agent/teammate_tracks.py`；`mapstatics` |
| 底图缓存/地图识别/地图库 | `agent/mapimg.py::ensure_base_cache/list_maps/maintain_library/atomic_write/synchronized`；`agent/map_identity.py::same_map`；`ui/map_library.py::MapLibrarySidebar/MapLibraryDialog` |
| 任务过滤/方案作用域 | `agent/task_layout.py::layout_modes/prepare/recognize`；`ui/task_filter.py::task_mode_combo/mission_name/task_choice_name`；`MainWindow._set_task_scope/_visible_schemes` |
| 标点/路线/区域/方案 | `ui/map_view.py` 的 `MarkerItem` 与 `_add_marker_at/_add_path/_redraw_paths/...`；`ui/area_editor.py::AreaEditor`；`store/models.py::Marker/PathLink/Scheme`；`store/areas.py::Area`；`store/markers.py::load_schemes/save_schemes` |
| 分享码导入/导出 | `store/share_code.py::encode/decode`；`store/share_binary.py::pack/unpack/TYPES`；`store/share_text.py`；`ui/share_scheme.py::ImportSchemeDialog` |
| 名单、击杀流、击毁过我的人 | `agent/roster.py::Roster`（`Roster.classify` 等）/`parse_line`/`is_self`；`agent/hudmsg.py::parse_hudmsg`；`agent/events.py::build_feed`；`agent/killcorr.py`；`ui/roster_panel.py::RosterPanel`；`ui/event_panel.py` |
| 告警/无线电/翻译 | `agent/alerts.py::AlertEngine`；`agent/threatwatch.py::NearbyDeathWatch/RampageWatch`；`agent/radio_alerts.py`；`agent/chat_translation.py::ChatTranslator`；`ui/sfx.py::Sfx`；`ui/combat_overlay.py::CombatOverlay`；`ui/radio_overlay.py::paint_radio_alerts` |
| 飞行仪表/姿态/燃油 | `ui/overlay.py::MapOverlay`；`agent/telemetry.py`；`agent/fuel.py::FuelEndurance`；`MapView.set_telemetry/set_attitude`；`ui/sidebar_settings.py` |
| 手机镜像 | `ui/main_window.py::MainWindow._show_sidebar`；`ui/phone_panel.py::PhonePanel`；`web/desktop.py::PhoneMirror`；`web/broadcaster.py::LiveBus`；`web/server.py::MirrorServer`；`web/static/*`；`web/copy.py::_TEXT` |
| 设置、语言、主题 | `ui/sidebar_settings.py::SidebarSettings`；`src/i18n.py::tr`；`src/locale_en.py::MESSAGES`；`src/locale_maps.py::MAP_NAMES`；`ui/theme.py::app_qss` |
| 收起侧栏和窗口快捷键 | `MainWindow.toggle_sidebar/_sync_window_layout/_sync_right_visibility/_remember_workspace_split`、`FramelessWindow.add_view_button`、`MainWindow._add_view_action/sync_view_controls`。已有数据链绑定优先，更换地图键或玩家键时刷新窗口键和按钮提示。 |
| 无边框全屏 | `MainWindow.toggle_fullscreen/_handle_escape`、`window_chrome.py::FramelessWindow.set_fullscreen/_place_view_controls/event`、`windows_frame.py::hit_test`、`map_page.py::PairButton.place`。全屏时将标题栏同一组按钮移到窗口右上角，鼠标离开后隐藏。 |
| 更新/安装脚本 | `src/updater.py::check_latest/prepare/launch_installer/extract_update`；`ui/update_controls.py::UpdateButton`；`assets/install_update.ps1`。当前发布约定为三个 Release 附件（`WTMonitorTerminal.rar`、`maps.zip`、`dma_map_config.json`），不提供更新包。 |
| 数据链开关/四页路由 | `ui/dma_mode/controller.py::DmaModeController.mount/_on_switch_toggled/_apply_enabled/_create_page`；`nav_buttons.py::DMA_TABS`；`mode_switch.py::DmaSwitch`；`pages.py::DmaPage` |
| 数据链网络/重连/状态 | `net/client.py::NetClient.start/switch_source/reconnect/stop/get_latest_snapshot/get_state/get_network_status`；`net/session.py::Session`；`net/protocol.py::SNAP_LAYOUT/parse_handshake/Wire/Decoder`；`net/config.py::SOURCES/load_config/load_client_id`、`pages.py::DmaPage._connect/refresh` |
| 数据链地图总控/选图/快捷键 | `ui/dma_mode/map_runtime.py::LinkMap.active/tick/sync/resume/pause/switch/set_mode/lost/choose/swap/set_hotkey/enter_library`；`map_page.py::MapPage`；`map_catalog.py::Catalog`；`map_hotkey.py::allow_key/occupied` |
| 数据链模式的 8111 网格 | `LinkMap.display_target/grid`、`MainWindow._on_map_info`、`MapView._set_map_grid/_layout_fixed_crop/drawForeground/scrollContentsBy`、`ui/dma_mode/map_grid.py::MapGrid.sync/configure/paint/paint_labels`、`cells/scale_bar`、`MapPage.sync_options` |
| 数据链动态层/残影/布局 | `map_tracks.py::Tracks.observe` + 模块函数 `drawable/row_key/options`；`map_layer.py::Layer.update/paint/set_mode/set_option` + 模块函数 `icon/draw_icon`；`map_overlay.py::Overlay`；`map_motion.py::Motion.push/position/retain_rows` |
| 数据链玩家信息/展示圈/快捷键 | `player_info.py::FIELDS/options/active_fields/identify/lines/angle`；`player_layer.py::PlayerLayer.sync/circle/triangle/under/over/eventFilter`；`player_page.py::PlayerPage.reset_display`、`agent/uiprefs.py::_player_display` |
| 桌面视角互斥 | `LinkMap.follow` → `player_follow.py::PlayerFollow.active/sync_view/stop_for_view_change`，`MapView.follow_8111_available/follow_8111_enabled/link_follow_active/fixed_crop_enabled/apply_view_mode/activity_fit_enabled`，`SidebarSettings.refresh`、`MainWindow._refresh_context` |
| 数据链本人跟随 | `LinkMap.tick` → `PlayerFollow.sync/_target/_advance/reset` → `MapView.center_link_player`。投影见 `map_tracks.py::drawable/project/inside/row_key`，图标与视角同步见 `Motion.position/snap`、`Layer.paint` |
| 手动暂停与回位 | `MapView.wheelEvent/mouseMoveEvent/show_whole_map`、`LinkMap.eventFilter` → `PlayerFollow.manual/release/remaining/option_changed/_step`。重排用 `restore_layout` 恢复实际倍率与归一化中心 |
| 跟随控件与倒计时 | `PlayerPage.sync_follow` 在切页和设置变更时阻断控件信号回填。取帧时只更新本人识别结果，不能重填输入框。`PlayerFollow.hint/_notify` 仅在提示变化时通知 `MainWindow._refresh_context` |
| 数据链跟随与网格偏好 | `player_info.py::follow_value/options`、`player_layer.py::PlayerLayer.set_follow_option`、`map_tracks.py::options`、`map_layer.py::Layer.set_option`、`MainWindow._save_ui_prefs/_flush_ui_prefs` |
| 数据链玩家列表/标记/队友 | `player_directory.py::PlayerDirectory.accept/rebuild/set_mark/clear_marks/set_squad/boundary`；`player_list_panel.py::PlayerListPanel/SquadEditor`；`map_layer.Layer.paint` 中绿色队友/准星的消费逻辑 |
| 数据链弹药/位置平滑 | `ammo_info.py::options/metrics/allowed/heading/sound_speed/lines`；`ammo_layer.py::AmmoLayer.observe/rebuild/paint`；`ammo_page.py::AmmoPage`；`map_motion.py::Motion` |
| 数据链 v4 告警 | `player_info.warning_target`、`missile_threat.evaluate/classify`、`gun_threat.evaluate/assess`、`Layer.sync_motion/refresh_warnings/paint`、`AmmoLayer.rebuild/paint_lines/paint`、`threat_paint.gun_pointers/aim_line/aim_rings/missile_line/_warning_arrow`、`threat_paint.draw_reticle/reticle_extent`、`player_layer.under_radius/TRIANGLE_RADIUS` |
| 告警开关与分组 | `warning_options.aim_options/missile_options`、`warning_controls.AimControls/MissileControls`，复用 `UiPrefs` 的玩家与弹药字典 |
| 发布构建/地图资料/自检 | `tools/build_share.py::main/bundle_maps/audit`；`tools/public_smoke.py::run`；`wt_terminal.spec`；`data/maps/`。发布工具现状和缺口见 §7。 |

## 5. 关键结构、配置与落盘

### 5.1 `config.yaml`（不是界面偏好）

- 由 `src/config.py::Config` / `load_config` 读取，示例见 `config.example.yaml`。主要字段：`host`、`port`、`config_blk_path`、`poll.*`、`session.*`、`replay.*`、`identity.my_nick`、`alerts.*`、`attitude.*`、`combat_overlay.*`、`web.*`、`data_dir`。
- `poll.*` 控制轮询节奏；`identity.my_nick` 是 8111 名单判断“本人/敌我”的昵称来源；`web.enabled` 默认 `false` 且服务无鉴权；`data_dir` 相对 `ROOT`（默认 `data`）。
- 唯一写回点是 `save_game_nickname()`，只改 `identity.my_nick`，同目录临时文件后原子替换；不要绕过它重写整份 YAML。
- 无有效消费方的键：`session.state_timeout`、`replay.enabled`、`attitude.auto_by_vehicle`（示例里有字段，但加载/运行未消费）；不要根据它们推断行为。
- 坏字段通常回落默认，但 `load_config` 并非对所有“整节不是 mapping”的坏 YAML 都完全容错；改配置解析后要实际覆盖坏输入（当前无测试框架）。

### 5.2 界面偏好与数据链配置

- `_flags.sidebar_collapsed` 默认 `false`，用标题栏按钮或 `Ctrl+B` 切换。隐藏整个右栏和竖屏顶部，原页保留在栈中，横竖屏分栏比例只在内存里保存。收起时 `PlayerLayer.sync` 视作战况页，展开后再按实际选中页判断。
- `_flags.window_fullscreen` 默认 `false`，用标题栏按钮或 `F11` 切换。`Esc` 先交给弹窗或取消当前区域编辑、连线，再次按下才退全屏。两个窗口开关独立于数据链，只在主动切换时写入。启动时在主窗口构造末尾设置全屏状态，随后由 `main.py` 统一显示。窗口键在 `LinkMap` 读取地图和玩家快捷键后注册，不加入标点键列表。

- `data/ui_state.json` 由 `agent/uiprefs.py::UiPrefs` 读写，`_flags` 里有原有界面开关、`dma_mode`、`dma_full`、`dma_side`、`dma_hotkey`、`dma_button`、`datalink_map_display`、`datalink_player_display`、`datalink_ammo_display`、`datalink_squadmates` 等。旧保存值优先，缺字段才用新默认。
- 数据链显示选项由 `map_tracks.options()`、`player_info.options()`、`ammo_info.options()` 规范化；每个模块的 `*_display` 偏好是独立字典。`datalink_squadmates` 是唯一主动保存的玩家名单类数据；`PlayerDirectory.marks`、残影/阵亡叉历史、`Motion.paths` 只在内存。
- `datalink_player_display` 中 `follow_enabled` 默认关闭，`follow_pause_s` 默认 3 秒（1–30），`follow_zoom` 默认 2.00 倍（0.25–50）。数据链倍率与原 8111 的 `_flags.follow_zoom` 分开保存。有效滚轮回写实际倍率，临时整图不回写。`datalink_map_display.show_grid` 默认开启，保留已存的 `false`，两种子模式都可在地图设置中切换。
- 跟随设置走 `PlayerLayer.set_follow_option`，不要调用会重置快捷键状态的 `PlayerLayer.save`。传入 `from_wheel=True` 的倍率更改和名单列宽共用 300 毫秒单次定时器。立即保存整份偏好时取消待写计时，`LinkMap.pause` 与 `MainWindow.closeEvent` 只补存尚未提交的修改。
- 默认 Hub 读根目录 `net_client.json`，手选 FRP 直连读 `net_client.frp.json`。均用 `net_client.example.json` 结构，含 `heartbeat_host / heartbeat_port / client_key / auto_connect / preferred_server`。密钥为 32 位十六进制，区分大小写。启动遵守 `auto_connect=false`。切换或重连先手动预检，失败不动当前连接。成功后代次递增并丢弃迟到发布。进程内重连保持当前源，重启默认 Hub。两份真实配置和 `data/net_client.id` 不入库不发布，TCP 明文仅限可信链路。
- 玩家信息三列 `default / hotkey / circle` 统一由 `player_info.FIELDS` 构建。V4 布局 2 停用装填，`UiPrefs` 读写副本时忽略三列旧 `reload` 键，正常保存不再写回。`PlayerLayer` 不再创建装填条、补间缓存或专用定时器。保护盾和剩余时间按各自有效位显示。
- 玩家设置保留三列中的 `heading`（车体朝向），新增 `gun_heading`（默认列关、快捷和圈内开）。`datalink_player_display.aim_warning` 包含 `enabled / start_m / full_m / vertical_ratio / min_opacity_pct / max_opacity_pct / line_px / ring_enabled / pulse_hz`。开始和满强度默认 25 / 10 m，竖直容差倍率 2。
- `datalink_ammo_display.missile_warning` 包含 `enabled / line_enabled / arcs_enabled / edge_enabled / outer_enabled / line_px` 和独立 `air / ground` 字典。「准星标记」沿用原四弧的 `arcs_enabled` 键及勾选状态。各组 `q_near_m / q_cyan_m / q_outer_m` 与 `red_km / orange_km / yellow_km` 须各自严格递增。空中默认 500 / 750 / 1000 m 和 7 / 20 / 25 km。地面默认 100 / 150 / 200 m 和 1.4 / 4 / 5 km。按本人实际载具选组，未知类型取标准空中默认值。两类告警总开关均默认关闭。
- 根目录 `dma_map_config.json`：`version: 1`，`pairs`（ground/air 互指）和 `singles`；`scene` 应匹配 `data/maps` 下目录名，bounds 必须为有限数字且宽高 > 0。`Catalog` 只在 `LinkMap.__init__` 读取一次；运行中改后要重启。
- `data/net_client.id` 是首次读到有效网络配置时生成的 32 位客户端标识；个人标识，不入库不发布。

### 5.3 地图、方案和其他持久数据

- `data/maps/<scene>/`：`base.png`、`thumb.png`、`meta.json`（`kinds`、`public_layouts` 等）；`data/.map-index-v1/` 是可重建的粗筛缓存；`data/statics.json` 是按场景保存的静态要素/对局派生缓存。
- `data/schemes/<scene>.json`：标点方案；`data/ui_state.json`：界面偏好；`data/diagnostic/`：诊断日志；`data/update_history/`：更新历史；`data/.map-updates/`：随包地图迁移标记。
- 方案/区域/分享的数据结构是 `Marker`、`PathLink`、`Scheme`、`Area`；分享码入口是 `share_code.encode/decode`。`scheme_edit.py` 负责选择、复制、移动合并。
- 文档与缓存不要互相替代：`data/maps` 及其中的公开任务布局是 8111 地图库和数据链地图的底图来源；`dma_map_config.json` 只是索引，不含图像。

### 5.4 数据链运行顺序和模式

- 引擎/图形初始化：`MainWindow.__init__` 先执行 `_build_ui`（其中创建 `DmaModeController`、`PlayerDirectory`、`PlayerListPanel`、`MapView` 等）、`_wire`、`_apply_ui_prefs`、`_sync_window_layout`，然后才创建 `LinkMap(self)`，并在 `LinkMap.__init__` 中设置 `MapView.link`；`DmaModeController` 构造时已启动 `NetClient`。不要在 `_build_ui` 阶段假定 `link_map` 或 `view.link` 已存在。
- 数据链运行时 `MapView.hide_8111` 跟随 `LinkMap.full`，仅完全模式隐藏 8111 普通单位。`LinkMap.tick` 每次只取一次 snapshot。敌军图标、文字与展示圈在两种模式都可绘制。绿色队友、手动玩家准星和数据链本人三角形要求 `full`，绿色队友和手动准星还要求图层与目录使用同一帧。
- 仅 v4 正式流的同帧有效本人可触发个人告警。由 `Layer.sync_motion` 在本人识别后一次计算，改设置使用 `refresh_warnings`。瞄准强度取竖直缩放后到炮口前向射线的距离。炮口短指针独立于本人和瞄准告警，水平投影退化时隐藏。仅战况显示方向和文字，设置页保留告警。切房首帧直接接纳，勿在接收后调用会提高 `since` 的主动换图复位。
- 导弹优先级为确认锁定、脱锁仍朝本人、近区 Q、外圈 Q。只有确认关系计入内部锁定数，界面不显示。告警启用后，前三类图标和上标均绕过普通绘制开关以及速度、接近率、距离筛选。上标仍按圈内、快捷、默认的优先级整列替换。外圈只给普通筛选通过的导弹点线提示。新帧缺项立即撤销，不能从旧轨迹补关系或方向。
- 两种子模式都可显示导弹准星。黄档及以上的准星跟随威胁颜色，上标避开顶部刻线。手动玩家准星沿用金色。导弹和瞄准告警共用指向本人的箭头，按屏幕逻辑像素计算。起点距图标或最外层标记 5 px，本人端箭头为 8 × 6 px，尖端距本人图标 6 px。红圈闪烁不改变留白。空间不足时省略线和箭头，保留图标及独立标记。屏外导弹提示仍指向来弹方向。
- 原 `settings.follow_player` 保存运行期选择，旧跟随的缩放、居中和提示统一看 `follow_8111_enabled()`。数据链期间允许手动操作，关闭总开关时恢复原选择。若此时仍选中固定裁切，裁切优先。`view.link` 为空的离屏视图仍走原逻辑。
- `PlayerFollow.active` 要求 `LinkMap.active`、地图定时器运行且 `follow_enabled` 为真。即使尚未匹配本人，也要暂停自动放大、边缘平移和固定裁切。`MapView.fixed_crop` 保存原选择，`fixed_crop_enabled()` 决定是否应用，`fixed_crop_active()` 判断实际裁切锁。临时让位不发 `fixed_crop_changed`。主动选回裁切或自动放大时先关闭并保存新跟随，再按当前地图重排一次。
- 跟随只取 `PlayerLayer.me`，不依赖侧栏控制的 `player.live`、过滤友军的 `Tracks.rows` 或 8111 本人。底图和边界须匹配，目录、图层与玩家须同帧。网络快照为空、数据过期（3 秒）、本人无效或投影在底图外时停止移动。手选地图有有效边界时允许 8111 离线跟随。
- 完全模式用 `row_key` 复用本人位置过渡，`Layer.paint` 读取 `PlayerFollow.fraction` 对齐视角。重新匹配时 `Motion.snap` 只截断本人旧路径。8111 子模式、零编号和缺少路径时直接用本帧投影。视角由 UI 线程在绘制外更新，禁止在绘制或页面回调中另取快照。
- 手动暂停从最后一次有效滚轮、实际拖动松手或查看整图计时。切换子模式、同图刷新、临时失去本人和窗口重排保留期限。新局、换图或边界变化、进入规划、关闭跟随或数据链时重置。回位使用固定起点和最新目标，用户操作可立即中断。
- 数据链网格只用已配对的当前显示图 `target.info`，要求 8111 在线且网格有效。配对图临时边界、无关图不补网格。数据链断流与网格无关。裁切锁由 `_crop_applied` 记录，禁用网格不能动裁切锁或清空无线电坐标。数据链运行时隐藏旧 `_fixed_grid`，退出后恢复原裁切网格。
- 8111 新源图信息先到时，`MainWindow._on_map_info` 会暂时隐藏网格。源图到达后，若 `LinkMap.sync` 复用桌面底图且 `target.info` 未变，仍须调用 `MapGrid.sync()` 重新判断显隐，因为 `MapView.set_map_info` 会跳过相同参数。
- `MapGrid` 按原始世界网格与底图交集绘线，用视口逻辑像素绘制原行列号与水平米制标尺。不能用裁切时平移过的 `map_grid_bounds` 重新编号。滚动时触发视口重绘以免编号拖影。

## 6. 常见改动路线

- **新增 YAML 配置项**：`config.example.yaml` 加键 → `src/config.py` 对应 dataclass 加字段和默认 → `load_config` 用 `_num/_names/_section` 等容错读取 → 消费处读 `cfg.xxx` → README/AGENTS 的配置说明。
- **新增界面偏好**：`agent/uiprefs.py::UiPrefs` 加字段、默认、`to_dict`/`from_dict` → `MainWindow` 的 setter/应用逻辑和 `_save_ui_prefs()` → 对应设置页控件；不要让 `UiPrefs` 与 `config.yaml` 混写。
- **新增地图元素/显示开关**：数据来源在 `agent/mapobj.py`/`mapstatics.py`；8111 绘制在 `MapView.set_map_objects`/`drawForeground`；数据链绘制在 `map_layer.Layer.paint`；显示选项在 `map_tracks.options`/`MapPage` 或 `player_info.options`/`ammo_info.options`。
- **新增界面文案**：`i18n.tr("中文…")`，英文加到 `locale_en.MESSAGES`；地图名加 `locale_maps.MAP_NAMES`；手机页文案同步改 `web/copy.py::_TEXT` 和 `src/web/static/*`（改静态文件后要重新打包）。
- **改标点/方案/分享**：模型在 `store/models.py`/`areas.py`；保存合法性在 `markers.py`；编码在 `share_code.py`/`share_binary.py`/`share_text.py`。类型 id 只追加，保留旧码读取。
- **改数据链协议**：先确认外部 C++ 后端同步；前端改 `net/protocol.py` 的结构/常量 → `NetClient` 快照字段 → `map_tracks.row_key`/`LinkMap`/`PlayerLayer`/`AmmoLayer` 的一致消费；不要只改一端或只改文档。
- **新增手机接口**：`web/server.py::do_GET` 加只读路由；数据从 `LiveBus.snapshot()`/事件补；需要主动推送用 `LiveBus` 的发布方法。写方法与 8111 的只读边界不能破。
- **改地图缓存/合并**：`agent/mapimg.py` 的 `synchronized`、`atomic_write`、快照比对和 `maintain_library`；`map_identity.py::same_map` 只能保守合并。坏方案或自定义底图不能被自动覆盖。
- **改更新流程**：先读 `src/updater.py` 的安全边界；涉及下载抓取、解压/校验、安装脚本或 `UNITS` 的改动要保留防穿越/防加密/大小限制。当前发布不以更新包为目标，别顺手扩大到发布脚本。
- **改发布构建**：先看 `wt_terminal.spec` 与 `tools/build_share.py` 的 assets/datas 和 excludes；`build_share.py` 的 `bundle_maps`/`audit` 修改会同时影响隐私检查、地图打包容许集合和自检。详见 §7 的已知缺口。

## 7. 已知坑和待核实

- **先信当前源码，不信旧注释**：部分 `dma_mode` 文件顶部还写“占位页/按钮 1/2/3”；`docs/` 的旧实现、行号和版本记录都已过期并已移除。遇到疑点用类名/方法名 grep，不要按旧行号跳转。
- **未接线/遗留入口**（保留但不要误认为可用）：`agent/calibration.py`、`agent/state.py`、`agent/killlines.py` 当前没有调用链；`ui/map_library.py::MapPickerPanel`、`ui/scheme_picker.py::SchemePicker`、`MainWindow._open_picker`、`Poller.map_objects_changed`（只发未接）、`UiPrefs.all_hidden`、`overlay_items_ground` 等旧字段/方法无有效消费方。`ui/browser_links.py::open_https_link` 的业务入口已注释，但 `tools/public_smoke.py::run` 的 `--self-test-browser` 分支仍会调用它（打开旧链接）。不要把它们接上新逻辑；需要清理时另行验证。
- **配置容错别过度承诺**：`load_config` 的 `_section` 不检查 dict，整节传入非 mapping 值时可能抛异常；旧文档曾宣称“坏 YAML 不会崩”，不要照抄。
- **数据链字段单位未全核实**：`protect`/`super_time`/`air_vel` 的量纲与 `pos` 米制假设、`yaw` 的实机标定，只能按当前代码/展示约定用，不要在 AGENTS 中扩写成已验证协议契约。`entity_id`、状态、`drawable`、`AIR_MODE` 判断等是前端代码事实。
- **极端分支**：`PlayerLayer.__init__` 在 F3–F24 全部被占用时 `next(...)` 无兜底；`MapLibraryDialog._delete_map` 删除当前锁定地图后可能继续显示已从库移除的图。如改这些路径，先复现再修。
- **手机镜像边界**：`PhoneMirror` 的离屏第二视图并没有给 `MapView` 接上 `link`，不保证绘制数据链前景；手机页面主要接 8111 数据与旧 `window.roster`。不要把手机端描述成数据链全功能镜像。
- **构建/发布已知缺口**：当前分支的 GitHub Release 直接上传 `dist/` 下的 `WTMonitorTerminal.rar`、`maps.zip`、`dma_map_config.json`，不经过 `tools/build_share.py`；发布前须核对三个附件来自可信构建且不含个人配置/数据。上游 `tools/build_share.py` 的 assets 白名单只复制 `app.ico`、字体/OFL（带 `--version` 时才另复制 `install_update.ps1`），不复制 `assets/datalink/*.svg`；也不包 `dma_map_config.json`、`config.example.yaml`、项目根 `LICENSE` 或 `net_client` 模板。`--include-maps` 会把 `data/maps` 中所有合格场景（含无 `public_level` 的 `map_*`）打进完整包，并不产独立地图包。当前分支不上传 `-Update-` / 轻量更新包；正式发布数据链前，先补这些资源或明确限制。本轮不改发布工具，也未实际构建验证。
- **不要用 `--version` 给当前发布编号**：`build_share.py` 带 `--version` 会生成 `update-version.txt`、`install_update.ps1` 和 Update/Light 包，使冻结版启用更新入口；而 `src/updater.py` 的 `REPOSITORY` / `GITEE_REPO` 常量仍指向旧发布源。当前分支不发布 Update/Light 包，构建时不传 `--version` 或 `--light-base`。
- **PyInstaller/静态资源**：`wt_terminal.spec` 与 `build_share.py` exclude 了 numpy、QtWebEngine、QtQuick、QtQml 等；新功能用到时可能“源码能跑、打包崩”。`src/web/static/*` 必须重新打包才会进 exe。`build_share.py` 依赖 PyInstaller 私有 API；当前本机为 6.22.3，勿随意升级。
- **数据链回归**。在项目虚拟环境设置 `QT_QPA_PLATFORM=offscreen`，先跑 `python -m unittest discover -s tests -p "test_net_*.py" -v`，再跑 `python -m unittest discover -s tests -v`。`tests/testdata/frontend-v4` 中 `vectors/` 为独立线路样本，08、09 和 `invalid/` 是拒收用例。`test_net_v4.py` 对照字节和 `expected.json`，`test_net_session.py`、`test_net_sources.py` 只连本机模拟服务。`test_threats.py` 的地面 5 / 10 / 15 m 和 3 / 5 / 7 km 仅用于边界测试。`test_map_grid.py` 与 `test_threat_ui.py` 使用临时地图库和偏好，停用游戏轮询和真实连接，核对 Qt 用例实际执行且未跳过。
- **发布自检**只能在隔离副本中通过 `public_launcher --self-test` 或 `tools/public_smoke.py::run()` 使用，因为自检会改写真实 `config.yaml` 的昵称。该脚本直接执行不会自动跑自检。`build_share.py` 在隔离副本里跑自测，修改发布工具后仍应先构建并查看校验报告。
- **编码/换行**：`打包.bat` 是 GBK+CRLF，其余文本是 UTF-8；有若干文件原为 CRLF（如 `启动终端.bat`、`requirements.txt`）；不要做批量编码/换行转换，也不要让编辑器改写。`.gitattributes` 用 `* -text` 保留原始字节。
- **未落盘/只运行期**：`AlertPanel` 的音效路径、`MapView` 的 `player_trail`/`own_deaths`/`follow_player` 等开关不是都进 `ui_state.json`；改持久化前先看 `UiPrefs` 与实际 setter，不要擅自“统一”。旧反馈功能已在 `MainWindow` 中注释保留，不要误删或误恢复。
- **发布工具/数据**：`data/maps` 是本地运行数据和发布地图库的关键输入，不能当普通缓存删除；当前仓库不能从零一键重建全部地图（地图同步工具依赖 `.tmp/map-sync` 前置文件）。`data/statics.json`、`data/diagnostic/`、`data/ui_state.json`、`data/net_client.id` 含个人/对局派生信息，不入库不发布。

## 8. 本文件的维护

- 每次新增、调整、修复或移除功能，都要在同一次改动中更新根目录的 [更新日志.md](更新日志.md)。在“未发布”下按日期倒序写明受影响的用户、操作入口、行为变化和验证方法，注明已知限制。只记录已实现的内容，发版时归入对应版本和日期，保留历史条目并同步 Release 说明。
- 改代码后同步更新 §0–§7 中受影响的项目定位、模块地图、功能符号、数据结构/配置、硬规则和坑；**不写行号**，只用文件 + 符号。
- 新增/删除模块、配置键、协议字段、数据链显示选项时，更新对应表格；如果某个旧说法只能靠运行样本证明，标“待核实”，不要写成既定事实。
- README.md 只写环境、下载、构建、运行文件布局和许可；不要复制本文件的源码索引。`docs/` 不重建；`.dsh-backup`、旧 docs、历史迁移说明只保留在仓库外备份。
- 本文件需要保持可快速扫读。过期的版本历史、逐日变更记录、逐行行号和外部交接稿不进入本文件。
