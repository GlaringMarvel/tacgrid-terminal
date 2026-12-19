"""Download a verified program-only release and hand off replacement on Windows.

职责: 检查 GitHub(备用 Gitee) 最新 Release → 多源竞速下载并校验 SHA-256 → 解压校验
      → 调 assets/install_update.ps1 替换程序文件 → 重启后由 mark_started() 回写"已更新"提示。
安全边界(改这段代码前先读): 只走 https 且只允许信任域跳转; 下载与解压都有大小上限;
      解压只接受包内 WTMonitorTerminal/ 下的普通文件, 拒绝加密条目/符号链接/穿越路径;
      安装脚本只执行"已安装的那份", 更新包无法指定安装路径。
轻量更新: Release.light 只含变化文件 + 复用清单(light-update.json), 校验本地旧文件后拷入,
      任一步失败就静默回退完整包, 用户无感。
被谁调用: ui/update_controls.py(UI 线程外执行), main.py 启动时调 mark_started()。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed
import base64
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import stat
import tempfile
from threading import Event, Lock
from zipfile import BadZipFile, ZipFile

import httpx

from .external_process import start_system_program
from .i18n import tr


# ---- 常量: 发布源 / 便携版文件布局 / 安全上限 ----
REPOSITORY = "Fish-Fy/WTmonitorTerminal"
RELEASE_URL = f"https://github.com/{REPOSITORY}/releases/latest"
API_URL = f"https://api.github.com/repos/{REPOSITORY}/releases/latest"
GITEE_REPO = "FishFy/WTMonitorTerminal"
GH_PROXY = "https://gh-proxy.org"
QUARK_URL = "https://pan.quark.cn/s/d0b76f323948"
EXE = "WTMonitorTerminal.exe"
UNITS = (EXE, "_internal", "licenses", "使用说明.txt")
VERSION_FILE = "update-version.txt"
NOTES_FILE = "update-notes.md"
HISTORY_DIR = "update_history"
NO_NOTES = "本版暂无更新说明。"
MAX_NOTES = 32000
MAX_ZIP = 512 * 1024 * 1024
MAX_UNPACKED = 1024 * 1024 * 1024
LIGHT_MANIFEST = "WTMonitorTerminal/light-update.json"
MAX_LIGHT_MANIFEST = 1024 * 1024
VERSION = re.compile(r"v(0|[1-9][0-9]{0,4})\.(0|[1-9][0-9]{0,4})\.(0|[1-9][0-9]{0,4})")


# ---- 版本与发布模型 ----

class UpdateError(Exception):
    """可展示给用户的更新失败原因(消息本身就是人话)。"""
    pass


class UpdateCancelled(UpdateError):
    pass


@dataclass(frozen=True)
class Release:
    """一个"可验证"的发布包: 版本号、下载直链、字节数与 SHA-256。

    light 非空表示同时提供了轻量包(只含变化文件), 优先尝试它, 失败再回退完整包。
    """
    tag: str
    url: str
    size: int
    sha256: str
    notes: str = ""
    light: Release | None = None

    @property
    def page(self):
        return f"https://github.com/{REPOSITORY}/releases/tag/{self.tag}"


# ---- 下载: 三源并发竞速 + 流式校验 ----


def download_sources(release):
    """为同一个发布包给出三个下载地址: GitHub 直连 / GitHub 加速站 / Gitee 镜像。"""
    name = release.url.rsplit("/", 1)[-1]
    suffix = f"/releases/download/{release.tag}/{name}"
    return {
        "GitHub": release.url,
        "GitHub 加速站": f"{GH_PROXY}/{release.url}",
        "Gitee": f"https://gitee.com/{GITEE_REPO}{suffix}",
    }


def version_key(tag):
    """把 "v1.2.3" 解析成可比较的三元组; 不合法/超范围返回 None(不抛异常)。

    每段限制 0..65535: 这是 Windows 版本资源(exe 文件属性)能表示的范围。
    """
    match = VERSION.fullmatch(tag) if isinstance(tag, str) else None
    if match:
        parts = tuple(map(int, match.groups()))
        if all(part <= 65535 for part in parts):
            return parts
    return None


def read_version(resources):
    """读包内的 update-version.txt; 缺失/损坏一律返回 None(调用方据此跳过更新检查)。"""
    try:
        version = (resources / VERSION_FILE).read_text(encoding="ascii").strip()
        return version if version_key(version) else None
    except (OSError, ValueError):
        return None


def asset_name(tag, *, light=False):
    """发布资源命名规则: WTMonitorTerminal-<tag>-Update|Light-Update-Windows-x64.zip。"""
    variant = "Light-Update" if light else "Update"
    return f"WTMonitorTerminal-{tag}-{variant}-Windows-x64.zip"


def release_asset(assets, tag, notes, *, light=False):
    """从 Release 的资产列表里挑出"可验证"的那个包; 不满足条件返回 None(不抛异常)。

    验证是硬门槛: 状态 uploaded、直链与预期完全一致、大小为正且不超上限、
    digest 必须是 sha256:<64 位 hex>。任一不符就当"这个版本没有可验证的在线包"。
    """
    name = asset_name(tag, light=light)
    asset = next((item for item in assets if item.get("name") == name), {})
    url = f"https://github.com/{REPOSITORY}/releases/download/{tag}/{name}"
    size = asset.get("size")
    digest = asset.get("digest")
    if (asset.get("state") == "uploaded" and asset.get("browser_download_url") == url
            and type(size) is int and 0 < size <= MAX_ZIP
            and isinstance(digest, str) and re.fullmatch(r"sha256:[0-9a-f]{64}", digest)):
        return Release(tag, url, size, digest[7:], notes)


def identify_release(metadata, current):
    """把 GitHub API 的 release JSON 判定成"要不要更新"。

    返回 None = 不更新(草稿/预发布/版本不新/无法解析); 有更小的轻量包时优先返回带 light 的对象;
    连完整包都不可验证则抛 UpdateError(提示"已发布但暂无可验证的在线包")。
    """
    if metadata.get("draft") or metadata.get("prerelease"):
        return None
    tag = metadata.get("tag_name")
    latest = version_key(tag)
    installed = version_key(current)
    if latest is None or installed is None or latest <= installed:
        return None
    notes = metadata.get("body")
    notes = notes[:MAX_NOTES].strip() if isinstance(notes, str) else ""
    assets = [item for item in metadata.get("assets", []) if isinstance(item, dict)]
    full = release_asset(assets, tag, notes)
    if not full:
        raise UpdateError(tr("{0} 已发布，暂时没有可验证的在线更新包。", tag))
    light = release_asset(assets, tag, notes, light=True)
    if light and light.size < full.size:
        return Release(full.tag, full.url, full.size, full.sha256, full.notes, light)
    return full


# ---- 更新历史与说明(落盘在 data/update_history) ----


def read_notes(path):
    """读更新说明文本(最多 MAX_NOTES 字符); 读不到就返回空串。"""
    try:
        with path.open(encoding="utf-8-sig") as stream:
            return stream.read(MAX_NOTES).strip()
    except (OSError, UnicodeError):
        return ""


def record_update(data_root, version, notes):
    """安装成功后把"版本 + 安装时间 + 说明"写进 data/update_history/<version>.md。"""
    from .agent.mapimg import atomic_write

    # 版本号会被拼进文件名, 先严格校验再落盘(防路径穿越/非法文件名)
    if version_key(version) is None:
        raise ValueError("Invalid version for update history")
    installed_at = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %z")
    entry = f"已安装 {version} · {installed_at}\n\n{notes}\n"
    atomic_write(data_root / HISTORY_DIR / f"{version}.md", entry.encode("utf-8"))


def history_notes(data_root):
    """读出所有历史版本的说明: {版本号: 文本}。"""
    entries = {}
    for path in (data_root / HISTORY_DIR).glob("v*.md"):
        if version_key(path.stem) and (entry := read_notes(path)):
            entries[path.stem] = entry
    return entries


# ---- 检查更新: GitHub 官方 API 优先, Gitee 镜像兜底 ----


def check_latest(client, current):
    """取最新 release 并判定是否需要更新。

    先 GitHub API; 失败再读 Gitee 的 update-manifest.json(内容 base64 包装的同一份 JSON)。
    两者都失败才抛 UpdateError, 且只报 Gitee 那条 —— 对用户只暴露一条人话原因。
    """
    gitee_feed = f"https://gitee.com/api/v5/repos/{GITEE_REPO}/contents/update-manifest.json"
    for feed in (API_URL, gitee_feed):
        try:
            reply = client.get(feed, headers={"Accept": "application/json"}, follow_redirects=False)
            reply.raise_for_status()
            metadata = reply.json()
            if feed == gitee_feed:
                metadata = json.loads(base64.b64decode(metadata["content"]))
            if not isinstance(metadata, dict) or not version_key(metadata.get("tag_name")):
                raise ValueError("invalid tag")
            return identify_release(metadata, current)
        except (httpx.HTTPError, UpdateError, ValueError, AttributeError, KeyError, TypeError) as error:
            if feed == gitee_feed:
                raise UpdateError(tr("无法从官方发布源取得可验证的版本信息。")) from error


def check_cancel(cancel):
    """取消点: 用户取消或另一条线路已成功时抛 UpdateCancelled(调用方据此静默停止)。"""
    if cancel.is_set():
        raise UpdateCancelled()


def allowed_redirect(source, url):
    """跳转白名单: 只允许 https、标准端口、无 userinfo, 且目标域属于该下载源。

    下载服务器会 302 到 CDN, 必须放行; 但不能放开成"任意地址" —— 否则中间人可劫持更新包。
    """
    if url.scheme != "https" or url.port not in (None, 443) or url.userinfo:
        return False
    github = {"github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com",
              "github-releases.githubusercontent.com"}
    if source == "GitHub 加速站":
        return url.host == httpx.URL(GH_PROXY).host or url.host in github
    if source == "Gitee":
        return url.host == "gitee.com" or url.host.endswith(".gitee.com")
    return url.host in github


def download_one(client, release, source, url, target, check, progress):
    """单线路下载: 边下边算 SHA-256, 边下边报进度。

    目标文件用 "xb" 独占创建(并发竞速时不会互相覆盖/截断); 最多跟 5 次 302 跳转;
    写出字节一旦超过发布记录的大小立即失败(防止被喂超大数据写满磁盘)。
    """
    checksum = hashlib.sha256()
    seen = 0
    for _ in range(5):
        check()
        with client.stream("GET", url, follow_redirects=False) as reply:
            if reply.is_redirect:
                url = reply.url.join(reply.headers.get("location", ""))
                if not allowed_redirect(source, url):
                    raise UpdateError(tr("更新下载跳转地址无效。"))
                continue
            reply.raise_for_status()
            # "xb": 独占创建, 目标已存在就直接失败
            with target.open("xb") as out:
                for chunk in reply.iter_bytes():
                    check()
                    seen += len(chunk)
                    if seen > release.size:
                        raise UpdateError(tr("下载大小与发布记录不一致。"))
                    out.write(chunk)
                    checksum.update(chunk)
                    progress(seen)
            break
    else:
        raise UpdateError(tr("更新下载跳转次数过多。"))
    if seen != release.size or checksum.hexdigest() != release.sha256:
        raise UpdateError(tr("更新包 SHA-256 校验失败。"))


def download(client, release, target, cancel, progress):
    """三源并发竞速下载, 第一条完成的线路胜出, 其余立刻停止(Event 取消)。

    进度按已落盘字节报并封顶到 size-1: 100% 留给最后的 SHA-256 校验通过,
    避免"进度条到 100 却报失败"。全部线路都失败时把各线路错误拼成一条提示抛出。
    """
    sources = download_sources(release)
    stop = Event()
    lock = Lock()
    percent = -1

    def check():
        check_cancel(cancel)
        check_cancel(stop)

    def report(seen):
        nonlocal percent
        with lock:
            # 封顶 size-1: 校验通过前不显示 100%
            verified_pending = min(seen, release.size - 1)
            current = verified_pending * 100 // release.size
            if current > percent and not stop.is_set():
                percent = current
                progress(verified_pending, release.size)

    check()
    errors = []
    with tempfile.TemporaryDirectory(prefix="mirrors-", dir=target.parent) as directory:
        with ThreadPoolExecutor(max_workers=len(sources)) as pool:
            tasks = {}
            for index, (source, url) in enumerate(sources.items()):
                part = Path(directory) / f"{index}.part"
                task = pool.submit(download_one, client, release, source, url, part, check, report)
                tasks[task] = source, part
            try:
                for task in as_completed(tasks):
                    check_cancel(cancel)
                    source, part = tasks[task]
                    try:
                        task.result()
                    except (httpx.HTTPError, UpdateError, OSError) as error:
                        errors.append(f"{tr(source)}: {error}")
                        continue
                    stop.set()
                    winner = part
                    break
                else:
                    raise UpdateError(tr("所有更新线路均失败。") + "\n" + "\n".join(errors))
            finally:
                stop.set()
        check_cancel(cancel)
        # 同盘 rename 是原子换名; 下载先写 .part 就是为了这一步
        winner.rename(target)
        progress(release.size, release.size)


# ---- 解压与校验: 路径白名单 + 大小上限 + 轻量复用清单 ----


def register_program_file(parts, canonical, files):
    """登记并校验包内相对路径; 不合法直接抛 UpdateError。

    只允许 UNITS 里的顶层单元, 且仅 _internal / licenses 下可带子路径;
    拒绝空段、"."、".."、结尾空格/点、Windows 非法字符与保留名(con/prn/...)。
    canonical/files 记录"大小写不敏感"的路径前缀, 用于发现同名冲突 ——
    Windows 文件系统大小写不敏感, 包内 A/x 与 a/x 会互相覆盖。
    """
    if (not parts or parts[0] not in UNITS
            or (len(parts) > 1 and parts[0] not in {"_internal", "licenses"})
            or any(not part or part in {".", ".."} or part.endswith((".", " "))
                   or re.search(r'[<>:"\\|?*\x00-\x1f]', part)
                   or PureWindowsPath(part).is_reserved() for part in parts)):
        raise UpdateError(tr("更新包中有不允许的文件路径。"))
    # 逐级登记前缀并查冲突(大小写不敏感比较)
    for depth in range(1, len(parts) + 1):
        prefix = "/".join(parts[:depth])
        key = prefix.casefold()
        if canonical.setdefault(key, prefix) != prefix or key in files:
            raise UpdateError(tr("更新包有重名或冲突的文件。"))
    files.add(key)


def copy_verified_local(root, parts, target, size, digest, cancel):
    """轻量更新用: 把已安装程序里"未变化"的文件拷进暂存区, 并逐字节校验。

    先 lstat 拒绝符号链接/非常规文件, 再比大小与 SHA-256; 任一处不符就失败
    (说明本地文件被改动过, 不能作为复用的基础)。
    """
    path = root
    for index, part in enumerate(parts):
        path = path / part
        info = path.lstat()
        expected_type = stat.S_ISREG if index == len(parts) - 1 else stat.S_ISDIR
        if not expected_type(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise UpdateError("The installed program file is not a regular file on this path.")
    if info.st_size != size:
        raise UpdateError("The installed program file has changed.")
    checksum = hashlib.sha256()
    target.parent.mkdir(parents=True, exist_ok=True)
    seen = 0
    with path.open("rb") as source, target.open("xb") as out:
        while chunk := source.read(1024 * 1024):
            check_cancel(cancel)
            seen += len(chunk)
            if seen > size:
                raise UpdateError("The installed program file has changed.")
            checksum.update(chunk)
            out.write(chunk)
    if seen != size or checksum.hexdigest() != digest:
        raise UpdateError("The installed program file checksum does not match.")


def read_light_manifest(archive):
    """读轻量更新清单: 必须恰好一条、未加密、格式 version 1 且 reuse 非空。"""
    entries = [entry for entry in archive.infolist() if entry.filename == LIGHT_MANIFEST]
    if len(entries) != 1 or entries[0].file_size > MAX_LIGHT_MANIFEST or entries[0].flag_bits & 1:
        raise UpdateError("The lightweight update manifest is invalid.")
    manifest = json.loads(archive.read(entries[0]))
    if (not isinstance(manifest, dict) or manifest.get("format") != 1
            or not isinstance(manifest.get("reuse"), dict) or not manifest["reuse"]):
        raise UpdateError("The lightweight update manifest is invalid.")
    return manifest["reuse"]


def extract_update(package, stage, tag, cancel, *, installed=None):
    """解压并校验更新包到 stage。

    installed 非空表示走轻量更新: 除压缩包内文件外, 还要从已安装目录拷入"复用"文件。
    解压前先累计大小, 超过 MAX_UNPACKED 立即停止(防 zip 炸弹)。
    """
    stage.mkdir()
    total = 0
    canonical = {}
    files = set()
    with ZipFile(package) as archive:
        reuse = read_light_manifest(archive) if installed is not None else {}
        for name, info in reuse.items():
            check_cancel(cancel)
            parts = name.split("/")
            if (parts[0] not in {"_internal", "licenses"} or len(parts) < 2
                    or not isinstance(info, list) or len(info) != 2
                    or type(info[0]) is not int or not 0 <= info[0] <= MAX_UNPACKED
                    or not isinstance(info[1], str) or not re.fullmatch(r"[0-9a-f]{64}", info[1])):
                raise UpdateError("The lightweight update manifest is invalid.")
            register_program_file(parts, canonical, files)
            total += info[0]
            if total > MAX_UNPACKED:
                raise UpdateError(tr("更新包解压大小超过限制。"))
        for entry in archive.infolist():
            check_cancel(cancel)
            if installed is not None and entry.filename == LIGHT_MANIFEST:
                continue
            parts = entry.filename.split("/")
            attrs = entry.external_attr
            # flag_bits & 1 = 加密条目; attrs & 0x410 = 目录 / reparse point(符号链接);
            # 高 16 位只允许普通文件或 0(用 Unix 工具打包时可能没有类型位)
            if (len(parts) < 2 or parts[0] != "WTMonitorTerminal" or entry.flag_bits & 1
                    or entry.is_dir() or attrs & 0x410 or stat.S_IFMT(attrs >> 16) not in (0, stat.S_IFREG)):
                raise UpdateError(tr("更新包中有不允许的文件路径。"))
            register_program_file(parts[1:], canonical, files)
            total += entry.file_size
            if total > MAX_UNPACKED:
                raise UpdateError(tr("更新包解压大小超过限制。"))
            destination = stage.joinpath(*parts[1:])
            destination.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(entry) as source, destination.open("xb") as out:
                shutil.copyfileobj(source, out)
        for name, (size, digest) in reuse.items():
            parts = name.split("/")
            copy_verified_local(installed, parts, stage.joinpath(*parts), size, digest, cancel)
    # 最后一道校验: 关键文件齐全, 且包内版本号必须等于 tag(防张冠李戴)
    if (not (stage / EXE).is_file() or not (stage / "licenses").is_dir()
            or not (stage / UNITS[-1]).is_file() or read_version(stage / "_internal") != tag):
        raise UpdateError(tr("更新包程序文件不完整，或内部版本号不符。"))


# ---- 安装准备与交接: 结构检查 → 磁盘检查 → 交给 PowerShell 脚本 ----


def ensure_install_root(root, data_root):
    """确认这是完整的便携版, 且程序文件与个人数据目录不重叠、不互为软链。

    重叠时自动更新可能覆盖自己或删掉 data, 所以宁可拒绝更新。
    """
    if not (root / EXE).is_file() or not (root / "_internal").is_dir():
        raise UpdateError(tr("找不到完整的便携版程序目录。"))
    data_root = data_root.resolve()
    for name in UNITS:
        part = root / name
        target = part.resolve()
        if (part.is_symlink() or part.is_junction() or target == data_root
                or target.is_relative_to(data_root) or data_root.is_relative_to(target)):
            raise UpdateError(tr("程序文件与个人数据的位置有重叠，无法安全地自动更新。"))


def prepare(client, release, root, data_root, cancel, progress):
    """准备可交给安装脚本的工作目录(下载 + 解压 + 校验), 返回该目录。

    磁盘要求 4× 包大小: 压缩包 + 解压结果 + 旧文件备份都要落在同一个盘上。
    有轻量包时先试轻量, 失败(OSError/格式错等)静默回退完整包; 用户取消则直接上抛。
    所有临时物都在返回的 work 目录里, 由安装脚本在安装完成后清理。
    """
    ensure_install_root(root, data_root)
    # 4 倍余量: 压缩包 + 解压结果 + 旧文件备份
    if shutil.disk_usage(root).free < 4 * release.size:
        raise UpdateError(tr("程序所在磁盘的可用空间不足。"))
    work = Path(tempfile.mkdtemp(prefix=".wt-update-", dir=root))
    try:
        stage = work / "stage"
        package = work / "download.zip"
        if release.light:
            try:
                download(client, release.light, package, cancel, progress)
                progress(0, 0)
                extract_update(package, stage, release.tag, cancel, installed=root)
            except UpdateCancelled:
                raise
            except (OSError, UpdateError, ValueError, BadZipFile, NotImplementedError):
                package.unlink(missing_ok=True)
                if stage.exists():
                    shutil.rmtree(stage)
        if not stage.exists():
            progress(0, release.size)
            download(client, release, package, cancel, progress)
            progress(0, 0)
            extract_update(package, stage, release.tag, cancel)
        if release.notes:
            (work / NOTES_FILE).write_text(release.notes, encoding="utf-8")
        package.unlink()
        check_cancel(cancel)
        return work
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)
        raise


def launch_installer(work, resources, *, parent_pid=None):
    """启动系统 PowerShell 执行"已安装目录里的" install_update.ps1。

    脚本内容用 -EncodedCommand(UTF-16LE base64) 传入, 不经过命令行拼接;
    通过环境变量把父进程 PID 与工作目录告诉脚本, 由脚本等父进程退出后再替换文件。
    """
    # Only the installed helper is run. The new package cannot choose the install paths.
    script = (resources / "install_update.ps1").read_text(encoding="utf-8")
    command = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    return start_system_program(
        [str(shell), "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", command],
        cwd=work.parent,
        environment={"WT_UPDATE_PARENT": str(parent_pid if parent_pid is not None else os.getpid()),
                     "WT_UPDATE_WORK": str(work), "PYINSTALLER_RESET_ENVIRONMENT": "1"},
    )


# ---- 更新后回写: 安装脚本留下标记, 新进程启动时读一次 ----


def mark_started():
    """Signal the installer and return the notes for this restart, if it was an update.

    安装脚本启动新进程时传 WT_UPDATE_READY=<标记文件路径>; 这里 pop 掉避免被继承,
    再 touch(exist_ok=False) 告知脚本"新进程已起来" —— 只能成功一次, 失败返回 None。
    """
    ready = os.environ.pop("WT_UPDATE_READY", "")
    if not ready:
        return None
    signal = Path(ready)
    notes = read_notes(signal.with_name(NOTES_FILE))
    try:
        signal.touch(exist_ok=False)
    except OSError:
        return None
    return notes
