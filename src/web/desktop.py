"""只读手机地图画面，手机和电脑可以选择不同底图。

职责: 手机镜像的控制器 —— 起 MirrorServer + LiveBus, 每 200ms 抓一次地图视图画面编成 JPEG,
      连同名单/场景/状态一起推进总线; 手机和电脑可以各看各的底图(见 _select_view)。
被谁调用: ui/main_window.py 持有 PhoneMirror; main.py 退出时 aboutToQuit → stop()。
关键实现: 手机端若与桌面视图同源就直接抓桌面; 否则创建**屏幕外 MapView**
      (WA_DontShowOnScreen) 自己加载地图/方案/轨迹并按桌面设置投影 —— 是"第二个地图视图",
      不是对桌面窗口截图。
注意: 抓图限制最长边 1400px、JPEG 质量 82; 抓图异常只记日志, 绝不把主程序带崩。
"""
from __future__ import annotations

import ipaddress
import logging
from dataclasses import replace

from PySide6.QtCore import QByteArray, QBuffer, QIODevice, QObject, Qt, QTimer, Signal
from PySide6.QtNetwork import QAbstractSocket, QNetworkInterface

from ..i18n import language, map_name, tr
from ..agent.roster import STATUS_LABELS, short_name
from ..agent.live_maps import LIVE_FRAME_SEC
from ..store.markers import load_schemes
from ..ui.map_view import MapView
from .broadcaster import LiveBus
from .server import MirrorServer

log = logging.getLogger(__name__)
_FRAME_INTERVAL_MS = 200          # 5Hz 抓图; 实际推送还叠加 LiveBus 的节流


def lan_addresses() -> list[str]:
    """枚举本机可用的局域网 IPv4(去掉回环/链路本地/未指定), 192.168.* 与 10.* 排前面。

    这些就是手机端可能用得上的地址; 排序只为了让面板上更容易认出来。
    """
    addresses = set()
    for interface in QNetworkInterface.allInterfaces():
        flags = interface.flags()
        if (not flags & QNetworkInterface.InterfaceFlag.IsUp
                or not flags & QNetworkInterface.InterfaceFlag.IsRunning
                or flags & QNetworkInterface.InterfaceFlag.IsLoopBack):
            continue
        for entry in interface.addressEntries():
            address = entry.ip()
            if address.protocol() != QAbstractSocket.NetworkLayerProtocol.IPv4Protocol:
                continue
            ip = ipaddress.ip_address(address.toString())
            if not ip.is_loopback and not ip.is_link_local and not ip.is_unspecified:
                addresses.add(str(ip))
    return sorted(addresses, key=lambda value: (not value.startswith("192.168."),
                                                not value.startswith("10."), value))


class PhoneMirror(QObject):
    """手机镜像的生命周期 + 采样循环; changed 信号用于刷新面板上的地址/错误。"""

    changed = Signal()

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.bus = LiveBus()
        self.server: MirrorServer | None = None
        self.error = ""
        self._map_view = None
        self._selected_map = None
        self._painted_objects = None
        self._painted_settings = None
        self._battle_maps = None
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.setInterval(_FRAME_INTERVAL_MS)
        self.timer.timeout.connect(self.capture)

    @property
    def running(self) -> bool:
        return self.server is not None

    @property
    def local_url(self) -> str:
        if not self.server:
            return ""
        host = "127.0.0.1" if self.server.host in ("0.0.0.0", "localhost") else self.server.host
        return f"http://{host}:{self.server.bound_port}/"

    def urls(self) -> list[str]:
        if not self.server:
            return []
        host = self.server.host
        if host == "0.0.0.0":
            addresses = lan_addresses()
        elif host in ("127.0.0.1", "localhost"):
            addresses = []
        else:
            addresses = [host]
        return [f"http://{address}:{self.server.bound_port}/" for address in addresses]

    def start(self, port: int | None = None) -> bool:
        """启动镜像(已启动则直接成功); 失败把原因写进 self.error 并返回 False。"""
        if self.running:
            return True
        cfg = self.window.cfg.web
        self.bus = LiveBus()
        server = MirrorServer(self.bus, host=cfg.host, port=cfg.port if port is None else port,
                              locale=language())
        try:
            server.start()
        except OSError as exc:
            self.error = tr('手机显示未能启动，端口可能已被占用：{0}', exc)
            self.changed.emit()
            return False
        self.server = server
        self.error = ""
        self.capture()
        self.timer.start()
        self.changed.emit()
        return True

    def stop(self) -> None:
        """停止采样 → 关服务 → 销毁屏幕外地图视图; 可重复调用。"""
        self.timer.stop()
        if self.server is not None:
            self.server.stop()
            self.server = None
        if self._map_view is not None:
            self._map_view.close()
            self._map_view.deleteLater()
            self._map_view = self._selected_map = self._painted_objects = self._painted_settings = None
            self._battle_maps = None
        self.changed.emit()

    def roster_summary(self) -> dict:
        """把名单压成手机端要的 JSON: 按 me/friend/enemy/unknown 分组并按状态排序。"""
        roster = self.window.roster
        result = {side: [] for side in ("me", "friend", "enemy", "unknown")}
        for name in roster.display_names():
            side = roster.side_of(name)
            stats = roster.stats(name)
            status = stats.get("status", "unknown")
            result.get(side, result["unknown"]).append({
                "name": name, "display_name": short_name(name),
                "kills": int(stats.get("kill_count") or 0),
                "vehicle": "?" if status == "killed" else stats.get("current_vehicle") or "?",
                "vehicles": [{"vehicle": vehicle, "kills": kills}
                             for vehicle, kills in roster.kills_detail(name)],
                "search_text": " ".join(roster.vehicles(name)),
                "status": tr(STATUS_LABELS.get(status, status)),
                "status_key": status,
                "status_time": float(stats.get("status_time") or 0),
                "is_me": side == "me",
                "highlight_killer": (self.window.roster_panel.highlight_killers()
                                     and side != "me" and bool(stats.get("killed_me"))),
                "killed_me": int(stats.get("killed_me") or 0),
            })
        order = {key: i for i, key in enumerate(("alive", "killed", "unknown", "left"))}
        for rows in result.values():
            rows.sort(key=lambda row: (order.get(row["status_key"], 2), -row["kills"], row["name"].casefold()))
        return result

    def _select_view(self):
        """决定这一帧用哪个地图视图渲染, 返回 (view, scene, planning)。

        1) 手机模式 follow 且桌面也在跟随时 → 直接抓桌面视图(省一次渲染);
        2) 手机选的底图恰好就是桌面当前那张 → 同样直接抓桌面;
        3) 其余情况用屏幕外 MapView 单独渲染(手机与桌面各看各的图)。
        scene 为 None 表示"还没地图", 页面显示等待提示。
        """
        window = self.window
        desktop = window.map_view
        maps = window._live_maps
        mode = window.ui_prefs.phone_map_mode
        if mode == "follow" and (window._map_locked or
                (maps.current is None and window.ui_prefs.desktop_map_mode == "follow")):
            return desktop, window._scene, window._map_locked
        target = maps.select(mode, window._veh_kind)
        if (target is not None and not window._map_locked
                and target is window._desktop_live_map and target.scene == window._scene):
            return desktop, target.scene, False
        if self._map_view is None:
            self._map_view = MapView(window)
            self._map_view.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
            self._map_view.resize(720, 720)
            self._map_view.show()
        view = self._map_view
        if target is None:
            if self._selected_map is not None and self._battle_maps is maps:
                self._selected_map.player_trails["phone"] = view.player_trail_snapshot()
            self._selected_map = self._painted_objects = None
            view.overlay.set_flight_active(False)
            view.set_scene_name(None)
            if view._scheme is not None:
                view.set_scheme(None)
            view.show_waiting_for_map(tr("等待本局所选地图 · 可在游戏内切图一次"))
            return view, None, False

        changed = self._selected_map is not target or self._battle_maps is not maps
        if changed:
            # 同一局内切图: 先把手机这边的轨迹存回旧地图, 切回来还能接着画
            if self._selected_map is not None and self._battle_maps is maps:
                self._selected_map.player_trails["phone"] = view.player_trail_snapshot()
            self._selected_map = target
            self._battle_maps = maps
            self._painted_objects = None
            view.on_reconnect()
            view.set_scene_name(target.scene)
            view.load_image(target.image, new_scene=True, map_info=target.info)
            view.user_adjusted_view()
            view.fit_whole_map()
            view.restore_player_trail(target.player_trails.get("phone"))
            schemes = load_schemes(window.data_root, target.scene)
            task_ids = target.task.ids if target.task else set()
            scheme = next((item for item in schemes if task_ids.intersection(item.task_ids)), None)
            view.set_scheme(scheme or next((item for item in schemes if not item.task_ids), None))

        # 手机端永不跟随玩家(由用户在手机上自己缩放), 其余显示开关照抄桌面
        settings = replace(desktop.settings, follow_player=False)
        options_changed = settings != self._painted_settings
        if options_changed:
            self._painted_settings = settings
            view.settings = settings
        view.set_fixed_crop(desktop.fixed_crop)
        view.set_map_info(target.info)
        view.set_aircraft_active(window._veh_kind == "air")
        view.set_overlay_items(desktop.overlay_items())
        view.overlay.set_aircraft_tilt(desktop.overlay.aircraft_tilt)
        flight_active = window._veh_kind == "air"
        view.overlay.set_flight_active(flight_active)
        view.set_online(getattr(window, "_online", False))
        if flight_active and desktop.overlay._att is not view.overlay._att:
            view.set_attitude(desktop.overlay._att)
        if flight_active and desktop.overlay._st is not view.overlay._st:
            view.set_telemetry(desktop.overlay._st)

        now = window._clock()
        # native: 这帧数据是不是"当前正在打的这张图"的实时对象; 否则用缓存/投影数据
        native = target is maps.current
        objects = window._game_objects if native else maps.checked_objects
        captured_at = window._game_objects_at if native else maps.checked_at
        if now - captured_at > LIVE_FRAME_SEC or (native and window._game_objects_map is not target):
            objects = None
        # 只有"对象集合变了"才重绘并记录轨迹: 同一帧反复画会把轨迹画成噪点
        if changed or options_changed or objects is not self._painted_objects:
            record_tracks = objects is not self._painted_objects
            self._painted_objects = objects
            if objects:
                frame = objects if native else maps.projected(target, now, LIVE_FRAME_SEC)
                if frame == []:
                    view.clear_objects()
                else:
                    view.set_map_objects(frame or [], record_tracks=record_tracks, ground_battle=maps.ground_battle)
            else:
                view.clear_objects()
                view.set_map_objects([], record_tracks=False)
        return view, target.scene, False

    def capture(self) -> None:
        """抓一帧: 取视图画面 → 限制尺寸 → JPEG → 连名单/状态一起推给总线。

        由 QTimer(200ms) 驱动; 任何异常只记录日志 —— 采样失败绝不能把主程序带崩。
        """
        if not self.server:
            return
        try:
            window = self.window
            view, scene, planning = self._select_view()
            pixmap = view.viewport().grab()
            # 手机无需桌面超宽屏的全部物理像素；等比例限制传输尺寸。
            if max(pixmap.width(), pixmap.height()) > 1400:
                pixmap = pixmap.scaled(1400, 1400, Qt.AspectRatioMode.KeepAspectRatio,
                                       Qt.TransformationMode.SmoothTransformation)
            data = QByteArray()
            buffer = QBuffer(data)
            buffer.open(QIODevice.OpenModeFlag.WriteOnly)
            if not pixmap.save(buffer, "JPEG", 82):
                return
            self.bus.publish_frame(bytes(data), scene=scene,
                                   scene_label=map_name(scene) if scene else None,
                                   online=bool(getattr(window, "_online", False)),
                                   stale=bool(view._objs_stale or not view._last_objs or not getattr(window, "_online", False)),
                                   message=view.banner_text(),
                                   planning=planning, width=pixmap.width(),
                                   height=pixmap.height(), has_map=view._base is not None,
                                   roster=self.roster_summary(),
                                   roster_options={
                                       "hide_left": window.roster_panel.alive_only(),
                                       "highlight_killers": window.roster_panel.highlight_killers(),
                                   })
        except Exception:
            log.exception("手机镜像采样失败")
