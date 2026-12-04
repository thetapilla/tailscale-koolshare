/* Tailscale Koolshare: one asynchronous request at a time, text-only rendering. */
(function (root, factory) {
    if (typeof module === 'object' && module.exports) { module.exports = factory; }
    else { root.TailscaleUI = { create: factory }; }
}(this, function (options) {
    'use strict';
    var $ = options.$, doc = options.document, clock = options.now || function () { return Date.now(); };
    var later = options.setTimeout || setTimeout, cancel = options.clearTimeout || clearTimeout;
    var storage = options.storage, ask = options.confirm || function () { return true; };
    var keys = ['tailscale_enable', 'tailscale_ipv4_enable', 'tailscale_ipv6_enable', 'tailscale_advertise_routes', 'tailscale_accept_routes', 'tailscale_exit_node', 'tailscale_watchdog_enable', 'tailscale_accept_dns', 'tailscale_custom_routes_enable', 'tailscale_app_connector', 'tailscale_accept_routes_lan', 'tailscale_app_connector_periodic', 'tailscale_proxy_compat', 'tailscale_relay_enable'];
    // An unset key reads as the backend's default. The installer writes the
    // other defaults; these are on, so an unset value must not read as off.
    var defaults = { tailscale_accept_routes_lan: '1', tailscale_proxy_compat: '1' };
    var draftPattern = /^(?:[01]{7}|[01]{9}|[01]{10}|[01]{12}|[01]{14})$/;
    var buttons = ['apply_settings', 'core_check', 'core_update', 'core_rollback', 'core_cleanup', 'run_status', 'run_netcheck', 'run_diagnostics'];
    // Software-center httpdb accepts request IDs of at most eight digits.
    var maxRequestId = 99999999, lastId = Math.floor(Math.random() * maxRequestId), timer = null, xhr = null;
    var started = false, stopped = false, inFlight = false, epoch = 0;
    var configReady = false, dirty = false, busy = false, pending = null, submitted = null, job = null, logTarget = null;
    var configDue = 0, statusDue = 0, interfacesDue = 0, jobDue = 0, logDue = 0;
    var canUpdate = false, canRollback = false, canCleanup = false, statusGood = false, lastStatus = null;
    // The retention choice is saved as soon as it changes, not by "apply settings".
    // keepWant holds a choice being saved ('0' or '1'), keepSent whether its
    // request went out; keepCheck holds one whose save had no definite
    // answer, until the next status read.
    var keepWant = null, keepDue = Infinity, keepSent = false, keepCheck = null;
    var configNotice = '', statusNotice = '', statusReadNotice = '', baseline = '', refreshingStatus = false;
    var jobStarted = 0, jobPaused = false, JOB_WINDOW = 15 * 60 * 1000;
    var routeRows = [], routeSerial = 0, baselineRoutes = '', legacyDraft = 0, routesNotice = '';
    // The port is sent only when it changed; portDrafted marks a value typed
    // on this page or restored from an unfinished task, which a config read keeps.
    var portDefault = '22893', baselinePort = portDefault, portDrafted = false;
    var relayPortDefault = '22913', baselineRelayPort = relayPortDefault, relayPortDrafted = false;
    var connectorKnown = false, connectorDraft = false;

    function node(id) { return doc.getElementById(id); }
    function plain(value, limit) {
        return typeof value === 'string' || typeof value === 'number' ? String(value).slice(0, limit || 2048) : '';
    }
    function text(id, value) { var el = node(id); if (el) { el.textContent = plain(value, 8192); } }
    function visible(id, show) { var el = node(id); if (el) { el.style.display = show ? '' : 'none'; } }
    function connectionNotice() { text('connection_notice', [configNotice, statusNotice].filter(Boolean).join('\n')); }
    function readError(error, response, subject) {
        if (error === 'parsererror' || (!error && response && typeof response.result === 'number')) {
            return '软件中心返回的' + subject + '内容无法读取，正在重试。';
        }
        if (error === 'timeout') { return '读取' + subject + '超时，正在重试。'; }
        return '暂时无法读取' + subject + '，正在重试；当前显示可能尚未更新。';
    }
    function savePending(value) {
        if (!storage) { return; }
        try {
            if (value) { storage.setItem('tailscale3_pending', JSON.stringify(value)); }
            else { storage.removeItem('tailscale3_pending'); }
        } catch (ignored) { /* Storage may be disabled in the router browser. */ }
    }
    function id() {
        lastId = lastId % maxRequestId + 1;
        return String(lastId);
    }
    function validId(value) { return /^[0-9]{1,15}$/.test(String(value)); }
    function unpack(response) {
        var value = response && response.result;
        if (typeof value === 'string') {
            try { value = JSON.parse(value); } catch (ignored) { return null; }
        }
        return value && typeof value === 'object' ? value : null;
    }
    function safeAuth(value) {
        return typeof value === 'string' && value.length <= 2048 && /^https:\/\/login\.tailscale\.com\/[A-Za-z0-9._~!$&'()*+,;=:@%/?#-]*$/.test(value) ? value : '';
    }
    function coreLabel(version, build) {
        var value = plain(version), revision = plain(build);
        if (!value) { return ''; }
        if (/^r[0-9]+$/.test(revision)) { return value + ' (' + revision + ')'; }
        if (revision === 'legacy') { return value + '（原版核心）'; }
        return value;
    }
    function recoveryTime(value) {
        var stamp = plain(value), date;
        function two(part) { return part < 10 ? '0' + part : String(part); }
        if (!stamp || stamp === '0') { return '暂无记录'; }
        if (!/^[0-9]{1,11}$/.test(stamp)) { return '时间不可用'; }
        date = new Date(Number(stamp) * 1000);
        if (isNaN(date.getTime())) { return '时间不可用'; }
        return date.getFullYear() + '-' + two(date.getMonth() + 1) + '-' + two(date.getDate()) + ' ' +
            two(date.getHours()) + ':' + two(date.getMinutes()) + ':' + two(date.getSeconds()) + '（本地时间）';
    }
    function errorMessage(value) {
        var code = plain(value), labels = {
            busy: '有其他操作正在进行，请稍后重试。',
            invalid_action: '操作请求无效，请刷新页面后重试。',
            invalid_config_snapshot: '设置提交无效，请刷新页面后重新设置。',
            invalid_configuration: '已保存的设置无效，请检查设置后重新应用。',
            invalid_custom_routes: '自定义网段无效，请检查标出的条目后重新应用。',
            invalid_port: 'UDP 端口无效，请填写 1024–65535 之间的整数。',
            invalid_relay_port: '中继端口无效，请填写 1024–65535 之间的整数。',
            relay_port_conflict: '中继端口不能与 UDP 端口相同，请换一个端口。',
            local_api_unavailable: '暂时无法读取本机服务状态；请查看运行状态或生成诊断摘要。'
        };
        return labels[code] || (code ? '操作返回错误：' + code + '。请查看操作日志。' : '请查看操作日志，确认详情后重试。');
    }
    function snapshot() {
        return keys.map(function (key) { return node(key).checked ? '1' : '0'; }).join('');
    }
    function configured(value, key) {
        if (value === '1' || value === 1 || value === true) { return '1'; }
        if (value === '0' || value === 0 || value === false) { return '0'; }
        return defaults[key] || '0';
    }
    function portDraft() { return node('tailscale_port') ? node('tailscale_port').value.trim() : baselinePort; }
    function validPort(value) { return /^[1-9][0-9]{3,4}$/.test(value) && Number(value) >= 1024 && Number(value) <= 65535; }
    function portHint() {
        // An invalid saved value counts too: the service cannot start with it.
        var el = node('tailscale_port'), bad = !validPort(portDraft());
        text('tailscale_port_hint', bad ? '请填写 1024–65535 之间的整数。' : '');
        if (el) { if (bad) { el.setAttribute('aria-invalid', 'true'); } else { el.removeAttribute('aria-invalid'); } }
        return !bad;
    }
    function relayPortDraft() { return node('tailscale_relay_port') ? node('tailscale_relay_port').value.trim() : baselineRelayPort; }
    function relayPortHint() {
        // The relay cannot share the UDP port; a relay that is off uses none.
        var el = node('tailscale_relay_port'), value = relayPortDraft(), relay = node('tailscale_relay_enable');
        var message = !validPort(value) ? '请填写 1024–65535 之间的整数。' :
            relay && relay.checked && value === portDraft() ? '不能与 UDP 端口相同。' : '';
        text('tailscale_relay_port_hint', message);
        if (el) { if (message) { el.setAttribute('aria-invalid', 'true'); } else { el.removeAttribute('aria-invalid'); } }
        return !message;
    }
    function isDirty() {
        return snapshot() !== baseline || routesDraft() !== baselineRoutes || portDraft() !== baselinePort || relayPortDraft() !== baselineRelayPort;
    }
    function routesDraft() {
        return routeRows.map(function (item) { return item.input.value.trim(); }).filter(Boolean).join(',');
    }
    function routesWire(value) {
        // httpdb discards an empty argument. A nonempty prefix also preserves an
        // empty list; UTF-8 encoding lets the backend explain invalid text.
        var utf8 = encodeURIComponent(value.replace(/[\uD800-\uDBFF][\uDC00-\uDFFF]|[\uD800-\uDFFF]/g, function (part) {
            return part.length === 2 ? part : '\uFFFD';
        })).replace(/%([0-9A-F]{2})/g, function (unused, hex) { return String.fromCharCode(parseInt(hex, 16)); });
        return 'b64.' + btoa(utf8).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
    }
    function clearRouteErrors() {
        routesNotice = '';
        routeRows.forEach(function (item) { item.input.removeAttribute('aria-invalid'); item.error.textContent = ''; });
    }
    function draftChanged() {
        if (busy || !configReady) { return; }
        clearRouteErrors();
        dirty = isDirty();
        controls();
    }
    function routeHint(item) {
        var value = item.input.value.trim();
        item.error.textContent = value && !/^[0-9a-fA-F:.]+\/[0-9]{1,3}$/.test(value) ? '请输入 IPv4 或 IPv6 CIDR；应用时会检查网段是否有效。' : '';
    }
    function addRoute(value) {
        var body = node('custom_routes_rows'), item;
        if (!body || routeRows.length >= 32) { return; }
        item = { row: doc.createElement('div'), input: doc.createElement('input'), button: doc.createElement('input'), error: doc.createElement('div') };
        item.row.className = 'ts_route_row';
        item.input.type = 'text'; item.input.className = 'input_32_table ts_route_input'; item.input.value = value || '';
        item.input.setAttribute('aria-label', '自定义共享网段 ' + (++routeSerial));
        item.input.setAttribute('placeholder', '例如 192.168.60.0/24 或 123.45.67.89/32');
        item.input.setAttribute('spellcheck', 'false');
        item.button.type = 'button'; item.button.className = 'button_gen ts_route_delete'; item.button.value = '删除';
        item.error.className = 'ts_notice ts_route_hint'; item.error.setAttribute('aria-live', 'polite');
        item.row.appendChild(item.input); item.row.appendChild(item.button); item.row.appendChild(item.error); body.appendChild(item.row);
        routeRows.push(item);
        $(item.input).on('input', function () { draftChanged(); routeHint(item); });
        $(item.input).on('change', function () { draftChanged(); routeHint(item); });
        $(item.button).on('click', function () {
            if (busy || !configReady) { return; }
            if (routeRows.length === 1) { item.input.value = ''; }
            else { body.removeChild(item.row); routeRows.splice(routeRows.indexOf(item), 1); }
            draftChanged();
        });
    }
    function setRoutes(value) {
        var body = node('custom_routes_rows'), values = typeof value === 'string' && value ? value.split(',') : [''];
        if (!body) { return; }
        while (body.firstChild) { body.removeChild(body.firstChild); }
        routeRows = [];
        // Preserve an oversized invalid draft for correction while retaining
        // the editor's 32-row limit.
        if (values.length > 32) { values = values.slice(0, 31).concat(values.slice(31).join(',')); }
        values.forEach(addRoute);
    }
    function routeError(detail) {
        var message = plain(detail, 8192), index = /^\s*([0-9]+)[\t ]/.exec(message);
        var rows = [], item;
        routeRows.forEach(function (row) {
            if (row.input.value.trim()) { row.input.value.trim().split(',').forEach(function () { rows.push(row); }); }
        });
        clearRouteErrors();
        routesNotice = message || errorMessage('invalid_custom_routes');
        if (index && (item = rows[Number(index[1]) - 1])) {
            item.input.setAttribute('aria-invalid', 'true'); item.error.textContent = routesNotice;
        }
    }
    function restoreDraft(task) {
        if (task.method !== 'tailscale_config' || typeof task.draft !== 'string' || !draftPattern.test(task.draft)) { return; }
        keys.slice(0, task.draft.length).forEach(function (key, index) { node(key).checked = task.draft.charAt(index) === '1'; });
        // A shorter draft predates later keys; those are read from the router.
        legacyDraft = task.draft.length < keys.length ? task.draft.length : 0;
        connectorDraft = task.draft.length >= 10;
        if (task.draft.length >= 9 && typeof task.routes === 'string') { setRoutes(task.routes); }
        if (typeof task.port === 'string' && /^[0-9]{1,5}$/.test(task.port) && node('tailscale_port')) {
            node('tailscale_port').value = task.port; portDrafted = true;
        }
        if (typeof task.relayPort === 'string' && /^[0-9]{1,5}$/.test(task.relayPort) && node('tailscale_relay_port')) {
            node('tailscale_relay_port').value = task.relayPort; relayPortDrafted = true;
        }
        dirty = true;
    }
    function activeTask() { return pending || submitted || job; }
    function transition() {
        var task = activeTask();
        if (!task || jobPaused || clock() - task.startedAt >= JOB_WINDOW || (task === job && !job.confirmed)) { return ''; }
        if (task.method === 'tailscale_config') {
            return task.intent === 'start' ? '正在启动…' : task.intent === 'stop' ? '正在停止…' : '正在应用设置…';
        }
        if (task.method === 'tailscale_core' && /^(update|rollback)$/.test(task.intent) && task.phase === 'switching') {
            return '正在切换核心…';
        }
        return '';
    }
    function refreshStatus() { if (lastStatus) { renderStatus(lastStatus); } }
    // Show the choice being saved; otherwise the value the router reports as saved.
    function keepShown() {
        var box = node('core_keep_previous'), core = lastStatus && lastStatus.core;
        if (!box) { return; }
        if (keepWant !== null) { box.checked = keepWant === '1'; }
        else if (core && typeof core.keep_previous === 'boolean') { box.checked = core.keep_previous; }
    }
    function controls() {
        var locked = busy || !configReady, task = activeTask(), settingTask = task && task.method === 'tailscale_config', i;
        var full = connectorKnown || connectorDraft;
        for (i = 0; i < keys.length; i++) { if (node(keys[i])) { node(keys[i]).disabled = locked; } }
        node('tailscale_app_connector').disabled = locked || !full;
        // A sub-option applies only with its parent. Settings after the
        // connector also need its value: a nine-bit submission cannot carry them.
        node('tailscale_accept_routes_lan').disabled = locked || !full || !node('tailscale_accept_routes').checked;
        node('tailscale_app_connector_periodic').disabled = locked || !full || !node('tailscale_app_connector').checked;
        ['tailscale_proxy_compat', 'tailscale_relay_enable', 'tailscale_relay_port'].forEach(function (key) {
            if (node(key)) { node(key).disabled = locked || !full; }
        });
        visible('app_connector_migration', configReady && !full);
        routeRows.forEach(function (item) { item.input.disabled = locked; item.button.disabled = locked; });
        if (node('tailscale_port')) { node('tailscale_port').disabled = locked; }
        if (node('custom_routes_add')) { node('custom_routes_add').disabled = locked || routeRows.length >= 32; }
        visible('custom_routes_editor', !!node('tailscale_custom_routes_enable').checked);
        for (i = 0; i < buttons.length; i++) { if (node(buttons[i])) { node(buttons[i]).disabled = locked; } }
        if (node('core_update')) { node('core_update').disabled = locked || !statusGood || !canUpdate || keepWant !== null || keepCheck !== null; }
        if (node('core_rollback')) { node('core_rollback').disabled = locked || !statusGood || !canRollback; }
        if (node('core_cleanup')) { node('core_cleanup').disabled = locked || !statusGood || !canCleanup; }
        if (node('core_keep_previous')) { node('core_keep_previous').disabled = locked || !statusGood || keepWant !== null || keepCheck !== null; }
        visible('job_resume', jobPaused);
        text('settings_notice', settingTask ? (jobPaused ? '设置结果尚未确认' : pending || submitted ? '正在提交设置…' : job.confirmed ? '正在应用设置…' : '正在确认设置结果…') :
            !configReady ? (configNotice ? '读取设置失败，正在重试…' : '正在读取设置…') : routesNotice || (dirty ? '设置尚未应用' : ''));
    }
    function schedule(delay) {
        if (stopped || !started) { return; }
        if (timer !== null) { cancel(timer); }
        timer = later(function () { timer = null; pump(); }, Math.max(0, delay));
    }
    function request(settings, callback) {
        var requestEpoch = epoch, finished = false;
        inFlight = true;
        settings.async = true;
        settings.timeout = 10000;
        settings.cache = false;
        settings.success = function (response) { complete(null, response); };
        settings.error = function (unused, reason) { complete(reason || 'network', null); };
        function complete(error, response) {
            if (finished || stopped || requestEpoch !== epoch) { return; }
            finished = true;
            inFlight = false;
            xhr = null;
            callback(error, response);
            schedule(0);
        }
        try { xhr = $.ajax(settings); }
        catch (error) { complete('network', null); }
    }
    function rpc(method, params, fields, requestId, callback) {
        request({ type: 'POST', url: '/_api/', dataType: 'json', contentType: 'application/json',
            data: JSON.stringify({ id: Number(requestId || id()), method: method, params: params || [], fields: fields || {} }) }, callback);
    }
    function readConfig() {
        request({ type: 'GET', url: '/_api/tailscale_', dataType: 'json' }, function (error, response) {
            var result = unpack(response), data = result && result[0], i, connector;
            if (error || !data || typeof data !== 'object') {
                configDue = clock() + 3000;
                configNotice = readError(error, response, '设置');
                connectionNotice();
                controls();
                return;
            }
            connector = data.tailscale_app_connector;
            connectorKnown = connector === '0' || connector === 0 || connector === false || connector === '1' || connector === 1 || connector === true;
            if (!connectorKnown && lastStatus && lastStatus.app_connector && typeof lastStatus.app_connector.advertise === 'boolean') {
                connector = lastStatus.app_connector.advertise; connectorKnown = true;
            }
            if (!dirty || legacyDraft) {
                for (i = 0; i < keys.length; i++) {
                    if (node(keys[i]) && (!dirty || i >= legacyDraft)) {
                        node(keys[i]).checked = configured(i === 9 ? connector : data[keys[i]], keys[i]) === '1';
                    }
                }
                if (!dirty || legacyDraft === 7) { setRoutes(typeof data.tailscale_custom_routes === 'string' ? data.tailscale_custom_routes : ''); }
                legacyDraft = 0;
                if (!dirty) { connectorDraft = false; }
            }
            baseline = keys.map(function (key, index) { return configured(index === 9 ? connector : data[key], key); }).join('');
            baselineRoutes = typeof data.tailscale_custom_routes === 'string' ? data.tailscale_custom_routes : '';
            // An unset port is the backend's default. An invalid saved value
            // is shown as it is, to be corrected.
            baselinePort = plain(data.tailscale_port, 16) || portDefault;
            if (node('tailscale_port') && (!dirty || !portDrafted)) { node('tailscale_port').value = baselinePort; }
            baselineRelayPort = plain(data.tailscale_relay_port, 16) || relayPortDefault;
            if (node('tailscale_relay_port') && (!dirty || !relayPortDrafted)) { node('tailscale_relay_port').value = baselineRelayPort; }
            if (!dirty) { portDrafted = false; relayPortDrafted = false; }
            dirty = isDirty();
            portHint();
            relayPortHint();
            configReady = true;
            configDue = Infinity;
            configNotice = '';
            connectionNotice();
            controls();
        });
    }
    function renderConnector(data, changing) {
        var appc = data.app_connector, message = '', domains, addresses = [], seen = Object.create(null);
        if (appc && typeof appc.advertise === 'boolean' && !connectorKnown) {
            connectorKnown = true;
            if (!connectorDraft) { node('tailscale_app_connector').checked = appc.advertise; }
            baseline = baseline.slice(0, 9) + (appc.advertise ? '1' : '0') + baseline.slice(10);
            if (configReady) { dirty = isDirty(); }
        }
        if (appc && appc.advertise === false) { visible('app_connector_status', false); return; }
        if ((!appc || appc.advertise === null) && (changing || refreshingStatus)) { message = changing ? '等待操作完成' : '正在刷新状态…'; }
        else if (!appc || appc.error || appc.advertise !== true) { message = '无法读取应用连接器状态'; }
        else if (!Array.isArray(appc.tags) || !appc.tags.length) {
            message = '本机没有标签，不能作为应用连接器。请在管理控制台为本机添加应用使用的标签。';
        } else {
            domains = Array.isArray(appc.assigned_domains) ? appc.assigned_domains.filter(function (value) { return typeof value === 'string'; }) : [];
            if (!domains.length) { message = '后台没有给本机的标签分配应用，请检查管理控制台的 Apps 设置。'; }
            else {
                if (appc.learned && typeof appc.learned === 'object' && !Array.isArray(appc.learned)) {
                    Object.keys(appc.learned).forEach(function (domain) {
                        if (Array.isArray(appc.learned[domain])) {
                            appc.learned[domain].forEach(function (address) {
                                if (typeof address === 'string' && !seen[address]) { seen[address] = true; addresses.push(address); }
                            });
                        }
                    });
                }
                message = '已分配：' + domains.join('、') + '；已学习 ' + addresses.length + ' 个地址' +
                    (addresses.length && addresses.length <= 8 ? '：' + addresses.join('、') : '');
            }
        }
        text('app_connector_status', message);
        visible('app_connector_status', true);
    }
    function renderStatus(data) {
        var core = data.core || {}, watchdog = data.watchdog || {}, changing = transition();
        var labels = { Running: '运行中', NeedsLogin: '等待登录，请登录并授权', NeedsMachineAuth: '等待设备授权，请在管理控制台批准', Stopped: '已停止', Starting: '启动中', NoState: '尚未就绪', InUseOtherUser: '被其他用户占用', Unavailable: '暂时无法读取' };
        var health = Array.isArray(data.health_messages) ? data.health_messages.filter(function (item) { return typeof item === 'string'; }).slice(0, 12).join('\n') : '';
        var auth = safeAuth(data.auth_url), link = node('auth_link');
        var installed = plain(core.installed), current = plain(data.core_version) || installed;
        var available = coreLabel(core.available, core.available_build), previous = coreLabel(core.previous, core.previous_build);
        var currentLabel, bitness;
        canUpdate = core.update_available === true;
        canRollback = core.can_rollback === true;
        canCleanup = core.can_cleanup === true;
        keepShown();
        text('plugin_version', plain(data.plugin_version) || '版本未知');
        currentLabel = coreLabel(current, current === installed ? core.installed_build : '');
        bitness = { arm: '32 位', arm64: '64 位' }[core.arch];
        text('core_current', currentLabel ? currentLabel + (bitness ? '，' + bitness : '') : '版本不可用');
        text('core_latest', available ? available + (core.update_available === false ? '（与当前核心相同）' : '') : '暂无检查结果');
        text('core_rollback_target', canRollback && previous ? '将回退到 ' + previous : '');
        visible('core_rollback_target', canRollback && !!previous);
        text('daemon_state', changing || (refreshingStatus ? '正在刷新状态…' : data.enabled === false ? '未启用' : labels[data.backend_state] || '状态未知（' + plain(data.backend_state) + '）'));
        text('tailnet_state', changing ? '等待操作完成' : refreshingStatus ? '正在刷新状态…' : data.online === true ? '已连接' : data.online === false ? '未连接' : '暂不可用');
        text('monitoring_state', changing ? '等待操作完成' : refreshingStatus ? '正在刷新状态…' : data.monitoring_available === true ? '可用' : '暂不可用');
        text('watchdog_state', (watchdog.enabled === true ? '已启用' : '已关闭') + ' · 24 小时内尝试恢复 ' + (Number(watchdog.count_24h) >= 0 ? Math.floor(Number(watchdog.count_24h)) : 0) + ' 次');
        text('watchdog_recovery', recoveryTime(watchdog.last_recovery));
        if (data.routes && Array.isArray(data.routes.advertised) && Array.isArray(data.routes.primary)) {
            text('routes_advertised', data.routes.advertised.filter(function (value) { return typeof value === 'string'; }).join('、') || '无');
            text('routes_primary', data.routes.primary.filter(function (value) { return typeof value === 'string'; }).join('、') || '无');
            visible('routes_status', true);
        } else { visible('routes_status', false); }
        renderConnector(data, changing);
        renderCompat(data, changing);
        renderRelay(data, changing);
        text('health_messages', health);
        visible('health_row', !!health);
        statusNotice = statusReadNotice || (data.error && !(data.error === 'local_api_unavailable' && (data.enabled === false || changing || refreshingStatus)) ? errorMessage(data.error) : '');
        connectionNotice();
        if (link) {
            if (auth) { link.setAttribute('href', auth); }
            else { link.removeAttribute('href'); }
        }
        visible('auth_link', !!auth);
        controls();
    }
    function renderCompat(data, changing) {
        var compat = data.proxy_compat && typeof data.proxy_compat === 'object' ? data.proxy_compat : {};
        var mark = compat.src_valid_mark, notes = [];
        notes.push(mark === 0 || mark === 1 ? '内核参数 src_valid_mark 当前为 ' + mark : '暂时无法读取内核参数 src_valid_mark');
        if (compat.enabled === true && compat.supported === false) {
            notes.push('当前核心不支持兼容模式，需要 1.106 或更新的核心');
        } else if (compat.enabled === true && mark === 1 && data.enabled === true && !changing && !refreshingStatus) {
            notes.push('兼容模式没有生效：参数被改回了 1，重新应用设置后恢复');
        }
        text('proxy_compat_state', notes.join('；'));
    }
    function renderRelay(data, changing) {
        var relay = data.relay && typeof data.relay === 'object' ? data.relay : {}, message = '';
        if (relay.enabled === true && !changing && !refreshingStatus) {
            if (relay.supported === false) {
                message = '当前核心不支持对等中继，需要 1.86 或更新的核心';
            } else if (relay.listening === true && typeof relay.port === 'number') {
                message = '正在监听 UDP 端口 ' + relay.port + (typeof relay.sessions === 'number' ? '，当前中继会话 ' + relay.sessions + ' 个' : '');
            } else if (relay.listening === false && data.enabled === true && data.backend_state === 'Running') {
                message = '中继没有在监听；端口可能被其他程序占用，请查看操作日志或生成诊断摘要';
            }
        }
        text('relay_status', message);
        visible('relay_status', !!message);
    }
    function readStatus() {
        rpc('tailscale_fettle', [], '', null, function (error, response) {
            var data = unpack(response);
            if (error || !data || data.schema !== 1 || typeof data.backend_state !== 'string') {
                statusGood = false;
                statusDue = clock() + 5000;
                refreshingStatus = false;
                statusReadNotice = readError(error, response, '状态');
                statusNotice = statusReadNotice;
                connectionNotice();
                if (lastStatus) { refreshStatus(); }
                else {
                    ['plugin_version', 'core_current', 'daemon_state', 'tailnet_state', 'monitoring_state', 'watchdog_recovery'].forEach(function (field) {
                        text(field, '暂时无法读取');
                    });
                }
                if (node('auth_link')) { node('auth_link').removeAttribute('href'); }
                visible('auth_link', false);
                controls();
                return;
            }
            lastStatus = data;
            statusGood = true;
            statusReadNotice = '';
            refreshingStatus = false;
            // Requests run one at a time, so this read followed the unanswered save.
            if (keepCheck !== null) {
                text('core_keep_notice', (data.core && data.core.keep_previous) === (keepCheck === '1') ? '' : '未能确认是否已保存，复选框显示路由器上的设置；如需更改，请重新选择');
                keepCheck = null;
            }
            renderStatus(data);
            statusDue = clock() + 5000;
        });
    }
    function readInterfaces() {
        rpc('tailscale_tsnets', [1], '', null, function (error, response) {
            var data = unpack(response), body = node('interfaces_body');
            interfacesDue = clock() + (error ? 5000 : 11000);
            if (error || !data || !Array.isArray(data.interfaces)) {
                text('interfaces_notice', '暂时无法读取网络接口，正在重试…');
                return;
            }
            if (body) {
                while (body.firstChild) { body.removeChild(body.firstChild); }
                data.interfaces.slice(0, 32).forEach(function (item) {
                    var row = doc.createElement('tr');
                    ['if', 'ip', 'rx', 'tx'].forEach(function (key) {
                        var cell = doc.createElement('td');
                        cell.textContent = plain(item && item[key], 256);
                        row.appendChild(cell);
                    });
                    body.appendChild(row);
                });
            }
            text('interfaces_notice', data.interfaces.length ? '' : '暂无 Tailscale 地址；连接后会自动刷新。');
        });
    }
    // Without a definite answer the save is not sent again: another page may
    // have saved a newer choice since. The next status read shows the saved
    // value, and says when it differs from this choice.
    function keepUnanswered() {
        keepCheck = keepWant;
        keepWant = null;
        keepSent = false;
        statusDue = 0;
        text('core_keep_notice', '正在确认保存结果…');
    }
    function saveKeep() {
        keepSent = true;
        rpc('tailscale_core', ['keep', keepWant], '', null, function (error, response) {
            var result = unpack(response), saved;
            keepDue = Infinity;
            keepSent = false;
            if (error || !result || typeof result.accepted !== 'boolean') {
                keepUnanswered();
                keepShown();
                controls();
                return;
            }
            if (result.accepted) {
                saved = typeof result.keep_previous === 'boolean' ? result.keep_previous : keepWant === '1';
                if (lastStatus && lastStatus.core) { lastStatus.core.keep_previous = saved; }
                text('core_keep_notice', '');
            } else {
                text('core_keep_notice', result.error === 'save_failed' ? '保存失败，请检查存储空间后重试' : '保存失败，请刷新页面后重试');
            }
            keepWant = null;
            keepShown();
            controls();
        });
    }
    function beginJob(action, uncertain) {
        job = { id: action.id, title: action.title, method: action.method, intent: action.intent, targetEnabled: action.targetEnabled,
            draft: action.draft, routes: action.routes, port: action.port, relayPort: action.relayPort, phase: action.phase || 'accepted', confirmed: !uncertain,
            startedAt: typeof action.startedAt === 'number' && action.startedAt <= clock() ? action.startedAt : clock(),
            reloadConfig: action.reloadConfig === true || action.method === 'tailscale_config' };
        jobStarted = job.startedAt;
        jobPaused = false;
        jobDue = 0;
        logTarget = null;
        logDue = Infinity;
        savePending(job);
        text('job_id', action.id);
        text('job_title', action.title);
        text('job_state', uncertain ? '正在确认操作是否已接收…' : '已接收，正在处理…');
        text('job_message', uncertain ? '连接暂时中断。正在查询同一任务，请勿重复提交。' : '');
        visible('task_panel', true);
        refreshStatus();
        controls();
    }
    function submit(action) {
        pending = null;
        submitted = action;
        savePending(action);
        rpc(action.method, action.params, action.fields, action.id, function (error, response) {
            var result = unpack(response);
            submitted = null;
            if (!error && response && response.result === -6 && action.method === 'tailscale_config') {
                savePending(null);
                busy = false;
                routeError('设置内容过长，软件中心未接收请求。请缩短自定义网段列表后重新应用。');
                text('job_state', '操作未被接收');
                text('job_message', routesNotice);
                refreshStatus();
                controls();
                return;
            }
            if (!error && result && result.accepted === false) {
                savePending(null);
                busy = false;
                text('job_state', result.error === 'busy' ? '有其他操作正在进行，请稍后重试。' : '操作未被接收');
                if (result.error === 'invalid_custom_routes') { routeError(result.detail); }
                text('job_message', result.error === 'busy' ? '' : result.error === 'invalid_custom_routes' ? routesNotice : errorMessage(result.error));
                refreshStatus();
                controls();
                return;
            }
            if (error || !result || result.accepted !== true || String(result.job_id) !== action.id) {
                beginJob(action, true);
                return;
            }
            beginJob(action, false);
        });
    }
    function readJob() {
        var expected = job.id;
        rpc('tailscale_job', [expected], '', null, function (error, response) {
            var data = unpack(response), terminal;
            if (!job || job.id !== expected) { return; }
            jobDue = clock() + 1500;
            if (!error && data && data.schema === 1 && String(data.id) === expected && data.state === 'unknown' && data.operation_busy === false) {
                // The backend checked the operation lock and rechecked the job
                // record. Release tracking, without claiming a task result.
                restoreDraft(job);
                job = null;
                busy = false;
                jobPaused = false;
                savePending(null);
                logTarget = null;
                logDue = Infinity;
                configDue = 0;
                configReady = false;
                statusDue = 0;
                interfacesDue = 0;
                text('job_state', '任务结果无法确认');
                text('job_message', '未找到任务记录。当前没有操作正在运行，请核对设置和状态后按需重试。');
                refreshStatus();
                controls();
                return;
            }
            if (error || !data || data.schema !== 1 || String(data.id) !== expected || !/^(running|success|failed|rolled_back)$/.test(data.state)) {
                jobDue = clock() + 3000;
                text('job_message', '任务状态暂不可用，正在重试。请勿重复提交。');
                return;
            }
            text('job_message', plain(data.message) || (data.state === 'failed' ? '请查看操作日志了解原因。' : ''));
            terminal = data.state !== 'running';
            job.phase = plain(data.phase);
            job.confirmed = true;
            savePending(job);
            text('job_state', { running: '正在处理…', success: '操作完成', failed: '操作失败', rolled_back: '核心切换未完成，已恢复上一核心' }[data.state]);
            if (logTarget !== expected) { logDue = 0; }
            logTarget = expected;
            if (terminal) {
                if (job.reloadConfig) { configDue = 0; configReady = false; if (data.state === 'success') { dirty = false; } else { restoreDraft(job); } }
                refreshingStatus = data.state === 'success' && (job.method === 'tailscale_config' || (job.method === 'tailscale_core' && /^(update|rollback)$/.test(job.intent)));
                busy = false;
                job = null;
                jobPaused = false;
                savePending(null);
                logDue = 0;
                statusDue = 0;
                interfacesDue = 0;
            }
            refreshStatus();
            controls();
        });
    }
    function readLog() {
        var expected = logTarget;
        if (!validId(expected)) { logDue = Infinity; return; }
        request({ type: 'GET', url: '/_temp/tailscale3_' + expected + '.log', dataType: 'text' }, function (error, response) {
            if (logTarget !== expected) { return; }
            if (!error && typeof response === 'string') {
                if (node('task_log')) { node('task_log').value = response.slice(-65536); }
                text('log_notice', '');
                logDue = job ? clock() + 2500 : Infinity;
            } else {
                text('log_notice', '日志暂不可用，可稍后重试。');
                logDue = job ? clock() + 5000 : Infinity;
            }
            visible('log_retry', !job && !!error);
        });
    }
    function pump() {
        var now = clock(), due, next = null;
        if (stopped || !started || inFlight) { return; }
        if (pending) { submit(pending); return; }
        if (job && !jobPaused && now - jobStarted >= JOB_WINDOW) {
            jobPaused = true;
            text('job_message', '操作耗时较长，暂未确认结果。可继续查询任务进度。');
            refreshStatus();
            controls();
        }
        // Select the oldest due request so a slow, failing endpoint cannot starve
        // the others. Ties retain save/task/config/status/interface order.
        due = Infinity;
        [[keepWant !== null ? keepDue : Infinity, saveKeep],
            [job && !jobPaused ? jobDue : Infinity, readJob], [logTarget ? logDue : Infinity, readLog],
            [configDue, readConfig], [statusDue, readStatus], [interfacesDue, readInterfaces]].forEach(function (entry) {
            if (entry[0] < due) { due = entry[0]; next = entry[1]; }
        });
        if (next && due <= now) { next(); return; }
        schedule(Math.max(100, Math.min(5000, due - now)));
    }
    function action(method, params, title, fields) {
        if (busy || !configReady || stopped) { return false; }
        busy = true;
        pending = { id: id(), method: method, params: params, title: title, fields: fields || {}, startedAt: clock(), phase: 'queued' };
        if (method === 'tailscale_config') {
            pending.draft = params[1];
            pending.routes = routesDraft();
            // A port the submission leaves out, or sends as "-", is the saved
            // one: after a failure the page reads it again instead of keeping its own.
            portDrafted = params.length > 3 && params[3] !== '-';
            if (portDrafted) { pending.port = params[3]; }
            relayPortDrafted = params.length > 4;
            if (relayPortDrafted) { pending.relayPort = params[4]; }
            pending.targetEnabled = params[1].charAt(0) === '1';
            pending.intent = baseline.charAt(0) === params[1].charAt(0) ? 'apply' : pending.targetEnabled ? 'start' : 'stop';
        } else if (method === 'tailscale_core') { pending.intent = params[0]; }
        logTarget = null;
        logDue = Infinity;
        text('task_log', '');
        if (node('task_log')) { node('task_log').value = ''; }
        text('job_id', pending.id);
        text('job_title', title);
        text('job_state', '正在提交…');
        text('job_message', '');
        text('log_notice', '');
        visible('log_retry', false);
        visible('task_panel', true);
        refreshStatus();
        controls();
        schedule(0);
        return true;
    }
    function apply() {
        var bits, params, port = portDraft(), relayPort = relayPortDraft(), full = connectorKnown || connectorDraft;
        if (busy || !configReady) { return false; }
        // Without the connector's value the relay settings cannot be sent.
        if (!portHint() || (full && !relayPortHint())) { controls(); return false; }
        // httpdb writes fields before dispatch. Keep the snapshot in params so
        // only the locked backend operation can change persisted settings.
        // An upgrade may leave the connector setting unset until the daemon can
        // report its existing preference. A nine-bit request preserves it, and
        // the settings after it, meanwhile.
        bits = snapshot().slice(0, full ? keys.length : 9);
        clearRouteErrors();
        params = ['web_submit', bits, routesWire(routesDraft())];
        // Only a changed port is sent: an unchanged one stays as saved, even
        // if another page changed it meanwhile. "-" keeps the UDP port when
        // only the relay port changed.
        if (port !== baselinePort) { params.push(port); }
        if (full && relayPort !== baselineRelayPort) {
            if (params.length === 3) { params.push('-'); }
            params.push(relayPort);
        }
        return action('tailscale_config', params, '应用设置', {});
    }
    function bind(id, event, callback) { if (node(id)) { $(node(id)).on(event, callback); } }
    function init() {
        var saved;
        if (started) { return; }
        started = true;
        stopped = false;
        setRoutes('');
        keys.forEach(function (key) {
            bind(key, 'change', function () {
                if (key === 'tailscale_app_connector' && !busy && configReady) { connectorDraft = true; }
                draftChanged();
                // Whether the relay port conflicts depends on the relay switch.
                if (key === 'tailscale_relay_enable') { relayPortHint(); }
            });
        });
        bind('tailscale_port', 'input', function () { portDrafted = true; draftChanged(); portHint(); relayPortHint(); });
        bind('tailscale_port', 'change', function () { portDrafted = true; draftChanged(); portHint(); relayPortHint(); });
        bind('tailscale_relay_port', 'input', function () { relayPortDrafted = true; draftChanged(); relayPortHint(); });
        bind('tailscale_relay_port', 'change', function () { relayPortDrafted = true; draftChanged(); relayPortHint(); });
        bind('custom_routes_add', 'click', function () {
            if (busy || !configReady || routeRows.length >= 32) { return; }
            addRoute(''); draftChanged();
        });
        bind('apply_settings', 'click', apply);
        bind('core_check', 'click', function () { action('tailscale_core', ['check'], '检查核心更新'); });
        bind('core_keep_previous', 'change', function () {
            // A disabled box cannot change; show the saved or saving value again.
            if (busy || !configReady || !statusGood || keepWant !== null || keepCheck !== null) { keepShown(); return; }
            keepWant = node('core_keep_previous').checked ? '1' : '0';
            keepDue = 0;
            text('core_keep_notice', '保存中…');
            controls();
            schedule(0);
        });
        bind('core_update', 'click', function () {
            var keep = !node('core_keep_previous') || node('core_keep_previous').checked;
            // The request carries the choice the prompt described, even if
            // another page saved a different one since this page last read it.
            if (!busy && canUpdate && statusGood && keepWant === null && keepCheck === null && ask('更新核心可能短暂中断 Tailscale 连接。' + (keep ? '' : '更新成功后将删除旧核心，之后无法回退。') + '是否继续？')) {
                action('tailscale_core', ['update', keep ? '1' : '0'], '更新核心');
            }
        });
        bind('core_rollback', 'click', function () {
            if (!busy && canRollback && statusGood && ask('回退核心可能短暂中断 Tailscale 连接。是否继续？')) { action('tailscale_core', ['rollback'], '回退核心'); }
        });
        bind('core_cleanup', 'click', function () {
            if (!busy && canCleanup && statusGood && ask('将删除当前核心以外的所有旧版核心，之后无法回退。是否继续？')) { action('tailscale_core', ['cleanup'], '清理旧版核心'); }
        });
        bind('run_status', 'click', function () { action('tailscale_status', [], '连接详情'); });
        bind('run_netcheck', 'click', function () { action('tailscale_ncheck', [], '网络检查'); });
        bind('run_diagnostics', 'click', function () { action('tailscale_diagnostics', [], '生成诊断摘要'); });
        bind('job_resume', 'click', function () { if (job) { jobPaused = false; jobStarted = clock(); job.startedAt = jobStarted; job.confirmed = false; job.phase = 'confirming'; jobDue = 0; savePending(job); refreshStatus(); controls(); schedule(0); } });
        bind('log_retry', 'click', function () { if (logTarget) { logDue = 0; visible('log_retry', false); schedule(0); } });
        try { saved = storage && JSON.parse(storage.getItem('tailscale3_pending')); } catch (ignored) { saved = null; }
        if (saved && validId(saved.id)) {
            lastId = Math.max(lastId, Number(saved.id));
            busy = true;
            if (saved.method === 'tailscale_config' && typeof saved.draft === 'string' && draftPattern.test(saved.draft)) {
                restoreDraft(saved);
            }
            beginJob({ id: String(saved.id), title: plain(saved.title) || '上次操作', method: plain(saved.method),
                intent: plain(saved.intent), targetEnabled: saved.targetEnabled === true, draft: saved.draft, routes: saved.routes, port: saved.port, relayPort: saved.relayPort,
                phase: 'confirming', startedAt: saved.startedAt, reloadConfig: saved.reloadConfig === true }, true);
        }
        controls();
        schedule(0);
    }
    function stop() {
        stopped = true;
        epoch++;
        if (submitted) { beginJob(submitted, true); submitted = null; }
        // A save already sent may have been written; one still queued was not.
        if (keepWant !== null && keepSent) { keepUnanswered(); }
        if (timer !== null) { cancel(timer); timer = null; }
        if (xhr && typeof xhr.abort === 'function') { xhr.abort(); }
        xhr = null;
        inFlight = false;
    }
    function resume() {
        if (!started || !stopped) { return; }
        stopped = false;
        statusGood = false;
        controls();
        statusDue = 0;
        interfacesDue = 0;
        schedule(0);
    }
    return { init: init, stop: stop, resume: resume, apply: apply, safeAuth: safeAuth };
}));
