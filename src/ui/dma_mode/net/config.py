"""数据链网络配置。

职责: 读取独立网络配置，管理稳定客户端标识。
输入输出: 程序根目录、数据目录 -> NetConfig。
注意: 不修改原项目 config.yaml，不记录密钥。
"""
from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path

SOURCES = {"hub": "net_client.json", "frp": "net_client.frp.json"}


@dataclass(frozen=True, slots=True)
class NetConfig:
    """一次连接所需的全部参数（不可变）；key 关闭 repr，避免被日志带出。"""

    host: str
    port: int
    key: str = field(repr=False)
    cid: str
    preferred_server: int | None
    source: str = "hub"


def load_client_id(data_root: Path) -> str:
    """同一个客户端在重启、断线重连后继续使用原有标识。

    首次调用生成 32 位十六进制并写入 data_root/net_client.id，之后只读。
    注意: 标识与密钥、服务器地址分开保存，换配置不影响客户端身份。
    """

    path = data_root / "net_client.id"

    try:
        cid = path.read_text(encoding="ascii").strip()
    except FileNotFoundError:
        cid = uuid.uuid4().hex

        data_root.mkdir(parents=True, exist_ok=True)

        try:
            # "x" 模式：并发/重复调用时只有一份内容生效，已存在则读回对方写的值
            with path.open("x", encoding="ascii") as f:
                f.write(cid)
        except FileExistsError:
            cid = path.read_text(encoding="ascii").strip()

    if not re.fullmatch(r"[0-9a-fA-F]{32}", cid):
        raise ValueError("net_client.id 格式错误")

    return cid


def load_config(
    root: Path,
    data_root: Path,
    manual: bool = False,
    *,
    source: str = "hub",
) -> NetConfig | None:
    """按来源读取独立配置；返回 None 表示 auto_connect=false 且不是手动重连。

    所有字段都做基本校验，坏配置统一抛 ValueError（文案直接给界面显示）。
    manual=True 用于界面上的手动切换和重连，此时忽略 auto_connect。
    """

    if source not in SOURCES:
        raise ValueError("未知连接来源")
    path = root / SOURCES[source]

    if not path.is_file():
        raise ValueError(f"缺少 {path.name}")

    try:
        # utf-8-sig：用户用记事本保存带 BOM 的 JSON 也能读
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except (json.JSONDecodeError, UnicodeError) as exc:
        raise ValueError(f"{path.name} 格式错误") from exc

    if not isinstance(raw, dict):
        raise ValueError("网络配置必须是 JSON 对象")

    auto = raw.get("auto_connect", True)

    # 用 type() 严格判定：JSON 里 1/"true" 之类不能当布尔用
    if type(auto) is not bool:
        raise ValueError("auto_connect 必须是 true 或 false")

    if not auto and not manual:
        return None

    host = raw.get("heartbeat_host", "127.0.0.1")
    port = raw.get("heartbeat_port", 1000)
    key = raw.get("client_key", "")
    preferred = raw.get("preferred_server")

    if not isinstance(host, str) or not host.strip():
        raise ValueError("心跳服务器地址错误")

    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("心跳服务器端口错误")

    # 密钥与后端 net.txt 的 CLIENT_KEY 逐字符比较，这里不做大小写转换
    if not isinstance(key, str) or not re.fullmatch(
        r"[0-9a-fA-F]{32}", key
    ):
        raise ValueError("请填写正确的 32 位客户端密钥")

    if preferred is not None and type(preferred) is not int:
        raise ValueError("preferred_server 必须是整数或 null")

    return NetConfig(
        host=host.strip(),
        port=port,
        key=key,
        cid=load_client_id(data_root),
        preferred_server=preferred,
        source=source,
    )
