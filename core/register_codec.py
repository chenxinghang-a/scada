# -*- coding: utf-8 -*-
"""寄存器 / 线圈编解码、位宽校验与写后回读单一真源。

收口原本分散在 `采集层/base_client.py`、`采集层/real_device_manager.py`、
`采集层/simulated_device_manager.py`、`智能层/device_control.py` 以及
`展示层/api/api_control.py` 的重复实现，保证所有写路径使用同一套：

- 字节序编解码（ABCD/BADC/CDAB/DCBA）；
- 布尔线圈严格字面量解析（拒绝 ``'off'``/``'maybe'``/``2`` 误强转为 True）；
- 整数位宽范围检查（禁止 ``& 0xFFFF`` 静默回绕）与 IEEE-754 float32 边界保护；
- 逐字写后回读确认（强制校验 ``last_read_source == 'fresh'``）。
"""

from __future__ import annotations

import math
import struct
from enum import Enum
from typing import Any

from core.safe_numeric import to_finite_float, try_finite_float

#: 整数点位的可写范围，超范围必须显式拒绝而不是截断回绕。
INTEGER_RANGES: dict[str, tuple[int, int]] = {
    'uint16': (0, 0xFFFF),
    'uint': (0, 0xFFFF),
    'word': (0, 0xFFFF),
    'int16': (-0x8000, 0x7FFF),
    'int': (-0x8000, 0x7FFF),
    'short': (-0x8000, 0x7FFF),
    'uint32': (0, 0xFFFFFFFF),
    'int32': (-0x80000000, 0x7FFFFFFF),
}

#: IEEE-754 单精度浮点最大可表示有限值。
FLOAT32_MAX: float = 3.4028234663852886e38

#: 线圈型点位类型名集合。
COIL_DATA_TYPES: frozenset[str] = frozenset({'bool', 'boolean', 'coil'})

#: 16 位单字整型类型名集合。
INT16_DATA_TYPES: frozenset[str] = frozenset({'uint16', 'int16', 'word', 'uint', 'int', 'short'})

#: 线圈真/假显式字面量集合。
TRUE_COIL_LITERALS: frozenset[str] = frozenset({'1', 'true', 'on', 'yes', 'enabled'})
FALSE_COIL_LITERALS: frozenset[str] = frozenset({'0', 'false', 'off', 'no', 'disabled'})


class ByteOrder(Enum):
    """寄存器型协议（Modbus/MC/FINS）的 32/64 位值字节序。"""

    ABCD = 'ABCD'
    BADC = 'BADC'
    CDAB = 'CDAB'
    DCBA = 'DCBA'


def _swap16(word: int) -> int:
    """交换 16 位字内的高/低字节。"""
    return ((word & 0xFF) << 8) | ((word >> 8) & 0xFF)


def normalize_byte_order_str(byte_order: Any) -> str:
    """规范化并校验编码字节序（空/None 默认 ABCD，非法串抛 ValueError）。"""
    if hasattr(byte_order, 'value'):
        byte_order = byte_order.value
    if byte_order is None or byte_order == '':
        return ByteOrder.ABCD.value
    return ByteOrder(str(byte_order).upper()).value


def reorder_32_words(w1: int, w2: int, byte_order: str = 'ABCD') -> int:
    """把两个 16 位字按字节序还原成 32 位无符号整数。"""
    order = str(getattr(byte_order, 'value', byte_order) or 'ABCD').upper()
    if order == 'CDAB':
        return (w2 << 16) | w1
    if order == 'BADC':
        return (_swap16(w1) << 16) | _swap16(w2)
    if order == 'DCBA':
        b0 = (w1 >> 8) & 0xFF
        b1 = w1 & 0xFF
        b2 = (w2 >> 8) & 0xFF
        b3 = w2 & 0xFF
        return (b3 << 24) | (b2 << 16) | (b1 << 8) | b0
    return (w1 << 16) | w2


def decode_float64_registers(registers: list[int], byte_order: str = 'ABCD') -> float:
    """按字节序解码 float64（4 个寄存器）。"""
    order = str(getattr(byte_order, 'value', byte_order) or 'ABCD').upper()
    if order == 'BADC':
        words = [registers[1], registers[0], registers[3], registers[2]]
    elif order == 'CDAB':
        words = [registers[2], registers[3], registers[0], registers[1]]
    elif order == 'DCBA':
        words = [_swap16(registers[3]), _swap16(registers[2]),
                 _swap16(registers[1]), _swap16(registers[0])]
    else:
        words = list(registers[:4])
    raw = struct.pack('>HHHH', *words)
    return struct.unpack('>d', raw)[0]


def decode_float64(registers: list[int], *, word_order: str = 'big',
                   byte_swap_in_word: bool = False) -> float:
    """按「字序 + 字内字节序」两个正交维度解码 float64（4 个寄存器）。"""
    order = str(word_order or 'big').lower()
    index_map = {
        'big': (0, 1, 2, 3),
        'little': (3, 2, 1, 0),
        'pair_swap': (1, 0, 3, 2),
        'dword_swap': (2, 3, 0, 1),
    }.get(order)
    if index_map is None:
        raise ValueError(f"未知 word_order: {word_order!r}（可选 big/little/pair_swap/dword_swap）")
    if len(registers) < 4:
        raise ValueError(f'float64 需要 4 个寄存器，只收到 {len(registers)} 个')

    words = [registers[i] & 0xFFFF for i in index_map]
    if byte_swap_in_word:
        words = [_swap16(w) for w in words]
    return struct.unpack('>d', struct.pack('>HHHH', *words))[0]


def encode_float32_registers(value: float, byte_order: str = 'ABCD') -> list[int]:
    """按字节序把 float32 编码成两个 16 位寄存器。"""
    if isinstance(value, bool):
        raise ValueError(f"float32 编码值不能为布尔: {value!r}")
    num = float(value)
    if not math.isfinite(num):
        raise ValueError(f"float32 编码值必须为有限数: {value!r}")
    raw = struct.pack('>f', num)
    w_hi = struct.unpack('>H', raw[0:2])[0]
    w_lo = struct.unpack('>H', raw[2:4])[0]

    order = normalize_byte_order_str(byte_order)
    if order == 'CDAB':
        return [w_lo, w_hi]
    if order == 'BADC':
        return [_swap16(w_hi), _swap16(w_lo)]
    if order == 'DCBA':
        return [_swap16(w_lo), _swap16(w_hi)]
    return [w_hi, w_lo]


def encode_float64_registers(value: float, byte_order: str = 'ABCD') -> list[int]:
    """按字节序把 float64 编码成四个 16 位寄存器。"""
    if isinstance(value, bool):
        raise ValueError(f"float64 编码值不能为布尔: {value!r}")
    num = float(value)
    if not math.isfinite(num):
        raise ValueError(f"float64 编码值必须为有限数: {value!r}")
    raw = struct.pack('>d', num)
    w0, w1, w2, w3 = struct.unpack('>HHHH', raw)

    order = normalize_byte_order_str(byte_order)
    if order == 'BADC':
        return [w1, w0, w3, w2]
    if order == 'CDAB':
        return [w2, w3, w0, w1]
    if order == 'DCBA':
        return [_swap16(w3), _swap16(w2), _swap16(w1), _swap16(w0)]
    return [w0, w1, w2, w3]


def encode_int32_registers(value: int, byte_order: str = 'ABCD',
                           signed: bool = True) -> list[int]:
    """按字节序把 32 位整数编码成两个 16 位寄存器。"""
    if isinstance(value, bool):
        raise ValueError(f"int32 编码值不能为布尔: {value!r}")
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError(f"int32 编码值必须为有限数: {value!r}")
    raw = struct.pack('>i' if signed else '>I', int(value))
    w_hi = struct.unpack('>H', raw[0:2])[0]
    w_lo = struct.unpack('>H', raw[2:4])[0]

    order = normalize_byte_order_str(byte_order)
    if order == 'CDAB':
        return [w_lo, w_hi]
    if order == 'BADC':
        return [_swap16(w_hi), _swap16(w_lo)]
    if order == 'DCBA':
        return [_swap16(w_lo), _swap16(w_hi)]
    return [w_hi, w_lo]


def is_coil_data_type(data_type: Any) -> bool:
    """判断点位类型是否属于开关量/线圈。"""
    return str(data_type or '').strip().lower() in COIL_DATA_TYPES


def coerce_coil_value(value: Any, *, allow_empty: bool = False) -> bool:
    """严格将设定值解析为布尔线圈状态；非法数字或未知文本一律抛 ``ValueError``。

    拒绝 ``2``、``-1``、``0.5``、``NaN``、``'maybe'``，并把 ``'off'``/``'disabled'``
    正确解析为 ``False``，防止把关闭语义强转成开启。
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        num = try_finite_float(value)
        if num == 1.0:
            return True
        if num == 0.0:
            return False
        raise ValueError(f'线圈数值只允许 0 或 1，收到: {value!r}')
    if isinstance(value, str):
        token = value.strip().lower()
        if token in TRUE_COIL_LITERALS:
            return True
        if token in FALSE_COIL_LITERALS or (allow_empty and token == ''):
            return False
    raise ValueError(f'无法解析为线圈开关值: {value!r}')


def checked_integer(data_type: str, raw_value: float, original: Any = None) -> int:
    """将原始浮点值四舍五入并校验位宽范围，越界抛 ``ValueError``。"""
    dt = str(data_type).lower()
    if dt not in INTEGER_RANGES:
        raise ValueError(f'未知整数类型: {data_type!r}')
    low, high = INTEGER_RANGES[dt]
    val = to_finite_float(raw_value, 'raw value')
    number = int(round(val))
    if not low <= number <= high:
        shown = raw_value if original is None else original
        raise ValueError(
            f'设定值 {shown} 换算为 {number}，超出 {dt} 可写范围 [{low}, {high}]'
        )
    return number


def encode_register_words(data_type: str, raw_value: float,
                          byte_order: str = 'ABCD',
                          original: Any = None) -> list[int]:
    """根据点位数据类型与字节序编码寄存器字列表（1/2/4 个 16 位无符号字）。"""
    dt = str(data_type or 'uint16').lower()
    raw_num = to_finite_float(raw_value, 'raw value')
    shown = raw_value if original is None else original

    if dt in ('float32', 'float', 'real'):
        if abs(raw_num) > FLOAT32_MAX:
            raise ValueError(
                f'设定值 {shown} 超出 float32 可表示范围（±{FLOAT32_MAX:.3e}）'
            )
        return encode_float32_registers(float(raw_num), byte_order)
    if dt == 'float64':
        return encode_float64_registers(float(raw_num), byte_order)
    if dt in ('int32', 'uint32'):
        return encode_int32_registers(
            checked_integer(dt, raw_num, shown),
            byte_order,
            signed=(dt == 'int32'),
        )
    if dt in INT16_DATA_TYPES:
        return [checked_integer(dt, raw_num, shown) & 0xFFFF]
    raise ValueError(f'data_type={dt!r} 不支持寄存器写入')


def write_registers_compat(client: Any, address: int, values: list[int]) -> bool:
    """写入单字或多字寄存器，兼容未实现 ``write_multiple_registers`` 的客户端。"""
    if len(values) == 1:
        return bool(client.write_single_register(address, int(values[0]) & 0xFFFF))
    fn = getattr(client, 'write_multiple_registers', None)
    if callable(fn):
        try:
            return bool(fn(address, [int(v) & 0xFFFF for v in values]))
        except NotImplementedError:
            pass
    ok = True
    for offset, word in enumerate(values):
        ok = bool(client.write_single_register(address + offset, int(word) & 0xFFFF)) and ok
    return ok


def read_back_registers(client: Any, address: int,
                        expected_words: list[int]) -> tuple[bool, str]:
    """写后逐字回读寄存器并校验新鲜度与一致性；无法确认一律判失败。"""
    reader = getattr(client, 'read_holding_registers', None)
    if not callable(reader):
        return False, '客户端不支持寄存器回读，无法确认写入结果'

    for offset, want in enumerate(expected_words):
        addr = address + offset
        try:
            values = reader(addr, 1)
        except Exception as exc:          # noqa: BLE001
            return False, f'回读寄存器 {addr} 异常: {exc}'
        source = getattr(client, 'last_read_source', None)
        if isinstance(source, str) and source != 'fresh':
            return False, f'回读寄存器 {addr} 不是新鲜数据(source={source})，无法确认写入'
        if not values:
            return False, f'回读寄存器 {addr} 无数据，无法确认写入'
        actual = int(values[0]) & 0xFFFF
        expected = int(want) & 0xFFFF
        if actual != expected:
            return False, f'回读不一致：寄存器 {addr} 写入 {expected}，读回 {actual}'
    return True, ''


def read_back_coil(client: Any, address: int, expected: bool) -> tuple[bool, str]:
    """写后回读线圈并校验新鲜度与一致性；无法确认一律判失败。"""
    reader = getattr(client, 'read_coils', None)
    if not callable(reader):
        return False, '客户端不支持线圈回读，无法确认写入结果'
    try:
        values = reader(address, 1)
    except Exception as exc:              # noqa: BLE001
        return False, f'回读线圈 {address} 异常: {exc}'
    source = getattr(client, 'last_read_source', None)
    if isinstance(source, str) and source != 'fresh':
        return False, f'回读线圈 {address} 不是新鲜数据(source={source})，无法确认写入'
    if not values:
        return False, f'回读线圈 {address} 无数据，无法确认写入'
    actual = bool(values[0])
    if actual != bool(expected):
        return False, f'回读不一致：线圈 {address} 写入 {bool(expected)}，读回 {actual}'
    return True, ''
