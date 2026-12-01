"""
工业数据采集与监控系统启动脚本
"""

import sys
import os

# 解决PyInstaller打包后中文乱码问题
if sys.platform == 'win32':
    os.system('chcp 65001 >nul 2>&1')
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    if hasattr(sys.stderr, 'reconfigure'):
        sys.stderr.reconfigure(encoding='utf-8')

import logging
import threading
from pathlib import Path
from datetime import datetime

# 初始化项目路径（必须在所有 import 之前）
import paths
paths.setup()

SYSTEM_START_TIME = datetime.now()

# 配置结构化日志（等保2.0 GB/T 22239）
from core.structured_logging import setup_logging, get_logger
from core.config_manager import load_logging_settings
from config import (
    AlarmOutputConfig, BroadcastConfig, FlaskConfig, LogConfig, TDengineConfig,
)

# round 266：日志参数改从 `配置/system.yaml` 的 `logging` 段读
# （优先级：环境变量 > 配置文件 > 兜底默认值）。
# 此前这一段是**装饰品** —— 文件里写 `max_size_mb: 10`，实际轮转按
# `LogConfig.LOG_ROTATION` 的 100 MB，运维改了没反应。
_log_settings = load_logging_settings()
setup_logging(
    log_dir=_log_settings['log_dir'],
    log_level=_log_settings['level'],
    json_format=_log_settings['json_format'],
    rotation=_log_settings['rotation'],
    retention=_log_settings['retention'],
    enable_console=_log_settings['console_enabled'],
    enable_file=_log_settings['file_enabled'],
)
logger = get_logger(__name__)

# 配置Schema验证
from core.config_validator import validate_startup_configs
from core.edition import get_edition, parse_cli_edition, set_runtime_edition
from core.safe_numeric import try_int


def _resolve_edge_register_address(device_manager, device_control,
                                  device_id: str, register_or_addr):
    """把边缘决策传入的点位名或寄存器地址解析为整型寄存器地址（拒绝 bool/非整数）。"""
    if register_or_addr is None or isinstance(register_or_addr, (bool, float)):
        return None

    if device_manager is not None:
        try:
            devices = (
                device_manager.get_all_devices()
                if hasattr(device_manager, 'get_all_devices')
                else getattr(device_manager, 'devices', None)
            ) or {}
        except Exception as e:  # noqa: BLE001
            logger.warning("边缘决策读取设备表失败 (%s): %s", device_id, e)
            devices = getattr(device_manager, 'devices', None) or {}
        dev_cfg = devices.get(device_id) if isinstance(devices, dict) else None
        if isinstance(dev_cfg, dict):
            for reg in (dev_cfg.get('registers') or []):
                if isinstance(reg, dict) and reg.get('name') == register_or_addr:
                    addr = try_int(reg.get('address'))
                    if addr is not None and not isinstance(reg.get('address'), bool):
                        return addr

    direct = try_int(register_or_addr)
    if direct is not None:
        return direct

    resolver = getattr(device_control, '_resolve_register_address', None)
    if callable(resolver):
        resolved = resolver(device_id, register_or_addr)
        if not isinstance(resolved, bool):
            return try_int(resolved)
    return None


def _execute_edge_write_register(device_manager, device_control,
                                 device_id: str, address, value) -> bool:
    """边缘决策 write_register / PID 输出回调：走安全层并返回明确 bool 成败。

    返回值契约（与 core.action_result / EdgeDecisionEngine._action_failed 对齐）：
    只有真正下发并验证通过才返回 True；阻断/异常/待审批/回读失败一律返回 False，
    绝不返回 None（None 在 _action_failed 里只留给无结论的报警通知）。
    """
    resolved_addr = _resolve_edge_register_address(
        device_manager, device_control, device_id, address)
    if resolved_addr is None:
        logger.error("边缘决策写入失败: 无法解析设备 %s 寄存器 %r 的地址",
                     device_id, address)
        return False

    try:
        # round 370（BUG-002）：PID 输出是**工程值浮点**，
        # 必须走 engineering=True —— 安全层内部按点位
        # scale/offset 换算、按 data_type 决定单/双寄存器，
        # 否则非整数输出会被"寄存器只接受整数"整条拒绝。
        result = device_control.write_with_verification(
            device_id, resolved_addr, value,
            operator='edge_decision', kind='register',
            engineering=True,
            # round 378：标记为自动来源，由设备自主等级
            # （manual/supervised/automatic）决定是否放行。
            origin='auto') or {}
    except Exception as e:      # noqa: BLE001
        logger.error("边缘决策写入异常: %s/%s=%s — %s",
                     device_id, address, value, e)
        return False

    if not isinstance(result, dict):
        logger.error("边缘决策写入返回非法结果: %s/%s=%s — %r",
                     device_id, address, value, result)
        return False

    if result.get('pending_approval'):
        # HITL：设备处于人工在环/未授权监督模式，动作已转为
        # 待审批提案。尚未落到现场，必须返回 False 让引擎如实记录未生效。
        logger.info("边缘决策写入等待人工审批: %s/%s=%s (action=%s)",
                    device_id, address, value, result.get('action_id'))
        return False
    if not result.get('success'):
        logger.error("边缘决策写入失败: %s/%s=%s — %s",
                     device_id, address, value,
                     result.get('message') or '未知原因')
        return False
    if result.get('verified') is False:
        # 写下去了但回读不一致：现场没变成期望值，
        # 必须报出来，否则闭环会在错误的实际值上继续调节。
        logger.warning("边缘决策写入已下发但回读不一致: %s/%s", device_id, address)
        return False
    return True


def _persisted_simulation_mode():
    """读取 ``配置/system.yaml`` 的 ``system.simulation_mode``。

    round 256：`POST /api/system/simulation-mode` 一直在把新值写进这个字段，
    而**启动侧从来没人读** —— 运行时切到真实模式、重启又回到模拟，
    接口却回 `success: true`（典型「写了个没人读的字段」）。
    这里补上读取方，返回 True/False；没有该键或读不出来返回 None。

    优先级：命令行 `--simulator` / `--real` > 本字段 > 默认模拟。
    """
    try:
        path = paths.resolve('配置/system.yaml')
        if not path.exists():
            return None
        import yaml as _yaml
        with open(path, encoding='utf-8') as f:
            cfg = _yaml.safe_load(f) or {}
        value = (cfg.get('system') or {}).get('simulation_mode')
        return value if isinstance(value, bool) else None
    except Exception as e:
        logger.warning("读取 system.simulation_mode 失败，按默认模拟模式处理: %s", e)
        return None


def _real_devices_ready() -> bool:
    """``devices_real.yaml`` 是否存在且 ``devices`` 非空（不带 --real 时的软检查）。"""
    try:
        import yaml as _yaml
        path = paths.resolve(paths.get_config_path('devices_real.yaml'))
        if not path.exists():
            return False
        with open(path, encoding='utf-8') as f:
            cfg = _yaml.safe_load(f) or {}
        return bool(cfg.get('devices'))
    except Exception as e:
        logger.warning("检查 devices_real.yaml 失败: %s", e)
        return False


def _resolve_listen_port(edition: str, simulation_mode: bool, web_config) -> int:
    """根据运行版本与环境变量解析 Web 监听端口。"""
    if edition == 'simulator':
        return int(web_config.PORT)
    if edition == 'real':
        if os.environ.get('SCADA_REAL_PORT'):
            return int(web_config.REAL_PORT)
        if os.environ.get('SCADA_PORT'):
            return int(web_config.PORT)
        return int(web_config.REAL_PORT)
    return int(web_config.REAL_PORT if not simulation_mode else web_config.PORT)


def _resolve_startup_mode(argv=None) -> tuple[str, bool, bool, str, str]:
    """解析启动版本与运行模式，返回 ``(edition, sim_live_mode, simulation_mode, config_path, db_path)``。"""
    args = list(sys.argv[1:] if argv is None else argv)

    try:
        cli_edition = parse_cli_edition(args, strict=True)
    except ValueError as exc:
        logger.error("无效的启动版本参数: %s", exc)
        print(f"ERROR: {exc}")
        sys.exit(1)

    if cli_edition is not None:
        set_runtime_edition(cli_edition)

    edition = get_edition()
    logger.info("运行版本 (Edition): %s", edition)

    if edition == 'simulator':
        if '--real' in args:
            logger.error("模拟版（Simulator Edition）禁止使用 --real 参数启动真实设备模式")
            print("ERROR: 模拟版（Simulator Edition）禁止使用 --real 启动真实设备模式")
            sys.exit(1)
        sim_live_mode = '--sim-live' in args
        if '--simulator' in args:
            logger.warning("模拟版已强制使用内置仿真模式（simulation_mode=True），忽略 --simulator 参数")
        simulation_mode = True
        config_path = paths.get_config_path('devices_simulated.yaml')
        db_path = paths.get_db_path('simulated')
        if sim_live_mode:
            logger.info("模拟版-真实协议线模式：起模拟服务端，采集层用真实客户端连接")
        else:
            logger.info("模拟版（Simulator Edition）：强制模拟模式（忽略 system.yaml 持久化开关）")
        return edition, sim_live_mode, simulation_mode, config_path, db_path

    if edition == 'real':
        sim_live_mode = False
        if '--simulator' in args or '--sim-live' in args:
            logger.warning("真实版（Real Edition）禁止进入模拟模式，已忽略模拟启动参数")
        simulation_mode = False
        config_path = paths.get_config_path('devices_real.yaml')
        db_path = paths.get_db_path('real')
        # 桌面端真实版首次启动时，允许空/缺失 devices_real.yaml cleanly 启动至 0 台设备，
        # 以便操作员登录改密后在界面添加真实设备（不走裸 CLI --real 的 sys.exit(1) 崩溃路径）。
        _real_cfg_file = paths.resolve(config_path)
        if not _real_cfg_file.exists():
            _real_cfg_file.parent.mkdir(parents=True, exist_ok=True)
            from core.config_io import dump_yaml
            if not dump_yaml(_real_cfg_file, {'devices': []}):
                logger.warning("自动创建空真实设备清单失败: %s（将以 0 台设备继续启动）", _real_cfg_file)
            else:
                logger.warning(
                    "真实版首次启动：真实设备清单 %s 不存在，已自动初始化空清单 (devices: [])，"
                    "请登录后修改初始密码并在设备管理页面添加真实设备",
                    _real_cfg_file,
                )
        else:
            try:
                import yaml as _yaml
                with open(_real_cfg_file, encoding='utf-8') as _f:
                    _real_cfg = _yaml.safe_load(_f) or {}
                if isinstance(_real_cfg, dict) and not (_real_cfg.get('devices') or []):
                    logger.warning(
                        "真实版以 0 台设备启动：%s 中尚无设备，请登录后在设备管理页面添加真实设备",
                        _real_cfg_file,
                    )
            except Exception as _e:
                logger.warning("预检查真实设备清单 %s 失败（交由 RealDeviceManager 处理）: %s",
                               _real_cfg_file, _e)
        logger.info("真实版（Real Edition）：强制真实设备模式（simulation_mode=False）")
        return edition, sim_live_mode, simulation_mode, config_path, db_path

    # 标准/开发版（edition == 'standard'）：完整保留既有 CLI 与持久化切换语义
    sim_live_mode = '--sim-live' in args
    if sim_live_mode:
        simulation_mode = True
        config_path = paths.get_config_path('devices_simulated.yaml')
        db_path = paths.get_db_path('simulated')
        logger.info("模拟-真实协议线模式：起模拟服务端，采集层用真实客户端连接")
    elif '--simulator' in args:
        simulation_mode = False
        config_path = paths.get_config_path('devices_modbus_sim.yaml')
        db_path = paths.get_db_path('simulator')
        logger.info("模拟器模式：连接外部 Modbus TCP 模拟器（真实协议）")
    elif '--real' in args:
        simulation_mode = False
        config_path = paths.get_config_path('devices_real.yaml')
        db_path = paths.get_db_path('real')
        import yaml as _yaml
        _real_cfg_file = paths.resolve(config_path)
        _allow_fallback = '--allow-fallback' in args
        _real_devices = []
        if _real_cfg_file.exists():
            try:
                with open(_real_cfg_file, encoding='utf-8') as _f:
                    _real_cfg = _yaml.safe_load(_f) or {}
                _real_devices = _real_cfg.get('devices') or []
            except Exception as _e:
                logger.error("解析 %s 失败: %s", config_path, _e)
                print(f"ERROR: 解析真实设备清单 {config_path} 失败: {_e}")
                sys.exit(1)
        else:
            logger.error("真实设备清单文件不存在: %s", config_path)
            print(f"ERROR: 真实设备清单 {config_path} 不存在。")

        if not _real_devices:
            if _allow_fallback:
                _fallback = paths.get_config_path('devices.yaml')
                logger.warning(
                    "!! 生产配置回退已触发 !! devices_real.yaml 为空，"
                    "因 --allow-fallback 显式回退到 devices.yaml（混合清单，含真实 IP，仅限临时排障）")
                config_path = _fallback
            else:
                logger.error(
                    "真实设备清单 %s 为空（devices: []），已禁止静默回退到 devices.yaml",
                    config_path)
                print(
                    "ERROR: 真实设备清单为空，请先按 文档/ 的 schema 填写 "
                    f"{config_path}；\n"
                    "       如需临时用混合配置（含真实 IP，存在误连风险）请显式加 --allow-fallback")
                sys.exit(1)
        logger.info("真实设备模式：使用真实设备配置")
    else:
        persisted = _persisted_simulation_mode()
        if persisted is False and _real_devices_ready():
            simulation_mode = False
            config_path = paths.get_config_path('devices_real.yaml')
            db_path = paths.get_db_path('real')
            logger.info("按 配置/system.yaml 的 system.simulation_mode=false "
                        "进入真实设备模式（命令行 --simulator 可强制模拟）")
        else:
            if persisted is False:
                logger.error(
                    "配置要求真实模式（system.simulation_mode=false），但 "
                    "devices_real.yaml 缺失或 devices 为空 —— 已退回模拟模式。"
                    "要真正上生产请填写清单后带 --real 启动。")
            simulation_mode = True
            config_path = paths.get_config_path('devices_simulated.yaml')
            db_path = paths.get_db_path('simulated')
            logger.info("模拟模式：使用模拟设备配置")

    return edition, sim_live_mode, simulation_mode, config_path, db_path


def main():
    """主函数"""
    try:
        logger.info("正在启动工业数据采集与监控系统...")

        # 启动时验证配置文件Schema
        validate_startup_configs()

        from 存储层.database import Database
        from 采集层.real_device_manager import RealDeviceManager
        from 采集层.simulated_device_manager import SimulatedDeviceManager
        from 报警层.alarm_manager import AlarmManager
        from 采集层.data_collector import DataCollector
        from 展示层.routes import create_app

        edition, sim_live_mode, simulation_mode, config_path, db_path = _resolve_startup_mode()

        # 初始化数据库
        logger.info("初始化数据库...")
        database = Database(db_path)

        # 补齐缺失索引（P1-6）。必须放在建库之后、开始采集之前：
        # 采集一旦跑起来，history_data/alarm_records 就会持续写入，
        # 事后补索引要在大表上重建、代价高得多。
        # ensure_indexes 是幂等的——已有索引原样跳过，单条失败不影响其它索引。
        from core.index_bootstrap import ensure_indexes
        index_result = ensure_indexes(database)
        logger.info(
            "数据库索引就绪: 新建 %d 个, 已存在 %d 个, 失败 %d 个",
            len(index_result['created']),
            len(index_result['already_existed']),
            len(index_result['failed']),
        )

        # 运维清理工具接线（round 162）。`core/ops_tools.py` 的全局单例 `data_cleaner`
        # 默认 `_db_path = None`，而 `set_db_path()` 此前**全仓库无任何调用方** ——
        # 结果是管理端 `POST /api/ops/cleanup/history` 100% 失败：`sqlite3.connect(None)`
        # 抛 TypeError，被 `except Exception` 收成 `{'status': 'error'}`，
        # 再被 `success_response` 包成 HTTP 200 → 界面显示"清理成功"，实际一行没删。
        # 与 ensure_indexes 同理，必须放在建库之后。
        #
        # `db_maintainer`（round 242）：同一批全局单例里**漏了这一个** ——
        # 它的 `set_db_path()` 同样零调用方，于是 `/api/ops/db/vacuum|reindex|analyze|
        # tables|integrity` 五个端点 100% 失败：`_get_conn()` 抛
        # 「数据库路径未设置」，`vacuum()` 甚至先撞 `os.path.getsize(None)` 的
        # TypeError。数据库维护整个功能区在生产环境从未成功执行过一次。
        from core.ops_tools import data_cleaner, db_maintainer
        data_cleaner.set_db_path(str(db_path))
        db_maintainer.set_db_path(str(db_path))
        logger.info("运维工具已接线: %s", db_path)

        # 数据保留策略调度接线（round 209）。
        #
        # `配置/system.yaml` 的 `database.retention`（历史 30 / 报警 90 / 归档 365 天）
        # 与 `存储层/database.py` 的 `enforce_retention_policy` 此前**生产路径零调用、
        # 全仓零调度器** —— 实测 679 MB 的 scada_simulated.db 里 105,028 条报警
        # 全是 5 月的（约 150 天前），配置说只留 90 天却一行没删。
        #
        # 刻意**不在这里判「配置是否启用」**：判断放在每轮里（`enforce_once`），
        # 这样「跑起来之后运维才去配置里打开」也能生效，不需要重启。
        # 也刻意**不阻塞启动**：daemon 线程 + 首次延迟 60s（启动阶段要建索引、
        # 起采集，此时做大批量 DELETE 会争 IO）。
        from core.retention_scheduler import start_retention_scheduler
        start_retention_scheduler(database)

        # 模拟-真实协议线：先起服务端，再建设备管理器
        if sim_live_mode:
            from 模拟服务端.server_main import start_all, stop_all
            import atexit
            logger.info("启动模拟协议服务端...")
            _sim_summary = start_all(config_path)
            atexit.register(stop_all)
            if _sim_summary.get('errors'):
                logger.warning("部分协议未启动（其余照常）: %s",
                               '; '.join(_sim_summary['errors']))
            logger.info("模拟服务端就绪：Modbus %d 个从站 / OPC UA %s / REST %d 个 / MQTT %s",
                        len(_sim_summary.get('modbus') or {}),
                        '✓' if _sim_summary.get('opcua') else '✗',
                        len(_sim_summary.get('rest') or {}),
                        '✓' if _sim_summary.get('mqtt') else '✗')

        # 初始化设备管理器（根据模式选择不同的管理器）
        logger.info("加载设备配置...")
        if simulation_mode:
            device_manager = SimulatedDeviceManager(
                config_path, live_protocol=sim_live_mode)
        else:
            device_manager = RealDeviceManager(config_path)

        # 初始化报警管理器（含声光报警器+广播系统）
        logger.info("加载报警配置...")
        from 报警层.alarm_output import AlarmOutput
        from 报警层.broadcast_system import BroadcastSystem

        # 从alarms.yaml读取灯控设备配置
        import yaml
        alarms_config_path = paths.resolve('配置/alarms.yaml')
        # 默认值来自 AlarmOutputConfig（此前这些字段全是装饰品：
        # run.py 写死 enabled=True + simulation=系统模式，host/port/do_mapping
        # 只能靠 YAML，改 config.py 一点用都没有）。YAML 里写了的键仍然优先。
        alarm_output_simulation = simulation_mode or AlarmOutputConfig.SIMULATION
        if AlarmOutputConfig.SIMULATION and not simulation_mode:
            logger.warning(
                "AlarmOutputConfig.SIMULATION=True：系统跑在真实设备模式，"
                "但声光输出被强制为模拟 —— 现场灯塔/蜂鸣器不会被驱动"
            )
        alarm_output_cfg = {
            'enabled': AlarmOutputConfig.ENABLED,
            'simulation': alarm_output_simulation,
            'modbus': {
                'host': AlarmOutputConfig.MODBUS_HOST,
                'port': AlarmOutputConfig.MODBUS_PORT,
                'slave_id': AlarmOutputConfig.MODBUS_SLAVE_ID,
            },
            'do_mapping': dict(AlarmOutputConfig.DO_MAPPING),
        }
        if alarms_config_path.exists():
            with open(alarms_config_path, 'r', encoding='utf-8') as f:
                alarms_yaml = yaml.safe_load(f) or {}
            ao_cfg = alarms_yaml.get('alarm_output', {})
            if ao_cfg:
                # 使用Patlite信号灯塔作为主输出
                tower = ao_cfg.get('signal_tower', {})
                alarm_output_cfg.update({
                    'modbus': {
                        'host': tower.get('host', '192.168.1.70'),
                        'port': tower.get('port', 502),
                        'slave_id': tower.get('slave_id', 1),
                    },
                    'do_mapping': tower.get('do_mapping', {
                        'red_light': 0, 'yellow_light': 1,
                        'green_light': 2, 'buzzer': 5
                    }),
                })
                logger.info(f"灯控设备: {tower.get('device_id')} @ {tower.get('host')}")
        alarm_output = AlarmOutput(alarm_output_cfg)
        # 广播系统默认值来自 BroadcastConfig（此前 areas / 模板 / 开关
        # 全是硬编码在 run.py 里的字面量，改 config.py 不起作用）
        broadcast_simulation = simulation_mode or BroadcastConfig.SIMULATION
        if BroadcastConfig.SIMULATION and not simulation_mode:
            logger.warning(
                "BroadcastConfig.SIMULATION=True：系统跑在真实设备模式，"
                "但广播被强制为模拟 —— 现场功放不会被驱动"
            )
        broadcast_system = BroadcastSystem({
            'enabled': BroadcastConfig.ENABLED,
            'simulation': broadcast_simulation,
            'areas': list(BroadcastConfig.AREAS),
            'default_area': 'all',
            'preset_templates': dict(BroadcastConfig.PRESET_TEMPLATES),
            'mqtt': {
                'broker': BroadcastConfig.MQTT_BROKER,
                'port': BroadcastConfig.MQTT_PORT,
            },
            'topic_prefix': BroadcastConfig.TOPIC_PREFIX,
        })
        alarm_manager = AlarmManager(database, '配置/alarms.yaml',
                                     alarm_output=alarm_output,
                                     broadcast_system=broadcast_system)

        # 初始化数据采集器（注入智能层模块）
        logger.info("初始化数据采集器...")

        # 初始化工业4.0智能层
        logger.info("初始化智能层模块...")
        from 智能层.predictive_maintenance import PredictiveMaintenance
        from 智能层.oee_calculator import OEECalculator
        from 智能层.spc_analyzer import SPCAnalyzer
        from 智能层.energy_manager import EnergyManager
        from 智能层.edge_decision import EdgeDecisionEngine
        from 智能层.device_control import DeviceControlSafety
        from 智能层.vibration_analyzer import VibrationAnalyzer

        predictive_maintenance = PredictiveMaintenance(database)
        oee_calculator = OEECalculator(database)
        spc_analyzer = SPCAnalyzer(database)
        energy_manager = EnergyManager(database)
        edge_decision = EdgeDecisionEngine(database)
        device_control = DeviceControlSafety(database, device_manager, alarm_manager)
        vibration_analyzer = VibrationAnalyzer(database)

        # 初始化TDengine适配器（可选，需要TDengine服务）
        realtime_bridge = None
        tsdb_adapter = None
        try:
            from 智能层.tsdb_adapter import TSDBAdapter, RealtimeDataBridge
            from timeseries.tdengine_client import TDengineClient

            # 这里原有一行 `import os`。它是**函数内**的 import，会让 Python 把
            # 整个 main() 里的 `os` 都当成局部变量 —— 于是本行**之前**任何使用
            # os 的代码都会抛
            #   UnboundLocalError: cannot access local variable 'os'
            # 模块级第 6 行已有 import os，这里删掉即可。
            # 环境变量解析收口在 config.py（TDengineConfig），这里不再重复读一遍：
            # 两处各自 `os.environ.get(...)` 时，改默认值只改一处、另一处悄悄不一致。
            tdengine = TDengineClient(
                TDengineConfig.HOST, TDengineConfig.PORT,
                user=TDengineConfig.USER,
                password=TDengineConfig.PASSWORD,
                database=TDengineConfig.DATABASE,
            )
            if tdengine.connect():
                tdengine.init_tables()

                # 创建实时数据桥接器
                realtime_bridge = RealtimeDataBridge(tdengine)

                # 创建智能层适配器
                tsdb_adapter = TSDBAdapter(
                    tdengine,
                    oee_calculator=oee_calculator,
                    predictive_maintenance=predictive_maintenance,
                    spc_analyzer=spc_analyzer,
                    energy_manager=energy_manager
                )

                logger.info("TDengine适配器初始化成功")
            else:
                logger.warning("TDengine连接失败，跳过TDengine集成")
        except Exception as e:
            logger.warning(f"TDengine初始化失败（可选组件）: {e}")

        # 注册边缘决策的动作回调
        def edge_set_alarm(message, level='warning'):
            """边缘决策报警回调。

            round 261：原来这里直接 `database.insert_alarm(alarm_id=f'edge_{秒}')` ——
            绕开了报警管理层（无去重、无升级、不触发声光/广播/WebSocket），
            而且**每秒生成一个新 alarm_id**，`insert_alarm` 的「同一条未确认记录」
            永远命中不了：真实库 `data/scada.db` 里 9 天堆了 **20931 条**同义记录
            （同一个「管道压力超限」），占全库报警 44%。
            现在改为按消息内容派生**稳定 ID**，并走 `raise_external_alarm`
            的完整链路。
            """
            import hashlib
            from datetime import datetime

            logger.warning(f"[边缘决策报警] [{str(level).upper()}] {message}")
            # `usedforsecurity=False`：这里只是**派生稳定 ID**，不是安全用途。
            # 显式声明后，FIPS 环境下也不会因为用 sha1 被拒。
            digest = hashlib.sha1(str(message).encode('utf-8'),
                                   usedforsecurity=False).hexdigest()[:10]
            try:
                # BUG-050：**返回值必须透传**。`raise_external_alarm` 失败时
                # 返回 False（不抛异常），原来这里丢掉返回值 → 决策引擎看不到
                # 失败，照样记「联锁已触发」。回调返回 None 时引擎按"无结论"
                # 处理，只有明确的 False 才算失败。
                return alarm_manager.raise_external_alarm(
                    alarm_id=f'edge_{digest}',
                    message=str(message),
                    level=level,
                    device_id='edge_decision',
                    register_name='auto',
                    timestamp=datetime.now(),
                )
            except Exception as e:
                logger.error(f"边缘决策报警登记失败: {e}")
                return False

        edge_decision.register_action('set_alarm', edge_set_alarm)

        data_collector = DataCollector(
            device_manager, database, alarm_manager,
            predictive_maintenance=predictive_maintenance,
            oee_calculator=oee_calculator,
            spc_analyzer=spc_analyzer,
            energy_manager=energy_manager,
            edge_decision=edge_decision,
            device_control=device_control,
            realtime_bridge=realtime_bridge,
            vibration_analyzer=vibration_analyzer,
        )

        # round 312：设备**被删除**时，通知各模块清掉按 device_id 索引的运行时状态。
        #
        # 为什么要在这里注册（而不是在 `api_devices` 里）：
        # 设备消失有**两条**路径 —— ①界面上删（`remove_device`）；
        # ②`devices.yaml` 热重载把设备删了（`reload_config` 的差集）。
        # 第 ② 条完全不经过 API 层，所以清理逻辑必须挂在
        # `core.device_lifecycle` 的事件上，而不是某个 handler 里。
        #
        # 监听器**显式捕获模块实例**、不碰 `current_app`：
        # 热重载发生在后台维护线程里，那里没有 app context。
        def _forget_device_state(device_id: str) -> None:
            # round 360：**加上 `alarm_manager`** —— 它此前只清 8 个模块，
            # 而报警层的「已触发标记 / 旁路 / 冷却 / 升级跟踪」同样按设备存。
            # （`alarm_manager.forget_device` 是 round 356 新增的）
            for _mod in (data_collector, device_control, alarm_manager,
                         edge_decision, oee_calculator, energy_manager,
                         vibration_analyzer, predictive_maintenance,
                         spc_analyzer, tsdb_adapter):
                if _mod is None:
                    continue
                _fn = getattr(_mod, 'forget_device', None)
                if callable(_fn):
                    _fn(device_id)

        from core.device_lifecycle import add_device_remove_listener
        add_device_remove_listener(_forget_device_state)
        logger.info("已注册设备删除监听器（清理 OEE/能耗/振动/预测维护/SPC/安全联锁/时序）")

        # 创建Flask应用
        logger.info("创建Web应用...")
        app = create_app(database, device_manager, alarm_manager, data_collector,
                         predictive_maintenance=predictive_maintenance,
                         oee_calculator=oee_calculator,
                         spc_analyzer=spc_analyzer,
                         energy_manager=energy_manager,
                         edge_decision=edge_decision,
                         device_control=device_control,
                         vibration_analyzer=vibration_analyzer)

        # 将启动时间传递给app
        app.system_start_time = SYSTEM_START_TIME

        # CSRF 防护 (GB/T 37980) 已由 `create_app()` 内部挂载（round 340）。
        # 这里保留一次**幂等**调用，只为兼容"run.py 之外直接拿 app 再补挂"的
        # 历史用法；`CSRFProtection.init_app` 会识别 `app.extensions`
        # 里的标记并直接返回，不会重复注册 before_request。
        from core.csrf_protection import csrf
        csrf.init_app(app)

        # 注册健康检查（内置检查 + 周期自动扫描）
        logger.info("注册健康检查...")
        from core.health_checker import HealthChecker
        HealthChecker.register_default_checks(
            database=database,
            device_manager=device_manager,
            data_collector=data_collector,
        )
        HealthChecker.start_periodic_checks(interval=30)

        # 把核心模块实例注册进模块注册表。
        # 此前生产环境从未注册过任何模块 → /modules API 恒返回空；
        # chaos_engineering / health_checker 里的 get_instance('alarm_manager'
        # | 'database' | 'data_collector') 每次抛 KeyError 被吞掉，
        # 导致这些检查实际上退化成常量。
        logger.info("注册核心模块到模块注册表...")
        from core.module_registry import ModuleRegistry
        ModuleRegistry.register_instance('database', database)
        ModuleRegistry.register_instance('device_manager', device_manager)
        ModuleRegistry.register_instance('alarm_manager', alarm_manager)
        ModuleRegistry.register_instance('data_collector', data_collector)
        logger.info(f"模块注册表已就绪: {len(ModuleRegistry.get_status())} 个模块")

        # 初始化高可用管理器
        logger.info("初始化高可用管理器...")
        # 同前：删掉函数内的 `import os`（模块级已有），
        # 否则它会遮蔽模块级的 os，让 main() 里所有 os 用法变成局部变量。
        from core.ha_manager import HAManager, HARole
        ha_manager = HAManager(
            node_id=os.environ.get('HA_NODE_ID', f'node-{os.getpid()}'),
            priority=int(os.environ.get('HA_PRIORITY', '100')),
            heartbeat_interval=float(os.environ.get('HA_HEARTBEAT_INTERVAL', '2')),
            heartbeat_timeout=float(os.environ.get('HA_HEARTBEAT_TIMEOUT', '10')),
            peer_address=os.environ.get('HA_PEER_ADDRESS', ''),
            peer_port=int(os.environ.get('HA_PEER_PORT', '9999')),
            # 主备心跳 HMAC 共享密钥。两节点必须一致；启用 HA（HA_PEER_ADDRESS 非空）
            # 却没给密钥时 HAManager 会直接报错，而不是各自随机生成 —— 随机密钥会让
            # 心跳验签永远失败、进而演变成「双主」。
            shared_secret=os.environ.get('HA_SHARED_SECRET', ''),
        )

        # 后台设备连接是否已完成。角色回调要等它置位后才动采集器，否则单机模式下
        # start() 会**同步**触发 PRIMARY 回调，在设备还没连上时就把采集线程拉起来。
        _bg_ready = threading.Event()

        def _apply_ha_role(role):
            """把 HA 角色真正接到采集器上（角色闭环）。

            只有 PRIMARY 才允许采集：备节点若也跑采集/写控制，两台机器会同时向
            同一个 PLC 写入 —— 这就是「双主」并发操作冲突。历史实现里 HA 角色
            只用于打日志，采集器无条件启动，闭环完全没接上。
            """
            if not _bg_ready.is_set():
                # 后台尚未完成设备连接：初始启停交给 _background_start，避免抢跑。
                return
            if role == HARole.PRIMARY:
                logger.info("HA 角色=主节点：启动数据采集")
                data_collector.start()
            else:
                logger.info("HA 角色=备节点：停止数据采集（只监听，不采集/不写）")
                data_collector.stop()

        def _on_ha_role_change(old_role, new_role):
            logger.info(f"HA角色: {old_role.value} -> {new_role.value}")
            try:
                _apply_ha_role(new_role)
            except Exception as e:
                logger.error(f"HA 角色变更后启停采集失败: {e}", exc_info=True)

        ha_manager.set_on_role_change(_on_ha_role_change)
        ha_manager.start()
        app.ha_manager = ha_manager

        # 打印密钥指纹供运维核对。构造期已挡住「不配密钥」，但**两节点配了不同密钥**
        # 仍会互丢心跳 → 各判对端失联 → 双主。指纹是单向派生，不含密钥本身。
        if ha_manager.peer_address:
            logger.info(
                "HA 共享密钥指纹: %s —— 主备两节点必须一致（不一致会各判对端失联，导致双主）",
                ha_manager.secret_fingerprint(),
            )

        # ---- 后台连接设备 + 启动采集（不阻塞Web服务启动） ----
        def _background_start():
            """后台线程：启动维护任务 → 连接设备 → 启动采集。

            整体包在 try/except 中：此前一旦 device_manager.start_reconnect_loop()
            等方法缺失或抛错，线程会静默崩溃，data_collector/报警/智能层全都不会启动，
            外部无任何提示。现在任何异常都会被明确记录，并写进 app.background_start_error
            以便运维查询（如 /api/system/status 读取）。

            顺序说明：**后台维护任务排在最前且独占一个 try** —— 它只依赖
            database/auth_manager（本地资源），不依赖设备连接；排在链尾时会被
            connect_all 等异常拖累而不启动，而"数据保留策略自动触发"（归档任务）
            正是靠它。由 tests/test_maintenance_ordering.py 钉住顺序与独立性。
            """
            # ---- 1) 后台维护任务：先启动（不依赖设备连接）----
            try:
                from core.maintenance import start_maintenance
                maintenance_started = start_maintenance(
                    database=database,
                    auth_manager=getattr(app, 'auth_manager', None),
                    # round 263：采集中断看门狗需要报警管理器才能"报警"而不只是改状态
                    alarm_manager=alarm_manager,
                    # round 277：还要设备清单，否则已删设备的"幽灵报警"永远清不掉
                    device_manager=device_manager,
                    # round 285：devices.yaml 热重载后要同步采集任务
                    # （只换配置表不同步任务 = 删掉的设备一直重试、新增的永远不采）
                    data_collector=getattr(app, 'data_collector', None),
                    # round 318：interlocks.yaml 热重载
                    # （`_load_preset_interlocks()` 只在构造时跑一次，
                    #  改阈值必须重启才生效，且没有任何提示）
                    device_control=getattr(app, 'device_control', None),
                    # round 319：energy.yaml 热重载（电价/碳排因子改了要生效）
                    energy_manager=getattr(app, 'energy_manager', None))
                logger.info(f"后台维护任务已启动: {', '.join(maintenance_started) or '（无）'}")
            except Exception as _mt_err:
                logger.error("后台维护任务启动失败: %s", _mt_err, exc_info=True)

            try:
                # 连接所有设备（带20s超时，避免阻塞太久）
                logger.info("后台连接设备...")
                connection_results = device_manager.connect_all(timeout=20)
                for device_id, success in connection_results.items():
                    status = "成功" if success else "失败"
                    logger.info(f"  设备 {device_id}: {status}")

                # 启动断线自动重连（每30秒检查一次）
                device_manager.start_reconnect_loop(interval=30)

                # 启动数据采集 —— 仅主节点。备节点保持只读监听，
                # 晋升为主节点后由 HA 角色回调 _apply_ha_role 自动启动。
                _bg_ready.set()
                _apply_ha_role(ha_manager.role)

                # 启动智能层模块
                logger.info("启动智能层模块...")
                predictive_maintenance.start()
                oee_calculator.start()
                energy_manager.start()
                edge_decision.start()
                vibration_analyzer.start()

                # 注册边缘决策PID输出回调
                def edge_write_register(device_id, address, value):
                    """边缘决策 PID 输出回调：**必须走安全层**并明确返回成败 bool。"""
                    return _execute_edge_write_register(
                        device_manager, device_control, device_id, address, value)

                edge_decision.register_action('write_register', edge_write_register)

                # 启动TDengine适配器（如果可用）
                if realtime_bridge:
                    realtime_bridge.start()
                    logger.info("TDengine实时数据桥接器已启动")
                if tsdb_adapter:
                    devices = device_manager.get_all_devices()
                    for dev_id, dev_config in devices.items():
                        registers = dev_config.get('registers', [])
                        if registers:
                            tsdb_adapter.register_device(dev_id, registers)
                    tsdb_adapter.start()
                    logger.info("TDengine智能层适配器已启动")

                # 注：后台维护任务（数据归档 / WAL checkpoint / 缓存清理）已**上移**到
                # 本函数开头（独立 try）—— 它不依赖设备连接，不该被 connect_all 的
                # 异常拖累。见 tests/test_maintenance_ordering.py。

                # 注入WebSocket推送函数到报警管理器
                from 展示层.websocket import emit_alarm, emit_broadcast
                alarm_manager.set_websocket_emit(emit_alarm)
                broadcast_system.add_callback(lambda msg: emit_broadcast(msg))

                logger.info("后台采集服务已就绪")
            except Exception as _bg_err:
                # 关键：禁止把异常吞成静默。明确记录 + 把失败状态写到 app 上。
                logger.error("后台采集服务启动失败: %s", _bg_err, exc_info=True)
                try:
                    app.background_start_error = {
                        'error': str(_bg_err),
                        'type': type(_bg_err).__name__,
                        'timestamp': datetime.now().isoformat(),
                    }
                except Exception as _state_err:
                    # 写失败状态本身失败：绝不能掩盖原始异常，但必须留痕，
                    # 否则运维只能看到"启动失败"却不知失败原因也丢了。
                    logger.error(
                        "记录后台启动失败状态时再次异常（原始异常仍为: %s）: %s",
                        _bg_err, _state_err, exc_info=True,
                    )

        bg_thread = threading.Thread(target=_background_start, daemon=True, name="bg_device_connect")
        bg_thread.start()

        # ---- 模拟模式初始化器（主线程创建，不依赖后台连接） ----
        simulation_initializer = None
        if simulation_mode:
            logger.info("模拟模式：初始化工业4.0模块数据...")
            from core.simulation_initializer import initialize_simulation_data
            # round 255：create_app 已无条件创建（真实模式也需要它来浏览设备预设），
            # 这里只在缺失时补建，避免建两个实例。
            if getattr(app, 'simulation_initializer', None) is None:
                simulation_initializer = initialize_simulation_data(
                    device_manager, oee_calculator, predictive_maintenance,
                    spc_analyzer, energy_manager
                )
                app.simulation_initializer = simulation_initializer
            else:
                simulation_initializer = app.simulation_initializer

        # 立即启动Web服务（不等待设备连接）

        # 先确定实际监听地址（模拟=5000，真实/模拟器=5001），供横幅与 runtime.json 使用
        from config import WebConfig, SecurityConfig
        host = WebConfig.HOST
        _default_port = WebConfig.REAL_PORT if not simulation_mode else WebConfig.PORT
        port = _resolve_listen_port(edition, simulation_mode, WebConfig) or _default_port

        # 写入运行时端口文件，供 Electron 发现真实端口（避免 5000/5001 错配）。
        # 格式：{"port": int, "host": str, "pid": int, "mode": "real"|"simulated", "edition": str, "started_at": ISO}
        # 路径：<DATA_DIR>/runtime.json（paths.RUNTIME_JSON_PATH）。
        # ⚠️ 冻结 onedir 布局下 DATA_DIR = <backend_dir>/_internal/data，
        # 所以真实落点是 <backend_dir>/_internal/data/runtime.json。
        # 前端（scada-app/electron/backend-paths.js）**两种布局都探测**；
        # 读不到则回退 5000 并探测 5000/5001。
        try:
            import json as _json
            _runtime = {
                'port': int(port),
                'host': host,
                'pid': os.getpid(),
                'mode': 'real' if not simulation_mode else 'simulated',
                'edition': edition,
                'started_at': datetime.now().isoformat(),
            }
            _runtime_path = paths.RUNTIME_JSON_PATH
            _runtime_path.parent.mkdir(parents=True, exist_ok=True)
            with open(_runtime_path, 'w', encoding='utf-8') as _rf:
                _json.dump(_runtime, _rf, ensure_ascii=False, indent=2)
            logger.info("运行时端口文件已写入: %s (port=%s, mode=%s)",
                        _runtime_path, port, _runtime['mode'])
        except Exception as _re:
            logger.warning("写入运行时端口文件失败（Electron 将回退 5000）: %s", _re)

        # 启动Web服务
        mode_str = "真实设备模式" if not simulation_mode else "模拟模式：使用仿真数据"
        logger.info("启动Web服务...")
        logger.info("=" * 50)
        logger.info("工业数据采集与监控系统已启动")
        logger.info(f"访问地址: http://{host}:{port}")
        logger.info(f"（{mode_str}）")
        logger.info("=" * 50)

        # 使用routes.py中已创建的SocketIO实例（init_socketio在create_app中已调用）
        from 展示层.websocket import socketio

        # TLS/HTTPS 支持 (GB/T 35718 + GB/T 37980)
        ssl_context = None
        if SecurityConfig.TLS_ENABLED:
            import ssl
            cert_file = SecurityConfig.TLS_CERT_FILE
            key_file = SecurityConfig.TLS_KEY_FILE
            if os.path.exists(cert_file) and os.path.exists(key_file):
                ssl_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                ssl_context.load_cert_chain(cert_file, key_file)
                ssl_context.minimum_version = ssl.TLSVersion.TLSv1_2
                logger.info(f"TLS 已启用: cert={cert_file}, min_version=TLSv1.2")
            else:
                logger.warning(f"TLS 证书文件不存在: cert={cert_file}, key={key_file}")
                logger.warning("回退到 HTTP 模式，请生成证书: python -m core.generate_certs")

        if socketio is None:
            logger.warning("SocketIO未初始化，使用普通Flask服务器")
            app.run(host=host, port=port, debug=FlaskConfig.DEBUG, ssl_context=ssl_context)
        else:
            socketio.run(app, host=host, port=port, debug=FlaskConfig.DEBUG,
                        allow_unsafe_werkzeug=True, ssl_context=ssl_context)

    except KeyboardInterrupt:
        logger.info("系统正在关闭...")
        if 'data_collector' in locals():
            data_collector.stop()
        if 'tsdb_adapter' in locals() and tsdb_adapter:
            tsdb_adapter.stop()
        if 'realtime_bridge' in locals() and realtime_bridge:
            realtime_bridge.stop()
        if 'alarm_output' in locals():
            alarm_output.disconnect()
        if 'broadcast_system' in locals():
            broadcast_system.disconnect()
        if 'device_manager' in locals():
            try:
                device_manager.stop_reconnect_loop()
            except Exception as _stop_err:
                # 关停阶段异常：程序即将退出，但必须留痕以定位"退出时挂住"类问题。
                logger.warning(
                    "停止设备重连循环失败: %s", _stop_err, exc_info=True,
                )
            device_manager.disconnect_all()
        if 'alarm_manager' in locals():
            # 停止升级/洪水定时器 + 配置热重载线程（stop() 幂等）
            alarm_manager.stop()
        if 'ha_manager' in locals():
            ha_manager.stop()
        if 'HealthChecker' in locals():
            HealthChecker.stop_periodic_checks()
        # 停止后台维护任务（幂等）
        from core.maintenance import stop_maintenance
        stop_maintenance()
        logger.info("系统已关闭")

    except Exception as e:
        logger.error(f"系统启动失败: {e}", exc_info=True)
        sys.exit(1)


if __name__ == '__main__':
    main()
