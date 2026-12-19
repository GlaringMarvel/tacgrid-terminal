"""Open HTTPS links in the default browser selected by the operating system.

职责: 把 https 链接交给系统默认浏览器; Windows 上优先 WinRT Launcher, 失败回退 ShellExecute。
输入/输出: open_https_link(url, dialog, finished) 异步启动, finished(ok: bool) 成功/失败回调一次(对话框先关时可能不回调)。
被谁调用: MainWindow._show_project_support() 的"点赞与反馈"对话框; 非 https 链接直接按失败处理。
注意: WinRT 结果靠挂 dialog 的定时器轮询 —— 对话框关闭即停, 不会在后台一直转。
"""
import logging
import os
import sys

from PySide6.QtCore import QTimer, QUrl
from PySide6.QtGui import QDesktopServices

from ..external_process import system_dll_directory


logger = logging.getLogger(__name__)


def _open_with_windows_shell(url):
    """ShellExecute 回退: 由系统按 HTTPS 关联打开; 失败只记日志并返回 False, 不在这里弹窗。"""
    try:
        # 冻结版会把 _internal 塞进 DLL 搜索路径, 这里清掉以免 Shell 加载包内同名 DLL(见 external_process.py)
        with system_dll_directory():
            # ShellExecute resolves the user's HTTPS association.
            os.startfile(url, "open", cwd=os.environ.get("SystemRoot"))
    except OSError as error:
        logger.warning("Windows Shell could not open the browser: %s", error)
        return False
    return True


def open_https_link(url, dialog, finished):
    """先校验只放行 https 且带主机名的地址, 再异步打开浏览器。

    finished(ok) 最多调用一次; 对话框先关只会停掉定时器、可能不回调。
    """
    target = QUrl(url)
    if target.scheme() != "https" or not target.isValid() or not target.host():
        finished(False)
        return
    if sys.platform != "win32":
        finished(QDesktopServices.openUrl(target))
        return

    address = target.toString(QUrl.FullyEncoded)
    try:
        from winrt.windows.foundation import AsyncStatus, Uri
        from winrt.windows.system import Launcher

        launch = Launcher.launch_uri_async(Uri(address))
    except (ImportError, OSError) as error:
        # 没装 winrt 包或调用失败都静默降级: 能用 Shell 打开就不打扰用户
        logger.info("WinRT could not start the browser: %s", error)
        finished(_open_with_windows_shell(address))
        return

    # Query the result on the Qt thread, keeping the dialog responsive throughout.
    timer = QTimer(dialog)

    def check_result():
        try:
            status = launch.status
            if status == AsyncStatus.STARTED:
                return
            opened = status == AsyncStatus.COMPLETED and launch.get_results()
            if not opened:
                logger.info("WinRT declined the browser launch (status %s)", status)
        except OSError as error:
            logger.info("WinRT browser launch failed: %s", error)
            opened = False
        timer.stop()
        timer.deleteLater()
        finished(opened or _open_with_windows_shell(address))

    timer.timeout.connect(check_result)
    dialog.finished.connect(timer.stop)
    timer.start(50)          # 50ms 轮询(启动本身是异步的, 不能阻塞 UI 线程)
