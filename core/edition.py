"""运行版本（Edition）单一真源。

支持三种版本口径：
  - ``'simulator'``: 模拟演示版（SmartSCADA-Simulator），强制模拟模式且禁止添加/连接真实设备
  - ``'real'``:      真实生产版（SmartSCADA-Real），强制真实模式且强制修改初始/弱口令
  - ``'standard'``:  标准/开发态（默认未锁定时），保留既有 CLI/配置切换行为

解析优先级（从高到低）：
  1. 显式运行时覆盖（``set_runtime_edition(...)``）或命令行 ``--edition simulator|real``
  2. 环境变量 ``SCADA_EDITION``（``simulator``/``sim`` -> ``'simulator'``；``real``/``prod`` -> ``'real'``）
  3. 打包内置标记文件 ``_BASE / 'EDITION'``（或 ``PROJECT_ROOT / '_internal' / 'EDITION'``）
  4. 默认值 ``'standard'``
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from typing import Sequence

import paths

logger = logging.getLogger(__name__)

EDITION_SIMULATOR = 'simulator'
EDITION_REAL = 'real'
EDITION_STANDARD = 'standard'
VALID_EDITIONS = (EDITION_SIMULATOR, EDITION_REAL, EDITION_STANDARD)

_EDITION_ALIASES = {
    'simulator': EDITION_SIMULATOR,
    'sim': EDITION_SIMULATOR,
    'simulation': EDITION_SIMULATOR,
    'real': EDITION_REAL,
    'prod': EDITION_REAL,
    'production': EDITION_REAL,
    'standard': EDITION_STANDARD,
    'std': EDITION_STANDARD,
}

_RUNTIME_EDITION: str | None = None


def normalize_edition(raw: str | None) -> str | None:
    """将版本名称/别名归一化为 ``'simulator' | 'real' | 'standard'``；非法或空值返回 ``None``。"""
    if raw is None:
        return None
    text = str(raw).strip().lower()
    if not text:
        return None
    return _EDITION_ALIASES.get(text)


def parse_cli_edition(
    argv: Sequence[str] | None = None,
    *,
    strict: bool = False,
) -> str | None:
    """从命令行参数解析 ``--edition <value>`` 或 ``--edition=<value>``。

    Args:
        argv: 参数序列（不含程序名）；传 ``None`` 时读取 ``sys.argv[1:]``。
        strict: 为 True 时遇到缺失参数值或非法版本名抛出 ``ValueError``；
            为 False 时记录告警并忽略。
    """
    args = list(sys.argv[1:] if argv is None else argv)
    found: str | None = None
    i = 0
    while i < len(args):
        arg = str(args[i])
        raw_val: str | None = None
        has_flag = False
        if arg == '--edition':
            has_flag = True
            if i + 1 >= len(args):
                if strict:
                    raise ValueError("--edition 缺少版本参数（可选: simulator, real, standard）")
                logger.warning("--edition 缺少版本参数，已忽略")
                return found
            raw_val = str(args[i + 1])
            i += 2
        elif arg.startswith('--edition='):
            has_flag = True
            raw_val = arg.split('=', 1)[1]
            i += 1
        else:
            i += 1

        if has_flag:
            norm = normalize_edition(raw_val)
            if norm is None:
                if strict:
                    raise ValueError(
                        f"不支持的 --edition 值: {raw_val!r}（可选: simulator, real, standard）"
                    )
                logger.warning("不支持的 --edition 值 %r，已忽略", raw_val)
            else:
                found = norm
    return found


def set_runtime_edition(edition: str | None) -> str | None:
    """设置（或传 ``None`` 清除）进程级显式版本覆盖。"""
    global _RUNTIME_EDITION
    if edition is None:
        _RUNTIME_EDITION = None
        return None
    norm = normalize_edition(edition)
    if norm is None:
        raise ValueError(
            f"不支持的版本标识: {edition!r}（可选: simulator, real, standard）"
        )
    _RUNTIME_EDITION = norm
    return _RUNTIME_EDITION


def _marker_candidates() -> tuple[Path, ...]:
    """返回打包/部署版内置 EDITION 标记文件的候选路径（去重保序）。"""
    raw_list: list[Path] = [Path(__file__).resolve().parent.parent / 'EDITION']
    meipass = getattr(sys, '_MEIPASS', None)
    if meipass:
        raw_list.append(Path(meipass) / 'EDITION')
    raw_list.extend([
        paths.BASE_DIR / 'EDITION',
        paths.PROJECT_ROOT / '_internal' / 'EDITION',
        paths.PROJECT_ROOT / 'EDITION',
    ])
    seen: list[Path] = []
    for candidate in raw_list:
        if candidate not in seen:
            seen.append(candidate)
    return tuple(seen)


def _read_edition_marker() -> str | None:
    """读取可选的内置 EDITION 标记文件。"""
    for marker_path in _marker_candidates():
        try:
            if not marker_path.is_file():
                continue
            text = marker_path.read_text(encoding='utf-8').strip()
            if not text:
                continue
            first_line = text.splitlines()[0].strip()
            norm = normalize_edition(first_line)
            if norm is not None:
                return norm
            logger.warning("EDITION 标记文件 %s 内容无效: %r", marker_path, first_line)
        except OSError as exc:
            logger.debug("读取 EDITION 标记文件 %s 失败: %s", marker_path, exc)
    return None


def get_edition() -> str:
    """返回当前生效的运行版本：``'simulator'``、``'real'`` 或 ``'standard'``。"""
    if _RUNTIME_EDITION is not None:
        return _RUNTIME_EDITION

    cli_edition = parse_cli_edition(strict=False)
    if cli_edition is not None:
        return cli_edition

    env_raw = os.environ.get('SCADA_EDITION')
    if env_raw is not None and env_raw.strip():
        env_edition = normalize_edition(env_raw)
        if env_edition is not None:
            return env_edition
        logger.warning("环境变量 SCADA_EDITION=%r 无效，已忽略", env_raw)

    marker_edition = _read_edition_marker()
    if marker_edition is not None:
        return marker_edition

    return EDITION_STANDARD


def is_simulator_edition() -> bool:
    """当前是否为模拟演示版（``'simulator'``）。"""
    return get_edition() == EDITION_SIMULATOR


def is_real_edition() -> bool:
    """当前是否为真实生产版（``'real'``）。"""
    return get_edition() == EDITION_REAL


def is_edition_locked() -> bool:
    """当前是否处于锁定版本（模拟版或真实版均禁止运行时切换模式）。"""
    return get_edition() in (EDITION_SIMULATOR, EDITION_REAL)
