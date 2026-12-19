"""Background update checks and the user's download/install decisions.

职责: 右栏更新按钮的状态机: 检查 → 发现新版 → 下载 → 安装; 网络/校验/替换全部委托给 src/updater.py。
输入/输出: 构造给 (window, resources 只读资源目录, version 当前版本号); 结果只通过按钮文字和对话框呈现。
被谁调用: 仅打包版由 MainWindow 构造; main.py 在更新重启后调 report_installed() 回显日志。
注意: 下载跑在 daemon 线程, 线程里绝不碰 Qt 控件 —— 结果一律经 SimpleQueue 交回 UI 线程的 _poll()。
"""
from __future__ import annotations

from queue import Empty, SimpleQueue
import shutil
from threading import Event, Thread
import time

import httpx
from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QTextDocument
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QLabel, QMenu, QMessageBox, QPushButton, QTextBrowser, QVBoxLayout,
)

from ..i18n import tr
from .. import updater


# ---- 区块：更新日志对话框(纯 Markdown 渲染, 不加载外部资源) ----

class ReleaseNotesView(QTextBrowser):
    def loadResource(self, resource_type, url):
        # 发布说明是外部数据: 覆写 loadResource 后, 说明里的图片/链接既不会发网络请求, 也不会读本地文件。
        # Render Markdown from the release as text and formatting only.
        return None


def notes_dialog(window, title, summary, notes):
    """更新日志 / 新版说明共用的对话框: 标题 + 摘要 + Markdown 正文(禁止 HTML)。

    返回 (dialog, buttons): 按钮不由本函数预置, 调用方按场景 addButton;
    accepted/rejected 已接到 accept/reject, 所以加 Ok/Cancel 类的标准按钮即可生效。
    """
    dialog = QDialog(window)
    dialog.setWindowTitle(title)
    dialog.resize(580, 420)
    layout = QVBoxLayout(dialog)
    label = QLabel(summary)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    layout.addWidget(label)
    viewer = ReleaseNotesView(dialog)
    viewer.setOpenLinks(False)
    markdown = QTextDocument.MarkdownFeature
    viewer.document().setMarkdown(notes, markdown.MarkdownDialectGitHub | markdown.MarkdownNoHTML)
    layout.addWidget(viewer, 1)
    buttons = QDialogButtonBox(dialog)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)
    return dialog, buttons


# ---- 区块：更新按钮(检查/下载/安装状态机 + 后台线程) ----

class UpdateButton(QPushButton):
    """右栏顶部的更新按钮: 按钮文字就是当前状态, 右键菜单可回看更新日志。
    phase 状态机: ""(空闲) → "check" → "download" → "install";
    空闲时还可能是 "有新版"(release 已找到) 或 "安装新版"(work 已备好), 点击含义见 _clicked()。
    """

    def __init__(self, window, resources, version):
        """window 提供 root/data_root, resources 是只读资源目录(取包内说明), version 是当前版本。"""
        super().__init__(tr("检查更新"), window)
        self.window = window
        self.resources = resources
        self.version = version
        self.phase = ""
        self.release = None
        self.work = None
        self.events = SimpleQueue()
        self.cancel = Event()
        self.setToolTip(tr('当前版本 {0} · 右键查看更新日志', version))
        self.clicked.connect(self._clicked)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._show_menu)
        self.timer = QTimer(self)
        self.timer.setInterval(120)
        self.timer.timeout.connect(self._poll)      # 轮询只收割队列事件, 不做网络 IO
        # 延后 6 秒再静默检查: 冷启动先让地图/轮询把网络与 CPU 让出来
        QTimer.singleShot(6000, self._background_check)
        # 先于检查执行: 上一轮安装失败留下的标记要在窗口可见之后再提示
        QTimer.singleShot(800, self._report_previous_failure)

    def _show_menu(self, position):
        menu = QMenu(self)
        menu.addAction(tr("更新日志…"), self._show_history)
        menu.exec(self.mapToGlobal(position))

    def _show_history(self):
        """右键菜单的更新日志: 本地历史记录 + 当前版本说明, 按版本号倒序拼接。"""
        entries = updater.history_notes(self.window.data_root)
        # 升级前的版本还没写进 data/update_history, 用包内 update-notes.md 补上当前版本这一篇
        if self.version not in entries:
            entries[self.version] = updater.read_notes(self.resources / updater.NOTES_FILE) or tr(updater.NO_NOTES)
        body = "\n\n---\n\n".join(
            f"## {version}\n\n{entries[version]}"
            for version in sorted(entries, key=updater.version_key, reverse=True)
        )
        dialog, buttons = notes_dialog(self.window, tr("更新日志"), tr('当前版本 {0}', self.version), body)
        buttons.addButton(QDialogButtonBox.StandardButton.Close)
        dialog.exec()

    def report_installed(self, online_notes):
        """更新重启后回显一次「更新完成」和本次说明; 由 main.py 在首帧后调用。
        写历史失败(只读目录/磁盘满)不打断启动, 只把摘要降级成"日志保存失败"。
        """
        notes = online_notes or updater.read_notes(self.resources / updater.NOTES_FILE) or tr(updater.NO_NOTES)
        summary = tr('已更新至 {0}。', self.version)
        try:
            updater.record_update(self.window.data_root, self.version, notes)
            summary += tr("可右键点击「检查更新」回看日志。")
        except OSError:
            summary += tr("本机日志保存失败。")
        dialog, buttons = notes_dialog(self.window, tr("更新完成"), summary, notes)
        buttons.addButton(QDialogButtonBox.StandardButton.Ok)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.open()

    def _background_check(self):
        """启动后的静默检查: manual=False, 没新版或失败都不弹窗, 只改按钮文字。"""
        # 已有检查结果、下载结果或正在忙时不再打扰(用户可能已经手动点过了)
        if not self.phase and not self.release and not self.work:
            self._check(False)

    def _report_previous_failure(self):
        """安装脚本失败时会在程序目录写 .wt-update-error.txt, 这里读一次并删除。
        读到即删: 否则每次启动都会重复弹同一条"上次更新未完成"。
        """
        status = self.window.root / ".wt-update-error.txt"
        try:
            detail = status.read_text(encoding="utf-8")
            status.unlink()
        except OSError:
            return
        self._message(tr("上次更新未完成。"), detail)

    def _message(self, text, detail="", links=False, history=False):
        """统一的信息框; links 附 GitHub/夸克下载入口, history 附「更新日志」按钮。"""
        dialog = QMessageBox(QMessageBox.Icon.Information, tr("软件更新"), text, parent=self.window)
        dialog.addButton(QMessageBox.StandardButton.Ok)
        if detail:
            dialog.setDetailedText(detail)
        if links:
            github = dialog.addButton(tr("打开 GitHub"), QMessageBox.ButtonRole.ActionRole)
            quark = dialog.addButton(tr("打开夸克下载"), QMessageBox.ButtonRole.ActionRole)
        log = dialog.addButton(tr("更新日志"), QMessageBox.ButtonRole.ActionRole) if history else None
        dialog.exec()
        clicked = dialog.clickedButton()
        if log is not None and clicked == log:
            self._show_history()
        if links:
            if clicked in (github, quark):
                QDesktopServices.openUrl(QUrl(updater.RELEASE_URL if clicked == github else updater.QUARK_URL))

    def _clicked(self):
        """点了按钮: 按当前状态决定是取消下载 / 开始检查 / 展开下载 / 启动安装。"""
        if self.phase == "download":
            if QMessageBox.question(self.window, tr("软件更新"), tr("取消下载此次更新？")) == QMessageBox.StandardButton.Yes:
                self.cancel.set()
                self.setText(tr("正在取消…"))
        elif self.phase:
            return
        elif self.work:
            self._install()
        elif self.release:
            self._offer_download()
        else:
            self._check(True)

    def _start(self, phase, action, manual):
        """起一个后台任务并进入 busy 状态.

        check 阶段禁用按钮(检查不能取消, 也不许并发第二次); download 阶段可点按钮取消。
        """
        self.phase = phase
        self.manual = manual
        self.cancel.clear()
        self.setText(tr("检查中…") if phase == "check" else tr("下载中…"))
        self.setEnabled(phase != "check")
        self.timer.start()

        def worker():
            # 后台线程只做网络/磁盘, 结果一律塞队列; 更新控件只能由 UI 线程的 _poll() 做
            try:
                with httpx.Client(timeout=12, headers={"User-Agent": f"WTMonitorTerminal/{self.version}"}) as client:
                    result = action(client)
                self.events.put(("result", result))
            except Exception as error:
                self.events.put(("error", error))

        Thread(target=worker, name="software-update", daemon=True).start()

    def _check(self, manual):
        self._start("check", lambda client: updater.check_latest(client, self.version), manual)

    def _offer_download(self):
        """展示新版说明并等用户确认下载; 取消就什么都不发生(下次点击还能再问)。"""
        release = self.release
        size = release.size / 1024**2
        # 轻量包只是"优先尝试"的乐观体积; 失败回退完整包由 updater.prepare() 内部完成
        if release.light:
            summary = tr('{0} → {1}\n优先尝试轻量更新（约 {2:.1f} MiB），需要时改用完整程序更新（约 {3:.0f} MiB）。\n更新会保留方案、地图和个人设置。',
                         self.version, release.tag, release.light.size / 1024**2, size)
        else:
            summary = tr('{0} → {1}（约 {2:.0f} MB）\n更新会保留方案、地图和个人设置。', self.version, release.tag, size)
        dialog, buttons = notes_dialog(
            self.window, tr("发现新版"), summary,
            release.notes or tr(updater.NO_NOTES),
        )
        buttons.addButton(tr("下载更新"), QDialogButtonBox.ButtonRole.AcceptRole)
        details = buttons.addButton(tr("打开发布页"), QDialogButtonBox.ButtonRole.ActionRole)
        details.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(release.page)))
        buttons.addButton(QDialogButtonBox.StandardButton.Cancel).setDefault(True)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return

        root, data_root, release = self.window.root, self.window.data_root, self.release
        self._start("download", lambda client: updater.prepare(
            client, release, root, data_root, self.cancel,
            lambda seen, size: self.events.put(("progress", (seen, size)))), True)

    def _install(self):
        """确认后启动已安装目录里的安装脚本, 然后等它写好 accepted 标记再退出本进程。"""
        if QMessageBox.question(
            self.window, tr("软件更新"), tr('现在关闭终端并重启到 {0}？', self.release.tag),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        ) != QMessageBox.StandardButton.Yes:
            return
        try:
            self.helper = updater.launch_installer(self.work, self.resources)
        except (OSError, ValueError) as error:
            self._message(tr("无法启动更新器。"), str(error), links=True)
            return
        self.phase = "install"
        self.deadline = time.monotonic() + 12
        self.setEnabled(False)
        self.setText(tr("准备重启…"))
        self.timer.start()

    def _poll(self):
        """120ms 定时器: 收割后台结果, 并在安装阶段看 accepted 标记决定何时退出。"""
        if self.phase == "install":
            # accepted 由安装脚本在"接管成功、开始等父进程退出"时写入; 看到它就主动 close()
            if (self.work / "accepted").is_file():
                self.work = None
                self.phase = ""
                self.timer.stop()
                self.window.close()
            elif self.helper.poll() is not None or time.monotonic() > self.deadline:
                # 脚本已退出或 12 秒没接管: 清掉 accepted 回到可重试状态, 别让按钮永远卡在"准备重启"
                if self.helper.poll() is None:
                    self.helper.kill()
                (self.work / "accepted").unlink(missing_ok=True)
                self._idle()
                self._message(tr("更新器未能启动。请稍后重试，或手动下载更新。"), links=True)
            return
        while True:
            try:
                kind, value = self.events.get_nowait()
            except Empty:
                return
            if kind == "progress":
                seen, size = value
                # size==0 是 updater 在解压/校验阶段发的哨兵进度, 显示"正在验证…"而不是 0% 卡住
                if not self.cancel.is_set():
                    self.setText(tr('下载 {0}%', seen * 100 // size) if size else tr("正在验证…"))
                continue
            phase, manual = self.phase, self.manual
            if kind == "result" and phase == "check":
                self.release = value
                self._idle()
                if manual:
                    if value:
                        self._offer_download()
                    else:
                        self._message(tr('{0} 已是最新版。', self.version), history=True)
            elif kind == "result":
                self.work = value
                self._idle()
            else:
                self._idle()
                if manual and not self.cancel.is_set():
                    description = (str(value) if isinstance(value, updater.UpdateError) else
                                   tr("无法完成更新。请检查网络、磁盘空间或文件夹权限后重试。"))
                    self._message(description, str(value), links=True, history=phase == "check")
            return

    def _idle(self):
        """回到空闲态: 停轮询、恢复按钮; 文字按「可安装 > 有新版 > 可检查」优先级显示。"""
        self.phase = ""
        self.timer.stop()
        self.setEnabled(True)
        self.setText(tr("安装新版") if self.work else tr("有新版") if self.release else tr("检查更新"))

    def can_close(self):
        """MainWindow.closeEvent 的守门: False = 现在不能销毁窗口, 调用方稍后重试 close()。
        安装中必须让脚本先接管(或超时); 下载中只请求取消;
        已下载但还没安装的临时目录要在关窗前清掉, 否则程序目录会留下一个几百 MB 的 .wt-update-*。
        """
        if self.phase == "install":
            return False
        if self.phase == "download":
            self.cancel.set()
            self.setText(tr("正在取消…"))
            return False
        if self.work:
            shutil.rmtree(self.work, ignore_errors=True)
            self.work = None
        return True
