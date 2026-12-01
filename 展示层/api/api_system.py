"""
系统信息与配置API
系统状态/数据库统计/模拟模式切换/系统配置管理
"""

import logging
import os
from pathlib import Path
from typing import Any

import yaml
from functools import wraps
from flask import Blueprint, jsonify, request, current_app
from datetime import datetime

from 用户层.auth import role_required, jwt_required
from ._common import load_yaml_config, save_yaml_config, api_error
import paths
from core.version import get_version
from core.config_io import dump_yaml
from core.edition import get_edition, is_edition_locked

logger = logging.getLogger(__name__)

system_bp = Blueprint('api_system', __name__, url_prefix='/api')


# ==================== 系统信息API ====================

@system_bp.route('/system/status', methods=['GET'])
@jwt_required
def get_system_status():
    """获取系统状态

    Query params:
        brief: 1=返回精简设备状态（100+设备场景），0=完整状态（默认）
    """
    start_time = getattr(current_app, 'system_start_time', None)
    uptime_seconds = (datetime.now() - start_time).total_seconds() if start_time else 0

    brief = request.args.get('brief', '0') == '1'
    # round 305：数据库统计走 30s TTL 缓存（6 条 COUNT(*) 全表扫描，
    # 而这个接口被前端 3~5s 轮询）。想立刻看实时数就带 `fresh=1`。
    fresh_db = request.args.get('fresh', '0') == '1'

    return jsonify({
        'version': get_version(),
        'database': current_app.database.get_database_stats(force=fresh_db),
        'devices': current_app.device_manager.get_all_status(brief=brief),
        'collector': current_app.data_collector.get_stats(),
        'alarms': current_app.alarm_manager.get_alarm_statistics(),
        'uptime_seconds': uptime_seconds,
        'start_time': start_time.isoformat() if start_time else None,
        'simulation_mode': current_app.device_manager.simulation_mode,
        'edition': get_edition(),
        'edition_locked': is_edition_locked(),
    })


@system_bp.route('/system/database', methods=['GET'])
@jwt_required
def get_database_stats():
    """获取数据库统计（用户主动查询，默认强制实时）"""
    # round 305：`/status` 走 TTL 缓存，但这个端点是人点出来的，默认要实时数。
    force = request.args.get('force', '1') != '0'
    return jsonify(current_app.database.get_database_stats(force=force))


@system_bp.route('/system/simulation-mode', methods=['GET'])
@jwt_required
def get_simulation_mode():
    """获取当前模拟/真实模式状态"""
    locked = is_edition_locked()
    return jsonify({
        'simulation_mode': current_app.device_manager.simulation_mode,
        'edition': get_edition(),
        'edition_locked': locked,
        'can_switch': not locked,
    })


@system_bp.route('/system/simulation-mode', methods=['POST'])
@role_required('admin', 'engineer')
def toggle_simulation_mode():
    """切换模拟/真实模式（运行时热切换，无需重启）"""
    data = request.get_json() or {}
    raw = data.get('simulation_mode')

    if raw is None:
        return jsonify({'success': False, 'message': '缺少simulation_mode参数'}), 400

    # round 302：**不许把任意真值当 True**。
    # `bool("false") == True` —— 前端表单/脚本传字符串 `"false"` 会直接切到模拟模式；
    # `bool([])`、`bool(0)` 又把明确的 0 当 False，语义完全靠 Python 真值表。
    if isinstance(raw, bool):
        new_mode = raw
    elif isinstance(raw, str) and raw.strip().lower() in ('true', 'false'):
        new_mode = raw.strip().lower() == 'true'
    elif isinstance(raw, int) and raw in (0, 1):
        new_mode = bool(raw)
    else:
        return jsonify({
            'success': False,
            'message': f'simulation_mode 必须是布尔值 true/false（收到 {raw!r}）',
        }), 400

    # 运行时热切换
    dm = current_app.device_manager
    if is_edition_locked() and new_mode != dm.simulation_mode:
        edition = get_edition()
        return jsonify({
            'success': False,
            'code': 'EDITION_LOCKED',
            'edition': edition,
            'persisted': False,
            'message': f'当前为锁定版本（{edition}），禁止切换运行模式',
        }), 403

    result = dm.switch_simulation_mode(new_mode) or {}

    # round 302：**运行时没切换成功，就绝不写盘**。
    # 原来完全不看 `result['success']`：`RealDeviceManager.switch_simulation_mode(True)`
    # 在真实模式下会明确回 `{'success': False, 'message': '...无法切换...'}`，
    # 但这里照样把 `simulation_mode: true` 写进 `配置/system.yaml`，
    # 而 `run.py` 启动时正是读这个键 ——
    # 运维点了「切模拟」当场被拒（界面提示失败），下次重启却真的进了模拟模式：
    # 采集的是合成数据，看板曲线依然"正常"。这是比报警更坏的一类假成功：
    # 它静默地换掉了**全部数据源**。反向同理（模拟模式下被拒的 false 会让
    # 下次启动连上现场真设备）。
    if not result.get('success', True):
        return jsonify({
            **result,
            'persisted': False,
            'message': result.get('message') or '模式切换失败，配置未修改',
        }), 400

    # 同时更新配置文件（持久化）
    # 未设 SCADA_CONFIG_DIR 时走 paths.resolve，兼容打包与测试对 paths.resolve 的重定向
    config_path = (
        paths.resolve_config_file('配置/system.yaml')
        if os.environ.get('SCADA_CONFIG_DIR')
        else paths.resolve('配置/system.yaml')
    )
    if config_path.exists():
        with open(config_path, 'r', encoding='utf-8') as f:
            config = yaml.safe_load(f) or {}
    else:
        config = {}

    if 'system' not in config:
        config['system'] = {}
    config['system']['simulation_mode'] = new_mode

    # round 256：原子写 + 就地合并。原来 `open(..., 'w')` 先截断再 dump，
    # 序列化一失败就把 system.yaml 清成 0 字节（端口、数据库、JWT 密钥段全没），
    # 而异常被上层吞成 500 —— 运行中的进程还能用，重启直接起不来。
    if not dump_yaml(config_path, config):
        logger.error("模拟模式已热切换，但写入 %s 失败（重启后不会保持）", config_path)
        # 注意顺序：`**result` 在前 —— 它在失败分支里必须被显式的
        # success/message 覆盖（`switch_simulation_mode` 自己会回 success: true）。
        return jsonify({
            **result,
            'success': False,
            'message': '模式已热切换，但配置持久化失败（重启后会恢复原模式）',
            'persisted': False,
        }), 500

    return jsonify(result)


@system_bp.route('/system/interlocks/reload', methods=['POST'])
@role_required('admin', 'engineer')
def reload_interlocks():
    """热重载 `配置/interlocks.yaml`，返回新旧规则差集。

    round 369（BUG-36）：`DeviceControlSafety.reload_interlocks()` 早就实现了
    差集重载 + 空表回滚保护，但**没有任何生产调用点** —— 现场调联锁阈值
    只能重启进程（24/7 系统）。这里把它接到运维接口上。

    安全语义（与 `reload_interlocks` 的约定一致）：
      * 重载后规则为 0 而原来非 0 → 视为加载失败，**保留旧规则**并回 500；
      * `changed` / `removed` 的规则运行时状态（已触发位、旁路审批）会被重置；
      * `kept` 规则的状态原样保留，不会重复触发。
    """
    device_control = getattr(current_app, 'device_control', None)
    if device_control is None or not hasattr(device_control, 'reload_interlocks'):
        return api_error('控制安全模块未初始化，无法重载联锁', 503)

    try:
        diff = device_control.reload_interlocks() or {}
    except Exception as e:
        logger.error("安全联锁重载异常: %s", e, exc_info=True)
        return api_error(f'联锁重载失败: {e}', 500)

    if diff.get('error'):
        # 回滚保护触发：旧规则仍在生效，但这次重载**没有成功**
        return jsonify({
            'success': False,
            'message': diff['error'],
            'rolled_back': True,
            **{k: diff.get(k, []) for k in ('added', 'removed', 'changed', 'kept')},
        }), 500

    return jsonify({
        'success': True,
        'message': '联锁规则已重载',
        'added': diff.get('added', []),
        'removed': diff.get('removed', []),
        'changed': diff.get('changed', []),
        'kept': diff.get('kept', []),
        'source': diff.get('source'),
    })


# ==================== 系统配置API ====================

#: 无论写哪个段都不允许通过本接口修改的键（批D-7）。
#:
#: 这些键各自有正规入口，且都有校验：
#:   · simulation_mode —— 走 POST /api/system/simulation-mode（会看
#:     `switch_simulation_mode()` 的真实结果；直接写盘等于「界面说切换失败、
#:     重启却真的换了数据源」）；
#:   · 密钥/口令类 —— 唯一真源是环境变量（见 配置/system.yaml 的注释与
#:     .env.example），写进 YAML 会被提交进仓库。
_FORBIDDEN_CONFIG_KEYS = {
    'simulation_mode', 'secret_key', 'jwt_secret', 'password', 'passwd',
    'token', 'api_key', 'auth_token', 'auth_password', 'refresh_token',
}


def _forbidden_config_keys(payload: Any) -> list[str]:
    """递归找出 payload 里被禁止写入的键（大小写不敏感）。"""
    hits: list[str] = []

    def _walk(obj):
        if isinstance(obj, dict):
            for k, v in obj.items():
                if str(k).lower() in _FORBIDDEN_CONFIG_KEYS:
                    hits.append(str(k))
                _walk(v)
        elif isinstance(obj, list):
            for item in obj:
                _walk(item)

    _walk(payload)
    return sorted(set(hits))


@system_bp.route('/config', methods=['GET'])
@jwt_required
def get_config():
    """获取系统配置（过滤敏感字段）"""
    config = load_yaml_config('配置/system.yaml')
    if not config:
        return api_error('配置文件不存在', 404)
    # 移除敏感字段，防止密钥泄露
    sensitive_keys = {
        'secret_key', 'jwt_secret', 'password', 'passwd', 'token', 'api_key',
        'auth_token', 'auth_password', 'refresh_token', 'secret', 'private_key',
        'access_key',
    }
    def _sanitize(obj):
        if isinstance(obj, dict):
            return {k: ('***' if k.lower() in sensitive_keys else _sanitize(v))
                    for k, v in obj.items()}
        elif isinstance(obj, list):
            return [_sanitize(i) for i in obj]
        return obj
    return jsonify({'config': _sanitize(config)})


# ==================== 高可用API ====================

@system_bp.route('/system/ha-status', methods=['GET'])
@jwt_required
def get_ha_status():
    """获取高可用状态"""
    ha_manager = getattr(current_app, 'ha_manager', None)
    if not ha_manager:
        return jsonify({'enabled': False, 'message': 'HA未启用'}), 200
    return jsonify({'enabled': True, **ha_manager.get_status()})


@system_bp.route('/system/ha-force-role', methods=['POST'])
@role_required('admin')
def ha_force_role():
    """强制切换HA角色"""
    ha_manager = getattr(current_app, 'ha_manager', None)
    if not ha_manager:
        return jsonify({'success': False, 'message': 'HA未启用'}), 400

    data = request.get_json() or {}
    role_str = data.get('role', '').lower()

    if role_str not in ('primary', 'standby'):
        return jsonify({'success': False, 'message': 'role必须是primary或standby'}), 400

    from core.ha_manager import HARole
    ha_manager.force_role(HARole(role_str))
    return jsonify({'success': True, 'message': f'角色已切换为{role_str}', **ha_manager.get_status()})


@system_bp.route('/config', methods=['PUT'])
@role_required('admin', 'engineer')
def update_config():
    """更新系统配置"""
    from ._common import get_auth_manager

    # 批D-7：`get_json()` 对非对象 body（数组/字符串）返回非 dict，
    # 下一行 `data.get(...)` 会 AttributeError → 500。
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not data:
        return api_error('请提供配置数据')

    config = load_yaml_config('配置/system.yaml')
    if not isinstance(config, dict):
        return jsonify({'success': False, 'message': '配置文件格式损坏，拒绝写入'}), 500

    # BUG-061：白名单原来只在 `else`（不带 section）分支生效 ——
    # 传 `{"section": "database", ...}` 就直接改数据库配置，绕过全部限制。
    # 白名单必须在**分支之前**统一判定；`data` 不是对象也不能走到 `.update()`。
    _WRITABLE = {'system', 'web', 'security'}
    section = data.get('section')
    if section is not None and not isinstance(section, str):
        return jsonify({'success': False, 'message': 'section 必须是字符串'}), 400
    if section and section not in _WRITABLE:
        return jsonify({'success': False, 'message': f'配置段 {section} 不允许修改'}), 400
    if section and not isinstance(data.get('data', {}), dict):
        return jsonify({'success': False, 'message': 'data 必须是对象'}), 400

    # 批D-7：`security` 段（会话/密钥/口令策略）只允许 admin 写。
    # engineer 也能改，等于把「谁能读写密钥策略」降了一级。
    if section == 'security':
        role = (getattr(request, 'current_user', None) or {}).get('role')
        if role != 'admin':
            return jsonify({
                'success': False,
                'message': 'security 配置段仅管理员可修改',
            }), 403

    if section:
        payload = data.get('data', {})
    else:
        # 安全限制：只允许更新白名单中的顶层字段
        payload = {k: v for k, v in data.items() if k in _WRITABLE}
        if not payload:
            return jsonify({'success': False, 'message': '无有效的配置段'}), 400

    # 批D-7：密钥/口令/模拟开关不能从这个「通用写盘口」改。
    bad = _forbidden_config_keys(payload)
    if bad:
        return jsonify({
            'success': False,
            'message': f'以下字段不允许通过配置接口修改: {", ".join(bad)}',
        }), 400

    if section:
        if not isinstance(config.get(section), dict):
            return jsonify({'success': False, 'message': f'配置段 {section} 不存在或不是字典'}), 400
        config[section].update(payload)
    else:
        # 批D-7：原来 `config.update(filtered)` 是**整段替换** ——
        # 提交 `{"web": {"port": 5001}}` 会把 web 段原有的 cors/host/debug
        # 全部抹掉（磁盘上一份残缺配置，重启后 CORS 白名单消失、实时通道全废）。
        # 改成按段合并；非对象的段值直接拒绝，不进 config。
        for k, v in payload.items():
            if not isinstance(v, dict):
                return jsonify({
                    'success': False,
                    'message': f'配置段 {k} 的值必须是对象',
                }), 400
            if not isinstance(config.setdefault(k, {}), dict):
                return jsonify({
                    'success': False,
                    'message': f'配置段 {k} 已存在且不是对象，拒绝覆盖',
                }), 400
            config[k].update(v)

    if not save_yaml_config('配置/system.yaml', config):
        return jsonify({'success': False, 'message': '配置保存失败'}), 500

    get_auth_manager().log_operation(
        request.current_user['username'], 'update_config', f"更新系统配置: {section or 'global'}")
    return jsonify({'success': True, 'message': '配置已保存'})


# ==================== 前端错误日志上报 ====================

_client_error_logger = logging.getLogger('client_error')

#: 未认证端点可接受的字段长度上限（round 340）。
#:
#: 这个端点**免认证**（错误可能发生在登录失败阶段），所以它是最容易被滥用
#: 的写入口。原来只给 `message` 截了 200，`url` / `type` / `userId` 完全不限长，
#: 且 `extra={'client_error': err}` 把**原始 dict** 整个塞进结构化日志 ——
#: 一个请求就能让日志行膨胀到数 MB，配合轮转策略可以把磁盘写满。
_CLIENT_ERROR_FIELD_MAX = {
    'type': 50,
    'message': 200,
    'url': 300,
    'userId': 64,
}


def _clip_field(value: Any, field: str) -> str:
    """把上报字段规整成**有界字符串**。

    三件事缺一不可：
    1. 非字符串先 `str()` —— 否则 `message[:200]` 在 int/dict 上直接 TypeError，
       一个格式错误的上报就能把端点打成 500；
    2. 去换行 —— 否则可以在日志里伪造出「第二条日志」（log injection）；
    3. 逐字段独立上限 —— `url` 天然比 `type` 长，统一 200 会截掉真正有用的路径。
    """
    limit = _CLIENT_ERROR_FIELD_MAX[field]
    text = value if isinstance(value, str) else str(value)
    text = text.replace('\r', ' ').replace('\n', ' ')
    return text[:limit]


@system_bp.route('/system/client-errors', methods=['POST'])
def report_client_errors():
    """接收前端错误日志上报

    等保2.0 GB/T 22239 要求：应记录安全事件，便于事后追溯。
    无需认证（错误可能发生在认证失败时），但限流保护。

    round 340：**输入面必须自我约束**。免认证 + 写日志 = 天然放大面，
    所以每个字段都要有类型与长度上限，且只落清洗后的副本。
    """
    # silent=True：非 JSON 请求体不该抛 415/400，统一按"格式不对"处理
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or 'errors' not in data:
        return jsonify({'success': False, 'message': '无效的错误数据'}), 400

    errors = data['errors']
    if not isinstance(errors, list) or len(errors) > 50:
        return jsonify({'success': False, 'message': '错误数据格式不正确'}), 400

    client_ip = request.remote_addr or 'unknown'
    received = 0
    for err in errors:
        # 元素必须是 dict：字符串 / 数字 / None 会让 `.get` 抛 AttributeError
        if not isinstance(err, dict):
            continue
        cleaned = {k: _clip_field(err.get(k, ''), k) for k in _CLIENT_ERROR_FIELD_MAX}
        _client_error_logger.warning(
            "前端错误 [%s] %s | url=%s user=%s ip=%s",
            cleaned['type'] or 'unknown',
            cleaned['message'],
            cleaned['url'],
            cleaned['userId'] or 'anonymous',
            client_ip,
            # 只落**清洗后**的字段，不落原始 dict
            extra={'client_error': cleaned},
        )
        received += 1

    return jsonify({'success': True, 'received': received})
