# -*- coding: utf-8 -*-
"""厂区拓扑图布局计算与关键读数选取（供 api_devices.get_topology 使用）。"""

from __future__ import annotations

import logging
from typing import Any

import yaml

import paths

logger = logging.getLogger(__name__)

_TOPO_NODE_W = 136
_TOPO_NODE_H = 74
_TOPO_GAP_X = 58
_TOPO_GAP_Y = 18
_TOPO_PAD = 30
_TOPO_LAYER_GAP = 34
_TOPO_KEY_VALUE_LIMIT = 2


def load_topology_skeleton() -> dict[str, Any]:
    """读厂区骨架；读不到返回空骨架，避免配置缺失导致拓扑接口 500。"""
    path = paths.resolve_config_file('配置/topology.yaml')
    try:
        data = yaml.safe_load(path.read_text(encoding='utf-8')) or {}
    except (OSError, yaml.YAMLError, UnicodeDecodeError) as exc:
        logger.error('拓扑骨架读取失败（将只按设备配置聚合）: %s — %s', path, exc)
        return {}
    return data if isinstance(data, dict) else {}


def device_points(dev_cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """合并四段点位定义（registers/nodes/topics/endpoints）。"""
    out: list[dict[str, Any]] = []
    for section in ('registers', 'nodes', 'topics', 'endpoints'):
        for p in (dev_cfg.get(section) or []):
            if isinstance(p, dict) and p.get('name'):
                out.append(p)
    return out


def pick_key_values(dev_cfg: dict[str, Any], latest: dict[str, Any],
                    limit: int = _TOPO_KEY_VALUE_LIMIT) -> list[dict[str, Any]]:
    """按工艺量 > 计数 > 状态位优先级筛选最多 ``limit`` 个展示读数。"""
    priority = ('temp', 'pressure', 'flow', 'speed', 'current', 'power',
                'level', 'vibration', 'weight', 'count', 'ratio')
    skip = ('cmd_', 'status', 'state', 'alarm', 'fault', 'self_test')

    def score(p: dict[str, Any]) -> int:
        name = str(p.get('name', '')).lower()
        if any(s in name for s in skip):
            return 999
        for i, kw in enumerate(priority):
            if kw in name:
                return i
        return 500

    picked: list[dict[str, Any]] = []
    for p in sorted(device_points(dev_cfg), key=score):
        name = p.get('name')
        if score(p) >= 999:
            continue
        raw = latest.get(name)
        value = raw.get('value') if isinstance(raw, dict) else raw
        if value is None:
            continue
        picked.append({'name': name, 'value': value, 'unit': p.get('unit', '')})
        if len(picked) >= limit:
            break
    return picked


def status_of(dev_id: str, status_map: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """把设备状态归一为 unknown / stopped / offline / fault / running。"""
    st = status_map.get(dev_id) or {}
    if not st:
        return {'state': 'unknown', 'text': '未知'}
    if st.get('stopped'):
        return {'state': 'stopped', 'text': '停机'}
    if not st.get('connected'):
        return {'state': 'offline', 'text': '离线'}
    if st.get('status') == 'fault':
        return {'state': 'fault', 'text': '故障'}
    return {'state': 'running', 'text': '运行'}


def layout_line(line: dict[str, Any], devices: list[dict[str, Any]],
                status_map: dict[str, dict[str, Any]],
                latest_map: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """计算单条产线的节点坐标与工艺流程连线。"""
    stages = list(line.get('stages') or [])
    controllers = [d for d in devices if d.get('role') == 'controller']
    flow_devices = [d for d in devices if d.get('role') != 'controller']

    by_stage: dict[str, list[dict[str, Any]]] = {s: [] for s in stages}
    orphan: list[dict[str, Any]] = []
    for d in flow_devices:
        st = d.get('stage')
        if st in by_stage:
            by_stage[st].append(d)
        else:
            orphan.append(d)

    if orphan and stages:
        tagged_orphan = []
        for d in orphan:
            dc = dict(d)
            dc['stage_unknown'] = True
            tagged_orphan.append(dc)
        by_stage[stages[-1]].extend(tagged_orphan)

    cols: list[tuple[str, list[dict[str, Any]]]] = [
        (s, by_stage[s]) for s in stages if by_stage[s]
    ]
    if not cols and not controllers:
        return {'id': line.get('id'), 'name': line.get('name'),
                'width': 0, 'height': 0, 'stages': stages,
                'nodes': [], 'edges': [], 'empty': True}

    layer_order = {'equipment': 0, 'instrument': 1}
    for _stage, group in cols:
        group.sort(key=lambda d: (layer_order.get(d.get('role', 'equipment'), 0),
                                  d.get('id', '')))

    max_rows = max((len(g) for _s, g in cols), default=0)
    flow_width = (_TOPO_PAD * 2 + len(cols) * _TOPO_NODE_W
                  + max(0, len(cols) - 1) * _TOPO_GAP_X) if cols else 0
    ctrl_width = (_TOPO_PAD * 2 + len(controllers) * _TOPO_NODE_W
                  + max(0, len(controllers) - 1) * _TOPO_GAP_X) if controllers else 0
    width = max(flow_width, ctrl_width, _TOPO_NODE_W + _TOPO_PAD * 2)

    flow_height = ((_TOPO_PAD * 2 + max_rows * _TOPO_NODE_H
                    + max(0, max_rows - 1) * _TOPO_GAP_Y) if cols else _TOPO_PAD)
    height = flow_height + ((_TOPO_LAYER_GAP + _TOPO_NODE_H) if controllers else 0)

    nodes: list[dict[str, Any]] = []
    for ci, (stage_name, group) in enumerate(cols):
        col_h = len(group) * _TOPO_NODE_H + max(0, len(group) - 1) * _TOPO_GAP_Y
        y0 = _TOPO_PAD + (flow_height - _TOPO_PAD * 2 - col_h) / 2.0
        for ri, d in enumerate(group):
            dev_id = d.get('id')
            nodes.append({
                'device_id': dev_id,
                'name': d.get('name', dev_id),
                'stage': stage_name,
                'stage_unknown': bool(d.get('stage_unknown')),
                'role': d.get('role', 'equipment'),
                'layer': 'process',
                'protocol': d.get('protocol', 'modbus_tcp'),
                'vendor': d.get('vendor', ''),
                'model': d.get('device_model', ''),
                'col': ci,
                'row': ri,
                'x': _TOPO_PAD + ci * (_TOPO_NODE_W + _TOPO_GAP_X),
                'y': round(y0 + ri * (_TOPO_NODE_H + _TOPO_GAP_Y), 1),
                'w': _TOPO_NODE_W,
                'h': _TOPO_NODE_H,
                'status': status_of(dev_id, status_map),
                'key_values': pick_key_values(d, latest_map.get(dev_id) or {}),
            })

    ctrl_y = flow_height + _TOPO_LAYER_GAP
    ctrl_span = max(0.0, width - _TOPO_PAD * 2 - _TOPO_NODE_W)
    for i, d in enumerate(sorted(controllers, key=lambda x: x.get('id', ''))):
        dev_id = d.get('id')
        cx = ((width - _TOPO_NODE_W) / 2.0 if len(controllers) == 1
              else _TOPO_PAD + ctrl_span * i / (len(controllers) - 1))
        nodes.append({
            'device_id': dev_id,
            'name': d.get('name', dev_id),
            'stage': '',
            'role': 'controller',
            'layer': 'control',
            'protocol': d.get('protocol', 'modbus_tcp'),
            'vendor': d.get('vendor', ''),
            'model': d.get('device_model', ''),
            'col': -1,
            'row': i,
            'x': round(cx, 1),
            'y': ctrl_y,
            'w': _TOPO_NODE_W,
            'h': _TOPO_NODE_H,
            'status': status_of(dev_id, status_map),
            'key_values': pick_key_values(d, latest_map.get(dev_id) or {}),
        })

    def _flow(devs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [d for d in devs if d.get('role', 'equipment') == 'equipment']

    edges: list[dict[str, Any]] = []
    if cols:
        prev = _flow(cols[0][1])
        prev_stage = cols[0][0]
        for stage_name, group in cols[1:]:
            cur = _flow(group)
            if prev and cur:
                if len(cur) == 1:
                    pairs = [(u, cur[0]) for u in prev]
                elif len(prev) == 1:
                    pairs = [(prev[0], dn) for dn in cur]
                else:
                    pairs = [(u, cur[min(i, len(cur) - 1)]) for i, u in enumerate(prev)]
                for up, dn in pairs:
                    edges.append({
                        'from': up.get('id'), 'to': dn.get('id'),
                        'from_stage': prev_stage, 'to_stage': stage_name,
                    })
            if cur:
                prev, prev_stage = cur, stage_name

    return {
        'id': line.get('id'),
        'name': line.get('name', line.get('id')),
        'width': width,
        'height': height,
        'stages': [s for s, _g in cols],
        'nodes': nodes,
        'edges': edges,
        'empty': False,
    }
