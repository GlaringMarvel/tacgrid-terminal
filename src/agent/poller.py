"""后台轮询线程: 在独立 QThread 内跑 asyncio 事件循环, 通过 Qt 信号投递结果到 UI 线程。

职责: 按 config.poll.* 的节拍抓本机游戏接口, 解析成数据对象后经各 *_changed 信号交给主线程;
  同时负责在线/离线判定、换图识别、底图校验与缓存、HUD 消息双游标去重。
输入输出: 输入 Config 与 data_root; 输出只有 Qt Signal(外加写进 data_root 的底图缓存/诊断文件)。
被谁调用: main_window.MainWindow 构造时 new + connect 信号 + start(), 关窗时 stop() + wait(3000)。
线程与定时: start() 后 run() 在本线程建 asyncio loop; _poll_loop 里每路接口各记一个"下次到期
  时刻", 到点才请求, 每轮最多睡 _STOP_TICK 秒以便及时响应 stop()。
注意: 子线程内绝不直接碰控件, UI 只经信号(排队投递)与 stop()/set_chat_enabled() 两个标量入口。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import threading
import time
from pathlib import Path
from typing import Any

from PySide6.QtCore import QThread, Signal

from ..config import Config
from .client import WTClient, detect_port
from .chat_translation import parse_chat
from .mission import extract_scene_name
from .mapinfo import MapInfo
from .mapobj import parse_map_objects, MapObj
from .live_maps import HUD_MAP, map_geometry
from .battle import DEFAULT_OFFLINE_GRACE
from .hudmsg import parse_hudmsg, HudEvent
from .telemetry import parse_indicators


log = logging.getLogger(__name__)

# 停止轮询的唤醒粒度(秒): 退出延迟上界, 同时是 stop() 后 wait() 的经验耗时上限
_STOP_TICK = 0.2
# 离线探活: 周期与单次超时。实测本机 127.0.0.1 无监听时一次 TCP 连接要约 2s 才失败,
# 若按 20Hz/10Hz/2Hz/1Hz 对死端口扇出请求, stop() 要到 ~10s 后才能退出, 故离线时降级探活。
_PROBE_PERIOD = 1.0
_PROBE_TIMEOUT = 0.4
_STATE_FAILURE_GRACE = 2.0
_STATE_RETRY_INTERVAL = 0.15
# 换了几何却收到上一张底图时，先等游戏更新图像。若确实共用底图，恢复对象后仍低频复查。
_SAME_IMAGE_GRACE_SEC = 3.0
_SAME_IMAGE_RECHECK_SEC = 5.0
_MAP_OBJECT_HZ = 8


# ---- 换图判定与底图校验: 模块级纯函数, 不持有任何轮询状态 ----


def _pseudo_scene(mi: MapInfo) -> str | None:
    """几何没变就拿不到真实地图名时, 用网格参数哈希出一个稳定的伪场景名(map_<8位hex>)。"""
    if not mi.valid:
        return None
    sig = ",".join(_quantize(v) for v in (*mi.grid_zero, *mi.grid_size))
    h = hashlib.md5(sig.encode()).hexdigest()[:8]
    return f"map_{h}"


def _quantize(v: float) -> str:
    """量化到 2 位有效数字。

    实测同一张图跨局网格会漂(131072.0 vs 131144.09375, 约 0.05%): 逐位哈希会让同一张图
    拿到不同伪场景名, 标点方案就再也调不出来。2 位有效数字既吃掉漂移, 又仍能区分
    尺寸不同的地图(如 1850 vs 131072)。
    """
    return f"{float(v):.2g}"


def map_img_due(prev_gen: int | None, new_gen: int | None, have_img: bool,
                sig_changed: bool = False) -> bool:
    """是否该下载 /map.img。

    游戏自带前端的官方做法: /map.img 是 512² 的 JPEG(实测单次 375ms/347KB), 只有在
    map_info.map_generation 变化时才重新取; 服务端串行处理, 盲拉会把 /state、/mission.json
    拖到超时。还没拿到底图时按缺图处理(重试)。

    `sig_changed` = **地图几何签名变了**(空中大图 ↔ 地面小图是两张不同的图): 这时即使 gen 没变
    也必须重取。真机现象: 陆战里先开飞机拿到空中大图, 下次出击换回地面载具时 gen 不变,
    只按 gen 判断就一直停在大地图上回不去。
    """
    if sig_changed or not have_img:
        return True
    if new_gen is None:
        return False
    return prev_gen != new_gen


MIN_BASE_PX = 512     # 底图最小边长(真图实测 2048²/4096²; 缓存里混进过 4 张 128×128 的失败垃圾)


def base_img_ok(img) -> bool:
    """底图可用性校验: 空图 / 尺寸异常一律丢弃, 绝不缓存。

    128² 那种失败缓存一旦被当成底图, 归一化坐标照样映射到整图 ⇒ 地图被放大得面目全非,
    而且会被 ensure_base_cache 写进 data/maps/<scene>/base.png, 那张地图长期被污染。
    """
    try:
        if img is None or img.isNull():
            return False
        return img.width() >= MIN_BASE_PX and img.height() >= MIN_BASE_PX
    except Exception:
        return False


def dump_diagnostic(data_root: Path | str, scene: str | None,
                    mission: Any, map_info: Any) -> None:
    """把 /mission.json 与 /map_info.json 原文落一份到 data/diagnostic/, 用于确认真实地图名键名。

    只在场景判定发生变化时调用(每局每图一次), 失败必须静默: 诊断落盘不得影响主流程。
    """
    try:
        d = Path(data_root) / "diagnostic"
        d.mkdir(parents=True, exist_ok=True)
        payload = {
            "captured_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "scene_used": scene,
            "mission": mission,
            "map_info": map_info,
        }
        (d / "last_capture.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        log.debug("诊断落盘失败(忽略)", exc_info=True)


class Poller(QThread):
    """采集中枢: 一条 QThread = 一个 asyncio 事件循环, 循环内按"下次到期时刻"分路轮询。

    线程结构: start() → run() 在本线程 new_event_loop() 并跑 _poll_loop(); 循环每轮只看
    各路 next_* 是否到点, 到点才发请求, 未到点就睡到最近到期时刻(单片上限 _STOP_TICK)。
    回调结构: 子线程只 emit 信号, 由 Qt 排队投递到主线程的槽; 本类不持有任何 Qt 控件。
    生命周期: __init__ 里只做轻量准备(探测端口/建停止标志), 真正的网络与状态都在 run 之后。
    """

    # 信号即跨线程交接点: 语义见行尾注释, 接收方一律是主窗口(main_window._on_*)。
    connection_changed = Signal(bool)
    state_changed = Signal(dict)              # 原始 /state 全字段
    indicators_changed = Signal(object)       # 解析后的 Attitude(符号已按真机标定翻正) | None
    battle_state_changed = Signal(bool)       # map_info.valid 翻转: True=在对局里 False=离开/回大厅
    mission_status_changed = Signal(str)      # /mission.json 的总体状态（包括结算时的 success/fail）
    map_changed = Signal(object, object)      # (QImage, scene_name)
    map_info_changed = Signal(object)         # MapInfo
    scene_changed = Signal(object)            # scene_name
    map_objects_changed = Signal(list)        # list[MapObj]
    map_objects_frame = Signal(list, bool)    # 对跨图投影，标记对象前后几何已复核的帧
    hud_events_changed = Signal(list, bool)   # (list[HudEvent], 是否启动/重连后的历史回放)
    chat_messages = Signal(int, list)
    radio_messages = Signal(list, object)

    def __init__(self, cfg: Config, data_root, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self.data_root = data_root
        # 停止标志必须是线程安全对象: 早先用 asyncio.Event 从 UI 线程 set(),
        # 唤醒的是别的线程里的 future(未定义行为), 轮询循环收不到 -> 退出时
        # QThread 仍在跑, Qt 报 "Destroyed while thread is still running" 并 fast-fail。
        # 现在用 threading.Event, 由循环每 _STOP_TICK 秒自查一次。
        self._stop = threading.Event()
        # 端口以游戏 config.blk 为准(玩家可能改过); 探测不到才回落到 config.yaml / 默认 8111
        self._port = detect_port(cfg.config_blk_path, cfg.port)
        # 聊天开关与版本号: UI 线程写、轮询线程每轮重读; 都是单个标量, 够用即可, 不额外加锁
        self.chat_enabled = False
        self.chat_revision = 0

    def set_chat_enabled(self, enabled: bool) -> None:
        """UI 线程调用。revision 递增后随每批聊天一起发出, 主窗口据此丢弃过期批次。"""
        self.chat_enabled = bool(enabled)
        self.chat_revision += 1

    def stop(self) -> None:
        """可从任意线程调用, 包括 start() 之前。"""
        self._stop.set()

    async def _poll_loop(self) -> None:
        """轮询主循环: 一次 while 迭代 = 各路过期就抓 → 解析 → emit → 睡到最近到期时刻。

        所有 last_*/next_* 都是本线程局部变量, 跨迭代保存游标与"上次成功时的值"。
        """
        # 延迟 import: 只在轮询线程里用, 等线程起来再加载 QtGui/PIL 相关模块
        from PySide6.QtGui import QImage
        from .map_identity import image_identity, same_map
        from .mapimg import ensure_base_cache

        # ---- 跨轮次状态: 全部只在本线程读写, 不跨线程共享 ----
        online = False
        last_scene: str | None = None
        last_map_info: MapInfo | None = None
        seen_event_ids: set[int] = set()
        dumped_once = False
        # 底图按 map_generation 取; mi_raw 缓存下来给场景判定复用, 不重复请求
        last_gen: int | None = None
        last_mission_status = ""
        last_sig: str | None = None         # 地图几何签名(空中↔地面是两张图), 变了就强制重取底图
        last_view = None
        seen_huds = set()
        checked_map_raw = None
        checked_map_at = float("-inf")
        last_image_data = b""
        pending_map = None
        same_image_since = 0.0
        recheck_image_at: float | None = None
        have_img = False
        map_ready = False                  # 对象必须归属到已确认的底图，换图下载失败时先等
        mi_raw: dict[str, Any] = {}
        # /hudmsg 是双游标增量接口(裸 GET 返回 400)
        last_evt_id = 0
        last_dmg_id = 0
        # 游标归零后的首批 HUD 是历史回放: 只作基线, 不能当成刚刚发生的新局边界。
        hud_replay = False
        state_failure_at = None
        offline_at = None
        chat_cursor = 0
        chat_seeded = False
        chat_revision = -1
        next_chat = 0.0

        # 整个轮询会话复用一个客户端(内部 httpx 连接池), 循环结束由 async with 关闭连接
        async with WTClient(self.cfg.host, self._port) as client:
            # config.poll.* 填的是 Hz, 这里统一换算成秒间隔; max(...,1) 兜底用户填 0/负数
            period_state = 1.0 / max(self.cfg.poll.state, 1)
            period_map = 1.0 / max(self.cfg.poll.map_img, 1)   # 这里是"核对 map_generation"的节奏
            period_mission = 1.0 / max(self.cfg.poll.mission, 1)
            # mission_idle<=0 视为关闭局内低频复查, 用 60s 兜底
            period_mission_idle = 1.0 / max(self.cfg.poll.mission_idle, 1) if self.cfg.poll.mission_idle > 0 else 60.0
            period_objs = 1.0 / _MAP_OBJECT_HZ
            period_hud = 1.0 / 2.0    # /hudmsg 2Hz(带游标)
            period_ind = 1.0 / max(float(self.cfg.poll.indicators), 0.5)   # /indicators 姿态仪

            next_state = 0.0
            next_map = 0.0
            next_objs = 0.0
            next_hud = 0.0
            next_mission = 0.0
            next_probe = 0.0
            next_ind = 0.0
            cur_mission_period = period_mission

            while not self._stop.is_set():
                now = time.monotonic()

                # ---- 离线探活与恢复: 死端口上只发 1Hz 短超时请求 ----
                # 离线降级: 只按 1Hz 发一次短超时探活, 不要对死端口扇出 5 路 2s 超时请求
                # (否则 stop() 要等一整轮才退出, 见 _PROBE_* 注释)。
                if not online:
                    if now < next_probe:
                        await asyncio.sleep(min(_STOP_TICK, next_probe - now))
                        continue
                    next_probe = now + _PROBE_PERIOD
                    try:
                        st = await client.fetch_state(timeout=_PROBE_TIMEOUT)
                    except Exception:
                        continue
                    online = True
                    # 短时断连续用游标，避免旧 HUD 消息重播后被误判为新局。
                    if offline_at is None or now - offline_at >= DEFAULT_OFFLINE_GRACE:
                        last_evt_id = last_dmg_id = 0
                        hud_replay = True
                        seen_event_ids.clear()
                        last_mission_status = ""
                        chat_cursor = 0
                        chat_seeded = False
                    offline_at = state_failure_at = None
                    self.connection_changed.emit(True)
                    if st:
                        self.state_changed.emit(st)
                    next_state = now + period_state
                    next_ind = next_map = next_objs = next_hud = next_mission = now
                    cur_mission_period = period_mission

                # /state 高频
                if now >= next_state:
                    next_state = now + period_state
                    try:
                        st = await client.fetch_state()
                        state_failure_at = None
                        if st:
                            self.state_changed.emit(st)
                    except Exception:
                        # 宽限期内只加速重试; 超过 _STATE_FAILURE_GRACE 才真判离线
                        failed_at = time.monotonic()
                        if state_failure_at is None:
                            state_failure_at = failed_at
                        if failed_at - state_failure_at < _STATE_FAILURE_GRACE:
                            next_state = failed_at + _STATE_RETRY_INTERVAL
                            await asyncio.sleep(_STATE_RETRY_INTERVAL)
                            continue
                        online = False
                        offline_at = failed_at
                        have_img = False       # 掉线/重开后底图与 gen 都不能信, 下一轮重新取
                        map_ready = False
                        last_gen = None
                        seen_huds.clear()
                        checked_map_raw = None
                        self.connection_changed.emit(False)
                        self._emit_map_objects([], False)
                        continue                  # 掉线后马上回到短超时探活，不继续扇出请求

                # ---- 在线: 各接口按各自 next_* 到期时间轮流抓取, 结果立刻 emit ----
                # /indicators 姿态仪数据源(~1.1KB): 解析后发 Attitude, 符号按 config.attitude 翻正
                if self._stop.is_set():
                    break
                if now >= next_ind:
                    next_ind = now + period_ind
                    try:
                        at = self.cfg.attitude
                        self.indicators_changed.emit(
                            parse_indicators(await client.fetch_indicators(),
                                             invert_pitch=at.invert_pitch, invert_roll=at.invert_roll))
                    except Exception:
                        self.indicators_changed.emit(None)

                # 中途止血: 各请求本身带超时, 越早发现停止信号退出越快
                if self._stop.is_set():
                    break

                # /map_info.json 提供底图版本号和几何；两者都能触发换图。
                if now >= next_map:
                    next_map = now + period_map
                    map_ready = False
                    try:
                        # 双图模式下，上一帧末尾复核过的几何可作为下一帧的起点。
                        mi_raw = (checked_map_raw if checked_map_raw is not None
                                  and now - checked_map_at <= period_objs else await client.fetch_map_info())
                        checked_map_raw = None
                        mi = MapInfo.from_dict(mi_raw)
                        # 每轮都报 valid: 主窗口要判断"持续 false 多久"才能区分真离开与瞬时抖动
                        self.battle_state_changed.emit(bool(mi.valid))
                        if mi.valid and mi != last_map_info:
                            last_map_info = mi
                            self.map_info_changed.emit(mi)
                        gen_raw = mi_raw.get("map_generation")
                        gen = int(gen_raw) if isinstance(gen_raw, (int, float)) else None
                        # 几何签名变化 = 空中大图 ↔ 地面小图 换了张图, gen 不变也得重取(修 K-4)
                        sig = _pseudo_scene(mi) if mi.valid else None
                        view = (mi.hud_type, map_geometry(mi))
                        sig_changed = last_sig is not None and (sig != last_sig or view != last_view)
                        map_key = (sig, gen, view)
                        if mi.valid and pending_map != map_key:
                            pending_map = None
                            recheck_image_at = None
                        if not mi.valid:
                            have_img = False
                            seen_huds.clear()
                        elif mi.hud_type in HUD_MAP:
                            seen_huds.add(mi.hud_type)
                        recheck = mi.valid and recheck_image_at is not None and now >= recheck_image_at
                        if recheck:
                            recheck_image_at = now + _SAME_IMAGE_RECHECK_SEC
                        if mi.valid and (recheck or map_img_due(last_gen, gen, have_img,
                                                               sig_changed=sig_changed)):
                            data = await client.fetch_map_img_bytes(gen)
                            if data:
                                img = QImage()
                                img.loadFromData(data)
                                if base_img_ok(img):
                                    # 换了几何却收到与上一张一样的图 = 游戏还没重画: 先挂 pending 等宽限,
                                    # 宽限(_SAME_IMAGE_GRACE_SEC)满仍一样才复用旧图并低频复查(recheck)。
                                    same_base = (sig_changed or pending_map is not None) and (
                                        data == last_image_data or same_map(image_identity(last_image_data),
                                                                            image_identity(data)))
                                    if same_base and pending_map is None:
                                        pending_map = map_key
                                        same_image_since = now
                                    reuse_base = (same_base and (sig_changed or not have_img)
                                                  and now - same_image_since >= _SAME_IMAGE_GRACE_SEC)
                                    if not same_base or reuse_base:
                                        # 同一几何可能有多套底图，底图与方案跟随缓存确认的实际目录名。
                                        actual = ensure_base_cache(self.data_root, sig, data).parent.name
                                        self.scene_changed.emit(actual)
                                        self.map_changed.emit(img, actual)
                                        have_img = True
                                        last_gen, last_sig, last_image_data = gen, sig, data
                                        last_view = view
                                        if reuse_base:
                                            recheck_image_at = now + _SAME_IMAGE_RECHECK_SEC
                                        else:
                                            pending_map = None
                                            recheck_image_at = None
                                else:
                                    log.warning("底图尺寸异常(%sx%s), 丢弃且不缓存",
                                                img.width(), img.height())
                                    # 记下被拒原因: 这类图**每次都会**被拒 ⇒ 永远没有底图, 地图库里
                                    # 只会看到网格画布。用户 2026-10-13 报的"空白地图"就是它。
                                    # 失败只记日志，禁止为了记拒绝原因创建无底图目录。
                        map_ready = bool(mi.valid and have_img and last_sig == sig
                                         and last_gen == gen and last_view == view)
                    except Exception:
                        log.debug("map_info/map.img 拉取失败", exc_info=True)

                # 先确认底图，再送这一轮的对象；否则起飞时的跑道会写到上一张陆战小图。
                if self._stop.is_set():
                    break
                if now >= next_objs:
                    next_objs = now + period_objs
                    try:
                        objs = parse_map_objects(await client.fetch_map_objects()) if map_ready else []
                        # seen_huds 记本局出现过的 HUD 类型: <2 说明只见过一张底图, 可直接信;
                        # 空中大图与地面小图共存时无从判断对象属于哪张, 需前后两次 map_info 复核。
                        checked = bool(map_ready and len(seen_huds) < 2)
                        if objs and not checked:
                            after_raw = await client.fetch_map_info()
                            after = MapInfo.from_dict(after_raw)
                            checked = (after.valid and after.hud_type == mi.hud_type
                                       and after.map_generation == mi.map_generation
                                       and _pseudo_scene(after) == sig and map_geometry(after) == view[1])
                            if checked:
                                checked_map_raw = after_raw
                                checked_map_at = now
                            else:
                                objs = []
                                map_ready = False
                                checked_map_raw = None
                                next_map = 0
                        self._emit_map_objects(objs, checked)
                    except Exception:
                        checked_map_raw = None
                        self._emit_map_objects([], False)

                # /hudmsg 2Hz: 带 lastEvt/lastDmg 游标向服务端要增量
                if self._stop.is_set():
                    break
                new: list[HudEvent] = []
                replay = False
                if now >= next_hud:
                    next_hud = now + period_hud
                    try:
                        replay = hud_replay
                        evs = parse_hudmsg(await client.fetch_hudmsg(last_evt=last_evt_id, last_dmg=last_dmg_id))
                        # 两路消息分别拉取，跨路按全局 ID 归并。旧游标以下的尾包即使重发也不送 UI。
                        for e in sorted(evs, key=lambda event: event.id):
                            cursor = last_evt_id if e.stream == "events" else last_dmg_id
                            if not e.id or e.id in seen_event_ids or (e.stream and e.id <= cursor):
                                continue
                            new.append(e)
                            seen_event_ids.add(e.id)
                        last_evt_id = max(last_evt_id, max((e.id for e in evs if e.stream == "events"), default=0))
                        last_dmg_id = max(last_dmg_id, max((e.id for e in evs if e.stream == "damage"), default=0))
                        # 防止集合无限增长: 仅保留最近 400 条
                        if len(seen_event_ids) > 400:
                            seen_event_ids = set(sorted(seen_event_ids)[-400:])
                        # 成功拿到首批历史后, 后续请求才是真正的增量。
                        hud_replay = False
                    except Exception:
                        pass

                # /mission.json 低频(用上面缓存的 map_info 判场景, 不再重复请求)
                if self._stop.is_set():
                    break
                if now >= next_mission:
                    next_mission = now + cur_mission_period
                    try:
                        m = await client.fetch_mission()
                        status = str(m.get("status") or "").strip().lower() if isinstance(m, dict) else ""
                        if status and status != last_mission_status:
                            last_mission_status = status
                            self.mission_status_changed.emit(status)
                        scene = extract_scene_name(m, mi_raw)
                        if not scene and mi_raw:
                            scene = _pseudo_scene(MapInfo.from_dict(mi_raw))
                        # 场景判定变化(或首次拿到数据)时留一份原文, 便于确认真实地图名键名
                        if scene != last_scene or not dumped_once:
                            dumped_once = True
                            dump_diagnostic(self.data_root, scene, m, mi_raw)
                        if scene and scene != last_scene:
                            last_scene = scene
                            # 场景名认出来后降到 mission_idle 的节奏: 局内地图名基本不再变
                            cur_mission_period = period_mission_idle
                            # 换图不清游标: 同一客户端会话里 hudmsg 的 id 单调递增, 清了会把整段缓冲重收一遍
                            # （重复面板行 + 重复告警）。游标与去重集只在「重连」时归零, 见上面探活分支。
                            # 只有底图经内容匹配确认后的真实缓存名才能发给 UI。
                            # 几何伪名不能覆盖已经识别出的人工命名地图。
                    except Exception:
                        pass

                if new:
                    # 增量集中在这里发: 空批不发, 避免 UI 每轮空转刷新
                    self.hud_events_changed.emit(new, replay)

                # ---- 聊天: 只在"在局内 + map_info 有效"时拉, 固定 1Hz ----
                if chat_revision != self.chat_revision:
                    chat_revision = self.chat_revision
                # mi 是最近一次 /map_info 的结果(可能不是本轮刷新), 聊天告警只需要它的几何/类型
                if (not self._stop.is_set() and now >= next_chat
                        and mi_raw.get("valid") and last_mission_status in ("running", "in_progress")):
                    next_chat = now + 1.0
                    try:
                        messages = parse_chat(await client.fetch_gamechat(chat_cursor))
                        fresh = [message for message in messages if message.id > chat_cursor]
                        chat_cursor = max(chat_cursor, max((m.id for m in messages), default=0))
                        # 首包只建游标不回放: 否则一进局就把历史聊天全当新消息播一遍
                        if chat_seeded and fresh:
                            self.radio_messages.emit(fresh, mi)
                            if self.chat_enabled:
                                self.chat_messages.emit(chat_revision, fresh)
                        chat_seeded = True
                    except Exception:
                        pass

                # ---- 本轮收尾: 睡到最近一个到期时刻, 单片不超过 _STOP_TICK ----
                upcoming = [v for v in (next_state, next_ind, next_objs, next_map, next_hud, next_mission) if v > 0]
                sleep_for = max(0.0, min(upcoming) - time.monotonic()) if upcoming else 0.05
                # 分片短睡: 每片醒来自查停止标志, stop() 后最迟约 _STOP_TICK 秒退出循环
                await asyncio.sleep(min(sleep_for, _STOP_TICK))

    def _emit_map_objects(self, objects, checked):
        """同一批对象发两份: changed 给渲染, frame 额外带 checked(几何已复核)标记。"""
        self.map_objects_changed.emit(objects)
        self.map_objects_frame.emit(objects, checked)

    def run(self) -> None:
        """QThread 入口: 在本线程建 asyncio 事件循环跑 _poll_loop; 异常只记日志, 不拖垮进程。"""
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._poll_loop())
        except Exception:
            log.exception("轮询线程崩溃")
        finally:
            loop.close()
