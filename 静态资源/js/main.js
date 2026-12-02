/**
 * 工业SCADA系统主JavaScript文件
 */

// XSS 安全转义
function escapeHtml(str) {
    if (str === null || str === undefined) return '';
    return String(str).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}

/**
 * 统一处理后端返回的首次登录强制改密拦截 (403 MUST_CHANGE_PASSWORD)
 */
function handleMustChangePasswordResponse(response, data) {
    if (!response || response.status !== 403) return false;
    const isMustChange = !!(data && (data.code === 'MUST_CHANGE_PASSWORD' || data.must_change_password === true));
    if (!isMustChange) return false;

    try { localStorage.setItem('scada_must_change_password', 'true'); } catch (e) {}
    const path = window.location.pathname;
    if (path !== '/force-change-password' && path !== '/login') {
        window.location.href = '/force-change-password';
    }
    return true;
}

// 非侵入式全局 fetch 监听：任意 /api/* 请求命中 403 MUST_CHANGE_PASSWORD 时自动跳转强制改密页
(function installMustChangeFetchGuard() {
    if (typeof window.fetch !== 'function' || window.__scadaFetchGuardInstalled) return;
    window.__scadaFetchGuardInstalled = true;
    const origFetch = window.fetch.bind(window);
    window.fetch = function (input, init) {
        const promise = origFetch(input, init);
        const urlStr = typeof input === 'string' ? input : (input && input.url ? input.url : '');
        if (urlStr && urlStr.indexOf('/api/') !== -1) {
            promise.then(resp => {
                if (resp && resp.status === 403) {
                    resp.clone().json().then(data => {
                        handleMustChangePasswordResponse(resp, data);
                    }).catch(() => {});
                }
            }).catch(() => {});
        }
        return promise;
    };
})();

// 全局变量
const API_BASE = '/api';
let socket = null;
let reconnectAttempts = 0;
const MAX_RECONNECT_ATTEMPTS = 50;
const BASE_RECONNECT_DELAY = 1000;  // 1秒

/**
 * 令牌化状态样式：建立「状态类名 → 设计令牌变量」的映射
 *
 * why：本文件是全站共享脚本，此前直接向元素写入内联色值（写死的十六进制），
 * 深色模式下这些亮色底/亮色点与暗背景冲突（报警条底色偏亮刺眼）。
 * 现在 JS 只切换类名，颜色一律来自 design-tokens.css 的变量，
 * 因此深浅色主题切换时颜色会自动跟随，无需 JS 重新计算。
 */
function ensureTokenStyles() {
    if (document.getElementById('scada-token-styles')) return;

    const style = document.createElement('style');
    style.id = 'scada-token-styles';
    style.textContent = [
        // WebSocket 连接指示灯（右下角小圆点）
        '.ws-status.ws-status--connected { color: var(--color-success); }',
        '.ws-status.ws-status--disconnected { color: var(--color-danger); }',
        '.ws-status.ws-status--failed { color: var(--color-danger); }',
        '.ws-status.ws-status--error { color: var(--color-warning); }',
        '.ws-status.ws-status--reconnecting { color: var(--color-info); }',
        // 顶部报警条：等级由底色 + 下边框色条表达，不做整行 opacity 闪烁
        '.alarm-banner.alarm-banner--critical { background: var(--level-critical-soft); border-bottom-color: var(--level-critical); }',
        '.alarm-banner.alarm-banner--warning { background: var(--level-warning-soft); border-bottom-color: var(--level-warning); }',
        '.alarm-banner .text-danger { color: var(--level-critical) !important; }',
    ].join('\n');

    if (document.head) {
        document.head.appendChild(style);
    } else {
        document.addEventListener('DOMContentLoaded', () => document.head.appendChild(style), { once: true });
    }
}
ensureTokenStyles();

/**
 * 初始化WebSocket连接（带断连重连 + 指数退避）
 */
function initWebSocket() {
    const wsToken = localStorage.getItem('auth_token');
    if (!wsToken) return;

    socket = io({
        query: {token: wsToken},
        reconnection: true,
        reconnectionAttempts: MAX_RECONNECT_ATTEMPTS,
        reconnectionDelay: BASE_RECONNECT_DELAY,
        reconnectionDelayMax: 30000,  // 最大30秒
        timeout: 10000,
    });

    window.socket = socket;  // 暴露给其他JS文件

    socket.on('connect', () => {
        console.log('WebSocket connected');
        reconnectAttempts = 0;
        updateSystemStatus('online');
        updateConnectionStatus('connected');

        // 重新订阅所有设备
        resubscribeAll();
    });

    socket.on('disconnect', (reason) => {
        console.log('WebSocket disconnected:', reason);
        updateSystemStatus('offline');
        updateConnectionStatus('disconnected');

        if (reason === 'io server disconnect') {
            // 服务器主动断开，需要手动重连
            setTimeout(() => socket.connect(), BASE_RECONNECT_DELAY);
        }
        // 其他情况socket.io自动重连
    });

    socket.on('connect_error', (error) => {
        console.error('WebSocket connection error:', error.message);
        reconnectAttempts++;
        updateConnectionStatus('error');

        // 只有明确的认证失败才清token（服务端返回401状态码）
        // 不要用 includes('401') 匹配，避免误判
    });

    socket.on('reconnect', (attemptNumber) => {
        console.log(`WebSocket reconnected after ${attemptNumber} attempts`);
        updateSystemStatus('online');
        updateConnectionStatus('connected');
    });

    socket.on('reconnect_failed', () => {
        console.error('WebSocket reconnection failed after max attempts');
        updateConnectionStatus('failed');
    });

    // 数据事件处理
    setupSocketHandlers(socket);
}

/**
 * 设置WebSocket数据事件处理器
 */
function setupSocketHandlers(sock) {
    sock.on('data_update', function(data) {
        handleDataUpdate(data);
    });

    sock.on('alarm', function(data) {
        handleAlarm(data);
    });

    sock.on('system_status', function(data) {
        updateSystemStats(data);
    });
}

/**
 * 更新系统状态显示
 */
function updateSystemStatus(status) {
    const statusElement = document.getElementById('system-status');
    if (statusElement) {
        if (status === 'online') {
            statusElement.innerHTML = '<i class="bi bi-circle-fill text-success"></i> 系统正常';
        } else {
            statusElement.innerHTML = '<i class="bi bi-circle-fill text-danger"></i> 连接断开';
        }
    }
}

/**
 * 更新WebSocket连接状态指示器（右下角小圆点）
 * 颜色由 .ws-status--* 类名 + 设计令牌提供，不写入硬编码色值
 */
function updateConnectionStatus(status) {
    const indicator = document.getElementById('ws-status');
    if (!indicator) return;

    const states = {
        'connected': {cls: 'ws-status--connected', text: '已连接'},
        'disconnected': {cls: 'ws-status--disconnected', text: '已断开'},
        'error': {cls: 'ws-status--error', text: '连接错误'},
        'reconnecting': {cls: 'ws-status--reconnecting', text: '重连中...'},
        'failed': {cls: 'ws-status--failed', text: '连接失败'},
    };

    const state = states[status] || states['disconnected'];
    indicator.className = 'ws-status ' + state.cls;
    indicator.textContent = '● ' + state.text;
    indicator.title = `WebSocket: ${state.text}`;
}

/**
 * 重连后重新订阅所有设备
 */
function resubscribeAll() {
    if (!socket || !socket.connected) return;

    // 从设备下拉框获取设备列表
    const deviceSelect = document.getElementById('trend-device-select');
    if (deviceSelect) {
        Array.from(deviceSelect.options).forEach(opt => {
            if (opt.value) {
                socket.emit('subscribe', {device_id: opt.value});
            }
        });
    }

    // 从设备网格获取设备列表
    const deviceCards = document.querySelectorAll('[data-device-id]');
    deviceCards.forEach(card => {
        const deviceId = card.dataset.deviceId;
        if (deviceId) {
            socket.emit('subscribe', {device_id: deviceId});
        }
    });
}

/**
 * 处理数据更新
 */
function handleDataUpdate(data) {
    // 更新实时数据表格（兼容函数，非仪表盘页面调用）
    if (typeof updateRealtimeTable === 'function') {
        updateRealtimeTable(data);
    }

    // 更新图表（兼容函数，非仪表盘页面调用）
    if (typeof updateCharts === 'function') {
        updateCharts(data);
    }
}

/**
 * 处理报警
 */
function handleAlarm(data) {
    // 去重检查：冷却窗口内同一报警不重复显示
    if (!AlarmDedupManager.shouldShow(data)) return;
    AlarmDedupManager.recordShow(data);
    // 保存最近报警数据，供dismiss按钮调用recordDismiss
    window._lastAlarmData = data;
    // 更新顶部报警条（不弹窗，不打断操作）
    updateAlarmBanner(data);
    // 更新导航栏计数
    updateAlarmCount();
    // 播放报警声音
    playAlarmSound(data);
}

/**
 * 报警去重管理器（前端）
 * 防止同一报警重复弹窗：
 * 1. 冷却窗口：同一 dedup_key 在冷却期内只显示一次 toast
 * 2. 用户dismissed跟踪：用户手动关闭的报警在冷却期内不重复显示
 * 3. 从后端动态获取去重配置
 */
const AlarmDedupManager = {
    // 去重配置（初始默认值，会从后端加载）
    config: {
        enabled: true,
        emit_cooldown_seconds: 60,
        acknowledge_suppress_seconds: 300,
        max_visible_toasts: 3,
        critical_toast_duration: 30,
        warning_toast_duration: 10,
    },

    // 推送记录：dedup_key -> last_show_timestamp
    _emitHistory: {},

    // 用户手动关闭记录：dedup_key -> dismiss_timestamp
    _dismissed: {},

    // 配置加载标记
    _configLoaded: false,

    /**
     * 从后端加载去重配置
     */
    async loadConfig() {
        try {
            const _token = localStorage.getItem('auth_token');
            const resp = await fetch(`${API_BASE}/alarms/dedup-config`, {
                headers: _token ? { 'Authorization': `Bearer ${_token}` } : {}
            });
            if (resp.ok) {
                const data = await resp.json();
                if (data.config) {
                    Object.assign(this.config, data.config);
                    this._configLoaded = true;
                    console.log('[AlarmDedup] 配置已加载:', this.config);
                }
            }
        } catch (e) {
            console.warn('[AlarmDedup] 加载配置失败，使用默认值:', e);
        }
    },

    /**
     * 生成去重key
     */
    _getKey(alarm) {
        return alarm.dedup_key || `${alarm.alarm_id || alarm.id || ''}:${alarm.device_id || ''}:${alarm.register_name || ''}`;
    },

    /**
     * 检查是否应该显示此报警
     * @returns {boolean} true=应该显示, false=应被去重
     */
    shouldShow(alarm) {
        if (!this.config.enabled) return true;

        const key = this._getKey(alarm);
        const now = Date.now();
        const cooldownMs = this.config.emit_cooldown_seconds * 1000;
        const suppressMs = this.config.acknowledge_suppress_seconds * 1000;

        // 检查用户dismissed记录
        const dismissTime = this._dismissed[key];
        if (dismissTime && (now - dismissTime) < suppressMs) {
            console.log(`[AlarmDedup] 被用户dismissed抑制: ${key}`);
            return false;
        }

        // 检查冷却窗口
        const lastShow = this._emitHistory[key];
        if (lastShow && (now - lastShow) < cooldownMs) {
            console.log(`[AlarmDedup] 在冷却窗口内: ${key}`);
            return false;
        }

        return true;
    },

    /**
     * 记录报警已显示
     */
    recordShow(alarm) {
        const key = this._getKey(alarm);
        this._emitHistory[key] = Date.now();
        // 清除dismissed记录（新报警覆盖旧的dismissed）
        delete this._dismissed[key];
    },

    /**
     * 记录用户手动关闭（dismissed）
     */
    recordDismiss(alarm) {
        const key = this._getKey(alarm);
        this._dismissed[key] = Date.now();
    },

    /**
     * 清理过期记录（防止内存泄漏）
     */
    cleanup() {
        const now = Date.now();
        const maxAge = Math.max(
            this.config.emit_cooldown_seconds,
            this.config.acknowledge_suppress_seconds
        ) * 1000 * 2;

        for (const key in this._emitHistory) {
            if (now - this._emitHistory[key] > maxAge) {
                delete this._emitHistory[key];
            }
        }
        for (const key in this._dismissed) {
            if (now - this._dismissed[key] > maxAge) {
                delete this._dismissed[key];
            }
        }
    }
};

// 定期清理过期记录
setInterval(() => AlarmDedupManager.cleanup(), 60000);

/**
 * 按报警等级切换报警条的令牌类
 * 等级只由「底色 + 下边框色条 + 图标色」表达，不做整行 opacity 闪烁
 * （整行闪烁会干扰同时阅读其他内容，长时间观看易眼疲劳）
 */
function applyAlarmBannerLevel(banner, isCritical) {
    banner.classList.toggle('alarm-banner--critical', !!isCritical);
    banner.classList.toggle('alarm-banner--warning', !isCritical);

    const icon = banner.querySelector('i.bi-exclamation-triangle-fill');
    if (icon) {
        icon.classList.toggle('text-danger', !!isCritical);
        icon.classList.toggle('text-warning', !isCritical);
    }
}

/**
 * 更新顶部报警条（不弹窗，不打断操作）
 */
function updateAlarmBanner(alarm) {
    const banner = document.getElementById('alarm-banner');
    if (!banner) return;

    const isCritical = alarm.level === 'critical' || alarm.alarm_level === 'critical';
    const msg = alarm.alarm_message || alarm.message || '新报警';
    const device = alarm.device_id || '';

    // 更新文字
    const textEl = document.getElementById('alarm-banner-text');
    if (textEl) {
        textEl.textContent = isCritical
            ? `紧急：${msg} (${device})`
            : `警告：${msg} (${device})`;
    }

    // 等级样式：切类名（颜色来自设计令牌）
    applyAlarmBannerLevel(banner, isCritical);

    // 显示
    banner.style.display = 'block';

    // 更新计数
    updateAlarmCount();
}

/**
 * 播放报警提示音
 */
function playAlarmSound() {
    try {
        // 使用Web Audio API播放简单提示音
        // BUG-093：**必须复用 AudioContext**。原来每次报警都 new 一个，
        // 且从不 close —— Chromium 单页上限约 6 个，第 7 次报警起
        // 构造直接抛异常并被 catch 吞掉 → 报警**永久静音**。
        const audioContext = playAlarmSound._ctx
            || (playAlarmSound._ctx = new (window.AudioContext || window.webkitAudioContext)());
        if (audioContext.state === 'suspended') {
            audioContext.resume();
        }
        const oscillator = audioContext.createOscillator();
        const gainNode = audioContext.createGain();
        
        oscillator.connect(gainNode);
        gainNode.connect(audioContext.destination);
        
        oscillator.frequency.value = 800;
        oscillator.type = 'sine';
        gainNode.gain.value = 0.3;
        
        oscillator.start();
        oscillator.stop(audioContext.currentTime + 0.2);
    } catch (e) {
        // 忽略音频播放错误
    }
}

/**
 * 校验 /alarms/active 的响应（批D-9）
 *
 * 后端 500/401 时返回的是 `{"error": ...}`，没有 alarms 字段。原来直接
 * `response.json()` 后 `data.alarms || []` —— count 变 0，报警条被隐藏，
 * 值班员会把"接口挂了"当成"报警全清了"。
 */
function checkAlarmResponse(response) {
    if (response.status === 401) {
        try { localStorage.removeItem('auth_token'); } catch (e) { /* 隐私模式 */ }
        if (!window.location.pathname.includes('/login')) {
            window.location.href = '/login';
        }
        throw new Error('HTTP 401');
    }
    if (!response.ok) {
        throw new Error('HTTP ' + response.status);
    }
    return response.json().then(data => {
        if (!data || !Array.isArray(data.alarms)) {
            throw new Error('Invalid payload');
        }
        return data;
    });
}

/**
 * 报警同步失败：保留上次成功的计数/报警条，只加"可能过期"标识（批D-9）
 * 绝不把计数清零、绝不隐藏报警条 —— 漏报比报错危险得多。
 */
function markAlarmDataStale() {
    const textEl = document.getElementById('alarm-banner-text');
    if (textEl) {
        // 保留上一条报警正文，只在前面加"可能过期"标识（不覆盖 = 不清零）
        const prev = textEl.textContent || '';
        if (!prev.startsWith('⚠ 报警同步失败')) {
            textEl.textContent = '⚠ 报警同步失败（显示可能已过期）｜ ' + prev;
        }
    }
    const banner = document.getElementById('alarm-banner');
    if (banner) {
        banner.style.display = 'block';
        banner.classList.remove('alarm-banner--critical');
        banner.classList.add('alarm-banner--warning');
    }
    ['active-alarms', 'alarm-count-card'].forEach(id => {
        const el = document.getElementById(id);
        if (el) {
            el.title = '⚠ 最近一次获取失败，显示的是上次成功的值，可能已过期';
            el.style.opacity = '0.55';
        }
    });
}

/**
 * 更新报警计数
 */
function updateAlarmCount() {
    const token = localStorage.getItem('auth_token');
    fetch(`${API_BASE}/alarms/active`, {
        headers: token ? { 'Authorization': `Bearer ${token}` } : {}
    })
        .then(checkAlarmResponse)
        .then(data => {
            const alarms = data.alarms;
            const count = alarms.length;

            // 导航栏计数
            const el = document.getElementById('active-alarms');
            if (el) el.textContent = count;

            // 报警卡片
            const countCard = document.getElementById('alarm-count-card');
            if (countCard) countCard.textContent = count;

            // 本轮成功 → 清掉上一次失败留下的"可能过期"标识
            ['active-alarms', 'alarm-count-card'].forEach(id => {
                const el = document.getElementById(id);
                if (el) { el.title = ''; el.style.opacity = ''; }
            });

            // 报警条
            const banner = document.getElementById('alarm-banner');
            if (!banner) return;

            if (count === 0) {
                banner.style.display = 'none';
                return;
            }

            // 有报警 → 显示报警条
            const critCount = alarms.filter(a => a.alarm_level === 'critical').length;
            const warnCount = alarms.filter(a => a.alarm_level === 'warning').length;

            // 显示最新一条报警信息
            const latest = alarms[0];
            const textEl = document.getElementById('alarm-banner-text');
            const isCrit = !!latest && latest.alarm_level === 'critical';
            if (textEl && latest) {
                const msg = latest.alarm_message || latest.alarm_id || '报警';
                const device = latest.device_id || '';
                textEl.textContent = isCrit
                    ? `紧急：${msg} (${device})`
                    : `警告：${msg} (${device})`;
            }
            // 等级样式：切类名（颜色来自设计令牌，深色模式自动适配）
            applyAlarmBannerLevel(banner, isCrit);

            // 更新徽章
            const critBadge = document.getElementById('alarm-banner-crit');
            const warnBadge = document.getElementById('alarm-banner-warn');
            const countBadge = document.getElementById('alarm-banner-count');

            if (critBadge) {
                critBadge.textContent = '紧急 ' + critCount;
                critBadge.style.display = critCount > 0 ? '' : 'none';
            }
            if (warnBadge) {
                warnBadge.textContent = '警告 ' + warnCount;
                warnBadge.style.display = warnCount > 0 ? '' : 'none';
            }
            if (countBadge) countBadge.textContent = count;

            banner.style.display = 'block';
        })
        .catch(err => {
            // 不清零、不隐藏报警条：只在计数与报警条上标注"可能已过期"
            console.error('updateAlarmCount fetch error:', err);
            markAlarmDataStale();
        });
}

/**
 * 静默更新报警计数（不弹窗）
 */
function updateAlarmCountSilent() {
    const token = localStorage.getItem('auth_token');
    fetch(`${API_BASE}/alarms/active`, {
        headers: token ? { 'Authorization': `Bearer ${token}` } : {}
    })
        .then(checkAlarmResponse)
        .then(data => {
            const count = data.alarms.length;
            const alarmEl = document.getElementById('active-alarms');
            if (alarmEl) {
                alarmEl.textContent = count;
            }
            
            const countCard = document.getElementById('alarm-count-card');
            if (countCard) {
                countCard.textContent = count;
            }
        })
        .catch((e) => {
            // 这个函数轮询的是**活动报警数**：接口一挂，计数就停在最后一次
            // 成功的值上 —— 界面上还显示"3 个报警"，实际可能已经是 7 个。
            // 不弹 toast（每 10 秒弹一次会烦死人），但必须留痕且**不得清零/隐藏**。
            console.warn('[alarms] 活动报警数轮询失败，当前显示的是最后一次成功的值:', e);
            markAlarmDataStale();
        });
}

/**
 * 更新系统统计信息
 */
function updateSystemStats(stats) {
    // 更新设备数量（安全设置，元素不存在不报错）
    if (stats.devices) {
        const devs = Array.isArray(stats.devices) ? stats.devices : Object.values(stats.devices);
        const deviceCount = devs.length;
        const onlineCount = devs.filter(d => d.connected).length;

        const el1 = document.getElementById('device-count');
        const el2 = document.getElementById('device-online');
        const el3 = document.getElementById('device-offline');
        if (el1) el1.textContent = deviceCount;
        if (el2) el2.textContent = onlineCount;
        if (el3) el3.textContent = deviceCount - onlineCount;
    }

    // 更新数据采集统计
    if (stats.collector_stats) {
        const el = document.getElementById('data-count');
        if (el) el.textContent = stats.collector_stats.total_collections || 0;
    }

    // 更新运行时间
    if (stats.start_time) {
        const el = document.getElementById('start-time');
        if (el) el.textContent = stats.start_time;
        updateUptime(stats.start_time);
    }
}

/**
 * 更新运行时间
 */
function updateUptime(startTime) {
    const el = document.getElementById('uptime');
    if (!el) return;  // 仪表盘页面没有这个元素，跳过

    const start = new Date(startTime);
    const now = new Date();
    const diff = now - start;

    const hours = Math.floor(diff / (1000 * 60 * 60));
    const minutes = Math.floor((diff % (1000 * 60 * 60)) / (1000 * 60));
    const seconds = Math.floor((diff % (1000 * 60)) / 1000);

    el.textContent = `${hours}:${minutes.toString().padStart(2, '0')}:${seconds.toString().padStart(2, '0')}`;
}

/**
 * API请求封装
 */
async function apiRequest(url, options = {}) {
    const token = localStorage.getItem('auth_token');
    const defaultOptions = {
        headers: {
            'Content-Type': 'application/json',
            ...(token ? { 'Authorization': `Bearer ${token}` } : {}),
        },
    };

    let response;
    try {
        // BUG-094：浅合并会让调用方传的 `headers` **整块覆盖**默认头，
        // Content-Type / Authorization 一起丢失 → 401 跳登录。
        // headers 必须单独再合并一层。
        response = await fetch(`${API_BASE}${url}`, {
            ...defaultOptions,
            ...options,
            headers: { ...defaultOptions.headers, ...(options.headers || {}) },
        });
    } catch (e) {
        // 网络错误/超时 → 不清token，不跳转
        console.error(`Network error for ${url}:`, e);
        return null;
    }

    // 处理认证失败
    if (response.status === 401) {
        try { localStorage.removeItem('auth_token'); } catch (e) {}
        try { localStorage.removeItem('scada_user'); } catch (e) {}
        try { localStorage.removeItem('scada_refresh_token'); } catch (e) {}
        document.cookie = 'token=; path=/; expires=Thu, 01 Jan 1970 00:00:00 GMT; SameSite=Strict';
        if (!window.location.pathname.includes('/login')) {
            window.location.href = '/login';
        }
        return null;
    }

    if (response.status === 403) {
        try {
            const errData = await response.clone().json();
            if (handleMustChangePasswordResponse(response, errData)) {
                return null;
            }
        } catch (e) {}
    }

    if (response.status === 503) {
        console.warn(`Service unavailable (503) for ${url}`);
        return null;
    }

    if (!response.ok) {
        console.error(`API error: ${response.status} ${url}`);
        return null;
    }

    try {
        return await response.json();
    } catch(e) {
        console.error(`JSON parse error for ${url}:`, e);
        return null;
    }
}

/**
 * 格式化日期时间
 */
function formatDateTime(dateString) {
    const date = new Date(dateString);
    return date.toLocaleString('zh-CN');
}

/**
 * 格式化数字
 */
function formatNumber(value, decimals = 2) {
    if (value === null || value === undefined) return '-';
    return Number(value).toFixed(decimals);
}

/**
 * 全局登出（round 369）
 *
 * 空闲超时（下方 15 分钟定时器）原来调用的是一个**不存在的** `logout()`：
 * 整个 main.js / dashboard.js / screen.js 里都没有定义它 —— 会话超时后
 * 浏览器抛 `Uncaught ReferenceError: logout is not defined`，
 * 既不清理 auth_token、也不跳登录页。等保 2.0 要求的"会话空闲自动登出"
 * 完全失效（用户第二天回来页面还停在原处、令牌仍然有效）。
 */
window.logout = async function logout() {
    const token = localStorage.getItem('auth_token');
    try {
        if (token) {
            await fetch('/api/auth/logout', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'Authorization': `Bearer ${token}`,
                },
                body: JSON.stringify({ token }),
            });
        }
    } catch (e) {
        // 服务端不可达也必须完成本地清理 —— 否则用户以为登出了、令牌还在
        console.warn('登出请求失败，仍将清理本地会话:', e);
    } finally {
        try { localStorage.removeItem('auth_token'); } catch (e) { /* 隐私模式 */ }
        try { localStorage.removeItem('scada_user'); } catch (e) { /* 隐私模式 */ }
        try { localStorage.removeItem('scada_refresh_token'); } catch (e) { /* 隐私模式 */ }
        try { localStorage.removeItem('scada_must_change_password'); } catch (e) { /* 隐私模式 */ }
        try { sessionStorage.clear(); } catch (e) { /* 隐私模式 */ }
        document.cookie = 'token=; path=/; expires=Thu, 01 Jan 1970 00:00:00 GMT; SameSite=Strict';
        if (!window.location.pathname.includes('/login')) {
            window.location.href = '/login';
        }
    }
};

// 兼容直接调用 `logout()` 的旧代码（非模块脚本，全局作用域）
var logout = window.logout;

/**
 * 页面加载完成后初始化
 */
document.addEventListener('DOMContentLoaded', function() {
    // 初始化WebSocket
    initWebSocket();

    // 加载去重配置
    AlarmDedupManager.loadConfig();

    // 加载初始数据
    loadInitialData();

    // 加载报警状态（含报警条显示）
    updateAlarmCount();

    // 定时更新报警（5秒，保持报警条实时）
    setInterval(updateAlarmCount, 5000);

    // 空闲超时 - 15分钟无操作自动登出 (GB/T 33008: 终端锁定)
    //
    // 批D-8：**不能用 confirm()**。它是同步阻塞的原生弹窗：
    //   · 弹窗期间浏览器主线程被冻结 —— WebSocket alarm/data_update 回调、
    //     5 秒报警轮询、playAlarmSound() 全部停摆，突发超温无声无提示；
    //   · 无人值守时弹窗永远不会自己关，logout() 永远不执行；
    //     路人点「确定」就能接管这个高权限会话。
    // 改为非阻塞 DOM 提示 + 60 秒倒计时，超时强制登出。
    let idleTimer = null;
    let graceTimer = null;
    const IDLE_TIMEOUT = 15 * 60 * 1000;  // 15 minutes
    const IDLE_WARN_BEFORE = 60 * 1000;   // 提前 60 秒提示，到点强制登出

    function hideIdleWarning() {
        const box = document.getElementById('idle-warning');
        if (box) box.remove();
    }

    function showIdleWarning() {
        hideIdleWarning();
        const box = document.createElement('div');
        box.id = 'idle-warning';
        box.setAttribute('role', 'alert');
        box.style.cssText = 'position:fixed;right:16px;bottom:16px;z-index:20000;'
            + 'max-width:320px;padding:12px 16px;border-radius:8px;'
            + 'background:var(--level-warning-soft,#fff3cd);'
            + 'border:1px solid var(--level-warning,#ffc107);'
            + 'color:var(--text-primary,#000);'
            + 'box-shadow:0 4px 12px rgba(0,0,0,.2);font-size:14px;';
        const text = document.createElement('div');
        text.textContent = '会话将在 60 秒后自动登出（GB/T 33008 终端锁定要求）。';
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.textContent = '继续工作';
        btn.style.cssText = 'margin-top:8px;padding:4px 12px;cursor:pointer;';
        btn.addEventListener('click', () => {
            clearTimeout(graceTimer);
            hideIdleWarning();
            resetIdleTimer();
        });
        box.appendChild(text);
        box.appendChild(btn);
        if (document.body) document.body.appendChild(box);
    }

    function resetIdleTimer() {
        clearTimeout(idleTimer);
        clearTimeout(graceTimer);
        hideIdleWarning();
        idleTimer = setTimeout(() => {
            showIdleWarning();
            graceTimer = setTimeout(() => {
                hideIdleWarning();
                logout();
            }, IDLE_WARN_BEFORE);
        }, IDLE_TIMEOUT - IDLE_WARN_BEFORE);
    }

    // Reset on user activity
    ['mousedown', 'mousemove', 'keypress', 'scroll', 'touchstart'].forEach(event => {
        document.addEventListener(event, resetIdleTimer, { passive: true });
    });

    // Start timer
    resetIdleTimer();
});

/**
 * 加载初始数据
 */
async function loadInitialData() {
    try {
        // 加载系统状态
        const status = await apiRequest('/system/status');
        updateSystemStats(status);
        
        // 加载设备列表
        // BUG-095：apiRequest 在接口异常时统一返回 null，
        // 直接解构 `null.devices` 会抛 TypeError 并中断后续全部初始化。
        const devices = await apiRequest('/devices');
        updateDeviceStatusList(devices && devices.devices);

        // 加载最新报警
        const alarms = await apiRequest('/alarms/active');
        updateLatestAlarms(alarms && alarms.alarms);
        
    } catch (error) {
        console.error('加载初始数据失败:', error);
    }
}

/**
 * 更新设备状态列表（兼容函数，非仪表盘页面调用）
 */
function updateDeviceStatusList(devices) {
    // 仪表盘页面有自己的updateDeviceGrid，这里只更新计数
    if (!devices) return;
    const devs = Array.isArray(devices) ? devices : Object.values(devices);
    const el1 = document.getElementById('device-count');
    const el2 = document.getElementById('device-online');
    const el3 = document.getElementById('device-offline');
    if (el1) el1.textContent = devs.length;
    if (el2) el2.textContent = devs.filter(d => d.connected).length;
    if (el3) el3.textContent = devs.filter(d => !d.connected).length;
}

/**
 * 更新最新报警列表
 * 单条为「左侧等级色条 + 两行(消息 / 设备·数值)」布局，
 * 等级由 .level-bar--* 与 .tag--* 表达，不使用整行闪烁
 */
function updateLatestAlarms(alarms) {
    const container = document.getElementById('latest-alarms');
    if (!container) return;

    if (!alarms || alarms.length === 0) {
        container.innerHTML = '<p class="text-muted text-center mb-0" style="font-size: var(--font-sm)">暂无报警</p>';
        return;
    }

    container.innerHTML = alarms.slice(0, 5).map(alarm => {
        const isCritical = alarm.alarm_level === 'critical';
        const levelCls = isCritical ? 'level-bar--critical' : 'level-bar--warning';
        const tagCls = isCritical ? 'tag--danger' : 'tag--warning';
        const levelText = isCritical ? '紧急' : '警告';
        const value = alarm.actual_value != null ? Number(alarm.actual_value).toFixed(2) : '-';

        return `
            <div class="d-flex align-items-stretch gap-2 py-2" style="border-bottom: 1px solid var(--border-subtle);">
                <span class="level-bar ${levelCls}"></span>
                <div class="flex-grow-1">
                    <div class="d-flex align-items-center gap-2">
                        <span class="tag ${tagCls}">${levelText}</span>
                        <span style="font-size: var(--font-sm); font-weight: var(--weight-medium); color: var(--text-primary);">
                            ${escapeHtml(alarm.alarm_message)}
                        </span>
                    </div>
                    <div class="metric-label" style="margin-top: var(--space-1);">
                        ${escapeHtml(alarm.device_id)} · 值 ${value}
                    </div>
                </div>
            </div>
        `;
    }).join('');
}
