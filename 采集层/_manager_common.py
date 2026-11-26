# -*- coding: utf-8 -*-
"""设备管理器公共基础设施：协议客户端工厂、精简状态投影、协议统计与原子配置落盘。

收口 `device_manager.py`、`real_device_manager.py` 与 `simulated_device_manager.py`
之间长期重复且出现漂移的实现（如 `simulated_device_manager` 遗漏裸字符串点位
防御、`device_manager._save_config` 绕过 `dump_yaml` 与 `${VAR}` 占位符还原等）。
"""

from __future__ import annotations

import logging
import threading
from typing import Any

import paths
from core.config_io import dump_yaml
from core.config_manager import restore_device_placeholders

logger = logging.getLogger(__name__)


def build_protocol_client(
    config: dict[str, Any],
    *,
    simulation_mode: bool,
    use_enhanced: bool = True,
    warn_if_missing: bool = False,
    class_overrides: dict[str, Any] | None = None,
) -> Any | None:
    """按设备配置 ``protocol`` 构造真实或模拟协议客户端。

    Args:
        config: 设备配置字典。
        simulation_mode: True 创建模拟客户端（``custom`` 仍走实际适配器）；
            False 创建真实协议客户端。
        use_enhanced: 模拟模式下是否选用增强模拟客户端。
        warn_if_missing: ``protocol`` 缺失时是否打印告警并回退 ``modbus_tcp``。
        class_overrides: 可选协议类映射（便于测试替身与外部注入）。
    """
    protocol = config.get('protocol')
    if not protocol:
        if warn_if_missing:
            logger.warning("设备 %s 未声明 protocol，按 modbus_tcp 处理", config.get('id'))
        protocol = 'modbus_tcp'

    if class_overrides and protocol in class_overrides:
        return class_overrides[protocol](config)

    if protocol == 'custom':
        from .adapter_spec import adapter_transport
        if adapter_transport(config) == 'plugin':
            from .plugin_adapter import PluginAdapterClient
            return PluginAdapterClient(config)
        from .custom_adapter import CustomAdapterClient
        return CustomAdapterClient(config)

    if simulation_mode:
        if use_enhanced:
            from .enhanced_simulated_client import (
                EnhancedSimulatedModbusClient,
                EnhancedSimulatedMQTTClient,
                EnhancedSimulatedOPCUAClient,
                EnhancedSimulatedRESTClient,
            )
            sim_map = {
                'modbus_tcp': EnhancedSimulatedModbusClient,
                'modbus_rtu': EnhancedSimulatedModbusClient,
                'mc': EnhancedSimulatedModbusClient,
                'fins': EnhancedSimulatedModbusClient,
                'opcua': EnhancedSimulatedOPCUAClient,
                'mqtt': EnhancedSimulatedMQTTClient,
                'rest': EnhancedSimulatedRESTClient,
            }
        else:
            from .simulated_client import (
                SimulatedModbusClient,
                SimulatedMQTTClient,
                SimulatedOPCUAClient,
                SimulatedRESTClient,
            )
            sim_map = {
                'modbus_tcp': SimulatedModbusClient,
                'modbus_rtu': SimulatedModbusClient,
                'mc': SimulatedModbusClient,
                'fins': SimulatedModbusClient,
                'opcua': SimulatedOPCUAClient,
                'mqtt': SimulatedMQTTClient,
                'rest': SimulatedRESTClient,
            }
        cls = sim_map.get(protocol)
        if cls is not None:
            return cls(config)
        logger.error("不支持的协议类型: %s", protocol)
        return None

    if protocol in ('modbus_tcp', 'modbus_rtu'):
        from .modbus_client import ModbusClient
        return ModbusClient(config)
    if protocol == 'opcua':
        from .opcua_client import OPCUAClient
        return OPCUAClient(config)
    if protocol == 'mqtt':
        from .mqtt_client import MQTTClient
        return MQTTClient(config)
    if protocol == 'rest':
        from .rest_client import RESTDeviceClient
        return RESTDeviceClient(config)
    if protocol == 'mc':
        from .mc_client import MCClient
        return MCClient(config)
    if protocol == 'fins':
        from .fins_client import FINSClient
        return FINSClient(config)

    logger.error("不支持的协议类型: %s", protocol)
    return None


def brief_items(items: Any, *, strip_topic_prefix: bool = False) -> list[dict[str, str]]:
    """把 registers/nodes/endpoints/topics 统一归一成 ``[{name, unit}]``。

    容忍配置中混入裸字符串元素，避免高频状态轮询单台异常拖垮全批。
    """
    out: list[dict[str, str]] = []
    for item in items or []:
        if isinstance(item, dict):
            out.append({
                'name': item.get('name', ''),
                'unit': item.get('unit', ''),
            })
        else:
            text = str(item)
            out.append({
                'name': text.rsplit('/', 1)[-1] if strip_topic_prefix else text,
                'unit': '',
            })
    return out


def build_brief_status(
    device_id: str,
    device_config: dict[str, Any],
    client: Any,
    *,
    stopped: bool,
    category: str,
    status_on_stopped: str = 'fault',
) -> dict[str, Any]:
    """构造统一的设备精简状态字典（供仪表盘轮询与 WebSocket 推送共用）。"""
    connected = getattr(client, 'connected', False) if client else False
    if stopped and status_on_stopped:
        status_str = status_on_stopped
    else:
        status_str = 'online' if connected else 'offline'
    return {
        'device_id': device_id,
        'id': device_id,
        'name': device_config.get('name', device_id),
        'zone': device_config.get('zone', ''),
        'connected': connected,
        'stopped': stopped,
        'status': status_str,
        'protocol': device_config.get('protocol', 'modbus_tcp'),
        'host': device_config.get('host', device_config.get('endpoint', '')),
        'device_category': category,
        'registers': brief_items(device_config.get('registers', [])),
        'nodes': brief_items(device_config.get('nodes', [])),
        'topics': brief_items(device_config.get('topics', []), strip_topic_prefix=True),
        'endpoints': brief_items(device_config.get('endpoints', [])),
    }


def summarize_protocols(devices: dict[str, dict[str, Any]]) -> dict[str, int]:
    """统计设备表按协议分类的数量分布。"""
    summary: dict[str, int] = {}
    for cfg in list(devices.values()):
        proto = cfg.get('protocol', 'modbus_tcp')
        summary[proto] = summary.get(proto, 0) + 1
    return summary


def save_devices_yaml(
    lock: threading.Lock | threading.RLock,
    devices: dict[str, dict[str, Any]],
    raw_devices: list[dict[str, Any]],
    config_path: str,
    *,
    label: str = '',
) -> bool:
    """线程安全取快照、还原 ``${VAR}`` 占位符并用 ``dump_yaml`` 原子落盘。"""
    prefix = f"[{label}] " if label else ""
    try:
        with lock:
            dev_list = list(devices.values())
            raw_list = list(raw_devices)
        payload = {'devices': restore_device_placeholders(dev_list, raw_list)}
        config_file = paths.resolve(config_path)
        config_file.parent.mkdir(parents=True, exist_ok=True)
        if not dump_yaml(config_file, payload):
            logger.error("%s设备配置落盘失败（原文件未被破坏）: %s", prefix, config_file)
            return False
        logger.info("%s设备配置已保存", prefix)
        return True
    except Exception as e:
        logger.error("%s保存配置文件异常: %s", prefix, e)
        return False
