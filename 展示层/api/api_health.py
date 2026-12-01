"""
健康检查API
提供系统健康状态监控
"""

import logging
from typing import Any

from flask import Blueprint, jsonify, current_app

from core.health_checker import HealthChecker, HealthStatus
from core.module_registry import ModuleRegistry
from core.service_response import success_response, error_response
from core.version import get_version
from core.edition import get_edition
from 用户层.auth import jwt_required

logger = logging.getLogger(__name__)

health_bp = Blueprint('api_health', __name__, url_prefix='/api/health')


def _compute_health_snapshot() -> dict[str, Any]:
    """健康快照的**唯一**计算入口。

    round 340：此前「整体状态」由 `get_health_status()` 自己算，
    而明细（modules / checks）也只在它那里产出 —— 于是一个**免认证**端点
    同时承担了「探活」和「内部诊断」两种用途，把组件名与异常原文一并暴露。

    现在拆成「一份快照 + 两个视图」：
      · `GET /status`（公开）    → 只回 version + global_status
      · `GET /status/detail`（认证）→ 在快照之上叠加 database/websocket/... 明细

    两个视图必须来自**同一次计算**。各自算一遍就是本项目反复踩的
    「同一语义两种形状」—— 迟早两边的结论不一致。
    """
    modules_status = ModuleRegistry.get_status()
    health_status = HealthChecker.get_status()

    unhealthy_modules = [
        name for name, info in modules_status.items()
        if isinstance(info, dict)
        and info.get('status') in ('error', 'disabled', 'unavailable')
    ]

    checks = health_status.get('checks', {}) if isinstance(health_status, dict) else {}
    unhealthy_checks = [
        name for name, info in checks.items()
        if isinstance(info, dict) and info.get('status') == HealthStatus.UNHEALTHY
    ]
    degraded_checks = [
        name for name, info in checks.items()
        if isinstance(info, dict) and info.get('status') == HealthStatus.DEGRADED
    ]
    checks_global = health_status.get('global_status') if isinstance(health_status, dict) else None

    # 两条线合并：模块注册表 OR 健康检查，取更严重的那个。
    #
    # 此前只统计 ModuleRegistry，健康检查结果**完全不参与** —— 磁盘写满、
    # 数据库探测失败时各 check 已经 unhealthy，顶层却照样回 healthy；
    # 而探活方只看顶层字段，等于这套健康检查对外不存在。
    if (unhealthy_modules or unhealthy_checks
            or checks_global == HealthStatus.UNHEALTHY):
        global_status = 'unhealthy'
    elif degraded_checks or checks_global == HealthStatus.DEGRADED:
        global_status = 'degraded'
    else:
        global_status = 'healthy'

    # 设备配置加载失败（坏 YAML/顶层非映射）：进程会以 0 台设备继续跑，
    # 采集与联锁全空，但探活此前照样回 healthy。这里必须让它变 unhealthy。
    device_config: dict[str, Any] = {'load_failed': False, 'device_count': None}
    try:
        from flask import current_app, has_app_context
        if has_app_context():
            mgr = getattr(current_app, 'device_manager', None)
            if mgr is not None:
                # 只认真正的 True：测试/替身把该属性做成 MagicMock 时，
                # bool(Mock) 恒为真会让健康检查无端变红。
                device_config['load_failed'] = (
                    getattr(mgr, 'config_load_failed', False) is True)
                devices = getattr(mgr, 'devices', None)
                if isinstance(devices, dict):
                    device_config['device_count'] = len(devices)
                schema_errors = getattr(mgr, 'get_config_schema_errors', None)
                if callable(schema_errors):
                    try:
                        device_config['schema_errors'] = len(schema_errors() or [])
                    except Exception as e:      # noqa: BLE001
                        logger.debug('读取设备配置校验错误失败: %s', e, exc_info=True)
    except Exception as e:      # noqa: BLE001 —— 探测失败不该让健康接口 500
        logger.debug("读取 device_manager 状态失败（按未失败处理）: %s", e,
                     exc_info=True)
    if device_config['load_failed']:
        global_status = 'unhealthy'

    checks_resolved = any(
        isinstance(info, dict) and bool(info.get('last_check'))
        for info in checks.values()
    )

    return {
        'version': get_version(),
        'global_status': global_status,
        'checks_resolved': checks_resolved,
        'device_config': device_config,
        'modules': modules_status,
        'checks': health_status,
        'unhealthy_modules': unhealthy_modules,
        'unhealthy_checks': unhealthy_checks,
    }


@health_bp.route('/status', methods=['GET'])
def get_health_status():
    """
    获取系统健康状态（无需认证，供负载均衡器探活）

    Returns:
        {
            "success": true,
            "data": {
                "global_status": "healthy|degraded|unhealthy",
                "modules": {...},
                "checks": {...}
            }
        }
    """
    try:
        snapshot = _compute_health_snapshot()
        # round 340：公开端点只回**结论**。
        #
        # 本端点免认证（供负载均衡器探活），原来却把 `modules` / `checks`
        # 全量（含 `f'数据库连接失败: {e}'` 这类异常原文）一起返回 ——
        # 内网任何人不带凭证即可读到内部组件名与错误文本。
        # 探活方只看 `global_status` 与状态码，明细对它没有价值。
        # 需要明细请用 `GET /status/detail`（带认证）。
        payload = {
            'version': snapshot['version'],
            'edition': get_edition(),
            'global_status': snapshot['global_status'],
            'checks_resolved': bool(snapshot.get('checks_resolved')),
        }
        # round 298：**探活接口必须用状态码表达不健康**。
        # 无条件 200 时，磁盘写满 / 数据库探测失败也让 Pod 永远 Ready，
        # 整套健康检查对自动化消费方等于不存在。
        response, _code = success_response(payload)
        return response, (503 if snapshot['global_status'] == 'unhealthy' else 200)
    except Exception as e:
        logger.error(f"获取健康状态失败: {e}", exc_info=True)
        return error_response("服务器内部错误", 500)


@health_bp.route('/status/detail', methods=['GET'])
@jwt_required
def get_health_detail():
    """
    获取详细组件健康状态（数据库/WebSocket/采集器等）

    Returns:
        {
            "success": true,
            "data": {
                "database": {"status": "ok", "latency_ms": 1.2},
                "websocket": {"status": "ok", "connected_clients": 5},
                "collector": {"status": "ok", "active_tasks": 10},
                "version": "1.3.1028",
                "queues": {"report": {...}, "export": {...}},
                "circuit_breakers": {...}
            }
        }

    注意：探测失败的组件降级为 `{"status": "unknown"|"unavailable", "reason": "..."}`
    而不是抛异常 —— 单个组件探不到不该让整个诊断接口 500。但 `reason` 一定带上，
    否则运维看到 unknown 却无从判断是组件坏了还是探测代码本身出错。
    """
    try:
        result = {}

        # 数据库状态
        try:
            db = current_app.database
            import time
            start = time.time()
            with db.get_connection(readonly=True) as conn:
                conn.execute("SELECT 1")
            latency = round((time.time() - start) * 1000, 2)
            result['database'] = {'status': 'ok', 'latency_ms': latency}
        except Exception as e:
            result['database'] = {'status': 'error', 'error': str(e)}

        # 下面 6 个组件探测都是「探测失败就降级为 unknown/unavailable，不抛异常」。
        # 这个降级本身是对的（一个组件探不到不该让整个诊断接口 500），
        # 但**必须留下原因**：本接口存在的意义就是告诉运维「哪个组件坏了、为什么」，
        # 静默吞异常会让「组件真的坏了」和「组件正常但探测代码本身出错」
        # 长得一模一样，运维只能看到 unknown 却无从下手。
        #
        # 真实踩过：`get_connected_count` 曾因函数改名而不存在，
        # ImportError 被吞 → websocket 状态永远是 unknown，没人发现是代码坏了。
        # 所以这里统一：**日志记完整原因（含栈），响应带简短 reason**。

        # WebSocket状态
        try:
            from 展示层.websocket import get_connected_count
            result['websocket'] = {'status': 'ok', 'connected_clients': get_connected_count()}
        except Exception as e:
            logger.warning("健康详情：WebSocket 状态探测失败: %s", e, exc_info=True)
            result['websocket'] = {'status': 'unknown', 'reason': str(e)}

        # 采集器状态
        try:
            dc = current_app.data_collector
            result['collector'] = {
                'status': 'ok' if dc.running else 'stopped',
                'active_tasks': len(getattr(dc, 'tasks', {})),
            }
        except Exception as e:
            logger.warning("健康详情：采集器状态探测失败: %s", e, exc_info=True)
            result['collector'] = {'status': 'unknown', 'reason': str(e)}

        # 版本和运行时间（版本号统一从唯一真源 VERSION 文件读取，见 core.version）
        try:
            from core.version import get_version
            result['version'] = get_version()
        except Exception as e:
            logger.warning("健康详情：读取版本号失败: %s", e, exc_info=True)
            result['version'] = 'unknown'

        # 请求队列状态
        try:
            from core.request_queue import report_queue, export_queue
            result['queues'] = {
                'report': report_queue.get_stats(),
                'export': export_queue.get_stats(),
            }
        except Exception as e:
            logger.warning("健康详情：请求队列状态探测失败: %s", e, exc_info=True)
            result['queues'] = {'status': 'unavailable', 'reason': str(e)}

        # 熔断器状态（round 251：以采集链的内联熔断器为真源）
        #
        # 原实现只读 `circuit_breaker_manager.get_all_stats()` —— 那套通用
        # 熔断器生产环境从未创建过实例，于是这个段永远是 **{}**。
        # 运维在健康详情里看到"没有熔断器"，而某台设备可能早已熔断打开、
        # 正在按 30 秒周期空转。真实状态在 DataCollector 里，这里读它。
        #
        # ⚠️ 必须校验形状再嵌进响应：这个接口的契约是「单个组件探不到不该让
        # 整个诊断接口 500」（round 168e 定下的）。第一版直接
        # `real['summary']` 嵌进去，撞上 MagicMock 采集器（测试夹具）或任何
        # 返回值不符预期的实现，jsonify 就炸，**连同其它组件的状态一起 500**。
        try:
            dc = current_app.data_collector
            real = dc.get_circuit_breaker_states()
            if not isinstance(real, dict):
                raise TypeError(
                    f'get_circuit_breaker_states 返回 {type(real).__name__}，不是 dict')
            summary = real.get('summary')
            devices = real.get('devices')
            if not isinstance(summary, dict) or not isinstance(devices, dict):
                raise TypeError('熔断状态缺少 summary/devices 字典')
            result['circuit_breakers'] = {
                'source': 'data_collector',
                'summary': summary,
                'devices': devices,
            }
        except Exception as e:
            logger.warning("健康详情：熔断器状态探测失败: %s", e, exc_info=True)
            result['circuit_breakers'] = {'status': 'unknown', 'reason': str(e)}

        # round 340：把「概览」并回这个**已认证**端点。
        #
        # 公开的 `/status` 现在只回结论，明细必须有个合法出口 ——
        # 否则就是「为了去敏把功能删了」。这里复用同一个快照函数，
        # 保证两个视图的结论永远一致。
        #
        # 快照自己抛异常时不能让整个诊断接口 500（那是 round 168e 定下的契约）：
        # 单个组件探不到只降级为 unknown，`reason` 一定带上。
        try:
            snapshot = _compute_health_snapshot()
            result['global_status'] = snapshot['global_status']
            result['modules'] = snapshot['modules']
            result['checks'] = snapshot['checks']
            result['unhealthy_modules'] = snapshot['unhealthy_modules']
            result['unhealthy_checks'] = snapshot['unhealthy_checks']
        except Exception as e:
            logger.warning("健康详情：整体快照计算失败: %s", e, exc_info=True)
            result['global_status'] = 'unknown'
            result['modules'] = {'status': 'unavailable', 'reason': str(e)}
            result['checks'] = {'status': 'unavailable', 'reason': str(e)}
            result['unhealthy_modules'] = []
            result['unhealthy_checks'] = []

        return success_response(result)
    except Exception as e:
        logger.error(f"获取详细健康状态失败: {e}", exc_info=True)
        return error_response("服务器内部错误", 500)


@health_bp.route('/modules', methods=['GET'])
@jwt_required
def get_modules_status():
    """
    获取所有模块状态

    Returns:
        {
            "success": true,
            "data": {
                "module_name": {
                    "status": "initialized|error|disabled|unavailable",
                    "has_instance": true|false,
                    "error": null|"error message"
                }
            }
        }
    """
    try:
        modules_status = ModuleRegistry.get_status()
        return success_response(modules_status)
    except Exception as e:
        logger.error(f"获取模块状态失败: {e}", exc_info=True)
        return error_response("服务器内部错误", 500)


@health_bp.route('/modules/<module_name>', methods=['GET'])
@jwt_required
def get_module_status(module_name):
    """
    获取指定模块状态

    Args:
        module_name: 模块名称

    Returns:
        {
            "success": true,
            "data": {
                "status": "initialized|error|disabled|unavailable",
                "has_instance": true|false,
                "error": null|"error message"
            }
        }
    """
    try:
        module_status = ModuleRegistry.get_status(module_name)

        if module_status.get('status') == 'not_found':
            return error_response(f"模块 '{module_name}' 未注册", 404)

        return success_response(module_status)
    except Exception as e:
        logger.error(f"获取模块状态失败: {e}", exc_info=True)
        return error_response("服务器内部错误", 500)


@health_bp.route('/checks', methods=['GET'])
@jwt_required
def get_health_checks():
    """
    获取所有健康检查结果

    Returns:
        {
            "success": true,
            "data": {
                "global_status": "healthy|degraded|unhealthy",
                "checks": {...}
            }
        }
    """
    try:
        health_status = HealthChecker.check()
        return success_response(health_status)
    except Exception as e:
        logger.error(f"获取健康检查结果失败: {e}", exc_info=True)
        return error_response("服务器内部错误", 500)


@health_bp.route('/checks/<check_name>', methods=['GET'])
@jwt_required
def run_health_check(check_name):
    """
    运行指定健康检查

    Args:
        check_name: 检查名称

    Returns:
        {
            "success": true,
            "data": {
                "status": "healthy|degraded|unhealthy",
                "message": "...",
                "details": {...}
            }
        }
    """
    try:
        result = HealthChecker.check(check_name)

        if result.get('status') == 'unknown':
            return error_response(f"健康检查 '{check_name}' 未注册", 404)

        return success_response(result)
    except Exception as e:
        logger.error(f"运行健康检查失败: {e}", exc_info=True)
        return error_response("服务器内部错误", 500)


@health_bp.route('/available', methods=['GET'])
@jwt_required
def get_available_modules():
    """
    获取所有可用模块

    Returns:
        {
            "success": true,
            "data": ["module1", "module2", ...]
        }
    """
    try:
        available = ModuleRegistry.get_available_modules()
        return success_response(available)
    except Exception as e:
        logger.error(f"获取可用模块失败: {e}", exc_info=True)
        return error_response("服务器内部错误", 500)


@health_bp.route('/unavailable', methods=['GET'])
@jwt_required
def get_unavailable_modules():
    """
    获取所有不可用模块

    Returns:
        {
            "success": true,
            "data": ["module1", "module2", ...]
        }
    """
    try:
        unavailable = ModuleRegistry.get_unavailable_modules()
        return success_response(unavailable)
    except Exception as e:
        logger.error(f"获取不可用模块失败: {e}", exc_info=True)
        return error_response("服务器内部错误", 500)


@health_bp.route('/tasks/<task_id>', methods=['GET'])
@jwt_required
def get_task_status(task_id):
    """
    查询异步任务状态

    Args:
        task_id: 任务ID

    Returns:
        {
            "success": true,
            "data": {
                "id": "abc123",
                "status": "pending|running|completed|failed",
                "created_at": 1234567890.0,
                "result": {...}
            }
        }
    """
    try:
        from core.request_queue import report_queue, export_queue

        # 在所有队列中查找任务
        for queue in [report_queue, export_queue]:
            status = queue.get_status(task_id)
            if status:
                return success_response(status)

        return error_response(f"任务 '{task_id}' 不存在", 404)
    except Exception as e:
        logger.error(f"查询任务状态失败: {e}", exc_info=True)
        return error_response("服务器内部错误", 500)
