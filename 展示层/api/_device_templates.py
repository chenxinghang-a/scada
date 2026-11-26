# -*- coding: utf-8 -*-
"""内置工业设备点位模板清单（供 api_devices.get_device_templates 返回）。"""

from __future__ import annotations

from typing import Any

BUILTIN_DEVICE_TEMPLATES: list[dict[str, Any]] = [
    # ==================== 传感器类 ====================
    {'id': 'temperature_sensor', 'name': '温度传感器', 'description': '常见温度传感器模板', 'protocol': 'modbus_tcp', 'port': 502,
     'registers': [
         {'name': 'temperature', 'description': '温度值', 'address': 0, 'length': 1, 'data_type': 'float32', 'scale': 0.1, 'unit': '°C'},
         {'name': 'humidity', 'description': '湿度值', 'address': 2, 'length': 1, 'data_type': 'float32', 'scale': 0.1, 'unit': '%RH'},
     ]},
    {'id': 'pressure_sensor', 'name': '压力传感器', 'description': '管道压力监测传感器', 'protocol': 'modbus_tcp', 'port': 502,
     'registers': [
         {'name': 'pressure', 'description': '压力值', 'address': 0, 'length': 1, 'data_type': 'float32', 'scale': 0.01, 'unit': 'MPa'},
         {'name': 'temperature', 'description': '介质温度', 'address': 2, 'length': 1, 'data_type': 'float32', 'scale': 0.1, 'unit': '°C'},
     ]},
    {'id': 'power_meter', 'name': '电力仪表', 'description': '多功能电力监测仪表', 'protocol': 'modbus_tcp', 'port': 502,
     'registers': [
         {'name': 'voltage', 'description': '电压', 'address': 0, 'length': 1, 'data_type': 'float32', 'scale': 0.1, 'unit': 'V'},
         {'name': 'current', 'description': '电流', 'address': 2, 'length': 1, 'data_type': 'float32', 'scale': 0.01, 'unit': 'A'},
         {'name': 'power', 'description': '有功功率', 'address': 4, 'length': 1, 'data_type': 'float32', 'scale': 0.001, 'unit': 'kW'},
         {'name': 'energy', 'description': '累计电量', 'address': 6, 'length': 2, 'data_type': 'float64', 'scale': 0.01, 'unit': 'kWh'},
     ]},
    {'id': 'flow_meter', 'name': '流量计', 'description': '管道流量监测仪表', 'protocol': 'modbus_tcp', 'port': 502,
     'registers': [
         {'name': 'flow_rate', 'description': '瞬时流量', 'address': 0, 'length': 1, 'data_type': 'float32', 'scale': 0.01, 'unit': 'm³/h'},
         {'name': 'total_flow', 'description': '累计流量', 'address': 2, 'length': 2, 'data_type': 'float64', 'scale': 0.01, 'unit': 'm³'},
         {'name': 'temperature', 'description': '介质温度', 'address': 4, 'length': 1, 'data_type': 'float32', 'scale': 0.1, 'unit': '°C'},
     ]},

    # ==================== PLC控制器类 ====================
    {'id': 'siemens_s7_1500', 'name': '西门子S7-1500 PLC', 'description': '高端PLC，支持Profinet/OPC UA', 'protocol': 'modbus_tcp', 'port': 502,
     'device_category': 'mechanical',
     'vendor': '西门子', 'device_model': 'S7-1516-3 PN/DP',
     'registers': [
         {'name': 'boiler_temperature', 'description': '锅炉出口温度', 'address': 0, 'length': 2, 'data_type': 'float32', 'scale': 1.0, 'unit': '°C'},
         {'name': 'boiler_pressure', 'description': '锅炉压力', 'address': 2, 'length': 2, 'data_type': 'float32', 'scale': 1.0, 'unit': 'MPa'},
         {'name': 'steam_flow', 'description': '蒸汽流量', 'address': 4, 'length': 2, 'data_type': 'float32', 'scale': 1.0, 'unit': 't/h'},
         {'name': 'feed_water_level', 'description': '给水液位', 'address': 6, 'length': 2, 'data_type': 'float32', 'scale': 1.0, 'unit': 'mm'},
         {'name': 'boiler_status', 'description': '锅炉状态 0=停炉/1=运行/2=故障', 'address': 8, 'length': 1, 'data_type': 'uint16', 'scale': 1, 'unit': ''},
     ]},
    {'id': 'siemens_s7_1200', 'name': '西门子S7-1200 PLC', 'description': '紧凑型PLC，适用于中小型设备', 'protocol': 'modbus_tcp', 'port': 502,
     'device_category': 'mechanical',
     'vendor': '西门子', 'device_model': 'S7-1214C DC/DC/DC',
     'registers': [
         {'name': 'motor_speed', 'description': '电机转速', 'address': 0, 'length': 2, 'data_type': 'float32', 'scale': 1.0, 'unit': 'RPM'},
         {'name': 'motor_current', 'description': '电机电流', 'address': 2, 'length': 2, 'data_type': 'float32', 'scale': 0.01, 'unit': 'A'},
         {'name': 'vibration', 'description': '振动值', 'address': 4, 'length': 2, 'data_type': 'float32', 'scale': 0.1, 'unit': 'mm/s'},
         {'name': 'temperature', 'description': '轴承温度', 'address': 6, 'length': 2, 'data_type': 'float32', 'scale': 0.1, 'unit': '°C'},
         {'name': 'run_status', 'description': '运行状态', 'address': 8, 'length': 1, 'data_type': 'uint16', 'scale': 1, 'unit': ''},
     ]},
    {'id': 'mitsubishi_fx5u', 'name': '三菱FX5U PLC', 'description': '高性能小型PLC，适用于注塑机/包装机', 'protocol': 'modbus_tcp', 'port': 502,
     'device_category': 'mechanical',
     'vendor': '三菱电机', 'device_model': 'FX5U-64M',
     'registers': [
         {'name': 'mold_temperature', 'description': '模具温度', 'address': 0, 'length': 2, 'data_type': 'float32', 'scale': 1.0, 'unit': '°C'},
         {'name': 'injection_pressure', 'description': '注射压力', 'address': 2, 'length': 2, 'data_type': 'float32', 'scale': 1.0, 'unit': 'MPa'},
         {'name': 'injection_speed', 'description': '注射速度', 'address': 4, 'length': 2, 'data_type': 'float32', 'scale': 1.0, 'unit': 'mm/s'},
         {'name': 'cycle_time', 'description': '成型周期', 'address': 6, 'length': 2, 'data_type': 'float32', 'scale': 1.0, 'unit': 's'},
         {'name': 'shot_count', 'description': '注射计数', 'address': 8, 'length': 1, 'data_type': 'uint16', 'scale': 1, 'unit': '个'},
     ]},
    {'id': 'schneider_m340', 'name': '施耐德M340 PLC', 'description': '中型PLC，适用于水处理/化工', 'protocol': 'modbus_tcp', 'port': 502,
     'device_category': 'mechanical',
     'vendor': '施耐德电气', 'device_model': 'BMX P34 2020',
     'registers': [
         {'name': 'inlet_flow', 'description': '进水流量', 'address': 0, 'length': 2, 'data_type': 'float32', 'scale': 1.0, 'unit': 'm³/h'},
         {'name': 'outlet_flow', 'description': '出水流量', 'address': 2, 'length': 2, 'data_type': 'float32', 'scale': 1.0, 'unit': 'm³/h'},
         {'name': 'water_level', 'description': '沉淀池液位', 'address': 4, 'length': 2, 'data_type': 'float32', 'scale': 1.0, 'unit': 'm'},
         {'name': 'ph_value', 'description': '出水pH值', 'address': 6, 'length': 2, 'data_type': 'float32', 'scale': 1.0, 'unit': ''},
         {'name': 'turbidity', 'description': '出水浊度', 'address': 8, 'length': 2, 'data_type': 'float32', 'scale': 1.0, 'unit': 'NTU'},
     ]},
    {'id': 'omron_nj', 'name': '欧姆龙NJ系列PLC', 'description': '机器自动化控制器，支持EtherCAT', 'protocol': 'modbus_tcp', 'port': 502,
     'device_category': 'mechanical',
     'vendor': '欧姆龙', 'device_model': 'NJ501-1300',
     'registers': [
         {'name': 'position_x', 'description': 'X轴位置', 'address': 0, 'length': 2, 'data_type': 'float32', 'scale': 0.001, 'unit': 'mm'},
         {'name': 'position_y', 'description': 'Y轴位置', 'address': 2, 'length': 2, 'data_type': 'float32', 'scale': 0.001, 'unit': 'mm'},
         {'name': 'speed', 'description': '运行速度', 'address': 4, 'length': 2, 'data_type': 'float32', 'scale': 1.0, 'unit': 'mm/s'},
         {'name': 'torque', 'description': '扭矩', 'address': 6, 'length': 2, 'data_type': 'float32', 'scale': 0.1, 'unit': 'N·m'},
         {'name': 'cycle_count', 'description': '循环计数', 'address': 8, 'length': 1, 'data_type': 'uint16', 'scale': 1, 'unit': '个'},
     ]},
    {'id': 'delta_dvp', 'name': '台达DVP PLC', 'description': '经济型PLC，适用于包装/输送', 'protocol': 'modbus_tcp', 'port': 502,
     'device_category': 'mechanical',
     'vendor': '台达电子', 'device_model': 'DVP32EH00T3',
     'registers': [
         {'name': 'conveyor_speed', 'description': '输送带速度', 'address': 0, 'length': 1, 'data_type': 'uint16', 'scale': 0.1, 'unit': 'm/min'},
         {'name': 'sealing_temperature', 'description': '封箱温度', 'address': 1, 'length': 1, 'data_type': 'uint16', 'scale': 0.1, 'unit': '°C'},
         {'name': 'label_count', 'description': '贴标计数', 'address': 2, 'length': 1, 'data_type': 'uint16', 'scale': 1, 'unit': '个'},
         {'name': 'reject_count', 'description': '剔除计数', 'address': 3, 'length': 1, 'data_type': 'uint16', 'scale': 1, 'unit': '个'},
         {'name': 'packing_status', 'description': '包装线状态', 'address': 4, 'length': 1, 'data_type': 'uint16', 'scale': 1, 'unit': ''},
     ]},
    {'id': 'inovance_h5u', 'name': '汇川H5U PLC', 'description': '国产高性能PLC，适用于涂装/喷涂', 'protocol': 'modbus_tcp', 'port': 502,
     'device_category': 'mechanical',
     'vendor': '汇川技术', 'device_model': 'H5U-3232MT',
     'registers': [
         {'name': 'spray_pressure', 'description': '喷涂压力', 'address': 0, 'length': 2, 'data_type': 'float32', 'scale': 1.0, 'unit': 'MPa'},
         {'name': 'oven_temperature', 'description': '烘干炉温度', 'address': 2, 'length': 2, 'data_type': 'float32', 'scale': 1.0, 'unit': '°C'},
         {'name': 'spray_speed', 'description': '喷涂速度', 'address': 4, 'length': 2, 'data_type': 'float32', 'scale': 1.0, 'unit': 'm/min'},
         {'name': 'coating_thickness', 'description': '涂层厚度', 'address': 6, 'length': 2, 'data_type': 'float32', 'scale': 1.0, 'unit': 'μm'},
         {'name': 'painted_count', 'description': '喷涂计数', 'address': 8, 'length': 1, 'data_type': 'uint16', 'scale': 1, 'unit': '个'},
     ]},
    {'id': 'hollysys_lk', 'name': '和利时LK PLC', 'description': '国产大型PLC，适用于化工/制药', 'protocol': 'modbus_tcp', 'port': 502,
     'device_category': 'mechanical',
     'vendor': '和利时', 'device_model': 'LK210',
     'registers': [
         {'name': 'distill_temperature', 'description': '蒸馏塔顶温度', 'address': 0, 'length': 2, 'data_type': 'float32', 'scale': 1.0, 'unit': '°C'},
         {'name': 'distill_pressure', 'description': '蒸馏塔压力', 'address': 2, 'length': 2, 'data_type': 'float32', 'scale': 1.0, 'unit': 'kPa'},
         {'name': 'dryer_temperature', 'description': '干燥机温度', 'address': 4, 'length': 2, 'data_type': 'float32', 'scale': 1.0, 'unit': '°C'},
         {'name': 'reflux_ratio', 'description': '回流比', 'address': 6, 'length': 2, 'data_type': 'float32', 'scale': 1.0, 'unit': ''},
         {'name': 'batch_count', 'description': '批次计数', 'address': 8, 'length': 1, 'data_type': 'uint16', 'scale': 1, 'unit': '个'},
     ]},

    # ==================== 变频器/驱动类 ====================
    {'id': 'inverter', 'name': '变频器', 'description': 'ABB/西门子等变频器', 'protocol': 'modbus_tcp', 'port': 502,
     'device_category': 'mechanical',
     'registers': [
         {'name': 'frequency', 'description': '输出频率', 'address': 0, 'length': 1, 'data_type': 'float32', 'scale': 0.01, 'unit': 'Hz'},
         {'name': 'current', 'description': '输出电流', 'address': 2, 'length': 1, 'data_type': 'float32', 'scale': 0.01, 'unit': 'A'},
         {'name': 'voltage', 'description': '输出电压', 'address': 4, 'length': 1, 'data_type': 'float32', 'scale': 0.1, 'unit': 'V'},
         {'name': 'status', 'description': '运行状态', 'address': 100, 'length': 1, 'data_type': 'uint16', 'scale': 1, 'unit': ''},
     ]},

    # ==================== OPC UA设备 ====================
    {'id': 'opcua_plc', 'name': 'OPC UA PLC控制器', 'description': '支持OPC UA的PLC（如西门子S7-1500）', 'protocol': 'opcua',
     'endpoint': 'opc.tcp://192.168.1.50:4840',
     'nodes': [
         {'node_id': 'ns=3;s=Temperature', 'name': 'temperature', 'description': '温度值', 'unit': '°C'},
         {'node_id': 'ns=3;s=Pressure', 'name': 'pressure', 'description': '压力值', 'unit': 'MPa'},
         {'node_id': 'ns=3;s=MotorSpeed', 'name': 'motor_speed', 'description': '电机转速', 'unit': 'RPM'},
         {'node_id': 'ns=3;s=RunningStatus', 'name': 'running_status', 'description': '运行状态', 'unit': ''},
     ]},

    # ==================== MQTT设备 ====================
    {'id': 'mqtt_iot_sensor', 'name': 'MQTT IoT传感器', 'description': '无线环境监测节点（MQTT协议）', 'protocol': 'mqtt', 'port': 1883,
     'topics': [
         {'topic': 'factory/workshop_a/temperature', 'name': 'temperature', 'unit': '°C', 'json_path': 'value'},
         {'topic': 'factory/workshop_a/humidity', 'name': 'humidity', 'unit': '%RH', 'json_path': 'value'},
         {'topic': 'factory/workshop_a/co2', 'name': 'co2', 'unit': 'ppm', 'json_path': 'value'},
     ]},

    # ==================== REST设备 ====================
    {'id': 'rest_gateway', 'name': 'REST智能网关', 'description': '产线数据网关（HTTP接口）', 'protocol': 'rest',
     'base_url': 'http://192.168.1.250/api',
     'endpoints': [
         {'name': 'temperature', 'path': '/sensors/temp', 'method': 'GET', 'json_path': 'data.value', 'unit': '°C'},
         {'name': 'humidity', 'path': '/sensors/humi', 'method': 'GET', 'json_path': 'data.value', 'unit': '%RH'},
         {'name': 'production_count', 'path': '/production/count', 'method': 'GET', 'json_path': 'data.total', 'unit': '个'},
     ]},

    # ==================== 伺服驱动器 ====================
    {'id': 'mitsubishi_servo', 'name': '三菱伺服驱动器', 'description': '三菱MR-J5/J4系列伺服驱动器（位置/速度/转矩控制）', 'protocol': 'modbus_tcp', 'port': 502,
     'vendor': '三菱电机', 'device_model': 'MR-J5-20A',
     'device_category': 'mechanical',
     'registers': [
         {'name': 'control_word', 'description': '控制字 (0x0006=使能/0x0007=启动)', 'address': 0, 'length': 1, 'data_type': 'uint16', 'scale': 1, 'unit': ''},
         {'name': 'status_word', 'description': '状态字 (运行/停止/故障)', 'address': 1, 'length': 1, 'data_type': 'uint16', 'scale': 1, 'unit': ''},
         {'name': 'operation_mode', 'description': '运行模式 (1=位置/3=速度/4=转矩)', 'address': 2, 'length': 1, 'data_type': 'int16', 'scale': 1, 'unit': ''},
         {'name': 'position_command', 'description': '位置指令', 'address': 10, 'length': 2, 'data_type': 'int32', 'scale': 1, 'unit': 'pulse'},
         {'name': 'position_feedback', 'description': '位置反馈', 'address': 12, 'length': 2, 'data_type': 'int32', 'scale': 1, 'unit': 'pulse'},
         {'name': 'following_error', 'description': '跟随误差', 'address': 14, 'length': 2, 'data_type': 'int32', 'scale': 1, 'unit': 'pulse'},
         {'name': 'velocity_command', 'description': '速度指令', 'address': 20, 'length': 2, 'data_type': 'int32', 'scale': 0.1, 'unit': 'r/min'},
         {'name': 'velocity_feedback', 'description': '速度反馈', 'address': 22, 'length': 2, 'data_type': 'int32', 'scale': 0.1, 'unit': 'r/min'},
         {'name': 'torque_command', 'description': '转矩指令', 'address': 30, 'length': 1, 'data_type': 'int16', 'scale': 0.1, 'unit': '%'},
         {'name': 'torque_feedback', 'description': '转矩反馈', 'address': 31, 'length': 1, 'data_type': 'int16', 'scale': 0.1, 'unit': '%'},
         {'name': 'alarm_code', 'description': '报警代码', 'address': 40, 'length': 1, 'data_type': 'uint16', 'scale': 1, 'unit': ''},
         {'name': 'motor_temperature', 'description': '电机温度', 'address': 50, 'length': 1, 'data_type': 'int16', 'scale': 0.1, 'unit': '°C'},
     ]},

    # ==================== 变频器（完整版） ====================
    {'id': 'abb_vfd', 'name': 'ABB变频器', 'description': 'ABB ACS580系列变频器（完整参数集）', 'protocol': 'modbus_tcp', 'port': 502,
     'vendor': 'ABB', 'device_model': 'ACS580-01',
     'device_category': 'mechanical',
     'registers': [
         {'name': 'output_frequency', 'description': '输出频率', 'address': 0, 'length': 2, 'data_type': 'float32', 'scale': 1.0, 'unit': 'Hz'},
         {'name': 'output_current', 'description': '输出电流', 'address': 2, 'length': 2, 'data_type': 'float32', 'scale': 1.0, 'unit': 'A'},
         {'name': 'output_voltage', 'description': '输出电压', 'address': 4, 'length': 2, 'data_type': 'float32', 'scale': 1.0, 'unit': 'V'},
         {'name': 'output_power', 'description': '输出功率', 'address': 6, 'length': 2, 'data_type': 'float32', 'scale': 1.0, 'unit': 'kW'},
         {'name': 'dc_bus_voltage', 'description': '直流母线电压', 'address': 8, 'length': 2, 'data_type': 'float32', 'scale': 1.0, 'unit': 'V'},
         {'name': 'motor_temperature', 'description': '电机温度', 'address': 10, 'length': 2, 'data_type': 'float32', 'scale': 1.0, 'unit': '°C'},
         {'name': 'heatsink_temperature', 'description': '散热器温度', 'address': 12, 'length': 2, 'data_type': 'float32', 'scale': 1.0, 'unit': '°C'},
         {'name': 'frequency_reference', 'description': '频率设定值', 'address': 20, 'length': 2, 'data_type': 'float32', 'scale': 1.0, 'unit': 'Hz'},
         {'name': 'acceleration_time', 'description': '加速时间', 'address': 22, 'length': 2, 'data_type': 'float32', 'scale': 1.0, 'unit': 's'},
         {'name': 'deceleration_time', 'description': '减速时间', 'address': 24, 'length': 2, 'data_type': 'float32', 'scale': 1.0, 'unit': 's'},
         {'name': 'run_status', 'description': '运行状态 (0=停止/1=运行/2=故障)', 'address': 30, 'length': 1, 'data_type': 'uint16', 'scale': 1, 'unit': ''},
         {'name': 'fault_code', 'description': '故障代码', 'address': 31, 'length': 1, 'data_type': 'uint16', 'scale': 1, 'unit': ''},
         {'name': 'energy_consumed', 'description': '累计耗电量', 'address': 40, 'length': 2, 'data_type': 'float32', 'scale': 1.0, 'unit': 'kWh'},
         {'name': 'power_factor', 'description': '功率因数', 'address': 42, 'length': 2, 'data_type': 'float32', 'scale': 1.0, 'unit': ''},
     ]},

    # ==================== 三菱MC协议设备 ====================
    {'id': 'fx5u_mc', 'name': '三菱FX5U PLC (MC协议)', 'description': '三菱FX5U系列PLC，SLMP/3E帧协议', 'protocol': 'mc', 'port': 5000,
     'device_category': 'mechanical',
     'vendor': '三菱电机', 'device_model': 'FX5U-64M',
     'registers': [
         {'name': 'temperature', 'description': '模具温度', 'address': 0, 'length': 2, 'data_type': 'float32', 'scale': 1.0, 'unit': '°C'},
         {'name': 'injection_pressure', 'description': '注射压力', 'address': 2, 'length': 2, 'data_type': 'float32', 'scale': 1.0, 'unit': 'MPa'},
         {'name': 'injection_speed', 'description': '注射速度', 'address': 4, 'length': 2, 'data_type': 'float32', 'scale': 1.0, 'unit': 'mm/s'},
         {'name': 'cycle_time', 'description': '成型周期', 'address': 6, 'length': 2, 'data_type': 'float32', 'scale': 1.0, 'unit': 's'},
         {'name': 'shot_count', 'description': '注射计数', 'address': 8, 'length': 1, 'data_type': 'uint16', 'scale': 1, 'unit': '个'},
         {'name': 'mold_temperature', 'description': '模具温度2', 'address': 10, 'length': 2, 'data_type': 'float32', 'scale': 1.0, 'unit': '°C'},
     ]},

    # ==================== 欧姆龙FINS协议设备 ====================
    {'id': 'nj501_fins', 'name': '欧姆龙NJ501 PLC (FINS协议)', 'description': '欧姆龙NJ系列机器自动化控制器', 'protocol': 'fins', 'port': 9600,
     'device_category': 'mechanical',
     'vendor': '欧姆龙', 'device_model': 'NJ501-1300',
     'registers': [
         {'name': 'position_x', 'description': 'X轴位置', 'address': 0, 'length': 2, 'data_type': 'float32', 'scale': 0.001, 'unit': 'mm'},
         {'name': 'position_y', 'description': 'Y轴位置', 'address': 2, 'length': 2, 'data_type': 'float32', 'scale': 0.001, 'unit': 'mm'},
         {'name': 'speed', 'description': '运行速度', 'address': 4, 'length': 2, 'data_type': 'float32', 'scale': 1.0, 'unit': 'mm/s'},
         {'name': 'torque', 'description': '扭矩', 'address': 6, 'length': 2, 'data_type': 'float32', 'scale': 0.1, 'unit': 'N·m'},
         {'name': 'cycle_count', 'description': '循环计数', 'address': 8, 'length': 1, 'data_type': 'uint16', 'scale': 1, 'unit': '个'},
     ]},

    # ==================== IO-Link主站 ====================
    {'id': 'io_link_master', 'name': 'IO-Link主站', 'description': 'Turck TBEN-L系列IO-Link主站（8端口）', 'protocol': 'modbus_tcp', 'port': 502,
     'vendor': 'Turck', 'device_model': 'TBEN-L4-8IOL',
     'registers': [
         {'name': 'port1_pressure', 'description': '端口1-压力传感器', 'address': 0, 'length': 2, 'data_type': 'float32', 'scale': 0.001, 'unit': 'MPa'},
         {'name': 'port2_flow', 'description': '端口2-流量传感器', 'address': 2, 'length': 2, 'data_type': 'float32', 'scale': 0.01, 'unit': 'L/min'},
         {'name': 'port3_temperature', 'description': '端口3-温度传感器', 'address': 4, 'length': 2, 'data_type': 'float32', 'scale': 0.1, 'unit': '°C'},
         {'name': 'port4_distance', 'description': '端口4-距离传感器', 'address': 6, 'length': 2, 'data_type': 'float32', 'scale': 0.1, 'unit': 'mm'},
         {'name': 'device_status', 'description': '设备状态字', 'address': 20, 'length': 1, 'data_type': 'uint16', 'scale': 1, 'unit': ''},
         {'name': 'port_status', 'description': '端口状态位图', 'address': 21, 'length': 1, 'data_type': 'uint16', 'scale': 1, 'unit': ''},
     ]},

    # ==================== 编码器 ====================
    {'id': 'absolute_encoder', 'name': '绝对值编码器', 'description': '多圈绝对值编码器（SSI/Biss-C接口）', 'protocol': 'modbus_tcp', 'port': 502,
     'vendor': '海德汉', 'device_model': 'ROQ 437',
     'registers': [
         {'name': 'position', 'description': '当前位置（多圈）', 'address': 0, 'length': 2, 'data_type': 'int32', 'scale': 1, 'unit': 'pulse'},
         {'name': 'position_mm', 'description': '当前位置(mm)', 'address': 2, 'length': 2, 'data_type': 'float32', 'scale': 0.001, 'unit': 'mm'},
         {'name': 'speed', 'description': '转速', 'address': 4, 'length': 2, 'data_type': 'float32', 'scale': 0.1, 'unit': 'r/min'},
         {'name': 'turns', 'description': '圈数', 'address': 6, 'length': 1, 'data_type': 'uint16', 'scale': 1, 'unit': '圈'},
         {'name': 'status', 'description': '编码器状态', 'address': 8, 'length': 1, 'data_type': 'uint16', 'scale': 1, 'unit': ''},
     ]},

    # ==================== 视觉系统 ====================
    {'id': 'vision_system', 'name': '机器视觉系统', 'description': '康耐视In-Sight系列视觉传感器', 'protocol': 'modbus_tcp', 'port': 502,
     'vendor': '康耐视', 'device_model': 'In-Sight 2800',
     'registers': [
         {'name': 'result', 'description': '检测结果 (0=NG/1=OK)', 'address': 0, 'length': 1, 'data_type': 'uint16', 'scale': 1, 'unit': ''},
         {'name': 'score', 'description': '匹配分数', 'address': 1, 'length': 2, 'data_type': 'float32', 'scale': 0.01, 'unit': '%'},
         {'name': 'position_x', 'description': '检测X坐标', 'address': 3, 'length': 2, 'data_type': 'float32', 'scale': 0.01, 'unit': 'mm'},
         {'name': 'position_y', 'description': '检测Y坐标', 'address': 5, 'length': 2, 'data_type': 'float32', 'scale': 0.01, 'unit': 'mm'},
         {'name': 'angle', 'description': '检测角度', 'address': 7, 'length': 2, 'data_type': 'float32', 'scale': 0.1, 'unit': '°'},
         {'name': 'total_count', 'description': '检测总数', 'address': 10, 'length': 1, 'data_type': 'uint16', 'scale': 1, 'unit': '个'},
         {'name': 'ng_count', 'description': '不良数', 'address': 11, 'length': 1, 'data_type': 'uint16', 'scale': 1, 'unit': '个'},
     ]},

    # ==================== 安全PLC ====================
    {'id': 'safety_plc', 'name': '安全PLC', 'description': 'Pilz PNOZ multi系列安全控制器', 'protocol': 'modbus_tcp', 'port': 502,
     'device_category': 'safety',
     'vendor': 'Pilz', 'device_model': 'PNOZ m B1',
     'registers': [
         {'name': 'safety_input_1', 'description': '安全输入1 (急停)', 'address': 0, 'length': 1, 'data_type': 'uint16', 'scale': 1, 'unit': ''},
         {'name': 'safety_input_2', 'description': '安全输入2 (安全门)', 'address': 1, 'length': 1, 'data_type': 'uint16', 'scale': 1, 'unit': ''},
         {'name': 'safety_input_3', 'description': '安全输入3 (光栅)', 'address': 2, 'length': 1, 'data_type': 'uint16', 'scale': 1, 'unit': ''},
         {'name': 'safety_output_1', 'description': '安全输出1 (主接触器)', 'address': 10, 'length': 1, 'data_type': 'uint16', 'scale': 1, 'unit': ''},
         {'name': 'safety_output_2', 'description': '安全输出2 (液压阀)', 'address': 11, 'length': 1, 'data_type': 'uint16', 'scale': 1, 'unit': ''},
         {'name': 'diagnostic_code', 'description': '诊断代码', 'address': 20, 'length': 1, 'data_type': 'uint16', 'scale': 1, 'unit': ''},
         {'name': 'reset_required', 'description': '需要复位 (0=正常/1=需要复位)', 'address': 21, 'length': 1, 'data_type': 'uint16', 'scale': 1, 'unit': ''},
     ]},

    # ==================== 条码/RFID读写器 ====================
    {'id': 'barcode_reader', 'name': '条码/RFID读写器', 'description': '基恩士SR系列条码读取器', 'protocol': 'modbus_tcp', 'port': 502,
     'vendor': '基恩士', 'device_model': 'SR-2000',
     'registers': [
         {'name': 'read_status', 'description': '读取状态 (0=无/1=成功/2=失败)', 'address': 0, 'length': 1, 'data_type': 'uint16', 'scale': 1, 'unit': ''},
         {'name': 'barcode_data', 'description': '条码数据(数值部分)', 'address': 1, 'length': 2, 'data_type': 'uint32', 'scale': 1, 'unit': ''},
         {'name': 'read_count', 'description': '读取成功次数', 'address': 10, 'length': 1, 'data_type': 'uint16', 'scale': 1, 'unit': '次'},
         {'name': 'error_count', 'description': '读取失败次数', 'address': 11, 'length': 1, 'data_type': 'uint16', 'scale': 1, 'unit': '次'},
         {'name': 'trigger', 'description': '触发读取 (写1触发)', 'address': 20, 'length': 1, 'data_type': 'uint16', 'scale': 1, 'unit': ''},
     ]},

    # ==================== 电力分析仪（完整版） ====================
    {'id': 'power_analyzer_full', 'name': '多功能电力分析仪', 'description': 'ABB M4M系列电力分析仪（完整参数）', 'protocol': 'modbus_tcp', 'port': 502,
     'vendor': 'ABB', 'device_model': 'M4M 30',
     'registers': [
         {'name': 'voltage_l1', 'description': 'L1相电压', 'address': 0, 'length': 2, 'data_type': 'float32', 'scale': 0.1, 'unit': 'V'},
         {'name': 'voltage_l2', 'description': 'L2相电压', 'address': 2, 'length': 2, 'data_type': 'float32', 'scale': 0.1, 'unit': 'V'},
         {'name': 'voltage_l3', 'description': 'L3相电压', 'address': 4, 'length': 2, 'data_type': 'float32', 'scale': 0.1, 'unit': 'V'},
         {'name': 'current_l1', 'description': 'L1相电流', 'address': 6, 'length': 2, 'data_type': 'float32', 'scale': 0.01, 'unit': 'A'},
         {'name': 'current_l2', 'description': 'L2相电流', 'address': 8, 'length': 2, 'data_type': 'float32', 'scale': 0.01, 'unit': 'A'},
         {'name': 'current_l3', 'description': 'L3相电流', 'address': 10, 'length': 2, 'data_type': 'float32', 'scale': 0.01, 'unit': 'A'},
         {'name': 'active_power', 'description': '有功功率', 'address': 12, 'length': 2, 'data_type': 'float32', 'scale': 0.001, 'unit': 'kW'},
         {'name': 'reactive_power', 'description': '无功功率', 'address': 14, 'length': 2, 'data_type': 'float32', 'scale': 0.001, 'unit': 'kvar'},
         {'name': 'apparent_power', 'description': '视在功率', 'address': 16, 'length': 2, 'data_type': 'float32', 'scale': 0.001, 'unit': 'kVA'},
         {'name': 'power_factor', 'description': '功率因数', 'address': 18, 'length': 2, 'data_type': 'float32', 'scale': 0.01, 'unit': ''},
         {'name': 'frequency', 'description': '频率', 'address': 20, 'length': 2, 'data_type': 'float32', 'scale': 0.01, 'unit': 'Hz'},
         {'name': 'thd_voltage', 'description': '电压谐波畸变率', 'address': 22, 'length': 2, 'data_type': 'float32', 'scale': 0.1, 'unit': '%'},
         {'name': 'thd_current', 'description': '电流谐波畸变率', 'address': 24, 'length': 2, 'data_type': 'float32', 'scale': 0.1, 'unit': '%'},
         {'name': 'energy_active', 'description': '有功电能', 'address': 30, 'length': 2, 'data_type': 'float64', 'scale': 0.01, 'unit': 'kWh'},
         {'name': 'energy_reactive', 'description': '无功电能', 'address': 34, 'length': 2, 'data_type': 'float64', 'scale': 0.01, 'unit': 'kvarh'},
     ]},
]
