"""数据链网络客户端统一入口。

职责: 管理后台网络线程，向 UI 发布最新完整快照。
输入输出: 网络配置与会话 -> 线程安全的只读数据接口。
注意: 网络线程不访问任何 Qt 控件。
"""
from __future__ import annotations

import asyncio
import logging
import threading
from pathlib import Path

from .config import load_config
from .protocol import DataSnapshot, ServerError
from .session import NetworkStatus, Session


log = logging.getLogger(__name__)


class NetClient:
    """数据链网络客户端：一个后台线程 + 一把锁 + 最新状态/快照。

    界面只通过本类访问网络数据，不接触 Session/Decoder/TCP。
    快照采用“整帧替换”：读到的 DataSnapshot 是不可变 NamedTuple，
    读取期间不会被网络线程改内容。

    线程模型:
        构造（UI 线程）-> start()（UI 线程）-> _worker（网络线程，asyncio.run）
        -> _publish（网络线程持锁写）/ get_state（UI 线程持锁读）
    """

    def __init__(self, root: Path, data_root: Path, nick_provider=None):

        self.root = root
        self.data_root = data_root
        # 可选的当前游戏昵称来源（由界面层提供）；网络线程通过 Hello/Stats 上报 Hub。
        self._nick_provider = nick_provider

        self._lock = threading.Lock()

        self._status = NetworkStatus()
        self._snapshot = None

        self._stop = threading.Event()
        self._wake = threading.Event()

        self._thread = threading.Thread(
            target=self._worker,
            name="DataLinkNetwork",
            daemon=True,          # 守护线程：主程序退出时不等它，避免卡死退出
        )

    # ---- 生命周期 ----

    def start(self) -> None:
        """启动网络线程；重复调用无效（已启动过就不再起第二个线程）。"""

        if self._thread.ident is None:

            self._publish(
                NetworkStatus("正在启动"),
                None,
            )

            self._thread.start()

    def stop(self, *_args) -> None:
        """停止网络模块；可安全地在 aboutToQuit / 重复调用时执行。"""

        if self._stop.is_set():
            return

        self._stop.set()
        self._wake.set()

        if self._thread.is_alive():
            self._thread.join(timeout=2.0)

        self._publish(
            NetworkStatus("已停止"),
            None,
        )

    def reconnect(self, *_args) -> None:
        """让后台线程结束当前会话、重新读取 net_client.json 再连接。"""

        if not self._stop.is_set():
            self._wake.set()

    # ---- 线程安全的数据接口 ----

    def _publish(
        self,
        status: NetworkStatus,
        snapshot: DataSnapshot | None,
    ) -> None:
        """网络线程写：状态与快照必须成对替换，避免界面读到“新状态+旧快照”。"""

        with self._lock:
            self._status = status
            self._snapshot = snapshot

    def get_latest_snapshot(self) -> DataSnapshot | None:
        """最新有效快照；None = 无数据/已过期/未连接（与“合法空快照”不同）。"""

        with self._lock:
            return self._snapshot

    def get_network_status(self) -> NetworkStatus:
        """当前网络状态（连接、延迟、服务器清单、最近错误）。"""

        with self._lock:
            return self._status

    def get_server_list(self):
        """当前数据服务器清单（每项带 latency/selected）。"""

        with self._lock:
            return self._status.servers

    def get_state(
        self,
    ) -> tuple[NetworkStatus, DataSnapshot | None]:
        """一次锁内同时取状态和快照，保证两者属于同一次发布。"""

        with self._lock:
            return self._status, self._snapshot

    # ---- 后台工作线程 ----

    def _worker(self) -> None:
        """网络线程主体：读配置 -> 跑会话 -> 出错/自动连接关闭时等手动重连。"""

        log.info("数据链：网络线程启动")

        manual = False

        while True:

            self._wake.clear()

            if self._stop.is_set():
                break

            self._publish(
                NetworkStatus("正在读取网络配置"),
                None,
            )

            try:
                cfg = load_config(
                    self.root,
                    self.data_root,
                    manual=manual,
                )

            except (OSError, ValueError) as exc:

                message = (
                    str(exc)
                    if isinstance(exc, ValueError)
                    else "网络配置或客户端标识文件读写失败"
                )

                self._publish(
                    NetworkStatus(
                        status_text="配置错误",
                        last_error=message,
                    ),
                    None,
                )

            else:

                if cfg is None:

                    # auto_connect=false 且不是手动重连：什么都不做，等用户点重连
                    self._publish(
                        NetworkStatus("自动连接已关闭"),
                        None,
                    )

                else:

                    try:
                        session = Session(
                            cfg,
                            self._publish,
                            nick_provider=self._nick_provider,
                        )

                        asyncio.run(
                            session.run(self._wake)
                        )

                    except ServerError as exc:

                        # 版本不兼容/密钥错误：重试没有意义，停下来等人工处理
                        self._publish(
                            NetworkStatus(
                                status_text="连接验证失败",
                                last_error=str(exc),
                            ),
                            None,
                        )

                    except Exception:

                        log.exception("数据链网络模块异常")

                        self._publish(
                            NetworkStatus(
                                status_text="网络模块异常",
                                last_error="请重新连接",
                            ),
                            None,
                        )

            if self._stop.is_set():
                break

            # 配置错误、验证失败或自动连接关闭时，
            # 在这里等待手动重连，不影响主程序。
            self._wake.wait()

            manual = True

        self._publish(
            NetworkStatus("已停止"),
            None,
        )

        log.info("数据链：网络线程退出")
