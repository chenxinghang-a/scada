# -*- coding: utf-8 -*-
"""版本隔离（Simulator / Real / Standard）、模拟版防真设备守卫、真实版强制改密测试。"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import yaml

import core.edition as edition_mod
import paths


@pytest.fixture(autouse=True)
def _reset_edition_state(monkeypatch):
    """每条用例前后复位运行时版本覆盖与环境变量，避免污染其它测试。"""
    edition_mod.set_runtime_edition(None)
    monkeypatch.delenv('SCADA_EDITION', raising=False)
    monkeypatch.setattr(sys, 'argv', ['run.py'])
    yield
    edition_mod.set_runtime_edition(None)


def _build_edition_app(tmp_path: Path, *, simulation_mode: bool, edition: str):
    """构建带真实 Database + AuthManager + DeviceManager 的测试 Flask 应用。"""
    from 存储层.database import Database
    from 采集层.real_device_manager import RealDeviceManager
    from 采集层.simulated_device_manager import SimulatedDeviceManager
    from 报警层.alarm_manager import AlarmManager
    from 报警层.alarm_output import AlarmOutput
    from 报警层.broadcast_system import BroadcastSystem
    from 展示层.routes import create_app

    edition_mod.set_runtime_edition(edition)

    db_file = tmp_path / f'test_{edition}.db'
    database = Database(str(db_file))

    if simulation_mode:
        cfg_path = tmp_path / 'devices_simulated.yaml'
        cfg_path.write_text(
            yaml.safe_dump({
                'devices': [{
                    'id': 'sim_pump_01',
                    'name': '模拟水泵',
                    'protocol': 'modbus_tcp',
                    'host': '127.0.0.1',
                    'port': 502,
                    'slave_id': 1,
                    'enabled': True,
                    'device_category': 'mechanical',
                    'virtual_only': True,
                    'registers': [
                        {'name': 'speed', 'address': 0, 'data_type': 'uint16'},
                    ],
                }]
            }, allow_unicode=True),
            encoding='utf-8',
        )
        device_manager = SimulatedDeviceManager(str(cfg_path))
    else:
        cfg_path = tmp_path / 'devices_real.yaml'
        device_manager = RealDeviceManager(str(cfg_path))

    alarm_manager = AlarmManager(
        database,
        str(Path(__file__).resolve().parent.parent / '配置' / 'alarms.yaml'),
        alarm_output=AlarmOutput({'enabled': False, 'simulation': True}),
        broadcast_system=BroadcastSystem({'enabled': False, 'simulation': True}),
    )
    data_collector = MagicMock()
    data_collector.running = True
    data_collector.tasks = {}
    data_collector.get_stats.return_value = {
        'running': True,
        'queue_size': 0,
        'total_collections': 0,
        'successful_collections': 0,
        'failed_collections': 0,
        'last_collection_time': None,
        'dropped_items': 0,
        'requeued_db_retry': 0,
        'dropped_db_retry': 0,
        'requeue_full_db_retry': 0,
        'protocols_active': {},
    }
    data_collector.start_device_task.return_value = True
    data_collector.sync_device_tasks.return_value = {
        'started': [], 'stopped': [], 'unchanged': [],
    }
    data_collector.get_circuit_breaker_states.return_value = {
        'summary': {'total': 0, 'closed': 0, 'open': 0, 'half_open': 0},
        'devices': {},
    }

    app = create_app(database, device_manager, alarm_manager, data_collector)
    app.config['TESTING'] = True
    return app, database, device_manager, alarm_manager


# ---------------------------------------------------------------------------
# 1. core.edition 解析优先级与锁定判定
# ---------------------------------------------------------------------------

class TestEditionResolution:
    def test_default_edition_is_standard(self, monkeypatch, tmp_path):
        monkeypatch.setattr(paths, 'BASE_DIR', tmp_path)
        monkeypatch.setattr(paths, 'PROJECT_ROOT', tmp_path)
        assert edition_mod.get_edition() == 'standard'
        assert edition_mod.is_simulator_edition() is False
        assert edition_mod.is_real_edition() is False
        assert edition_mod.is_edition_locked() is False

    @pytest.mark.parametrize('raw,expected', [
        ('simulator', 'simulator'),
        ('sim', 'simulator'),
        ('SIM', 'simulator'),
        ('real', 'real'),
        ('prod', 'real'),
        ('STANDARD', 'standard'),
    ])
    def test_env_var_normalization(self, monkeypatch, tmp_path, raw, expected):
        monkeypatch.setattr(paths, 'BASE_DIR', tmp_path)
        monkeypatch.setattr(paths, 'PROJECT_ROOT', tmp_path)
        monkeypatch.setenv('SCADA_EDITION', raw)
        assert edition_mod.get_edition() == expected

    def test_marker_file_fallback(self, monkeypatch, tmp_path):
        internal = tmp_path / '_internal'
        internal.mkdir()
        (internal / 'EDITION').write_text('real\n', encoding='utf-8')
        monkeypatch.setattr(paths, 'BASE_DIR', internal)
        monkeypatch.setattr(paths, 'PROJECT_ROOT', tmp_path)
        assert edition_mod.get_edition() == 'real'
        assert edition_mod.is_real_edition() is True
        assert edition_mod.is_edition_locked() is True

    def test_precedence_runtime_gt_cli_gt_env_gt_marker(self, monkeypatch, tmp_path):
        (tmp_path / 'EDITION').write_text('standard\n', encoding='utf-8')
        monkeypatch.setattr(paths, 'BASE_DIR', tmp_path)
        monkeypatch.setattr(paths, 'PROJECT_ROOT', tmp_path)
        monkeypatch.setenv('SCADA_EDITION', 'simulator')
        assert edition_mod.get_edition() == 'simulator'

        monkeypatch.setattr(sys, 'argv', ['run.py', '--edition', 'real'])
        assert edition_mod.get_edition() == 'real'

        edition_mod.set_runtime_edition('sim')
        assert edition_mod.get_edition() == 'simulator'
        assert edition_mod.is_simulator_edition() is True
        assert edition_mod.is_edition_locked() is True

    def test_parse_cli_edition_supports_equals_and_strict(self):
        assert edition_mod.parse_cli_edition(['--edition=prod']) == 'real'
        assert edition_mod.parse_cli_edition(['--edition', 'sim']) == 'simulator'
        with pytest.raises(ValueError):
            edition_mod.parse_cli_edition(['--edition', 'invalid'], strict=True)
        with pytest.raises(ValueError):
            edition_mod.set_runtime_edition('bogus')


# ---------------------------------------------------------------------------
# 2. run.py 启动隔离行为
# ---------------------------------------------------------------------------

class TestRunStartupEdition:
    def test_simulator_edition_forbids_real_flag(self):
        import run
        with pytest.raises(SystemExit) as exc:
            run._resolve_startup_mode(['--edition', 'simulator', '--real'])
        assert exc.value.code == 1

    def test_simulator_edition_ignores_persisted_false(self, monkeypatch, tmp_path):
        import run
        sys_yaml = tmp_path / 'system.yaml'
        sys_yaml.write_text('system:\n  simulation_mode: false\n', encoding='utf-8')
        monkeypatch.setenv('SCADA_EDITION', 'simulator')
        monkeypatch.setenv('SCADA_CONFIG_DIR', str(tmp_path))
        monkeypatch.setenv('SCADA_DATA_DIR', str(tmp_path))

        ed, sim_live, sim_mode, cfg_path, db_path = run._resolve_startup_mode([])
        assert ed == 'simulator'
        assert sim_live is False
        assert sim_mode is True
        assert cfg_path.endswith('devices_simulated.yaml')
        assert db_path.endswith('scada_simulated.db')

    def test_real_edition_starts_cleanly_when_devices_real_missing(self, monkeypatch, tmp_path):
        import run
        from config import WebConfig
        from 采集层.real_device_manager import RealDeviceManager

        cfg_dir = tmp_path / 'cfg'
        data_dir = tmp_path / 'data'
        monkeypatch.setenv('SCADA_EDITION', 'real')
        monkeypatch.setenv('SCADA_CONFIG_DIR', str(cfg_dir))
        monkeypatch.setenv('SCADA_DATA_DIR', str(data_dir))
        monkeypatch.delenv('SCADA_REAL_PORT', raising=False)
        monkeypatch.delenv('SCADA_PORT', raising=False)

        ed, sim_live, sim_mode, cfg_path, db_path = run._resolve_startup_mode([])
        assert ed == 'real'
        assert sim_live is False
        assert sim_mode is False
        assert Path(cfg_path).is_file()
        assert db_path.endswith('scada_real.db')

        # RealDeviceManager 应以 0 台设备正常初始化，不崩溃
        mgr = RealDeviceManager(cfg_path)
        assert mgr.devices == {}
        assert mgr.simulation_mode is False
        assert run._resolve_listen_port('real', False, WebConfig) == WebConfig.REAL_PORT

    def test_real_edition_honors_scada_port_fallback(self, monkeypatch):
        import run
        from config import WebConfig

        monkeypatch.delenv('SCADA_REAL_PORT', raising=False)
        monkeypatch.setenv('SCADA_PORT', '15001')
        monkeypatch.setattr(WebConfig, 'PORT', 15001)
        assert run._resolve_listen_port('real', False, WebConfig) == 15001

    def test_standard_cli_real_still_fails_closed_when_empty(self, monkeypatch, tmp_path):
        import run
        cfg_dir = tmp_path / 'cfg'
        cfg_dir.mkdir()
        (cfg_dir / 'devices_real.yaml').write_text('devices: []\n', encoding='utf-8')
        monkeypatch.setenv('SCADA_CONFIG_DIR', str(cfg_dir))
        monkeypatch.setenv('SCADA_DATA_DIR', str(tmp_path / 'data'))

        with pytest.raises(SystemExit) as exc:
            run._resolve_startup_mode(['--real'])
        assert exc.value.code == 1


# ---------------------------------------------------------------------------
# 3. 模拟版（Simulator Edition）禁添真设备 & 锁模式
# ---------------------------------------------------------------------------

class TestSimulatorEditionIsolation:
    def test_simulator_blocks_add_device_and_mode_switch_and_hw_edit(self, tmp_path, monkeypatch):
        app, db, dm, am = _build_edition_app(tmp_path, simulation_mode=True, edition='simulator')
        try:
            from 用户层.auth import DEFAULT_ADMIN_PASSWORD
            client = app.test_client()
            login_resp = client.post(
                '/api/auth/login',
                json={'username': 'admin', 'password': DEFAULT_ADMIN_PASSWORD},
            )
            assert login_resp.status_code == 200
            login_data = login_resp.get_json()
            assert login_data['edition'] == 'simulator'
            headers = {'Authorization': f"Bearer {login_data['token']}"}

            # 1. GET /api/auth/verify, /api/system/status, /api/system/simulation-mode, /api/health/status
            verify_data = client.get('/api/auth/verify', headers=headers).get_json()
            assert verify_data['edition'] == 'simulator'
            assert verify_data['user']['must_change_password'] is False

            health_resp = client.get('/api/health/status')
            assert health_resp.status_code == 200
            assert health_resp.get_json()['data']['edition'] == 'simulator'

            status_data = client.get('/api/system/status', headers=headers).get_json()
            assert status_data['edition'] == 'simulator'
            assert status_data['edition_locked'] is True

            mode_data = client.get('/api/system/simulation-mode', headers=headers).get_json()
            assert mode_data['simulation_mode'] is True
            assert mode_data['edition'] == 'simulator'
            assert mode_data['edition_locked'] is True
            assert mode_data['can_switch'] is False

            # 2. POST /api/system/simulation-mode false -> 403 EDITION_LOCKED
            switch_resp = client.post(
                '/api/system/simulation-mode',
                json={'simulation_mode': False},
                headers=headers,
            )
            assert switch_resp.status_code == 403
            switch_json = switch_resp.get_json()
            assert switch_json['success'] is False
            assert switch_json['code'] == 'EDITION_LOCKED'
            assert switch_json['edition'] == 'simulator'
            assert switch_json['persisted'] is False

            # 3. POST /api/devices -> 403 SIMULATOR_NO_REAL_DEVICE
            add_resp = client.post(
                '/api/devices',
                json={
                    'id': 'real_plc_1',
                    'name': '现场PLC',
                    'protocol': 'modbus_tcp',
                    'host': '192.168.1.50',
                    'port': 502,
                },
                headers=headers,
            )
            assert add_resp.status_code == 403
            add_json = add_resp.get_json()
            assert add_json['success'] is False
            assert add_json['code'] == 'SIMULATOR_NO_REAL_DEVICE'
            assert '模拟版不允许添加真实设备' in add_json['error']
            assert 'real_plc_1' not in dm.devices

            # 4. PUT /api/devices/<id> 修改硬件连接目标字段 -> 403 SIMULATOR_NO_REAL_DEVICE
            for field, val in (
                ('host', '192.168.10.20'),
                ('port', 1502),
                ('endpoint', 'opc.tcp://192.168.10.20:4840'),
                ('base_url', 'http://192.168.10.20'),
                ('broker', '192.168.10.20'),
                ('baudrate', 115200),
                ('slave_id', 9),
                ('protocol', 'opcua'),
                ('plc_type', 's7-1500'),
            ):
                put_resp = client.put(
                    '/api/devices/sim_pump_01',
                    json={field: val},
                    headers=headers,
                )
                assert put_resp.status_code == 403, f"expected 403 for {field}"
                assert put_resp.get_json()['code'] == 'SIMULATOR_NO_REAL_DEVICE'

            # 允许修改非连接描述字段
            ok_put = client.put(
                '/api/devices/sim_pump_01',
                json={'name': '模拟水泵-改名'},
                headers=headers,
            )
            assert ok_put.status_code == 200

            # 5. SimulatedDeviceManager.add_device 直接调用守卫
            assert dm.add_device({
                'id': 'direct_hw_1',
                'name': '直连PLC',
                'protocol': 'modbus_tcp',
                'host': '10.0.0.1',
                'port': 502,
            }) is False
            assert 'direct_hw_1' not in dm.devices

            assert dm.add_device({
                'id': 'virtual_sim_1',
                'name': '虚拟设备',
                'protocol': 'modbus_tcp',
                'host': '127.0.0.1',
                'port': 502,
                'virtual_only': True,
            }) is True
            assert 'virtual_sim_1' in dm.devices

            # 6. /test 端点绝不发起真实 TCP/Serial 连接（强制 simulation_mode=True）
            seen_sim_flags = []
            import 展示层.api.api_devices as api_dev_mod
            orig_create = api_dev_mod._create_test_client

            def _spy_create(cfg, sim_mode):
                seen_sim_flags.append(sim_mode)
                return orig_create(cfg, sim_mode)

            monkeypatch.setattr(api_dev_mod, '_create_test_client', _spy_create)
            test_resp = client.post('/api/devices/sim_pump_01/test', headers=headers)
            assert test_resp.status_code == 200
            assert seen_sim_flags == [True]

            # 7. 模拟故障注入、强制状态、预设添加在模拟版正常工作
            fault_resp = client.post(
                '/api/devices/sim_pump_01/inject-fault',
                json={'fault_type': 'overheating', 'severity': 0.5},
                headers=headers,
            )
            assert fault_resp.status_code == 200
            state_resp = client.post(
                '/api/devices/sim_pump_01/force-state',
                json={'state': 'RUNNING'},
                headers=headers,
            )
            assert state_resp.status_code == 200
            beh_resp = client.get('/api/devices/sim_pump_01/behavior', headers=headers)
            assert beh_resp.status_code == 200
        finally:
            am.stop()
            db.close()


# ---------------------------------------------------------------------------
# 4. 真实版（Real Edition）强制改密 & 锁模式
# ---------------------------------------------------------------------------

class TestRealEditionMandatoryPasswordChange:
    def test_real_edition_enforces_password_change_and_rejects_weak(self, tmp_path):
        app, db, dm, am = _build_edition_app(tmp_path, simulation_mode=False, edition='real')
        try:
            from 用户层.auth import DEFAULT_ADMIN_PASSWORD
            client = app.test_client()

            # 1. 默认 admin 登录返回 403 + status=must_change_password + token
            login_resp = client.post(
                '/api/auth/login',
                json={'username': 'admin', 'password': DEFAULT_ADMIN_PASSWORD},
            )
            assert login_resp.status_code == 403
            login_json = login_resp.get_json()
            assert login_json['status'] == 'must_change_password'
            assert login_json['must_change_password'] is True
            assert login_json['edition'] == 'real'
            temp_token = login_json['token']
            temp_headers = {'Authorization': f'Bearer {temp_token}'}

            # 2. 未改密前，/api/auth/verify 可自检，非白名单端点全被 jwt_required 拦截 403
            verify_resp = client.get('/api/auth/verify', headers=temp_headers)
            assert verify_resp.status_code == 200
            assert verify_resp.get_json()['edition'] == 'real'
            assert verify_resp.get_json()['user']['must_change_password'] is True

            blocked_status = client.get('/api/system/status', headers=temp_headers)
            assert blocked_status.status_code == 403
            assert blocked_status.get_json()['code'] == 'MUST_CHANGE_PASSWORD'

            blocked_devices = client.get('/api/devices', headers=temp_headers)
            assert blocked_devices.status_code == 403
            assert blocked_devices.get_json()['code'] == 'MUST_CHANGE_PASSWORD'

            # 3. 禁止改成默认密码或弱口令（含大小写变体如 Admin123）
            for weak_pw in (DEFAULT_ADMIN_PASSWORD, 'admin123', 'Admin123'):
                bad_resp = client.post(
                    '/api/auth/force-change-password',
                    json={'username': 'admin', 'new_password': weak_pw},
                    headers=temp_headers,
                )
                assert bad_resp.status_code == 400, f"weak password {weak_pw!r} should be rejected"
                assert bad_resp.get_json()['success'] is False
            for weak_pw in ('Admin@123', 'ChangeMe'):
                res = app.auth_manager.force_change_password('admin', weak_pw)
                assert res['success'] is False

            # 4. 改成强密码后解锁全部接口
            strong_pw = 'RealPlant#2026'
            ok_resp = client.post(
                '/api/auth/force-change-password',
                json={'username': 'admin', 'new_password': strong_pw},
                headers=temp_headers,
            )
            assert ok_resp.status_code == 200
            assert ok_resp.get_json()['success'] is True

            # 旧临时令牌已被撤销（黑名单 + password_changed_at）
            assert client.get('/api/system/status', headers=temp_headers).status_code == 401

            # 用新强密码重新登录 -> 200
            login2 = client.post('/api/auth/login', json={'username': 'admin', 'password': strong_pw})
            assert login2.status_code == 200
            login2_json = login2.get_json()
            assert login2_json['edition'] == 'real'
            assert 'status' not in login2_json
            real_headers = {'Authorization': f"Bearer {login2_json['token']}"}

            # 验证常规改密也拒绝弱口令
            weak_ch = client.post(
                '/api/auth/change-password',
                json={'old_password': strong_pw, 'new_password': 'Admin123'},
                headers=real_headers,
            )
            assert weak_ch.status_code == 400

            # 系统状态 & 模式锁定检查
            st_resp = client.get('/api/system/status', headers=real_headers)
            assert st_resp.status_code == 200
            assert st_resp.get_json()['edition'] == 'real'
            assert st_resp.get_json()['edition_locked'] is True
            assert st_resp.get_json()['simulation_mode'] is False

            sw_resp = client.post(
                '/api/system/simulation-mode',
                json={'simulation_mode': True},
                headers=real_headers,
            )
            assert sw_resp.status_code == 403
            assert sw_resp.get_json()['code'] == 'EDITION_LOCKED'
            assert sw_resp.get_json()['edition'] == 'real'
            assert sw_resp.get_json()['persisted'] is False

            # 真实版允许通过 POST /api/devices 添加真实设备（0 台设备起步后可添加）
            add_real = client.post(
                '/api/devices',
                json={
                    'id': 'field_plc_01',
                    'name': '现场1号PLC',
                    'protocol': 'modbus_tcp',
                    'host': '192.168.1.88',
                    'port': 502,
                    'slave_id': 1,
                    'registers': [{'name': 'temp', 'address': 0, 'data_type': 'uint16'}],
                },
                headers=real_headers,
            )
            assert add_real.status_code == 200
            assert add_real.get_json()['success'] is True
            assert 'field_plc_01' in dm.devices
        finally:
            am.stop()
            db.close()

    def test_real_edition_forces_change_even_if_flag_cleared_with_default_pw(self, tmp_path):
        import bcrypt
        from config import AuthConfig
        app, db, dm, am = _build_edition_app(tmp_path, simulation_mode=False, edition='real')
        try:
            # 模拟历史库或人为把 must_change_password 清零但密码仍是默认 admin123
            pw_hash = bcrypt.hashpw(
                AuthConfig._DEV_DEFAULT_ADMIN_PW.encode('utf-8'),
                bcrypt.gensalt(),
            ).decode('utf-8')
            with db.get_connection() as conn:
                conn.execute(
                    "UPDATE users SET password_hash = ?, must_change_password = 0, "
                    "password_changed_at = NULL WHERE username = 'admin'",
                    (pw_hash,),
                )
            client = app.test_client()
            resp = client.post(
                '/api/auth/login',
                json={'username': 'admin', 'password': AuthConfig._DEV_DEFAULT_ADMIN_PW},
            )
            assert resp.status_code == 403
            data = resp.get_json()
            assert data['status'] == 'must_change_password'
            assert data['must_change_password'] is True
        finally:
            am.stop()
            db.close()
