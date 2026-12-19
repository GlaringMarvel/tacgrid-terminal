"""Start a Windows system program outside the bundled Python DLL environment.

职责: 从打包后的 exe 里安全地启动系统程序(主要是 PowerShell 更新脚本)。
为什么要这么绕: PyInstaller 的 exe 启动时把 _internal 目录塞进了 DLL 搜索路径,
      子进程会继承它, 于是系统程序可能优先加载包内的同名 DLL 而崩。这里先
      SetDllDirectory(None) 清空搜索目录、启动后再恢复, 并把 PATH 里的包内目录剔除。
注意: SetDllDirectory 是进程级状态, 用 _launch_lock 串行化, 避免并发启动互相踩。
"""
import os
from contextlib import contextmanager
from pathlib import Path
import subprocess
import sys
from threading import Lock


# SetDllDirectory 是进程级全局状态: 启动外部程序必须串行, 否则两个启动会互相覆盖
_launch_lock = Lock()


@contextmanager
def system_dll_directory():
    """临时清空进程的 DLL 搜索目录, 让子进程远离包内 DLL(非冻结运行直接透传)。"""
    if not getattr(sys, "frozen", False):
        yield
        return

    import ctypes

    # SetDllDirectory is process-wide and inherited when Windows creates a child.
    with _launch_lock:
        set_directory = ctypes.windll.kernel32.SetDllDirectoryW
        if not set_directory(None):
            raise ctypes.WinError()
        try:
            yield
        finally:
            if not set_directory(sys._MEIPASS):
                raise ctypes.WinError()


def start_system_program(command, *, cwd, environment=None):
    """启动一个"干净"的系统子进程: 过滤 PyInstaller 环境变量、无窗口、不继承标准流。"""
    # 去掉 PyInstaller 注入的 _PYI_* 变量, 否则子进程会以为自己也是解包环境
    env = {key: value for key, value in os.environ.items() if not key.startswith("_PYI_")}
    if environment:
        env.update(environment)
    # 无控制台窗口、不继承标准流: 更新脚本不会闪黑框, 输出也不会混进主程序
    options = dict(cwd=cwd, env=env, creationflags=subprocess.CREATE_NO_WINDOW,
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if getattr(sys, "frozen", False):
        # 从 PATH 里剔除 _internal 目录: 否则子进程可能加载包内同名 DLL(原因见文件头)
        bundle = Path(sys._MEIPASS).resolve()
        env["PATH"] = os.pathsep.join(
            entry for entry in env.get("PATH", "").split(os.pathsep)
            if entry and not Path(entry.strip('"')).resolve().is_relative_to(bundle))
    with system_dll_directory():
        return subprocess.Popen(command, **options)
