# -*- coding: utf-8 -*-
"""Regression guards for unified register codec & coil coercion (Partition R1)."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
import yaml

from core.register_codec import (
    checked_integer,
    coerce_coil_value,
    encode_register_words,
    read_back_coil,
    read_back_registers,
)
from 采集层.base_client import decode_float64_registers
from 采集层.simulated_device_manager import SimulatedDeviceManager


def test_coerce_coil_value_strict_semantics():
    for val in (True, 1, 1.0, '1', 'true', 'ON', 'yes', 'enabled'):
        assert coerce_coil_value(val) is True
    for val in (False, 0, 0.0, '0', 'false', 'OFF', 'no', 'disabled'):
        assert coerce_coil_value(val) is False

    for bad in (2, -1, 0.5, float('nan'), float('inf'), 'maybe', '', None):
        with pytest.raises(ValueError):
            coerce_coil_value(bad)


def test_encode_register_words_all_types_and_bounds():
    assert encode_register_words('uint16', 65535) == [65535]
    assert encode_register_words('int16', -100) == [(-100) & 0xFFFF]
    assert len(encode_register_words('float32', 12.5, 'CDAB')) == 2
    f64 = encode_register_words('float64', -42.125, 'DCBA')
    assert len(f64) == 4
    assert decode_float64_registers(f64, 'DCBA') == pytest.approx(-42.125)

    with pytest.raises(ValueError, match='超出'):
        checked_integer('uint16', 65536, 65536)
    with pytest.raises(ValueError, match='超出'):
        encode_register_words('float32', 1e39)
    with pytest.raises(ValueError, match='不支持'):
        encode_register_words('float128', 1.0)


def test_read_back_rejects_stale_source():
    class StaleClient:
        last_read_source = 'cache'

        def read_holding_registers(self, address, count=1):
            return [42]

        def read_coils(self, address, count=1):
            return [True]

    ok_reg, reason_reg = read_back_registers(StaleClient(), 10, [42])
    assert ok_reg is False and '新鲜' in reason_reg
    ok_coil, reason_coil = read_back_coil(StaleClient(), 10, True)
    assert ok_coil is False and '新鲜' in reason_coil


def test_simulated_manager_adjust_parity_float64_and_bad_scale(tmp_path):
    cfg = tmp_path / 'sim_devices.yaml'
    cfg.write_text(
        yaml.safe_dump({
            'devices': [{
                'id': 'sim_eq',
                'name': 'SimEq',
                'protocol': 'modbus_tcp',
                'byte_order': 'CDAB',
                'registers': [
                    {'name': 'f64_sp', 'address': 10, 'data_type': 'float64', 'scale': 1.0, 'offset': 0.0},
                    {'name': 'bad_scale_sp', 'address': 20, 'data_type': 'uint16', 'scale': 'oops', 'offset': 0.0},
                ],
            }]
        }, allow_unicode=True),
        encoding='utf-8',
    )
    mgr = SimulatedDeviceManager(config_path=str(cfg))
    client = mgr.get_client('sim_eq')
    assert client is not None
    client.connect()

    r_ok = mgr.adjust_device('sim_eq', 'f64_sp', 321.5)
    assert r_ok['success'] is True

    r_bad = mgr.adjust_device('sim_eq', 'bad_scale_sp', 10)
    assert r_bad['success'] is False


def test_api_write_coil_parses_off_as_zero_and_rejects_ambiguous(client, app, auth_headers):
    dc = MagicMock()
    dc.write_with_verification.return_value = {'success': True, 'message': 'ok'}
    app.device_control = dc

    resp_off = client.post('/api/devices/d1/write-coil', json={'address': 1, 'value': 'off'}, headers=auth_headers)
    assert resp_off.status_code == 200
    assert dc.write_with_verification.call_args.args[2] == 0

    for bad in ('maybe', 2, -1, 0.5):
        resp_bad = client.post('/api/devices/d1/write-coil', json={'address': 1, 'value': bad}, headers=auth_headers)
        assert resp_bad.status_code == 400
