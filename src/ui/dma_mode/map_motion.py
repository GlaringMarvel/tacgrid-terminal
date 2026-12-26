"""数据链图标的位置过渡。跟随视角复用本人路径，坐标按当前底图归一化。"""

from time import monotonic

from PySide6.QtCore import Qt, QTimer


class Motion:
    """数据链实体位置动画。"""

    def __init__(self, viewport):
        self.viewport = viewport

        self.timer = QTimer(viewport)
        self.timer.setTimerType(Qt.PreciseTimer)
        self.timer.timeout.connect(self.tick)

        self.clear()

    def clear(self):
        """切图、关闭数据链或重置身份时清空。"""

        self.timer.stop()
        self.paths = {}
        self.start = 0.0

    def progress(self, now=None):
        """计算当前100ms过渡的实际进度。"""

        if now is None:
            now = monotonic()

        return min(
            1.0,
            max(0.0, (now - self.start) / 0.1),
        )

    def position(self, key, target, t):
        """取得当前显示位置。"""

        pair = self.paths.get(key)

        if pair is None:
            return target

        a, b = pair

        if t >= 1 or a == b:
            return b

        return (
            a[0] + (b[0] - a[0]) * t,
            a[1] + (b[1] - a[1]) * t,
        )

    def snap(self, key, xy):
        """跟随重新匹配时只截断本人的旧路径，保留其他实体的动画。"""
        if key in self.paths:
            self.paths[key] = (xy, xy)

    def push(self, rows, ammo):
        """收到一份新快照后建立新的位置过渡。"""

        now = monotonic()
        t = self.progress(now)

        paths = {}
        moving = False

        # 只保留本帧仍存在且存活的编号。
        # 同号换槽、换型号、大位移都继续平滑。
        # 阵亡或缺席的实体自然结束动画。

        for group, unit in ((rows, True), (ammo, False)):

            for key, dot in group.items():

                # 无可靠编号时直接显示当帧位置

                if not dot.row.entity_id:
                    continue

                # 玩家和独立载具需要判断存活状态
                # 弹药没有state字段

                if unit and dot.row.state != 0:
                    continue

                b = dot.xy

                # 新帧提前到达时，从当前视觉位置继续

                a = self.position(key, b, t)

                paths[key] = (a, b)

                moving |= a != b

        self.paths = paths
        self.start = now

        if not moving:
            self.timer.stop()

        elif not self.timer.isActive():
            self.timer.start(33)

    def retain_rows(self, visible):
        """只保留本帧实际绘制过的玩家/载具路径，弹药路径保持原样。

        被丢弃的路径对应未绘制（或绘制中断）的玩家/载具；它下次恢复绘制时
        position() 查不到旧路径，会直接落在当前目标，不再从旧视觉位置过渡。
        """

        for key in list(self.paths):
            if key[0] in ("p", "u") and key not in visible:
                self.paths.pop(key, None)

    def tick(self):
        """约30FPS额外刷新，最后一次刷新确保到达终点。"""

        if self.progress() >= 1:
            self.timer.stop()

        self.viewport.update()
