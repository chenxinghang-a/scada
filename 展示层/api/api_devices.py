"""
设备管理API
设备CRUD/连接测试/协议列表/设备模板
"""

from typing import Any
import logging
import threading
from functools import wraps
from flask import Blueprint, jsonify, request, current_app

from 用户层.auth import jwt_required, role_required
from core.edition import is_simulator_edition
from core.safe_numeric import to_int
from core.device_lifecycle import notify_device_removed
from core.device_templates import load_custom_templates, merge_templates
from 采集层.adapter_spec import AdapterConfigError, AdapterSpec
from 采集层._manager_common import build_protocol_client
from ._common import get_auth_manager, api_error_handler, api_error, safe_int
from ._device_templates import BUILTIN_DEVICE_TEMPLATES
from ._device_topology import (
    _TOPO_GAP_X,
    _TOPO_GAP_Y,
    _TOPO_KEY_VALUE_LIMIT,
    _TOPO_LAYER_GAP,
    _TOPO_NODE_H,
    _TOPO_NODE_W,
    _TOPO_PAD,
    device_points as _device_points,
    layout_line as _layout_line,
    load_topology_skeleton as _load_topology_skeleton,
    pick_key_values as _pick_key_values,
    status_of as _status_of,
)

logger = logging.getLogger(__name__)

devices_bp = Blueprint('api_devices', __name__, url_prefix='/api')

_require_auth = jwt_required
_require_engineer = role_required('admin', 'engineer')

#: `配置/devices.yaml` 的「读 → 改 → 落盘」必须串行：并发写入时后保存者会
#: 用自己读到的旧快照覆盖前者刚写入的内容（丢设备/丢改动）。与
#: `api_alarms._ALARM_CONFIG_LOCK` 同构。
_DEVICE_CONFIG_LOCK = threading.RLock()


def _serialize_device_config(fn):
    """把设备配置的读改写整段串行化（只用于写接口）。"""
    @wraps(fn)
    def wrapper(*args, **kwargs):
        with _DEVICE_CONFIG_LOCK:
            return fn(*args, **kwargs)
    return wrapper


_SIMULATOR_NO_REAL_DEVICE_MSG = '模拟版不允许添加真实设备，请使用真实版（SmartSCADA-Real）'
_SIMULATOR_HW_TARGET_FIELDS = (
    'host', 'port', 'endpoint', 'base_url', 'broker',
    'serial_port', 'baudrate', 'slave_id', 'protocol', 'plc_type',
)


def _simulator_forbidden_response(message: str = _SIMULATOR_NO_REAL_DEVICE_MSG):
    """模拟版禁止真实设备操作的统一 403 响应。"""
    return jsonify({
        'success': False,
        'error': message,
        'message': message,
        'code': 'SIMULATOR_NO_REAL_DEVICE',
    }), 403


# ==================== 设备管理API ====================

@devices_bp.route('/devices', methods=['GET'])
@_require_auth
def get_devices():
    """获取所有设备列表（支持按区域过滤）"""
    devices = current_app.device_manager.get_all_status()
    zone = request.args.get('zone')
    if zone:
        if isinstance(devices, dict):
            devices = {k: v for k, v in devices.items() if v.get('zone') == zone}
        elif isinstance(devices, list):
            devices = [d for d in devices if d.get('zone') == zone]
    return jsonify({'devices': devices})


# ==================== 拓扑（实现在 _device_topology.py） ====================


@devices_bp.route('/devices/topology', methods=['GET'])
@_require_auth
def get_topology():
    """厂区拓扑：车间 → 产线 → 设备（含布局坐标与实时状态）。

    查询参数：
        workshop  只看某个车间
        line      只看某条产线
    """
    manager = current_app.device_manager
    try:
        devices = manager.get_all_devices()
    except AttributeError:
        # 真实/模拟管理器都有 get_all_devices；走到这里说明装配出了问题，
        # 明确报 503 而不是给一个空拓扑（空拓扑会被当成「厂里没设备」）。
        return api_error('设备管理器不可用，无法生成拓扑', 503)

    status_map: dict[str, dict[str, Any]] = {}
    try:
        statuses = manager.get_all_status(brief=True)
        if isinstance(statuses, dict):
            statuses = list(statuses.values())
        for st in statuses:
            if not isinstance(st, dict):
                logger.warning('拓扑：状态条目格式不符，已跳过: %r', type(st))
                continue
            status_map[st.get('device_id') or st.get('id')] = st
    except (AttributeError, TypeError) as exc:
        logger.warning('拓扑：状态获取失败，状态将全部显示为未知: %s', exc)

    # 实时值：只读**已创建**的客户端。
    #
    # 不能用 `manager.get_client(dev_id)` —— 那是懒创建，会把 128 台设备
    # 的客户端（每台带一个行为模拟器）全部实例化。拓扑是只读接口，
    # 一次 GET 顺手把整个采集层的对象都建出来，既慢又有副作用
    # （真实模式下等于对 128 台设备各建一个 TCP 连接）。
    #
    # 没连上的设备就没有值 —— 拓扑上显示 `--`，这是对的。
    latest_map: dict[str, dict[str, Any]] = {}
    clients = getattr(manager, 'clients', None) or {}
    for dev_id, client in list(clients.items()):
        try:
            latest_map[dev_id] = client.get_latest_data() or {}
        except Exception as exc:      # noqa: BLE001
            # 单个客户端取数失败不该让整张拓扑图变空白 —— 记下来继续
            logger.debug('拓扑：设备 %s 取数失败: %s', dev_id, exc)

    skeleton = _load_topology_skeleton()
    site = skeleton.get('site') or {'id': 'default', 'name': '厂区'}
    workshops_def = skeleton.get('workshops') or []

    want_ws = (request.args.get('workshop') or '').strip()
    want_line = (request.args.get('line') or '').strip()

    # 骨架里没登记的车间/产线也要出现在图上 —— 现场临时加设备很常见，
    # 不能因为忘了改 topology.yaml 就让它从图上消失。
    ws_index: dict[str, dict[str, Any]] = {}
    for w in workshops_def:
        ws_index[w.get('id')] = {
            'id': w.get('id'), 'name': w.get('name', w.get('id')),
            'icon': w.get('icon', ''), 'order': w.get('order', 999),
            'lines': [dict(ln) for ln in (w.get('lines') or [])],
        }

    # 把设备挂到 (workshop, line)
    buckets: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for dev_id, cfg in devices.items():
        if not isinstance(cfg, dict):
            continue
        ws = cfg.get('workshop') or 'unassigned'
        ln = cfg.get('line') or 'unassigned'
        buckets.setdefault((ws, ln), []).append(cfg)
        if ws not in ws_index:
            ws_index[ws] = {
                'id': ws,
                'name': cfg.get('zone') or ws,
                'icon': '❓', 'order': 999,
                'lines': [],
            }

    # 补上「设备里有、骨架里没写」的产线
    for ws, ln in buckets:
        entry = ws_index[ws]
        if not any(l.get('id') == ln for l in entry['lines']):
            sample = buckets[(ws, ln)][0]
            entry['lines'].append({
                'id': ln,
                'name': ln,
                # 没有骨架就没有工序顺序 —— 按设备在配置里的出现顺序当列，
                # 至少保证每台设备都画得出来
                'stages': [],
                '_implicit': True,
                '_sample_stage': sample.get('stage'),
            })

    out_workshops: list[dict[str, Any]] = []
    def _order_key(kv):
        order = kv[1].get('order')
        return (999 if order is None else order, kv[0] or '')

    for ws_id, ws in sorted(ws_index.items(), key=_order_key):
        if want_ws and ws_id != want_ws:
            continue
        ws_devices = [d for (w, _l), group in buckets.items() if w == ws_id for d in group]
        if not ws_devices:
            # 骨架里有、但一台设备都没挂的车间：跳过（画个空框没意义）
            continue

        lines_out: list[dict[str, Any]] = []
        for ln in ws['lines']:
            ln_id = ln.get('id')
            if want_line and ln_id != want_line:
                continue
            group = buckets.get((ws_id, ln_id)) or []
            if not group:
                continue
            stages = ln.get('stages') or []
            if not stages:
                # 隐式产线：按设备出现顺序去重当工序
                seen: list[str] = []
                for d in group:
                    st = d.get('stage') or '未分工序'
                    if st not in seen:
                        seen.append(st)
                stages = seen
            lines_out.append(_layout_line({'id': ln_id, 'name': ln.get('name'), 'stages': stages},
                                          group, status_map, latest_map))

        if not lines_out:
            continue

        all_nodes = [n for l in lines_out for n in l['nodes']]
        out_workshops.append({
            'id': ws_id,
            'name': ws.get('name', ws_id),
            'icon': ws.get('icon', ''),
            'stats': {
                'devices': len(all_nodes),
                'running': sum(1 for n in all_nodes if n['status']['state'] == 'running'),
                'stopped': sum(1 for n in all_nodes if n['status']['state'] == 'stopped'),
                'fault': sum(1 for n in all_nodes if n['status']['state'] == 'fault'),
                'offline': sum(1 for n in all_nodes if n['status']['state'] == 'offline'),
            },
            'lines': lines_out,
        })

    total_nodes = sum(w['stats']['devices'] for w in out_workshops)
    return jsonify({
        'site': {'id': site.get('id'), 'name': site.get('name')},
        'generated_at': __import__('datetime').datetime.now().isoformat(timespec='seconds'),
        'summary': {
            'workshops': len(out_workshops),
            'lines': sum(len(w['lines']) for w in out_workshops),
            'devices': total_nodes,
            'running': sum(w['stats']['running'] for w in out_workshops),
            'stopped': sum(w['stats']['stopped'] for w in out_workshops),
            'fault': sum(w['stats']['fault'] for w in out_workshops),
            'offline': sum(w['stats']['offline'] for w in out_workshops),
        },
        #: 车间之间的物料流（全厂视图用）。目前按「工艺顺序」推导：
        #: 注塑 → 涂装 → 包装 → 装配。写死会过时，但配置里没有这个信息，
        #: 先给默认链，等 topology.yaml 补了 flows 段就以配置为准。
        'flows': skeleton.get('flows') or [],
        'workshops': out_workshops,
    })


# ==================== 插件适配器（工厂开发空间，round 377）====================

@devices_bp.route('/devices/adapters', methods=['GET'])
@_require_auth
def list_adapter_plugins():
    """列出 `扩展/adapters/` 下可用的插件（只读元数据，不执行插件代码）。"""
    from 采集层.plugin_adapter import discover_plugins, get_plugin_dir

    return jsonify({
        'plugins': discover_plugins(),
        'directory': str(get_plugin_dir()),
        'note': '插件以主进程权限运行，只部署可信代码；改完代码可调用 '
                'POST /api/devices/adapters/reload 热加载。',
    })


@devices_bp.route('/devices/adapters/reload', methods=['POST'])
@_require_engineer
def reload_adapter_plugins():
    """断开所有插件设备并清模块缓存，下一次采集重新加载插件代码。"""
    from 采集层.plugin_adapter import clear_plugin_cache

    manager = current_app.device_manager
    disconnected = []
    for dev_id, cfg in list(getattr(manager, 'devices', {}).items()):
        adapter = cfg.get('adapter') if isinstance(cfg, dict) else None
        if isinstance(adapter, dict) and adapter.get('transport') == 'plugin':
            try:
                manager.disconnect_device(dev_id)
                disconnected.append(dev_id)
            except Exception as e:      # noqa: BLE001
                logger.warning("热加载插件时断开设备 %s 失败: %s", dev_id, e)

    removed = clear_plugin_cache()
    logger.info("插件热加载: 清理模块 %d 个，断开设备 %s", removed, disconnected)
    return jsonify({
        'success': True,
        'cleared_modules': removed,
        'reconnecting_devices': disconnected,
    })


@devices_bp.route('/devices/<device_id>/adapter-config', methods=['GET'])
@_require_engineer
def get_device_adapter_config(device_id):
    """读取设备的 `adapter` 配置。

    优先返回**文件原文**（`${ENV}` 占位符未被展开），供界面/工具编辑；
    运行时新增（文件里没有）的设备回退到内存配置 —— 那种情况可能含明文密钥，
    所以只对 engineer 及以上开放。
    """
    manager = current_app.device_manager
    runtime = getattr(manager, 'devices', {}).get(device_id)
    if not runtime:
        return api_error(f'设备 {device_id} 不存在', 404)

    raw = next((d for d in getattr(manager, '_raw_devices', [])
                if isinstance(d, dict) and d.get('id') == device_id), None)
    source = raw or runtime
    adapter = source.get('adapter')
    if adapter is None:
        return api_error(f'设备 {device_id} 不使用 adapter 配置', 404)
    return jsonify({
        'device_id': device_id,
        'adapter': adapter,
        'source': 'raw' if raw else 'runtime',
    })


@devices_bp.route('/devices/<device_id>', methods=['GET'])
@_require_auth
def get_device(device_id):
    """获取单个设备详情"""
    status = current_app.device_manager.get_device_status(device_id)
    if 'error' in status:
        return api_error(status['error'], 404)
    return jsonify({'device': status})


def _sanitize_text_field(value, field_label: str, *, max_len: int = 200) -> str:
    """文本字段的**统一**清洗出口（round 331）。

    POST 与 PUT 必须走同一个出口。原来：POST 只查 `name` 的尖括号、
    PUT 连 `name` 都不查，而 `description` 两处都直通。

    为什么这是安全问题：这些字段最终以 ``${device.name}`` /
    ``${device.description}`` 形式拼进前端 ``innerHTML``
    （``模板/devices.html``），而 access token 存在 ``localStorage``
    （``模板/base.html:208``）—— 一次存储型 XSS 就能拿走**长期令牌**，
    工程师账号即可完成对管理员的垂直越权。

    只拒绝尖括号（构成标签的必要字符），保留 ``&``、引号等普通文本 ——
    过度拒绝会让「温度>80报警」这类正常描述写不进去。前端另有一层
    ``escapeHtml`` 兜底（纵深防御）。

    Raises:
        ValueError: 类型错 / 过长 / 含尖括号。调用方转成 400。
    """
    if value is None:
        return ''
    if not isinstance(value, str):
        raise ValueError(f'{field_label} 必须是文本')
    if len(value) > max_len:
        raise ValueError(f'{field_label} 过长（最多 {max_len} 字符）')
    # 只拒 '<'：没有左尖括号构不成标签；'>' 在「温度>80报警」这类
    # 正常描述里到处都是。
    if '<' in value:
        raise ValueError(f'{field_label} 不能包含HTML标签')
    return value


@devices_bp.route('/devices', methods=['POST'])
@_require_engineer
@_serialize_device_config
def add_device():
    """添加新设备（支持所有协议）"""
    if is_simulator_edition():
        return _simulator_forbidden_response()

    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not data:
        return api_error('请提供设备配置（JSON 对象）')

    # 基础必填字段
    for field in ('id', 'name'):
        if field not in data:
            return api_error(f'缺少必填字段: {field}')

    # 设备ID格式验证（防止SQL注入和特殊字符）
    device_id = data.get('id', '')
    if not isinstance(device_id, str):
        return api_error('设备ID必须是字符串')
    if not device_id or not device_id.replace('_', '').replace('-', '').isalnum():
        return api_error('设备ID只能包含字母、数字、下划线和连字符')

    # round 331：name / description 走**同一个**清洗出口。
    # 原来只查 name 的尖括号、description 完全直通 —— 而两者都以
    # `${device.name}` / `${device.description}` 形式拼进前端 innerHTML。
    try:
        device_name = _sanitize_text_field(data.get('name'), '设备名称')
        description = _sanitize_text_field(data.get('description'), '设备描述')
    except ValueError as e:
        return api_error(str(e))
    if not device_name.strip():
        return api_error('设备名称必须是非空文本')
    # 清洗后的值写回，下游 `_build_device_config` 无需改动
    data['name'] = device_name
    data['description'] = description

    protocol = data.get('protocol', 'modbus_tcp')

    # 协议级必填字段验证
    try:
        _validate_protocol_fields(protocol, data)
    except ValueError as e:
        logger.warning(f"设备配置验证失败: {e}")
        # 自定义适配器的错误必须原样带回（`records`/`points` 拼错时，
        # "请检查必填字段"等于没说，用户根本不知道该改哪一行）。
        return api_error(f'设备配置验证失败: {e}')

    # 构建设备配置
    try:
        device_config = _build_device_config(protocol, data)
    except ValueError as e:
        logger.warning(f"设备配置类型错误: {e}")
        return api_error(str(e))

    success = current_app.device_manager.add_device(device_config)
    if success:
        get_auth_manager().log_operation(
            request.current_user['username'], 'add_device', f"添加设备: {data['id']}")
        # 设备存在 → 启动采集任务 → 数据开始入库
        # round 382：返回值必须检查。采集器未运行/定时器创建失败时，
        # 设备配置已落盘但永远不采集，接口还回“添加成功”。
        #
        # 但**禁用的设备本来就不该采集**：`enabled: false` 时
        # `start_device_task` 返回 False 是设计行为，把它当成失败会回
        # 500「采集任务未启动（不会产生数据）」—— 明明是加成功了一台
        # 待投运设备，用户却看到服务端错误。实测就这么误报过。
        device_enabled = bool(device_config.get('enabled', True))
        collection_started = (_start_device_collection(data['id'])
                              if device_enabled else False)
        # 获取设备状态（包含连接状态）
        device_status = current_app.device_manager.get_device_status(data['id'])
        if device_enabled and not collection_started:
            # 审计必须与真实结果一致：配置已落盘但采集没起来
            get_auth_manager().log_operation(
                request.current_user['username'], 'add_device_collection_failed',
                f"添加设备: {data['id']}（配置已落盘，采集任务未启动）")
            return jsonify({
                'success': False,
                'persisted': True,
                'collection_started': False,
                'connected': device_status.get('connected', False),
                'message': f"设备 {data['id']} 已写入配置，但**采集任务未启动**"
                           "（不会产生数据，请检查采集器状态）",
            }), 500

        if not device_enabled:
            # 禁用设备：落盘即成功，如实说明"不会采集"而不是报错
            return jsonify({
                'success': True,
                'persisted': True,
                'enabled': False,
                'collection_started': False,
                'connected': False,
                'message': f"设备 {data['id']} 已添加（enabled=false，暂不启动采集）",
                'device': device_status,
            })

        return jsonify({
            'success': True,
            'enabled': True,
            'collection_started': True,
            'message': f"设备 {data['id']} 添加成功",
            'connected': device_status.get('connected', False),
            'device': device_status
        })
    else:
        # round 302：`add_device` 现在会在配置落盘失败时**回滚并返回 False**
        # （以前它会吞掉 `_save_config()` 的结果，接口回「添加成功」，
        # 重启后设备消失）。这里仍用 400 —— 该返回值无法区分「参数/协议不合法」
        # 与「落盘失败」两种情况，改用 500 会把客户端的配置错误误报成服务端故障。
        # 但文案必须点出「可能没保存」，否则运维会以为只是参数写错、重试就好。
        return jsonify({
            'success': False,
            'persisted': False,
            'message': f'设备 {data["id"]} 添加失败'
                       '（若参数无误，则可能是配置未能保存、改动已回滚）',
        }), 400


#: 这些字段一变，旧客户端/采集任务就可能仍按旧参数工作，必须断连重连。
_RECONNECT_TRIGGER_KEYS = (
    'protocol', 'host', 'port', 'slave_id', 'registers', 'adapter',
    'poll_interval', 'endpoint', 'nodes', 'topics', 'base_url', 'endpoints',
    'serial_port', 'baudrate', 'security_mode', 'username', 'password',
    'network', 'pc',
)


@devices_bp.route('/devices/<device_id>', methods=['PUT'])
@_require_engineer
@_serialize_device_config
def update_device(device_id):
    """更新设备配置（支持所有协议）"""
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not data:
        return api_error('请提供设备配置（JSON 对象）')

    device_manager = current_app.device_manager
    if device_id not in device_manager.devices:
        return api_error(f'设备 {device_id} 不存在', 404)

    if is_simulator_edition():
        existing_cfg = device_manager.devices[device_id]
        if any(field in data and data[field] != existing_cfg.get(field)
               for field in _SIMULATOR_HW_TARGET_FIELDS):
            return _simulator_forbidden_response(
                '模拟版不允许修改真实设备连接参数，请使用真实版（SmartSCADA-Real）'
            )

    # round 382：在**副本**上改。原实现拿 devices 里的活对象原地赋值，
    # custom 的 adapter 校验在字段写入之后才跑，一抛错就留下“内存半套新值、
    # 磁盘仍是旧值”；落盘失败也没有回滚。
    import copy
    device_config = copy.deepcopy(device_manager.devices[device_id])
    protocol = data.get('protocol', device_config.get('protocol', 'modbus_tcp'))

    # 通用字段
    try:
        for key in ('name', 'description', 'enabled', 'collection_interval',
                    'protocol', 'device_class', 'device_category',
                    'electrical', 'autonomy'):
            if key in data:
                if key == 'collection_interval':
                    _ci = safe_int(data[key], key)
                    if not 1 <= _ci <= 3600:
                        raise ValueError('collection_interval 必须在 1~3600 秒之间')
                    device_config[key] = _ci
                elif key == 'device_category':
                    if data[key] not in ('mechanical', 'instrument', 'safety'):
                        raise ValueError(
                            f'非法 device_category: {data[key]!r}'
                            '（只允许 mechanical/instrument/safety）')
                    device_config[key] = data[key]
                elif key == 'device_class':
                    if data[key] is not None and data[key] not in (
                            'sensor', 'actuator', 'drive', 'meter', 'plc', 'relay', 'hmi', 'other'):
                        raise ValueError(f'非法 device_class: {data[key]!r}')
                    device_config[key] = data[key]
                elif key == 'autonomy':
                    if data[key] is not None and str(data[key]).lower() not in (
                            'manual', 'supervised', 'automatic', 'hitl', 'hotl', 'hootl'):
                        raise ValueError(
                            f'非法 autonomy: {data[key]!r}'
                            '（允许 manual/supervised/automatic 或 hitl/hotl/hootl）')
                    device_config[key] = data[key]
                elif key == 'electrical':
                    if data[key] is not None and not isinstance(data[key], dict):
                        raise ValueError('electrical 必须是对象（铭牌参数）')
                    device_config[key] = data[key]
                elif key == 'enabled':
                    # 布尔字段：字符串 "false"/"0"/"off" 都应视为 False
                    v = data[key]
                    if isinstance(v, str):
                        v = v.strip().lower() not in (
                            'false', '0', 'no', 'off', 'disabled', 'n', '')
                    device_config[key] = v
                elif key in ('name', 'description'):
                    # round 331：与 POST 走**同一个**清洗出口。
                    # 原来这里完全不校验 —— PUT 可以往 name/description 塞
                    # `<img src=x onerror=...>`，POST 那条路查得再严也没用
                    # （两条写路径对同一个字段的校验必须等价）。
                    device_config[key] = _sanitize_text_field(
                        data[key], '设备名称' if key == 'name' else '设备描述')
                    if key == 'name' and not device_config[key].strip():
                        raise ValueError('设备名称必须是非空文本')
                else:
                    device_config[key] = data[key]
    except ValueError as e:
        return api_error(str(e))

    # 协议专属字段
    try:
        _update_protocol_fields(protocol, device_config, data)
    except ValueError as e:
        return api_error(str(e))

    # 全校验通过后才换入内存，然后落盘。写盘失败**保留运行时改动**：
    # 响应会明确告知“已生效但未持久化”，调用方可重试；直接回滚会让
    # 已经验证通过的变更莫名失效（既有契约见 test_device_config_persist_failure）。
    with device_manager._lock:
        device_manager.devices[device_id] = device_config

    if not device_manager._save_config():
        logger.error("设备 %s 配置已应用到运行时，但写入配置文件失败", device_id)
        # 运行时已换入新配置，旧连接必须断开重建，否则仍按旧 host/port 采。
        try:
            device_manager.disconnect_device(device_id)
        except Exception as e:      # noqa: BLE001
            logger.warning("设备 %s 配置未持久化，断开旧连接失败: %s", device_id, e)
        # 运行时已经变了，旧状态缓存必须作废。
        _sc = getattr(device_manager, '_status_cache', None)
        if isinstance(_sc, dict):
            _sc.pop(device_id, None)
        _sct = getattr(device_manager, '_status_cache_time', None)
        if isinstance(_sct, dict):
            _sct.pop(device_id, None)
        return jsonify({
            'success': False,
            'message': (
                f'设备 {device_id} 的配置已应用到运行时，但**未能写入配置文件**，'
                f'重启后会丢失。请检查配置文件所在目录的写权限与磁盘空间。'
            ),
            'runtime_applied': True,
            'persisted': False,
        }), 500

    # 名称/协议等字段变了，别让 5 秒状态缓存继续返回旧值。
    _sc = getattr(device_manager, '_status_cache', None)
    if isinstance(_sc, dict):
        _sc.pop(device_id, None)
    _sct = getattr(device_manager, '_status_cache_time', None)
    if isinstance(_sct, dict):
        _sct.pop(device_id, None)
    # BUG-056：**热更新必须真的"热"**。
    # ① 连接参数变了却继续用旧 client：`DeviceManager.clients` 是缓存，
    #    只有 `disconnect_device()` 会失效它。改完 host/port/protocol 仍是
    #    旧连接在采数（甚至写到已经换掉的 PLC 上）。
    # ② enabled / collection_interval 变了不同步采集任务：定时器还是旧周期，
    #    禁用设备照旧在采、改周期不生效，直到重启。
    # round 382：触发断连的字段必须覆盖各协议的**连接/点位**字段。
    # 原来只列了 modbus 那几项：改 OPC UA endpoint/nodes、MQTT topics、
    # REST base_url/endpoints、RTU 串口后旧 client 继续采旧点位。
    if any(k in data for k in _RECONNECT_TRIGGER_KEYS):
        try:
            device_manager.disconnect_device(device_id)
        except Exception as e:      # noqa: BLE001 —— 断开失败不影响配置已生效
            logger.warning("设备 %s 配置已变更，断开旧连接失败: %s", device_id, e)

    data_collector = getattr(current_app, 'data_collector', None)
    if data_collector is not None and any(
            k in data for k in ('enabled', 'collection_interval', 'protocol')):
        try:
            data_collector.sync_device_tasks()
        except Exception as e:      # noqa: BLE001
            logger.error("设备 %s 更新后同步采集任务失败: %s", device_id, e)

    get_auth_manager().log_operation(
        request.current_user['username'], 'update_device', f"更新设备: {device_id}")
    return jsonify({'success': True, 'message': f'设备 {device_id} 更新成功'})


@devices_bp.route('/devices/reload', methods=['POST'])
@_require_engineer
@_serialize_device_config
def reload_device_config():
    """热重载设备配置（`配置/devices.yaml`）并**同步采集任务**。

    round 283：此前改设备配置只能重启进程。`DeviceManager.reload_config()`
    虽然存在，但没有任何调用方；而且它只替换配置表 —— 采集器的定时器
    不会跟着变：

    * 配置里删掉/禁用的设备 → 定时器照旧跑，`get_client()` 找不到配置 →
      每次采集失败 → 退避 → **无限重试**（日志刷「设备 xxx 配置不存在」，
      还给一台不存在的设备累计失败计数、可能触发「设备离线」报警）；
    * 配置里新增的设备 → 没有定时器，**永远不采集**（界面上有配置没数据，
      看起来像设备坏了）。

    所以这里必须两步一起做：先 reload 配置表，再按差集同步采集任务。
    """
    device_manager = current_app.device_manager
    data_collector = getattr(current_app, 'data_collector', None)

    try:
        diff = device_manager.reload_config() or {}
    except Exception as e:      # noqa: BLE001 —— 配置文件坏了要如实报给运维
        logger.error("设备配置热重载失败: %s", e)
        return jsonify({
            'success': False,
            'message': f'设备配置重载失败（配置文件可能有语法错误）: {e}',
        }), 400

    # round 284：**被拒绝的重载绝不能继续往下走**。
    # `reload_config` 在解析失败 / 解析成 0 台设备时保留原配置表并给出
    # `rejected` —— 如果这里还去 `sync_device_tasks()`，差集就是"全部移除"，
    # 采集任务被全部停掉，**现场所有设备停止采集**，而接口回的是成功。
    rejected = diff.get('rejected')
    if rejected:
        logger.error("设备配置重载被拒绝，未做任何变更: %s", rejected)
        return jsonify({
            'success': False,
            'message': f'设备配置未生效：{rejected}',
            'config_diff': diff,
        }), 400

    sync = {'started': [], 'stopped': [], 'unchanged': [], 'skipped': True}
    if data_collector is not None:
        try:
            sync = data_collector.sync_device_tasks()
        except Exception as e:      # noqa: BLE001
            logger.error("设备任务同步失败: %s", e)
            return jsonify({
                'success': False,
                'message': f'配置已重载，但同步采集任务失败: {e}',
                'config_diff': diff,
            }), 500

    get_auth_manager().log_operation(
        request.current_user['username'], 'reload_device_config',
        f"重载设备配置: 新增{diff.get('added')}, 移除{diff.get('removed')}, "
        f"采集启动{sync.get('started')}, 停止{sync.get('stopped')}")

    return jsonify({
        'success': True,
        'message': (
            f"设备配置已重载：新增 {len(diff.get('added') or [])} 台，"
            f"移除 {len(diff.get('removed') or [])} 台；"
            f"采集任务启动 {len(sync.get('started') or [])} 个，"
            f"停止 {len(sync.get('stopped') or [])} 个"
        ),
        'config_diff': diff,
        'task_sync': sync,
    })


@devices_bp.route('/devices/<device_id>', methods=['DELETE'])
@_require_engineer
@_serialize_device_config
def delete_device(device_id):
    """删除设备（先验证存在 → 停采集 → 删配置）"""
    # 先检查设备是否存在
    devices = current_app.device_manager.devices
    if device_id not in devices:
        return jsonify({'success': False, 'message': f'设备 {device_id} 不存在'}), 404

    # 停止采集任务
    data_collector = getattr(current_app, 'data_collector', None)
    if data_collector:
        data_collector.remove_device_task(device_id)

    # 删除设备配置
    initializer = _get_simulation_initializer()
    if initializer is not None:
        result = initializer.remove_device(device_id)
        if result and result.get('success'):
            get_auth_manager().log_operation(
                request.current_user['username'], 'delete_device', f"删除设备: {device_id}")
            # round 310：删掉之后必须清各模块的按设备状态
            _forget_device_everywhere(device_id)
            # round 360：**还要通知设备生命周期监听器**。
            # `run.py` 早就 `add_device_remove_listener()` 注册了一个清理回调
            # （覆盖 data_collector / device_control / alarm_manager / OEE /
            # 能耗 / 振动 / 预测维护 / SPC / **tsdb_adapter**），
            # 但 `notify_device_removed()` 在**生产代码里零调用** ——
            # 监听器从注册那天起就没被触发过，时序库侧的按设备状态从未清理。
            # 两个清理函数内容有重叠，但各自覆盖的模块不完全一致
            # （`_forget_device_state` 有 tsdb_adapter，`_forget_device_everywhere`
            #   走 current_app 拿不到它）；`forget_device` 都是幂等的，重复调用无害。
            notify_device_removed(device_id)
            return jsonify({'success': True, 'message': f'设备 {device_id} 已删除'})
        # 回退到 device_manager
        success = current_app.device_manager.remove_device(device_id)
    else:
        success = current_app.device_manager.remove_device(device_id)

    if success:
        get_auth_manager().log_operation(
            request.current_user['username'], 'delete_device', f"删除设备: {device_id}")
        _forget_device_everywhere(device_id)
        # round 360：同上一分支 —— 生命周期监听器必须收到通知（见上方注释）
        notify_device_removed(device_id)
        return jsonify({'success': True, 'message': f'设备 {device_id} 已删除'})
    # round 302：删除同样会因落盘失败而回滚（设备被放回内存）。
    # 保持 400（与 add 一致：该返回值也可能是「设备本就不存在」），
    # 但文案要说明「已恢复」——否则运维会以为设备真的删掉了。
    # round 382：落盘失败时 remove_device 会把设备放回配置表，但采集任务
    # 已在上面停掉 —— 不恢复就是“设备在、没人采、无任何告警”。
    if data_collector and device_id in current_app.device_manager.devices:
        if not _start_device_collection(device_id):
            logger.error("设备 %s 删除失败已回滚，但采集任务恢复失败", device_id)
    return jsonify({
        'success': False,
        'persisted': False,
        'message': f'删除设备 {device_id} 失败'
                   '（设备不存在，或配置未能保存、设备已恢复）',
    }), 400


def _control_failure(detail: dict, message: str) -> tuple[int, str]:
    """把 batch_control 的单设备失败结果映射成非 2xx（批D-4）。

    原来 /start、/stop、/connect 无论底层成功与否都回 HTTP 200，
    且丢弃 detail 里的拦截原因 —— 只看 2xx 的 MES/监控会把
    「急停锁死、联锁阻塞、回读不一致、设备未连接」一律当成「已停机/已启动」。
    """
    if not isinstance(detail, dict):
        detail = {}
    msg = str(message or '')
    if detail.get('blocked_by') or ('急停' in msg) or ('联锁' in msg):
        return 409, 'estop_or_interlock'
    if ('未连接' in msg) or ('客户端不存在' in msg):
        return 503, 'device_unavailable'
    return 502, 'write_failed'


@devices_bp.route('/devices/<device_id>/connect', methods=['POST'])
@_require_engineer
def connect_device(device_id):
    """连接设备"""
    device_manager = current_app.device_manager
    config = device_manager.devices.get(device_id)
    if not config:
        return jsonify({'success': False, 'message': f'设备 {device_id} 不存在'}), 404

    result = device_manager.connect_device(device_id)
    if not result:
        # 批D-4：连接失败不能回 200 —— 调用方会当成「设备已在线」。
        return jsonify({
            'success': False,
            'message': f'设备 {device_id} 连接失败',
            'error_code': 'connect_failed',
        }), 502
    username = getattr(request, 'current_user', {}).get('username', 'system')
    get_auth_manager().log_operation(username, 'connect_device', f'连接设备: {device_id}')
    return jsonify({'success': True, 'message': f'设备 {device_id} 连接成功'})


@devices_bp.route('/devices/<device_id>/disconnect', methods=['POST'])
@_require_engineer
def disconnect_device(device_id):
    """断开设备连接"""
    device_manager = current_app.device_manager
    config = device_manager.devices.get(device_id)
    if not config:
        return jsonify({'success': False, 'message': f'设备 {device_id} 不存在'}), 404

    try:
        device_manager.disconnect_device(device_id)
    except Exception as e:      # noqa: BLE001
        logger.error("设备 %s 断开连接失败: %s", device_id, e)
        return jsonify({'success': False,
                        'message': f'设备 {device_id} 断开失败: {e}'}), 500
    username = getattr(request, 'current_user', {}).get('username', 'system')
    get_auth_manager().log_operation(username, 'disconnect_device', f'断开设备: {device_id}')
    return jsonify({'success': True, 'message': f'设备 {device_id} 已断开'})


@devices_bp.route('/devices/<device_id>/stop', methods=['POST'])
@_require_engineer
def stop_device(device_id):
    """停止设备（仅 mechanical 类型有效）"""
    device_manager = current_app.device_manager
    config = device_manager.devices.get(device_id)
    if not config:
        return api_error(f'设备 {device_id} 不存在', 404)

    from 采集层.interfaces import IDeviceManager
    category = IDeviceManager.get_device_category(config)
    if category != 'mechanical':
        return api_error(f'{category} 类型设备不支持启停操作')

    # round 341：**改走安全层**，不再直接调 device_manager.stop_device。
    #
    # 原来这两个端点（/start /stop）绕过的是整个安全层：
    # 急停期间仍能停设备、联锁触发时仍能启动、写失败/成功都没有回读验证、
    # 审计只记「设备停止」（不记点位与结果）。
    # 而 /api/control/* 走的是 device_control.write_with_verification，
    # 同一件事两条路、闸门数量不同 —— 挑少的那条就绕过去了。
    #
    # 现在统一走 batch_control（单设备就是长度为 1 的批量）：
    # 急停拦截、联锁拦截、点位类型严格、审计、部分成功语义全部继承。
    device_control = getattr(current_app, 'device_control', None)
    if device_control is None:
        return api_error('安全模块不可用，已拒绝启停（无法执行急停/联锁校验）', 503)

    operator = request.current_user.get('username', 'system')
    outcome = device_control.batch_control('stop', operator, [device_id])
    detail = (outcome.get('results') or {}).get(device_id) or {}
    success = bool(detail.get('success'))
    message = detail.get('message') or outcome.get('message') or (
        f'设备 {device_id} 已停止' if success else f'设备 {device_id} 停止失败')
    if success:
        return jsonify({'success': success, 'message': message})
    # 批D-4：急停/联锁拦截 → 409，设备不可用 → 503，写入或回读失败 → 502
    status, error_code = _control_failure(detail, message)
    return jsonify({'success': False, 'message': message,
                    'error_code': error_code}), status


@devices_bp.route('/devices/<device_id>/start', methods=['POST'])
@_require_engineer
def start_device(device_id):
    """启动设备"""
    device_manager = current_app.device_manager
    config = device_manager.devices.get(device_id)
    if not config:
        return api_error(f'设备 {device_id} 不存在', 404)

    from 采集层.interfaces import IDeviceManager
    category = IDeviceManager.get_device_category(config)
    if category != 'mechanical':
        return jsonify({'success': False, 'message': f'{category} 类型设备不支持启停操作'}), 400

    # 同 stop：统一走安全层（见上方注释）
    device_control = getattr(current_app, 'device_control', None)
    if device_control is None:
        return api_error('安全模块不可用，已拒绝启停（无法执行急停/联锁校验）', 503)

    operator = request.current_user.get('username', 'system')
    outcome = device_control.batch_control('start', operator, [device_id])
    detail = (outcome.get('results') or {}).get(device_id) or {}
    success = bool(detail.get('success'))
    message = detail.get('message') or outcome.get('message') or (
        f'设备 {device_id} 已启动' if success else f'设备 {device_id} 启动失败')
    if success:
        return jsonify({'success': success, 'message': message})
    # 批D-4：同 /stop，失败必须是明确非 2xx
    status, error_code = _control_failure(detail, message)
    return jsonify({'success': False, 'message': message,
                    'error_code': error_code}), status


def _start_device_collection(device_id: str) -> bool:
    """为已添加的设备启动采集任务

    Returns:
        bool: 采集任务是否**真的挂上了**。

    round 308：这是 `DataCollector.start_device_task()` 的**平行调用点**
    （另一个在 `DataCollector.sync_device_tasks()`）。原来返回值被丢弃 ——
    添加设备后采集没起来，接口照样回"设备已添加"，界面上一台设备
    **永远没有数据**，看起来像设备坏了，实际是没人拉它。
    """
    data_collector = getattr(current_app, 'data_collector', None)
    if not data_collector:
        # 采集器未装配（单测 / 纯配置管理场景）—— 不是失败
        return True
    device_config = current_app.device_manager.get_all_devices().get(device_id)
    if not device_config:
        logger.error("设备 %s 已添加但不在配置表中，无法启动采集", device_id)
        return False
    if not device_config.get('enabled', True):
        # 禁用的设备**本来就不该采集**：`start_device_task` 对它返回 False
        # 是设计行为。这里直接判成功，避免调用方把"没启动"当成故障
        # （add_device 曾因此对禁用设备回 500「采集任务未启动」）。
        logger.info("设备 %s 为 enabled=false，按设计不启动采集", device_id)
        return True
    if not data_collector.start_device_task(device_id, device_config):
        logger.error("设备 %s 已添加，但**采集任务启动失败**（该设备不会产生数据）",
                     device_id)
        return False
    return True


#: 设备被删除后必须清掉「按 device_id 索引的运行时状态」的模块。
#: 这里用属性名而不是直接 import —— 模块可能未装配（单测 / 精简部署）。
_FORGET_DEVICE_HOLDERS = (
    'data_collector',       # 采集层：失败计数 / 间隔 / 断路器状态
    'device_control',       # 安全联锁：健康状态 / 通信失败计数 / 写锁
    'alarm_manager',        # 报警层（round 356）：已触发标记 / 旁路 / 冷却 / 升级跟踪
    'oee_calculator',       # OEE：产量 / 班次 / 理论产能
    'energy_manager',       # 能耗：实时功率 / kWh 差分基准 / 能耗基线
    'vibration_analyzer',   # 振动：波形缓冲 / 评分 / 采样率
    'mqtt_subscriber',      # 网关订阅端：遥测/状态缓存
    'predictive_maintenance',
    'spc_analyzer',
)


def _forget_device_everywhere(device_id: str) -> dict:
    """设备**真的删掉之后**，清掉各模块里按 device_id 索引的运行时状态。

    Returns:
        dict: `{模块属性名: True/False/异常文本}`，只含"确实有该设备状态"的模块。

    为什么必须做（round 310）：`device_manager.remove_device()` 只删配置表与
    客户端，而智能层/网关里十几个容器都以 `device_id` 为 key、**没有任何删除点**。
    设备删掉后：

    * 报表里继续出现这台不存在的设备（OEE / 能耗 / 振动 / 遥测缓存）；
    * **重新添加同名设备会继承旧状态** —— 最硬的是
      `DeviceControlSafety._comm_failures`：删之前连续失败 5 次，
      新设备第一次采样前就被判离线、写操作被拒，重启才恢复。

    与 round 274 修 `DataCollector._device_intervals` 是同一族问题，
    区别是那次只在采集层内部清，这次跨模块统一入口。
    """
    from flask import current_app

    result: dict[str, Any] = {}
    for attr in _FORGET_DEVICE_HOLDERS:
        module = getattr(current_app, attr, None)
        forget = getattr(module, 'forget_device', None)
        if not callable(forget):
            continue
        try:
            if forget(device_id):
                result[attr] = True
        except Exception as e:      # noqa: BLE001 —— 清理失败不许影响删除结果
            result[attr] = f'清理异常: {e}'
            logger.error("清理设备 %s 的 %s 状态失败: %s", device_id, attr, e)
    if result:
        logger.info("设备 %s 已删除，清理了这些模块的运行时状态: %s",
                    device_id, ', '.join(sorted(result)))
    return result


@devices_bp.route('/devices/<device_id>/test', methods=['POST'])
@_require_auth
@_require_engineer
def test_device_connection(device_id):
    """测试设备连接（支持所有协议）"""
    device_manager = current_app.device_manager
    device_config = device_manager.devices.get(device_id)

    if not device_config:
        return jsonify({'success': False, 'message': f'设备 {device_id} 不存在'}), 404

    protocol = device_config.get('protocol', 'modbus_tcp')

    if is_simulator_edition() and protocol == 'custom':
        return _simulator_forbidden_response(
            '模拟版不允许发起外部硬件/自定义协议连接测试，请使用真实版（SmartSCADA-Real）'
        )

    sim_mode = True if is_simulator_edition() else device_manager.simulation_mode
    test_client = None
    try:
        test_client = _create_test_client(device_config, sim_mode)
        if test_client is None:
            return jsonify({'success': False, 'message': f'不支持的协议: {protocol}'}), 400

        connected = test_client.connect()
        if not connected:
            # 状态码必须跟着 success 走：这是全仓库扫出来**唯一**一处
            # 「success:false 却回 200」的接口（见 tools/audit_false_success.py，
            # 按括号配对精确判定 278 个 jsonify 调用后剩这一处）。
            # 前端 `apiRequest` 只看 `response.ok`，200 会被当成"测试通过"。
            return jsonify({
                'success': False,
                'message': f'连接失败（协议: {protocol}）',
                'protocol': protocol,
                'endpoint': device_config.get('host', device_config.get('endpoint', ''))
            }), 400

        # 读取示例数据
        sample = {}
        if protocol in ('modbus_tcp', 'modbus_rtu'):
            registers = device_config.get('registers', [])
            if registers:
                reg = registers[0]
                result = test_client.read_holding_registers(reg['address'], reg.get('length', 1))
                if result is not None:
                    sample = {'register': reg['name'], 'value': result, 'unit': reg.get('unit', '')}
        elif protocol == 'opcua':
            latest = test_client.get_latest_data()
            if latest:
                name, ldata = list(latest.items())[0]
                sample = {'node': name, 'value': ldata.get('value'), 'unit': ldata.get('unit', '')}
        elif protocol == 'rest':
            for ep in device_config.get('endpoints', []):
                value = test_client.read_endpoint(ep)
                if value is not None:
                    sample = {'endpoint': ep.get('name'), 'value': value, 'unit': ep.get('unit', '')}
                    break
        elif protocol == 'mqtt':
            pass

        return jsonify({
            'success': True, 'message': f'连接成功（协议: {protocol}）',
            'protocol': protocol, 'sample_data': sample
        })
    except Exception as e:
        logger.error(f"连接测试失败: {e}", exc_info=True)
        return jsonify({
            'success': False,
            'message': f'连接测试失败（协议: {protocol}），请检查设备配置与网络',
            'protocol': protocol,
            'error': str(e),
        }), 500
    finally:
        # round 382：mc/fins/custom、connect 返回 False、读取异常 —— 所有路径
        # 都必须在 finally 关闭，否则测试连接会泄漏 socket/订阅。
        if test_client is not None:
            try:
                test_client.disconnect()
            except Exception as e:      # noqa: BLE001
                logger.warning("测试连接后关闭客户端失败: %s", e)


@devices_bp.route('/devices/protocols', methods=['GET'])
@_require_auth
def get_supported_protocols():
    """获取系统支持的协议列表"""
    protocols = [
        {'id': 'modbus_tcp', 'name': 'Modbus TCP', 'description': '工业以太网标准协议，适用于PLC/仪表/传感器', 'default_port': 502, 'requires': ['host', 'port', 'slave_id', 'registers']},
        {'id': 'modbus_rtu', 'name': 'Modbus RTU', 'description': '串口通信协议，适用于传统工业设备', 'default_port': None, 'requires': ['serial_port', 'baudrate', 'slave_id', 'registers']},
        {'id': 'opcua', 'name': 'OPC UA', 'description': '工业4.0标准协议，面向对象，内置安全认证', 'default_port': 4840, 'requires': ['endpoint', 'nodes']},
        {'id': 'mqtt', 'name': 'MQTT', 'description': '物联网消息协议，适合无线传感器和IoT设备', 'default_port': 1883, 'requires': ['host', 'port', 'topics']},
        {'id': 'rest', 'name': 'REST HTTP', 'description': 'HTTP接口，适合智能网关和云平台对接', 'default_port': 80, 'requires': ['base_url', 'endpoints']},
        {'id': 'custom', 'name': '自定义接口', 'description': '声明式 HTTP 适配器：records/points 映射第三方接口，无需改代码', 'default_port': 443, 'requires': ['adapter']},
        {'id': 'mc', 'name': '三菱MC协议', 'description': '三菱PLC SLMP/3E帧协议，适用于FX5U/Q/iQ-R系列', 'default_port': 5000, 'requires': ['host', 'port', 'registers']},
        {'id': 'fins', 'name': '欧姆龙FINS', 'description': '欧姆龙PLC FINS/TCP协议，适用于NJ/NX/CJ系列', 'default_port': 9600, 'requires': ['host', 'port', 'registers']},
    ]
    return jsonify({'protocols': protocols, 'summary': current_app.device_manager.get_protocol_summary()})


@devices_bp.route('/devices/<device_id>/behavior', methods=['GET'])
@_require_auth
def get_device_behavior(device_id):
    """获取设备行为模拟状态（增强版模拟专用）"""
    device_manager = current_app.device_manager
    client = device_manager.get_client(device_id)
    
    if not client:
        return api_error(f'设备 {device_id} 不存在或未连接', 404)

    # 检查是否是增强版模拟客户端
    if hasattr(client, 'behavior_simulator'):
        simulator = client.behavior_simulator
        return jsonify({
            'device_id': device_id,
            'state': simulator.state.name,
            'state_value': simulator.state.value,
            'health_score': round(simulator.health.overall_score, 1),
            'health_details': {
                'mechanical': round(simulator.health.mechanical_health, 1),
                'electrical': round(simulator.health.electrical_health, 1),
                'thermal': round(simulator.health.thermal_health, 1),
                'vibration': round(simulator.health.vibration_health, 1)
            },
            'active_fault': simulator.active_fault.value,
            'fault_severity': round(simulator.fault_severity, 2),
            'operating_hours': round(simulator.health.operating_hours, 2),
            'stats': simulator.stats
        })
    else:
        return jsonify({
            'device_id': device_id,
            'message': '该设备未使用增强版模拟',
            'connected': getattr(client, 'connected', False)
        })


@devices_bp.route('/devices/<device_id>/inject-fault', methods=['POST'])
@_require_engineer
def inject_device_fault(device_id):
    """注入设备故障（测试用）"""
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not data:
        return api_error('请提供故障配置（JSON 对象）')

    fault_type = data.get('fault_type', 'sensor_drift')
    severity = data.get('severity', 0.5)
    if isinstance(severity, bool) or not isinstance(severity, (int, float)):
        return api_error('severity 必须是 0~1 之间的数值', 400)
    severity = float(severity)
    if not 0.0 <= severity <= 1.0:
        return api_error('severity 必须在 0~1 之间', 400)

    device_manager = current_app.device_manager

    if not device_manager.simulation_mode:
        return api_error('故障注入仅在模拟模式下可用', 403)

    client = device_manager.get_client(device_id)

    if not client:
        return api_error(f'设备 {device_id} 不存在或未连接', 404)

    # 检查是否是增强版模拟客户端
    if hasattr(client, 'inject_fault'):
        from 采集层.device_behavior_simulator import FaultType
        
        # 映射故障类型
        fault_map = {
            'sensor_drift': FaultType.SENSOR_DRIFT,
            'overheating': FaultType.OVERHEATING,
            'pressure_leak': FaultType.PRESSURE_LEAK,
            'motor_wear': FaultType.MOTOR_WEAR,
            'communication': FaultType.COMMUNICATION,
            'power_fluctuation': FaultType.POWER_FLUCTUATION
        }
        
        fault = fault_map.get(fault_type)
        if not fault:
            return api_error(f'不支持的故障类型: {fault_type}')

        client.inject_fault(fault, severity)

        get_auth_manager().log_operation(
            request.current_user['username'], 'inject_fault',
            f"注入故障: {device_id} - {fault_type} (严重度: {severity})")

        return jsonify({
            'success': True,
            'message': f'已注入故障: {fault_type}',
            'device_id': device_id,
            'fault_type': fault_type,
            'severity': severity
        })
    else:
        return api_error('该设备不支持故障注入')


@devices_bp.route('/devices/<device_id>/force-state', methods=['POST'])
@_require_engineer
def force_device_state(device_id):
    """强制设置设备状态（测试用）"""
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not data:
        return api_error('请提供状态配置（JSON 对象）')
    
    state_name = data.get('state', 'RUNNING')
    
    device_manager = current_app.device_manager

    if not device_manager.simulation_mode:
        return api_error('状态强制设置仅在模拟模式下可用', 403)

    client = device_manager.get_client(device_id)

    if not client:
        return api_error(f'设备 {device_id} 不存在或未连接', 404)

    # 检查是否是增强版模拟客户端
    if hasattr(client, 'force_state'):
        from 采集层.device_behavior_simulator import DeviceState

        # 映射状态
        state_map = {
            'STOPPED': DeviceState.STOPPED,
            'IDLE': DeviceState.IDLE,
            'RUNNING': DeviceState.RUNNING,
            'FAULT': DeviceState.FAULT,
            'MAINTENANCE': DeviceState.MAINTENANCE,
            'SETUP': DeviceState.SETUP
        }

        state = state_map.get(state_name)
        if not state:
            return api_error(f'不支持的状态: {state_name}')

        client.force_state(state)

        get_auth_manager().log_operation(
            request.current_user['username'], 'force_state',
            f"强制状态: {device_id} → {state_name}")

        return jsonify({
            'success': True,
            'message': f'已设置状态: {state_name}',
            'device_id': device_id,
            'state': state_name
        })
    else:
        return api_error('该设备不支持状态强制设置')


@devices_bp.route('/devices/templates', methods=['GET'])
@_require_auth
def get_device_templates():
    """获取设备模板列表"""
    templates = list(BUILTIN_DEVICE_TEMPLATES)

    # 工厂自定义模板（配置/device_template_library.yaml）合并进来。
    # 模板库整份写坏时回落内置列表，错误只体现在 template_error 上 ——
    # 设备页至少还能用内置模板加设备，不能 500。
    custom: list[dict[str, Any]] = []
    template_error: str | None = None
    try:
        custom = load_custom_templates()
    except (ValueError, OSError) as exc:
        template_error = str(exc)
        logger.error('自定义设备模板库不可用，已回落内置模板: %s', exc)

    payload: dict[str, Any] = {
        'templates': merge_templates(templates, custom),
        'custom_count': len(custom),
    }
    if template_error:
        payload['template_error'] = template_error
    return jsonify(payload)


# ==================== 内部辅助函数 ====================

def _validate_protocol_fields(protocol: str, data: dict[str, Any]):
    """验证协议必填字段，失败抛异常"""
    # round 378：设备模型元数据（所有协议通用）
    autonomy = data.get('autonomy')
    if autonomy is not None and str(autonomy).lower() not in (
            'manual', 'supervised', 'automatic', 'hitl', 'hotl', 'hootl'):
        raise ValueError(f'非法 autonomy: {autonomy!r}'
                         '（允许 manual/supervised/automatic 或 hitl/hotl/hootl）')
    device_class = data.get('device_class')
    if device_class is not None and device_class not in (
            'sensor', 'actuator', 'drive', 'meter', 'plc', 'relay', 'hmi', 'other'):
        raise ValueError(f'非法 device_class: {device_class!r}')
    if data.get('electrical') is not None and not isinstance(data['electrical'], dict):
        raise ValueError('electrical 必须是对象（铭牌参数）')
    # 批D-5：三分类是 E-STOP 的唯一依据，必须校验 ——
    # 原来这里不校验，`device_category: "Mechanical"`（大小写错）或
    # `null` 都能落盘；落盘后 get_device_category() 只能按关键词猜，
    # 猜成 instrument 的机械执行机构在急停时会被**跳过**。
    category = data.get('device_category')
    if category is not None and category not in ('mechanical', 'instrument', 'safety'):
        raise ValueError(
            f'非法 device_category: {category!r}'
            '（只允许 mechanical/instrument/safety）')

    if protocol == 'modbus_tcp':
        for field in ('host', 'port'):
            if field not in data:
                raise ValueError(f'Modbus设备缺少必填字段: {field}')
        _validate_port(data['port'])
    elif protocol == 'modbus_rtu':
        if not (data.get('serial_port') or data.get('host')):
            raise ValueError('Modbus RTU设备缺少必填字段: serial_port/host')
        if 'port' in data and data['port'] is not None:
            _validate_port(data['port'])
    elif protocol == 'opcua':
        if 'endpoint' not in data:
            raise ValueError('OPC UA设备缺少必填字段: endpoint')
        if not data.get('nodes'):
            raise ValueError('OPC UA设备缺少节点配置')
    elif protocol == 'mqtt':
        for field in ('host', 'port'):
            if field not in data:
                raise ValueError(f'MQTT设备缺少必填字段: {field}')
        _validate_port(data['port'])
        if not data.get('topics'):
            raise ValueError('MQTT设备缺少主题配置')
    elif protocol == 'rest':
        if 'base_url' not in data:
            raise ValueError('REST设备缺少必填字段: base_url')
        if not data.get('endpoints'):
            raise ValueError('REST设备缺少端点配置')
    elif protocol == 'custom':
        if not isinstance(data.get('adapter'), dict):
            raise ValueError('自定义接口设备缺少 adapter 配置')
        try:
            AdapterSpec.from_device_config(data)
        except AdapterConfigError as exc:
            raise ValueError(f'自定义接口配置非法: {exc}') from exc
    elif protocol == 'mc':
        for field in ('host', 'port'):
            if field not in data:
                raise ValueError(f'MC协议设备缺少必填字段: {field}')
        _validate_port(data['port'])
    elif protocol == 'fins':
        for field in ('host', 'port'):
            if field not in data:
                raise ValueError(f'FINS协议设备缺少必填字段: {field}')
        _validate_port(data['port'])


def _validate_port(value: Any) -> int:
    """验证 TCP/MQTT 等协议端口处于合法范围。

    ⚠️ 走 `to_int` 而不是裸 `int()`：`{"port": 1e400}` 在 JSON 里会被解析成
    `inf`，`int(inf)` 抛 **OverflowError**（不在 `(TypeError, ValueError)` 里）
    → 漏成 500。`{"port": NaN}` 更糟：`1 <= NaN` 恒为 False，会静默存进去。
    """
    try:
        port = to_int(value, 'port')
    except ValueError as exc:
        raise ValueError('端口必须是整数') from exc
    if not 1 <= port <= 65535:
        raise ValueError('端口范围必须是1到65535')
    return port


def _build_device_config(protocol: str, data: dict[str, Any]) -> dict[str, Any]:
    """根据协议类型构建设备配置字典"""
    config = {
        'id': data['id'],
        'name': data['name'],
        'description': data.get('description', ''),
        'protocol': protocol,
        # 批D-5：`data.get('device_category', 'instrument')` 在显式传 null 时
        # 返回 None（默认值只在**缺键**时生效），null 会原样落盘，
        # 后续分类退化成关键词猜测 —— 换成 `or` 保证落盘值合法。
        'device_category': data.get('device_category') or 'instrument',
        # round 378：面向任意电气设备的元数据（可选）
        'device_class': data.get('device_class', 'other'),
        'electrical': data.get('electrical') or {},
        'autonomy': data.get('autonomy', 'automatic'),
        # POST 与 PUT 口径一致：字符串 "false" 不能被当成启用
        'enabled': (data.get('enabled', True)
                    if not isinstance(data.get('enabled', True), str)
                    else data.get('enabled', True).strip().lower()
                    not in ('false', '0', 'no', 'off', 'disabled', 'n', '')),
        'collection_interval': safe_int(
            data.get('collection_interval', 5), 'collection_interval')
    }
    if not 1 <= config['collection_interval'] <= 3600:
        raise ValueError('collection_interval 必须在 1~3600 秒之间')

    if protocol == 'modbus_tcp':
        config['host'] = data['host']
        config['port'] = safe_int(data['port'], 'port')
        config['slave_id'] = safe_int(data.get('slave_id', 1), 'slave_id')
        config['registers'] = data.get('registers', [])
    elif protocol == 'modbus_rtu':
        serial_port = data.get('serial_port') or data.get('host', '/dev/ttyUSB0')
        config['serial_port'] = serial_port
        if 'host' in data:
            config['host'] = data['host']
        if 'port' in data and data['port'] is not None:
            config['port'] = safe_int(data['port'], 'port')
        config['slave_id'] = safe_int(data.get('slave_id', 1), 'slave_id')
        config['baudrate'] = safe_int(data.get('baudrate', 9600), 'baudrate')
        if 'parity' in data:
            config['parity'] = data['parity']
        if 'stopbits' in data and data['stopbits'] is not None:
            config['stopbits'] = safe_int(data['stopbits'], 'stopbits')
        if 'bytesize' in data and data['bytesize'] is not None:
            config['bytesize'] = safe_int(data['bytesize'], 'bytesize')
        config['registers'] = data.get('registers', [])
    elif protocol == 'opcua':
        config['endpoint'] = data['endpoint']
        config['security_mode'] = data.get('security_mode', 'None')
        if data.get('username'):
            config['username'] = data['username']
            config['password'] = data.get('password', '')
        config['nodes'] = data['nodes']
    elif protocol == 'mqtt':
        config['host'] = data['host']
        config['port'] = safe_int(data['port'], 'port')
        if data.get('username'):
            config['username'] = data['username']
            config['password'] = data.get('password', '')
        config['topics'] = data['topics']
    elif protocol == 'custom':
        # round 375：声明式适配器。`poll_interval` 同时决定客户端轮询周期；
        # 没填时跟随采集周期，避免"采集每 5s 拉一次缓存、缓存却 60s 才更新"。
        config['adapter'] = data['adapter']
        # 轮询周期允许写在 adapter 段（与 spec 一致），也兼容设备级字段。
        _adapter = data.get('adapter') or {}
        config['poll_interval'] = safe_int(
            data.get('poll_interval',
                     _adapter.get('poll_interval',
                                  data.get('collection_interval', 5))),
            'poll_interval')
    elif protocol == 'rest':
        config['base_url'] = data['base_url']
        config['poll_interval'] = safe_int(data.get('poll_interval', 10), 'poll_interval')
        auth_type = data.get('auth_type', 'none')
        if auth_type != 'none':
            config['auth_type'] = auth_type
            if auth_type in ('bearer', 'api_key'):
                config['auth_token'] = data.get('auth_token', '')
            elif auth_type == 'basic':
                config['auth_username'] = data.get('auth_username', '')
                config['auth_password'] = data.get('auth_password', '')
        config['endpoints'] = data['endpoints']
    elif protocol == 'mc':
        config['host'] = data['host']
        config['port'] = safe_int(data['port'], 'port')
        config['network'] = safe_int(data.get('network', 0), 'network')
        config['pc'] = safe_int(data.get('pc', 0xFF), 'pc')
        config['registers'] = data.get('registers', [])
    elif protocol == 'fins':
        config['host'] = data['host']
        config['port'] = safe_int(data['port'], 'port')
        config['registers'] = data.get('registers', [])

    return config


def _update_protocol_fields(protocol: str, device_config: dict[str, Any], data: dict[str, Any]):
    """更新协议专属字段"""
    _int_keys_map = {
        'modbus_tcp': ('port', 'slave_id'),
        'modbus_rtu': ('port', 'slave_id', 'baudrate', 'stopbits', 'bytesize'),
        'mqtt': ('port',),
        'rest': ('poll_interval',),
        'mc': ('port', 'network', 'pc'),
        'fins': ('port',),
    }
    int_keys = _int_keys_map.get(protocol, ())

    if protocol == 'modbus_tcp':
        fields = ('host', 'port', 'slave_id', 'registers')
    elif protocol == 'modbus_rtu':
        fields = ('host', 'serial_port', 'port', 'slave_id', 'registers', 'baudrate',
                  'parity', 'stopbits', 'bytesize')
    elif protocol == 'opcua':
        fields = ('endpoint', 'security_mode', 'username', 'password', 'nodes')
    elif protocol == 'mqtt':
        fields = ('host', 'port', 'username', 'password', 'topics')
    elif protocol == 'custom':
        fields = ('adapter', 'poll_interval')
    elif protocol == 'rest':
        fields = ('base_url', 'poll_interval', 'auth_type', 'auth_token', 'auth_username', 'auth_password', 'endpoints')
    elif protocol == 'mc':
        fields = ('host', 'port', 'network', 'pc', 'registers')
    elif protocol == 'fins':
        fields = ('host', 'port', 'registers')
    else:
        return

    for key in fields:
        if key in data:
            if key == 'port':
                device_config[key] = _validate_port(data[key])
            elif key in int_keys:
                device_config[key] = safe_int(data[key], key)
            else:
                device_config[key] = data[key]

    # round 375：改完立即校验适配器规格，别等下一次连接才报错。
    if protocol == 'custom':
        try:
            AdapterSpec.from_device_config(device_config)
        except AdapterConfigError as exc:
            raise ValueError(f'自定义接口配置非法: {exc}') from exc


# ==================== 模拟设备预设API ====================

def _create_test_client(config: dict, simulation_mode: bool):
    """创建连接测试用协议客户端（委托 采集层._manager_common.build_protocol_client）。"""
    return build_protocol_client(
        config,
        simulation_mode=simulation_mode,
        use_enhanced=True,
    )


def _get_simulation_initializer():
    """安全获取SimulationInitializer实例"""
    try:
        return getattr(current_app, 'simulation_initializer', None)
    except Exception as e:      # noqa: BLE001 —— 装配异常不能被伪装成「未加载」
        logger.error("读取 simulation_initializer 失败: %s", e, exc_info=True)
        return None


@devices_bp.route('/devices/presets', methods=['GET'])
@_require_auth
def get_simulation_presets():
    """获取所有模拟设备预设列表"""
    initializer = _get_simulation_initializer()
    if initializer is None:
        return jsonify({'success': False, 'message': '模拟初始化器未加载'}), 500

    presets = initializer.get_presets()
    categories = initializer.get_preset_categories()
    return jsonify({'success': True, 'presets': presets, 'categories': categories})


@devices_bp.route('/devices/presets/<preset_id>', methods=['GET'])
@_require_auth
def get_preset_detail(preset_id):
    """获取单个预设详情"""
    initializer = _get_simulation_initializer()
    if initializer is None:
        return jsonify({'success': False, 'message': '模拟初始化器未加载'}), 500

    preset = initializer.get_preset_detail(preset_id)
    if preset is None:
        return jsonify({'success': False, 'message': f'预设 {preset_id} 不存在'}), 404

    return jsonify({'success': True, 'preset': preset})


@devices_bp.route('/devices/presets/add', methods=['POST'])
@_require_engineer
@_serialize_device_config
def add_preset_device():
    """一键添加预设设备"""
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not data:
        return jsonify({'success': False,
                        'message': '请提供预设配置（JSON 对象）'}), 400

    preset_id = data.get('preset_id')
    if not preset_id:
        return jsonify({'success': False, 'message': '缺少 preset_id'}), 400

    custom_device_id = data.get('device_id')  # 可选

    initializer = _get_simulation_initializer()
    if initializer is None:
        return jsonify({'success': False, 'message': '模拟初始化器未加载'}), 500

    result = initializer.add_preset_device(preset_id, custom_device_id)
    if result['success']:
        get_auth_manager().log_operation(
            request.current_user['username'], 'add_preset',
            f"添加预设设备: {preset_id} -> {result.get('device_id', '')}")
        # 启动采集
        # round 309：**返回值不能丢**（这是上一轮 round 308 留下的半成品 ——
        # `_start_device_collection()` 改成返回 bool 了，但三个调用点还在当语句调）。
        # 采集没起来时接口仍回 `success: true`「已添加」，
        # 界面上一台设备**永远没有数据**，看起来像设备坏了，实际是没人拉它。
        started = _start_device_collection(result.get('device_id', ''))
        result['collection_started'] = started
        if not started:
            result['message'] = (
                f"{result.get('message', '设备已添加')}"
                '（**采集任务未启动**：设备已写入配置，但不会产生数据，请检查采集器状态）')
            # round 369：配置写进去了但采集没起来，不能回 200「已添加」
            result['success'] = False
            return jsonify(result), 500
        return jsonify(result)

    # round 369：**失败不能回 200**。预设不存在 / 落盘失败时原来直接
    # `jsonify(result)`，调用方只看状态码会以为设备加上了。
    return jsonify(result), 400


@devices_bp.route('/devices/presets/batch-add', methods=['POST'])
@_require_engineer
@_serialize_device_config
def batch_add_presets():
    """批量添加预设设备"""
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not data:
        return jsonify({'success': False,
                        'message': '请提供预设列表（JSON 对象）'}), 400

    preset_ids = data.get('preset_ids', [])
    if not isinstance(preset_ids, list) or not preset_ids:
        return jsonify({'success': False,
                        'message': '缺少 preset_ids（必须是数组）'}), 400

    initializer = _get_simulation_initializer()
    if initializer is None:
        return jsonify({'success': False, 'message': '模拟初始化器未加载'}), 500

    result = initializer.add_preset_batch(preset_ids)
    if result.get('success'):
        get_auth_manager().log_operation(
            request.current_user['username'], 'batch_add_presets',
            f"批量添加预设: {preset_ids}")
        # 批D-6：逐条汇总「添加」本身的失败。
        # add_preset_batch 的 success 是 `success_count > 0` —— 10 台里成功 8 台
        # 也回 True，接口于是回 200 + success:true，前端提示"全部成功"。
        add_failed = [r for r in result.get('results', []) if not r.get('success')]
        if add_failed:
            result['add_failed'] = add_failed
            result['success'] = False
            names = '、'.join(str(r.get('device_id') or r.get('message') or '?')[:40]
                              for r in add_failed)
            result['message'] = (
                f"{result.get('message', '')}；其中 {len(add_failed)} 台**添加失败**（{names}）")
        # 启动所有成功添加的设备的采集
        # round 309：逐台收集启动结果 —— 批量添加最容易掩盖"添加成功但采集没起"
        failed = []
        for r in result.get('results', []):
            if r.get('success') and r.get('device_id'):
                if not _start_device_collection(r['device_id']):
                    failed.append(r['device_id'])
        result['collection_failed'] = failed
        if failed:
            result['message'] = (
                f"{result.get('message', '')}；其中 {len(failed)} 台**采集任务未启动**"
                f"（{', '.join(failed)}）：配置已写入，但不会产生数据")
            result['success'] = False
            return jsonify(result), 500
        if add_failed:
            # 半失败（部分预设没加上）：207 明确"部分完成"，不能回 200 全成功
            return jsonify(result), 207
        return jsonify(result)
    # round 369：整体失败（预设不存在 / 落盘失败）必须回 4xx/5xx
    return jsonify(result), 400


@devices_bp.route('/devices/presets/add-all', methods=['POST'])
@_require_engineer
@_serialize_device_config
def add_all_presets():
    """一键添加全部预设设备"""
    initializer = _get_simulation_initializer()
    if initializer is None:
        return jsonify({'success': False, 'message': '模拟初始化器未加载'}), 500

    presets = getattr(initializer, 'presets', [])
    if not presets:
        return jsonify({'success': False, 'message': '没有可用的预设设备配置，请检查 simulation_presets.yaml 文件'}), 400

    all_preset_ids = [p.get('id') for p in presets
                      if isinstance(p, dict) and p.get('id')]
    if not all_preset_ids:
        return jsonify({'success': False,
                        'message': '预设配置缺少 id 字段，无法批量添加'}), 400
    result = initializer.add_preset_batch(all_preset_ids)
    if result.get('success'):
        get_auth_manager().log_operation(
            request.current_user['username'], 'add_all_presets',
            f"添加全部预设: {result.get('message', '')}")
        # 批D-6：同 batch_add_presets，先汇总「添加」失败的条目
        add_failed = [r for r in result.get('results', []) if not r.get('success')]
        if add_failed:
            result['add_failed'] = add_failed
            result['success'] = False
            names = '、'.join(str(r.get('device_id') or r.get('message') or '?')[:40]
                              for r in add_failed)
            result['message'] = (
                f"{result.get('message', '')}；其中 {len(add_failed)} 台**添加失败**（{names}）")
        failed = []
        for r in result.get('results', []):
            if r.get('success') and r.get('device_id'):
                if not _start_device_collection(r['device_id']):
                    failed.append(r['device_id'])
        result['collection_failed'] = failed
        if failed:
            result['message'] = (
                f"{result.get('message', '')}；其中 {len(failed)} 台**采集任务未启动**"
                f"（{', '.join(failed)}）：配置已写入，但不会产生数据")
            result['success'] = False
            return jsonify(result), 500
        if add_failed:
            # 半失败：207（部分完成），见 batch_add_presets 处的说明
            return jsonify(result), 207
        return jsonify(result)
    # round 369：整体失败必须回 4xx/5xx
    return jsonify(result), 400
