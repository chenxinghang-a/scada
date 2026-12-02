"""
Flask路由模块
定义Web页面路由
"""

import logging
import os
import threading
import time
from pathlib import Path as _Path
_BASE_DIR = _Path(__file__).resolve().parent.parent  # industrial_scada/

import jwt
from flask import Flask, render_template, jsonify, request, redirect, url_for, g, current_app
from flask_socketio import SocketIO

logger = logging.getLogger(__name__)

from .api import register_api_blueprints
from .websocket import init_socketio
from core.rate_limiter import create_limiter
from core.circuit_breaker import circuit_breaker_manager
from core.dynamic_rate_limiter import dynamic_rate_limiter
from core.degradation_manager import degradation_manager
from core.edition import get_edition, is_edition_locked
from core.version import get_version
from 用户层.auth import AuthManager
from config import AuthConfig


def create_app(database, device_manager, alarm_manager, data_collector,
               predictive_maintenance=None, oee_calculator=None,
               spc_analyzer=None, energy_manager=None, edge_decision=None,
               device_control=None, vibration_analyzer=None):
    """
    创建Flask应用

    Args:
        database: 数据库实例
        device_manager: 设备管理器实例
        alarm_manager: 报警管理器实例
        data_collector: 数据采集器实例
        predictive_maintenance: 预测性维护实例（可选）
        oee_calculator: OEE计算器实例（可选）
        spc_analyzer: SPC分析器实例（可选）
        energy_manager: 能源管理实例（可选）
        edge_decision: 边缘决策引擎实例（可选）
        device_control: 设备控制安全管理实例（可选）
        vibration_analyzer: 振动分析器实例（可选）

    Returns:
        Flask: Flask应用实例
    """
    app = Flask(__name__,
                template_folder=str(_BASE_DIR / '模板'),
                static_folder=str(_BASE_DIR / '静态资源'),
                static_url_path='/static')

    from config import FlaskConfig, SecurityConfig
    app.config['SECRET_KEY'] = FlaskConfig.SECRET_KEY

    # 请求体上限（`SCADA_MAX_CONTENT_MB`，默认 16MB）。
    #
    # ⚠️ 这个旋钮此前是**装饰品**：`FlaskConfig.MAX_CONTENT_LENGTH` 定义在
    # config.py 里，但全库没有任何一处把它交给 Flask，于是 Werkzeug 用默认值
    # （不限制）—— 任何带认证的接口都能被一个超大 JSON body 顶到 OOM。
    # `MAX_CONTENT_LENGTH` 是 Flask 读取的标准键，赋值后 Werkzeug 在解析
    # 请求体时就会拒绝超限请求（413），不需要逐个端点写校验。
    app.config['MAX_CONTENT_LENGTH'] = FlaskConfig.MAX_CONTENT_LENGTH

    # ---- 并发请求上限（`SCADA_MAX_CONCURRENT`，默认 100）----
    # 这个旋钮此前也是装饰品：`FlaskConfig.MAX_CONCURRENT_REQUESTS` 定义了但没人读。
    # 没有它时，慢请求（DB 锁等待 / 设备 I/O）会让 WSGI 线程无限堆积，
    # 最终把内存和 SQLite 连接数一起吃满 —— 而且**没有任何提示**，
    # 表现为「系统越用越慢、最后连健康检查都超时」。
    # 用 BoundedSemaphore 而不是 Lock：多释放一次会立刻抛异常，不会被掩盖。
    _request_slots = threading.BoundedSemaphore(FlaskConfig.MAX_CONCURRENT_REQUESTS)
    app.extensions['request_slots'] = _request_slots
    _slow_request_seconds = FlaskConfig.REQUEST_TIMEOUT

    @app.before_request
    def _acquire_request_slot():
        # 静态资源不占槽位：一个页面几十个 js/css 请求会把 API 挤掉
        if request.path.startswith('/static/'):
            return None
        if not _request_slots.acquire(blocking=False):
            logger.warning(
                "并发请求已达上限 %d，拒绝 %s %s",
                FlaskConfig.MAX_CONCURRENT_REQUESTS, request.method, request.path,
            )
            resp = jsonify({
                'success': False,
                'error': '服务器繁忙（并发请求已达上限），请稍后重试',
                'error_code': 'TOO_MANY_CONCURRENT_REQUESTS',
            })
            resp.status_code = 503
            resp.headers['Retry-After'] = '1'
            return resp
        g._request_slot_held = True
        g._request_started_at = time.monotonic()
        return None

    @app.teardown_request
    def _release_request_slot(exc):
        # 注意：`before_request` 短路（返回 503）时本函数**仍会执行**，
        # 但那时没有取到槽位，靠 `_request_slot_held` 区分，避免多释放。
        if getattr(g, '_request_slot_held', False):
            g._request_slot_held = False
            _request_slots.release()

    @app.after_request
    def _warn_slow_request(response):
        started = getattr(g, '_request_started_at', None)
        if started is not None:
            elapsed = time.monotonic() - started
            # Prometheus：HTTP 请求数与耗时（round 253）。
            #
            # ⚠️ 标签必须用**路由模板**（`/api/devices/<id>`），不能用
            # `request.path`（`/api/devices/dev123`）—— 后者每个设备 id 都会
            # 生成一个新时间序列，指标内存无界增长，Prometheus 侧也会爆。
            # 未匹配到路由时统一归到 `<unmatched>`，同样是为了基数可控。
            try:
                from core.metrics import HTTP_REQUESTS, HTTP_DURATION
                rule = request.url_rule
                endpoint = rule.rule if rule is not None else '<unmatched>'
                status = str(response.status_code)
                HTTP_REQUESTS.labels(
                    method=request.method, endpoint=endpoint, status=status).inc()
                HTTP_DURATION.labels(
                    method=request.method, endpoint=endpoint).observe(elapsed)
            except Exception as e:      # noqa: BLE001 —— 指标失败不能影响响应
                logger.debug("HTTP 指标打点失败: %s", e)

            if elapsed > _slow_request_seconds:
                # `SCADA_REQUEST_TIMEOUT` 的语义是「一个请求最多该花多久」。
                # WSGI 里没法安全地中途杀掉处理函数，所以这里做成**可观测**的
                # 硬阈值告警：超了就打 WARNING 并带在响应头里，
                # 而不是假装「超时会被中止」。
                logger.warning(
                    "慢请求 %.1fs（阈值 %ds）: %s %s",
                    elapsed, _slow_request_seconds, request.method, request.path,
                )
                response.headers['X-Slow-Request'] = f'{elapsed:.1f}s'
        return response

    # 登记「当前进程实际在用的库路径」（唯一真源）—— 入口在这里登记一次，
    # 别的模块（性能指标、运维工具…）只读，避免各自去猜模式。
    # 实测背景（2026-10-11，round 212）：api_performance 写死 data/scada.db，
    # 而模拟模式实际用 data/scada_simulated.db → 性能页永远显示 0.0MB / 0 条。
    # 而 data/ 下两个库**同时存在**，「取第一个存在的」这种猜法会静默指错，
    # 所以必须由入口登记。
    try:
        import paths as _paths
        _paths.set_active_db_path(getattr(database, 'db_path', None))
        if _paths.get_active_db_path() is not None:
            logger.debug("已登记当前库路径: %s", _paths.get_active_db_path())
        else:
            logger.warning("无法登记当前库路径（database 未暴露 db_path）—— "
                           "性能指标将报告 unknown 而非猜测值")
    except Exception as e:  # noqa: BLE001 —— 登记失败不该让建应用失败
        logger.warning("登记当前库路径失败（非致命）: %s", e)

    # 初始化认证管理器
    auth_manager = AuthManager(database)

    # 速率限制 (GB/T 22239 等保2.0)
    limiter = create_limiter(app)
    app.limiter = limiter

    # 动态限流器 - 关联Flask-Limiter并启动
    dynamic_rate_limiter.set_flask_limiter(limiter)
    try:
        dynamic_rate_limiter.start()
    except Exception as e:
        logger.warning(f"动态限流器启动失败（非致命）: {e}")

    # 熔断器管理器 - 注册内置熔断器
    circuit_breaker_manager.get_or_create('database', failure_threshold=3, recovery_timeout=60)
    circuit_breaker_manager.get_or_create('device_comm', failure_threshold=5, recovery_timeout=30)
    circuit_breaker_manager.get_or_create('alarm_system', failure_threshold=3, recovery_timeout=45)

    # 降级管理器 - 注册默认触发器并启动
    def _health_degrade_trigger():
        """基于健康检查的降级触发器"""
        try:
            from core.health_checker import HealthChecker, HealthStatus
            status = HealthChecker.get_status()
            unhealthy_count = sum(
                1 for s in status.get('checks', {}).values()
                if s.get('status') == HealthStatus.UNHEALTHY
            )
            if unhealthy_count >= 3:
                from core.degradation_manager import DegradationLevel
                return DegradationLevel.SEVERE
            elif unhealthy_count >= 2:
                return DegradationLevel.MODERATE
            elif unhealthy_count >= 1:
                return DegradationLevel.LIGHT
        except Exception as e:
            # 健康检查读取失败会导致降级触发器失明：系统实际已不健康却不会降级，
            # 属于安全机制失效（功能降级），必须留痕
            logger.warning("健康降级触发器执行失败，本次将不做降级判定: %s", e)
        return None

    degradation_manager.register_trigger(_health_degrade_trigger)
    try:
        degradation_manager.start()
    except Exception as e:
        logger.warning(f"降级管理器启动失败（非致命）: {e}")

    # 请求追踪与响应时间中间件
    from core.request_tracking import init_request_tracking
    init_request_tracking(app)

    # 请求去重（防止重复提交）
    from core.request_dedup import init_request_dedup
    init_request_dedup(app)

    # 注册API蓝图（模块化拆分后的多个Blueprint）
    register_api_blueprints(app)

    # CSRF 防护（GB/T 37980）—— **必须在这里挂，不能只在 run.py 挂**。
    #
    # round 340：此前唯一调用点是 `run.py`，于是「create_app 返回的 app
    # 没有 CSRF」是一个合法状态。任何不走 run.py 的入口（WSGI 部署、
    # 嵌入式调用、测试夹具、将来新增的启动方式）都会静默失去 CSRF，
    # 而 SecurityConfig.CSRF_ENABLED 仍是 true、日志也不会报 ——
    # 与 round 255 修的 `data_cleaner.set_db_path()` 完全同形状
    # （接线写在入口脚本里，而正确位置是 create_app）。
    #
    # init_app 现在是幂等的，run.py 里那句保留也不会重复注册。
    from core.csrf_protection import csrf as _csrf
    _csrf.init_app(app)

    # 分级限流绑定：登录/改密接口严格限流，防暴力破解与令牌被盗后暴力改密
    from core.rate_limiter import apply_endpoint_limits
    apply_endpoint_limits(app, limiter)

    # 初始化WebSocket
    socketio = init_socketio(app, database, data_collector)

    # 存储实例
    app.database = database
    app.device_manager = device_manager
    app.alarm_manager = alarm_manager
    app.data_collector = data_collector
    app.auth_manager = auth_manager

    # 工业4.0智能层实例
    app.predictive_maintenance = predictive_maintenance
    app.oee_calculator = oee_calculator
    app.spc_analyzer = spc_analyzer
    app.energy_manager = energy_manager
    app.edge_decision = edge_decision
    app.device_control = device_control
    app.vibration_analyzer = vibration_analyzer

    # 运维工具的单例接线（round 255）。
    #
    # 此前 `data_cleaner` / `db_maintainer` 的 `set_db_path()` 只写在 `run.py` 里，
    # 于是**任何不走 run.py 的入口**（测试夹具、WSGI 部署、嵌入式调用）都会
    # 拿到 `_db_path=None` 的单例 —— `/api/ops/db/*` 与 `/api/ops/cleanup/*`
    # 直接 500「数据库路径未设置」。
    #
    # 接线位置应该在**创建 app 的地方**（这里能拿到 database），
    # 而不是某一个入口脚本。run.py 里那句调用保留（幂等），
    # 但正确性不再依赖它。
    try:
        from core.ops_tools import data_cleaner, db_maintainer
        db_path = getattr(database, 'db_path', None)
        if db_path:
            data_cleaner.set_db_path(str(db_path))
            db_maintainer.set_db_path(str(db_path))
            logger.debug("运维工具已接线: %s", db_path)
        else:
            logger.warning(
                "数据库实例没有 db_path —— 运维清理/维护接口会返回"
                "「数据库路径未设置」。这属于装配问题，请检查 database 的构造")
    except Exception as e:      # noqa: BLE001 —— 接线失败不该阻断建 app
        logger.error("运维工具接线失败（/api/ops/db/* 将不可用）: %s", e, exc_info=True)

    # 模拟初始化器（设备预设浏览/添加）。
    #
    # round 255：此前**只在 run.py 的模拟模式分支里创建**，于是真实模式
    # （simulation_mode=False）下 `app.simulation_initializer` 不存在 →
    # `GET /api/devices/presets` 直接 500「模拟初始化器未加载」，
    # 而设备预设是"添加设备"用的**模板**，与模拟/真实模式无关。
    #
    # `initialize_simulation_data()` 重写后只创建实例、不再预设设备
    # （见其 docstring），成本极低，所以这里无条件创建。
    try:
        if getattr(app, 'simulation_initializer', None) is None:
            from core.simulation_initializer import initialize_simulation_data
            app.simulation_initializer = initialize_simulation_data(
                device_manager, oee_calculator, predictive_maintenance,
                spc_analyzer, energy_manager)
    except Exception as e:      # noqa: BLE001
        logger.error("模拟初始化器创建失败（/api/devices/presets 将不可用）: %s",
                     e, exc_info=True)

    # 安全响应头 (GB/T 22239 等保2.0)
    @app.after_request
    def add_security_headers(response):
        if not SecurityConfig.SECURITY_HEADERS:
            return response
        # 防止点击劫持
        response.headers['X-Frame-Options'] = 'SAMEORIGIN'
        # 防止MIME类型嗅探
        response.headers['X-Content-Type-Options'] = 'nosniff'
        # 内容安全策略 - 允许CDN资源 (GB/T 33008 + GB/T 37980)
        csp_directives = [
            "default-src 'self'",
            "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://cdnjs.cloudflare.com https://cdn.socket.io" + (' ' + ' '.join(SecurityConfig.CSP_EXTRA_SCRIPTS) if SecurityConfig.CSP_EXTRA_SCRIPTS else ''),
            "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://cdnjs.cloudflare.com https://fonts.googleapis.com",
            "font-src 'self' https://fonts.gstatic.com https://cdn.jsdelivr.net",
            "img-src 'self' data: blob:",
            "connect-src 'self' ws: wss:",
            "frame-ancestors 'self'",
        ]
        response.headers['Content-Security-Policy'] = '; '.join(csp_directives)
        # 严格传输安全 (HTTPS时启用，或配置强制启用TLS时)
        if request.is_secure or SecurityConfig.TLS_ENABLED:
            response.headers['Strict-Transport-Security'] = f'max-age={SecurityConfig.HSTS_MAX_AGE}; includeSubDomains'
        # 引荐来源策略
        response.headers['Referrer-Policy'] = 'strict-origin-when-cross-origin'
        # 权限策略
        response.headers['Permissions-Policy'] = 'camera=(), microphone=(), geolocation=()'
        return response

    @app.context_processor
    def inject_edition_context():
        """注入版本标识、锁定状态与系统版本号到全部 Jinja2 模板。"""
        return {
            'scada_edition': get_edition(),
            'scada_edition_locked': is_edition_locked(),
            'scada_version': get_version(),
        }

    # 页面级认证 - 等保2.0 (GB/T 22239)
    # 所有页面路由检查JWT，API路由已有自己的jwt_required装饰器
    @app.before_request
    def check_page_auth():
        """页面级JWT认证 - 等保2.0要求"""
        path = request.path

        # 跳过API路由（已有自己的认证）、静态资源、登录页及强制改密页
        if path.startswith(('/api/', '/static/')) or path in ('/login', '/force-change-password'):
            return None

        # round 306：**/metrics 必须能被 Prometheus 抓到**。
        # 它不在上面任何一个白名单里 → 抓取请求不带 cookie，被 302 到 /login，
        # 整套 HTTP 指标在实际部署中**一条都采不到**，而且没有任何报错
        # （Grafana 面板只是"没有数据"，看起来像面板没配）。
        # 当前状态是「既没采到、也没暴露」—— 纯粹的功能性失效。
        #
        # 策略：工业内网默认放行；若设置了 `PROMETHEUS_SCRAPE_TOKEN` 环境变量，
        # 则要求抓取端带 `X-Prometheus-Scrape-Token` 头（零配置可用、需要时能加固，
        # 不用改一行 Prometheus 配置就能先跑起来）。
        if path == '/metrics':
            expected = os.environ.get('PROMETHEUS_SCRAPE_TOKEN', '').strip()
            if not expected:
                return None
            if request.headers.get('X-Prometheus-Scrape-Token', '') == expected:
                return None
            logger.warning("拒绝 /metrics 抓取：scrape token 不匹配，来源=%s",
                           request.remote_addr)
            return jsonify({'error': 'forbidden'}), 403

        # 跳过favicon等**静态资源**请求。
        # BUG-063：原来判据是 `'.' in last_segment` —— 任何含点的路径都放行，
        # `/users.` / `/config.x` 之类可绕过整个页面鉴权。改成只看扩展名白名单。
        last_segment = path.split('/')[-1]
        if last_segment.rsplit('.', 1)[-1].lower() in {
                'ico', 'png', 'jpg', 'jpeg', 'gif', 'svg', 'webp',
                'css', 'js', 'map', 'woff', 'woff2', 'ttf', 'eot'}:
            return None

        # 检查JWT token（从cookie或Authorization header获取）
        token = request.cookies.get('token')
        if not token:
            auth_header = request.headers.get('Authorization', '')
            if auth_header.startswith('Bearer '):
                token = auth_header[7:]

        if not token:
            return redirect('/login')

        try:
            # Use full verification including blacklist check
            auth_manager = current_app.auth_manager
            payload = auth_manager.verify_token(token)
            if not payload:
                return redirect('/login')
            g.current_user = payload

            # 首次登录未改密前禁止访问业务页面，强制跳转改密页
            if payload.get('must_change_password') and path != '/force-change-password':
                return redirect('/force-change-password')

            # BUG-063：页面路由也必须做**角色**校验。API 侧有 `role_required`，
            # 页面此前只验证 token 有效 —— viewer（只读）可以直接打开
            # 用户管理 / 系统配置 / 设备控制页，前端按钮藏了但 URL 没藏。
            _PAGE_ROLES = {
                '/users': {'admin'},
                '/config': {'admin', 'engineer'},
                '/control': {'admin', 'engineer', 'operator'},
                '/alarm-output': {'admin', 'engineer', 'operator'},
            }
            _need = _PAGE_ROLES.get(path.rstrip('/') or '/')
            if _need and payload.get('role') not in _need:
                logger.warning("页面越权访问被拒: user=%s role=%s path=%s",
                               payload.get('username'), payload.get('role'), path)
                return jsonify({'error': '权限不足'}), 403
        except Exception:
            return redirect('/login')

        return None

    # 页面路由
    @app.route('/')
    def index():
        """首页 - 仪表盘"""
        return render_template('dashboard.html')

    @app.route('/dashboard')
    def dashboard():
        """仪表盘页面"""
        return render_template('dashboard.html')

    @app.route('/screen')
    def big_screen():
        """数据大屏（全屏工业可视化）"""
        return render_template('screen.html')

    @app.route('/history')
    def history():
        """历史数据页面"""
        return render_template('history.html')

    @app.route('/alarms')
    def alarms():
        """报警管理页面"""
        return render_template('alarms.html')

    @app.route('/config')
    def config():
        """配置页面"""
        return render_template('config.html')

    @app.route('/devices')
    def devices():
        """设备管理页面"""
        return render_template('devices.html')

    @app.route('/login')
    def login_page():
        """登录页面"""
        return render_template('login.html')

    @app.route('/force-change-password')
    def force_change_password_page():
        """首次登录强制修改密码页面"""
        return render_template('force_change_password.html')

    @app.route('/users')
    def users_page():
        """用户管理页面"""
        return render_template('users.html')

    @app.route('/control')
    def control_page():
        """设备控制页面"""
        return render_template('control.html')

    @app.route('/alarm-output')
    def alarm_output_page():
        """报警输出与广播控制页面"""
        return render_template('alarm_output.html')

    @app.route('/industry40')
    def industry40_page():
        """工业4.0智能仪表盘"""
        return render_template('industry40.html')

    # 隐藏图表分析路由
    # @app.route('/charts')
    # def charts_page():
    #     """图表自选页面"""
    #     return render_template('charts.html')

    # CSRF令牌端点 (GB/T 37980)
    @app.route('/api/csrf-token', methods=['GET'])
    def get_csrf_token():
        """获取CSRF令牌"""
        from core.csrf_protection import csrf
        token = csrf.generate_token()
        return jsonify({'csrf_token': token})

    # 站点图标。
    # 浏览器对**每个页面**都会自动请求 /favicon.ico，站点没提供时控制台就挂一条
    # 「Failed to load resource: 404」。这条噪音会淹没真正的报错 —— E2E 巡检里
    # 每个页面都"有 console error"，等于判定标准失效。
    # 用内联 SVG（齿轮），不新增静态文件依赖，也不用管 .ico 的二进制格式。
    @app.route('/favicon.ico')
    def favicon():
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
            '<rect width="32" height="32" rx="7" fill="#2563eb"/>'
            '<circle cx="16" cy="16" r="7.5" fill="none" stroke="#fff" stroke-width="2.6"/>'
            '<circle cx="16" cy="16" r="2.6" fill="#fff"/>'
            '</svg>'
        )
        return app.response_class(svg, mimetype='image/svg+xml')

    # 错误处理
    @app.errorhandler(404)
    def not_found(error):
        # 页面请求给 HTML，API 请求给 JSON。
        # 原来不分请求类型一律返回 JSON —— 用户在地址栏敲错一个字母，
        # 看到的是白底一行 {"error": "Not found"}，既不知道发生了什么、
        # 也没有回首页的入口。
        if request.path.startswith('/api/'):
            return jsonify({'error': 'Not found'}), 404
        wants_json = request.accept_mimetypes.best == 'application/json'
        if wants_json and request.accept_mimetypes['application/json'] > \
                request.accept_mimetypes['text/html']:
            return jsonify({'error': 'Not found'}), 404
        return render_template('404.html'), 404

    @app.errorhandler(500)
    def internal_error(error):
        return jsonify({'error': 'Internal server error'}), 500

    @app.errorhandler(429)
    def rate_limit_exceeded(e):
        return jsonify({
            'error': 'Rate limit exceeded',
            'message': str(e.description),
            'retry_after': e.retry_after
        }), 429

    return app
