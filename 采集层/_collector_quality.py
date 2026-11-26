# -*- coding: utf-8 -*-
"""采集数据质量评估（OPC UA 质量码）、缓存新鲜度与时间戳规范化。

从 `采集层/data_collector.py` 拆出独立承载，保证轮询采集、推送回调与
批处理消费者对质量降级与时间戳回推使用同一口径。
"""

from __future__ import annotations

import logging
import math
import time
from datetime import datetime, timedelta
from typing import Any

from core.safe_numeric import try_finite_float

logger = logging.getLogger(__name__)

SENSOR_STUCK_WINDOW_S = 300


def normalize_timestamp(ts: Any) -> datetime:
    """把字典/磁盘恢复的时间戳统一转为 ``datetime``。"""
    if isinstance(ts, datetime):
        return ts
    if isinstance(ts, str):
        try:
            return datetime.fromisoformat(ts)
        except ValueError:
            pass
    return datetime.now()


def read_is_stale(client: Any) -> bool:
    """本次读取是否由客户端陈旧缓存兜底返回。"""
    return getattr(client, 'last_read_source', 'fresh') == 'cache'


def stale_value_timestamp(client: Any, address: int, count: int,
                          fallback: datetime) -> datetime:
    """反推陈旧缓存值原本的采集时刻，避免把旧值伪装成当前时刻入库。"""
    getter = getattr(client, 'get_cache_age', None)
    if getter is None:
        return fallback
    try:
        age = getter(address, count)
    except Exception as e:
        logger.debug(f"查询缓存年龄失败 ({address},{count}): {e}")
        return fallback
    if age is None:
        return fallback
    seconds = try_finite_float(age)
    if seconds is None:
        return fallback
    return fallback - timedelta(seconds=seconds)


class DataQualityAssessor:
    """数据质量评估器 - OPC UA质量码"""

    GOOD = 192
    UNCERTAIN = 104
    BAD = 0
    BAD_SENSOR_FAILURE = 4
    BAD_COMM_FAILURE = 6
    BAD_OUT_OF_SERVICE = 8
    UNCERTAIN_SENSOR_CAL = 80
    UNCERTAIN_LAST_USABLE = 64

    @staticmethod
    def assess(value: float, register_name: str, device_status: str,
               last_value: float = None, last_time: float = None) -> int:
        """根据设备状态、数值有限性与卡死窗口评估 OPC UA 质量码。"""
        if device_status in ('offline', 'disconnected'):
            return DataQualityAssessor.BAD_COMM_FAILURE
        if device_status == 'fault':
            return DataQualityAssessor.BAD_SENSOR_FAILURE
        if value is None or (isinstance(value, float) and math.isnan(value)):
            return DataQualityAssessor.BAD
        if isinstance(value, bool):
            value = int(value)
        if not isinstance(value, (int, float)):
            return DataQualityAssessor.BAD
        if not math.isfinite(value):
            return DataQualityAssessor.BAD_SENSOR_FAILURE
        if abs(value) > 1e10:
            return DataQualityAssessor.BAD_SENSOR_FAILURE
        if (isinstance(last_value, (int, float))
                and last_time is not None):
            if abs(value - last_value) < 0.001 and time.monotonic() - last_time > SENSOR_STUCK_WINDOW_S:
                return DataQualityAssessor.UNCERTAIN_LAST_USABLE
        return DataQualityAssessor.GOOD


def apply_client_quality_overrides(quality: int, *, stale: bool = False,
                                   client_quality: Any = None) -> int:
    """叠加缓存陈旧降级与客户端自带质量覆盖，绝不把 BAD 往回升级为 GOOD。"""
    if stale and quality == DataQualityAssessor.GOOD:
        quality = DataQualityAssessor.UNCERTAIN_LAST_USABLE
    if client_quality is not None:
        cq_norm = str(client_quality).strip().upper()
        if client_quality == 0 or cq_norm in (
            '0', 'BAD', 'BAD_COMM_FAILURE', 'BAD_SENSOR_FAILURE', 'BAD_OUT_OF_SERVICE'
        ):
            quality = DataQualityAssessor.BAD
        elif (
            client_quality == DataQualityAssessor.UNCERTAIN_LAST_USABLE
            or cq_norm.startswith('UNCERTAIN')
        ) and quality == DataQualityAssessor.GOOD:
            quality = DataQualityAssessor.UNCERTAIN_LAST_USABLE
    return quality


def classify_device_status(device_info: Any) -> str:
    """把 ``get_device_status()`` 返回结构归类为评估器输入状态串。"""
    if not isinstance(device_info, dict):
        return 'unknown'
    if not device_info.get('connected', False):
        return 'offline'
    if device_info.get('stopped'):
        return 'stopped'
    if device_info.get('error'):
        return 'fault'
    return 'unknown'
