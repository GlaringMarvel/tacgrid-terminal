"""Lossless 14-bit CJK transport for existing checksummed share packets.

职责: 把 WT1..WT4 的 ASCII 分享码无损转成"汉字分享码"(WT5.), 便于手动传抄或在聊天里发。
原理: 原码 = 'WT<n>.' + base64url; 这里取出 n 与 base64 解出的字节, 按 14 bit 一组映射到
      汉字区(U+4E00 起); 首个汉字记录"末尾填充位数", 解码时校验填充与版本号。
被谁调用: store/share_code.py 的 encode(chinese=True) 与 decode。
注意: 只是**传输层**, 不做压缩; 必须能逐字节还原, 任何越界/填充不符都报"分享码损坏"。
"""
import base64
from ..i18n import tr

PREFIX = "WT5."
START = 0x4E00
BITS = 14
MASK = (1 << BITS) - 1


def encode(ascii_code):
    """ASCII 分享码 → WT5 汉字码; 按 14bit 切分, 首字符记录尾部填充位数。"""
    token = ascii_code[4:]
    packet = bytes([int(ascii_code[2])]) + base64.urlsafe_b64decode(token + '=' * (-len(token) % 4))
    # 首字符存"末尾补了多少位", 解码时用它把比特流对齐回字节
    padding = (-len(packet) * 8) % BITS
    chars = [chr(START + padding)]
    buffer = count = 0
    for byte in packet:
        buffer = (buffer << 8) | byte
        count += 8
        if count >= BITS:
            count -= BITS
            chars.append(chr(START + (buffer >> count)))
            buffer &= (1 << count) - 1
    if count:
        chars.append(chr(START + (buffer << padding)))
    return PREFIX + ''.join(chars)


def decode(code):
    """WT5 汉字码 → 原始 ASCII 分享码; 校验版本(1..4)、字符范围与填充位。"""
    values = [ord(char) - START for char in code[4:]]
    if len(values) < 2 or not 0 <= values[0] < BITS or any(not 0 <= v <= MASK for v in values[1:]):
        raise ValueError(tr('汉字分享码含有无效字符'))
    padding = values[0]
    if ((len(values) - 1) * BITS - padding) % 8 or values[-1] & ((1 << padding) - 1):
        raise ValueError(tr('汉字分享码长度或末尾内容无效'))
    result = bytearray()
    buffer = count = 0
    for value in values[1:]:
        buffer = (buffer << BITS) | value
        count += BITS
        while count >= 8:
            count -= 8
            result.append(buffer >> count)
            buffer &= (1 << count) - 1
    # 填充 ≥8 位说明末尾多拼出了一个整字节, 丢弃它
    if padding >= 8:
        result.pop()
    if not result or result[0] not in (1, 2, 3, 4):
        raise ValueError(tr('汉字分享码版本无效'))
    return f'WT{result[0]}.' + base64.urlsafe_b64encode(result[1:]).decode('ascii').rstrip('=')
