# -*- coding: utf-8 -*-
"""后端内置 Web UI 双版本隔离、强制改密与独立双包打包回归测试。"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent


def _make_app_for_edition(tmp_path: Path, monkeypatch, edition: str):
    """创建隔离数据库与指定 SCADA_EDITION 的最小 Flask 测试应用。"""
    monkeypatch.setenv('SCADA_EDITION', edition)
    monkeypatch.setenv('SCADA_DATA_DIR', str(tmp_path / f'{edition}_data'))

    from core.edition import set_runtime_edition
    from 展示层.routes import create_app
    from 存储层.database import Database
    from 采集层.simulated_device_manager import SimulatedDeviceManager
    from 报警层.alarm_manager import AlarmManager
    from 采集层.data_collector import DataCollector

    set_runtime_edition(edition)
    db_file = tmp_path / f'{edition}.db'
    db = Database(str(db_file))
    cfg = tmp_path / f'devices_{edition}.yaml'
    cfg.write_text('devices: []\n', encoding='utf-8')
    dm = SimulatedDeviceManager(str(cfg))
    am = AlarmManager(db, str(tmp_path / 'alarms.yaml'))
    dc = DataCollector(dm, db, am)
    return create_app(db, dm, am, dc)


def test_edition_marker_candidates_include_meipass(tmp_path, monkeypatch):
    """PyInstaller --onefile 解压的 sys._MEIPASS/EDITION 必须被识别。"""
    from core import edition as edition_mod

    fake_meipass = tmp_path / '_mei_bundle'
    fake_meipass.mkdir()
    (fake_meipass / 'EDITION').write_text('real\n', encoding='utf-8')

    monkeypatch.setattr(sys, '_MEIPASS', str(fake_meipass), raising=False)
    monkeypatch.delenv('SCADA_EDITION', raising=False)
    edition_mod.set_runtime_edition(None)

    cands = edition_mod._marker_candidates()
    assert (fake_meipass / 'EDITION') in cands


def test_real_edition_web_ui_enforces_force_change_redirect_and_hides_default_pw(tmp_path, monkeypatch):
    """真实版 Web UI：未改密访问业务页面重定向到 /force-change-password，登录页隐去默认密码卡片。"""
    from core.edition import set_runtime_edition
    from config import AuthConfig

    try:
        app = _make_app_for_edition(tmp_path, monkeypatch, 'real')
        client = app.test_client()

        login_html = client.get('/login').get_data(as_text=True)
        assert '真实版' in login_html
        assert 'fillDefault' not in login_html

        fcp_html = client.get('/force-change-password').get_data(as_text=True)
        assert '/api/auth/force-change-password' in fcp_html
        assert '真实版' in fcp_html

        resp = client.post(
            '/api/auth/login',
            json={'username': 'admin', 'password': AuthConfig.SCADA_ADMIN_PASSWORD},
        )
        assert resp.status_code == 403
        body = resp.get_json()
        assert body['must_change_password'] is True
        token = body['token']

        # 未改密直接访问 /dashboard 或 /devices 时应强制跳回 /force-change-password
        for page in ('/dashboard', '/devices', '/config'):
            page_resp = client.get(page, headers={'Authorization': f'Bearer {token}'})
            assert page_resp.status_code in (302, 303), f"{page} returned {page_resp.status_code}"
            assert '/force-change-password' in (page_resp.headers.get('Location') or '')
    finally:
        set_runtime_edition(None)


def test_simulator_edition_web_ui_locks_devices_and_config_switch(tmp_path, monkeypatch):
    """模拟版 Web UI：devices 页锁定真实设备添加，config 页锁定模式切换。"""
    from core.edition import set_runtime_edition
    from config import AuthConfig

    try:
        app = _make_app_for_edition(tmp_path, monkeypatch, 'simulator')
        client = app.test_client()

        login_html = client.get('/login').get_data(as_text=True)
        assert '模拟版' in login_html

        resp = client.post(
            '/api/auth/login',
            json={'username': 'admin', 'password': AuthConfig.SCADA_ADMIN_PASSWORD},
        )
        assert resp.status_code == 200
        token = resp.get_json()['token']
        headers = {'Authorization': f'Bearer {token}'}

        devices_html = client.get('/devices', headers=headers).get_data(as_text=True)
        assert '模拟版' in devices_html
        assert '不允许添加或连接真实硬件设备' in devices_html

        config_html = client.get('/config', headers=headers).get_data(as_text=True)
        assert '版本已锁定' in config_html
    finally:
        set_runtime_edition(None)


def test_build_py_and_nsis_define_isolated_dual_editions():
    """build.py 与 installer/scada-backend.nsi 必须定义完全隔离的双版本标识与安装路径。"""
    import build as build_mod

    sim = build_mod.EDITION_SPECS['sim']
    real = build_mod.EDITION_SPECS['real']
    assert sim['edition'] == 'simulator'
    assert real['edition'] == 'real'
    assert sim['exe_name'] != real['exe_name']
    assert sim['setup_name'] != real['setup_name']
    assert sim['runtime_dir'] != real['runtime_dir']

    nsi = (_REPO_ROOT / 'installer' / 'scada-backend.nsi').read_text(encoding='utf-8')
    assert r'InstallDir "$LOCALAPPDATA\Programs\${APP_ID}"' in nsi
    assert r'Uninstall\${APP_ID}' in nsi
    assert 'SCADA-Sim' in nsi and 'SCADA-Real' in nsi
    # 停进程必须按当前 EXE 或 INSTDIR 作用域，不得全局误杀另一版本的后端
    assert 'StartsWith' in nsi
    assert not re.search(r'taskkill\.exe["\s/A-Z]+scada-backend\.exe', nsi, re.IGNORECASE)
