"""数据链网络接收模块（后加）：TCP 客户端、协议解析、会话管理与统一对外入口。

职责:
    本目录只负责“从后端收数据”：
        config.py    读 net_client.json、管理 data/net_client.id
        protocol.py  TCP 帧、文本 KV、META 缓存、SNAP 解码与对外数据结构
        session.py   心跳/令牌/选服/正式数据流/降级/断线恢复（只在网络线程的 asyncio 里跑）
        client.py    NetClient —— 后台线程 + 线程安全的只读发布接口
输入输出:
    对界面只暴露 NetClient；界面用 get_state()/get_latest_snapshot() 取已解析好的快照。
被谁调用:
    src/ui/dma_mode/controller.py 构造并启动；pages.py 的第 4 个“网络状态”页读状态；
    以后的地图绘制模块也只用 NetClient，不直接碰 Session/Decoder/TCP。
注意:
    * 网络接收独立于“数据链”界面开关：开关只管界面显隐，数据一直在收。
    * 不新增第三方依赖：只用 asyncio/struct/threading/json/uuid/re 等标准库。
    * 本目录不导入任何 Qt 模块，也不访问控件；跨线只靠 NetClient 的一把锁。
"""
from .client import NetClient
from .protocol import DataSnapshot, EntityRow, ObjectRow
from .session import NetworkStatus, ServerInfo

__all__ = [
    "NetClient",
    "DataSnapshot",
    "EntityRow",
    "ObjectRow",
    "NetworkStatus",
    "ServerInfo",
]
