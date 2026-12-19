"""Windows 热点入站修复：仅提升固定的防火墙命令，不提升主程序。

职责: 手机走 Windows 移动热点时系统会拦入站连接; 这里生成一条只放行热点网段
      (192.168.137.0/24) 到本机端口的 TCP 规则, 并用 UAC **只提权这一步**。
安全: 规则名与端口只来自校验过的整数, 脚本用 -EncodedCommand 传递,
      不把任何来自配置/界面的字符串拼进 PowerShell。
被谁调用: ui/phone_panel.py 的"修复热点"入口(repair_command → start_system_program)。
"""
from __future__ import annotations

import base64
import os
from pathlib import Path


def _encoded(script: str) -> str:
    """PowerShell 的 -EncodedCommand 只接受 UTF-16LE 的 base64。"""
    return base64.b64encode(script.encode("utf-16-le")).decode("ascii")


def hotspot_rule_script(port: int) -> str:
    """生成"创建或更新"防火墙规则的 PowerShell 脚本(规则名带端口, 便于排查/删除)。

    只放行热点网段 192.168.137.0/24 的入站 TCP; 规则已存在则原地更新, 不重复新建。
    """
    if type(port) is not int or not 1024 <= port <= 65535:
        raise ValueError("手机显示端口必须在 1024–65535 之间")
    # 参数只来自经过校验的整数；不执行来自配置/地址栏的命令文本。
    return f"""$ErrorActionPreference = 'Stop'
try {{
    $rule = @{{
        Name = 'WTMonitorTerminal-Phone-Hotspot-TCP-{port}'
        DisplayName = 'WT Phone Hotspot TCP {port}'
        Direction = 'Inbound'
        Action = 'Allow'
        Enabled = 'True'
        Profile = 'Any'
        Protocol = 'TCP'
        LocalPort = {port}
        RemoteAddress = '192.168.137.0/24'
        PolicyStore = 'PersistentStore'
    }}
    $existing = Get-NetFirewallRule -Name $rule.Name -PolicyStore PersistentStore -ErrorAction SilentlyContinue
    if ($existing) {{
        $displayName = $rule.DisplayName
        $rule.Remove('DisplayName')
        Set-NetFirewallRule @rule -NewDisplayName $displayName | Out-Null
    }} else {{
        New-NetFirewallRule @rule | Out-Null
    }}
    exit 0
}} catch {{
    exit 1
}}
"""


def repair_command(port: int) -> tuple[str, list[str]]:
    """返回 (powershell.exe 路径, 参数): 外层普通权限进程负责弹 UAC、等子进程、回传退出码。

    两段脚本: 外层 launcher(普通权限) → Start-Process -Verb RunAs 提权子进程(只含固定的规则脚本)。
    """
    encoded = _encoded(hotspot_rule_script(port))
    # 1223 = 用户在 UAC 弹窗点了"否": 原样带回, 让 UI 显示"已取消"而不是"失败"
    launcher = f"""$ErrorActionPreference = 'Stop'
try {{
    $child = Start-Process -FilePath (Join-Path $PSHOME 'powershell.exe') -Verb RunAs -WindowStyle Hidden -Wait -PassThru -ArgumentList '-NoProfile -NonInteractive -WindowStyle Hidden -EncodedCommand {encoded}'
    exit $child.ExitCode
}} catch {{
    if ($_.Exception.NativeErrorCode -eq 1223 -or $_.Exception.InnerException.NativeErrorCode -eq 1223) {{ exit 1223 }}
    exit 1
}}
"""
    powershell = Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    return str(powershell), ["-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden",
                             "-EncodedCommand", _encoded(launcher)]
