# -*- coding: utf-8 -*-
"""控制写路径公共安全门禁与幂等执行管线。

收口 `展示层/api/api_control.py` 中 `write_register`、`write_coil`、
`adjust_device`、`write_endpoint` 之间重复的幂等锁生命周期与
急停/联锁前置校验逻辑，避免成对路径门禁漂移。
"""

from __future__ import annotations

import logging
from typing import Any, Callable

from flask import current_app, jsonify

logger = logging.getLogger(__name__)


def run_verified_device_write(
    *,
    device_id: str,
    write_key: str,
    missing_module_message: str,
    idempotency_begin: Callable[[str], Any],
    idempotency_end: Callable[[str, bool], None],
    get_device_lock: Callable[[str], Any],
    invoke_write: Callable[[Any], dict[str, Any]],
    format_response: Callable[[dict[str, Any], bool], Any] | None = None,
):
    """统一执行「安全模块存在校验 → 幂等占位 → 设备锁写入 → 幂等落实」。"""
    device_control = getattr(current_app, 'device_control', None)
    if device_control is None:
        logger.error(
            "%s device=%s write_key=%s",
            missing_module_message, device_id, write_key,
        )
        return jsonify({'success': False, 'message': missing_module_message}), 503

    early = idempotency_begin(write_key)
    if early is not None:
        return early

    success = False
    try:
        with get_device_lock(device_id):
            result = invoke_write(device_control) or {}
        success = bool(result.get('success'))
        if format_response is not None:
            return format_response(result, success)
        return (jsonify(result), 200) if success else (jsonify(result), 403)
    finally:
        idempotency_end(write_key, success)


def check_endpoint_safety_gates(
    device_control: Any,
    device_id: str,
    endpoint_name: str,
    operator: str,
    *,
    on_block: Callable[[str], None] | None = None,
):
    """校验 REST 端点写入前的安全模块急停、联锁与采样可信度。

    Returns:
        通过校验返回 ``None``；被拦截返回可直接响应的 ``(Response, status_code)``。
    """
    def _deny(status: int, message: str, audit_detail: str):
        if on_block is not None:
            on_block(audit_detail)
        return jsonify({'success': False, 'message': message}), status

    try:
        estop = device_control.get_estop_status()
    except Exception as e:      # noqa: BLE001 —— 读不到安全状态一律 fail-closed
        logger.error("读取急停状态失败，拒绝端点写入: %s", e, exc_info=True)
        return _deny(
            503,
            '无法读取急停状态，已拒绝写入（安全状态未知不允许下发）',
            '下发前无法读取急停状态',
        )
    if not isinstance(estop, dict) or 'active' not in estop:
        logger.error("急停状态接口返回格式不符: %r", estop)
        return _deny(503, '急停状态接口返回格式不符，已拒绝写入', '下发前急停状态格式不符')
    if estop['active']:
        logger.warning(
            "急停状态下拒绝端点写入: device=%s endpoint=%s operator=%s",
            device_id, endpoint_name, operator,
        )
        return _deny(
            403,
            '紧急停机状态中，禁止下发端点写入（请先解除急停）',
            '急停状态中拒绝下发',
        )

    try:
        interlocks = device_control.get_interlock_status()
    except Exception as e:      # noqa: BLE001
        logger.error("读取联锁状态失败，拒绝端点写入: %s", e, exc_info=True)
        return _deny(
            503,
            '无法读取联锁状态，已拒绝写入（安全状态未知不允许下发）',
            '下发前无法读取联锁状态',
        )
    if not isinstance(interlocks, dict):
        logger.error("联锁状态接口返回格式不符: %r", type(interlocks))
        return _deny(503, '联锁状态接口返回格式不符，已拒绝写入', '下发前联锁状态格式不符')

    for rule_id, st in interlocks.items():
        if not isinstance(st, dict) or 'triggered' not in st:
            logger.error("联锁条目结构不符，拒绝端点写入: rule=%s st=%r", rule_id, st)
            return _deny(
                503,
                f'联锁 {rule_id} 状态不可判定，已拒绝写入',
                f'联锁 {rule_id} 状态不可判定',
            )
        if 'data_trusted' in st and st['data_trusted'] is False and not st.get('bypassed'):
            logger.warning(
                "联锁采样不可信拒绝端点写入: device=%s rule=%s operator=%s",
                device_id, rule_id, operator,
            )
            return _deny(
                403,
                f'联锁 {rule_id} 采样不可信（传感器故障/超时），已拒绝下发端点写入',
                f'联锁 {rule_id} 采样不可信拒绝下发',
            )
        if not st.get('triggered') or st.get('bypassed'):
            continue
        act = st.get('action') or {}
        cond = st.get('condition') or {}
        act_type = act.get('type') or act.get('action')
        if device_id in {act.get('device_id'), cond.get('device_id')} or act_type == 'emergency_stop':
            logger.warning(
                "联锁触发中拒绝端点写入: device=%s rule=%s operator=%s",
                device_id, rule_id, operator,
            )
            return _deny(
                403,
                f'联锁 {rule_id} 正在触发，禁止对该设备下发端点写入',
                f'联锁 {rule_id} 触发中拒绝下发',
            )

    return None
