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
    // The settings the backend takes for on when they are unset, see
    // ts_config_read. Shown as off, applying anything else would turn them off.
    var defaults = { tailscale_ipv4_enable: '1', tailscale_ipv6_enable: '1', tailscale_advertise_routes: '1', tailscale_accept_routes: '1',
        tailscale_watchdog_enable: '1', tailscale_accept_routes_lan: '1', tailscale_proxy_compat: '1' };
    var draftPattern = /^[01]{14}$/;
    var buttons = ['apply_settings', 'core_check', 'core_update', 'core_rollback', 'core_cleanup', 'run_status', 'run_netcheck', 'run_diagnostics'];
    // Software-center httpdb accepts request IDs of at most eight digits.
    var maxRequestId = 99999999, lastId = Math.floor(Math.random() * maxRequestId), timer = null, xhr = null;
    var started = false, stopped = false, inFlight = false, epoch = 0;
    var configReady = false, dirty = false, busy = false, pending = null, submitted = null, job = null, logTarget = null;
    var configDue = 0, statusDue = 0, jobDue = 0, logDue = 0;
    var canUpdate = false, canRollback = false, canCleanup = false, statusGood = false, lastStatus = null;
    // The retention choice is saved as soon as it changes, not by "apply settings".
    // keepWant holds a choice being saved ('0' or '1'), keepSent whether its
    // request went out; keepCheck holds one whose save had no definite
    // answer, until the next status read.
    var keepWant = null, keepDue = Infinity, keepSent = false, keepCheck = null;
    var configNotice = '', statusNotice = '', statusReadNotice = '', baseline = '', refreshingStatus = false;
    var jobStarted = 0, jobPaused = false, JOB_WINDOW = 15 * 60 * 1000, SEND_WINDOW = 60 * 1000;
    var routeRows = [], routeSerial = 0, baselineRoutes = '', routesNotice = '', routesRefused = false;
    // The port is sent only when it changed; portDrafted marks a value typed
    // on this page or restored from an unfinished task, which a config read keeps.
    var portDefault = '22893', baselinePort = portDefault, portDrafted = false;
    var relayPortDefault = '22913', baselineRelayPort = relayPortDefault, relayPortDrafted = false;
    var tabs = ['share', 'conn', 'core', 'log', 'watch'], tab = 'share';
    // The live view: devices by ID with their recent rates, the rows on
    // screen in order, and the device whose curve and round trips are shown.
    // watchAt is the router's time of the last read, watchRead the browser's.
    var WATCH_INTERVAL = 3000, WATCH_SPAN = 60000, WATCH_GAP = 30000;
    var watchDue = Infinity, devices = {}, deviceOrder = [], selected = '', choice = 0, visit = 0, watchAt = 0, watchRead = 0, choosing = true;
    var DERP = { ams: '阿姆斯特丹', bom: '孟买', dbi: '迪拜', den: '丹佛', dfw: '达拉斯', fra: '法兰克福', hel: '赫尔辛基', hkg: '香港', iad: '阿什本',
        jnb: '约翰内斯堡', lax: '洛杉矶', lhr: '伦敦', mad: '马德里', mia: '迈阿密', nai: '内罗毕', nue: '纽伦堡', nyc: '纽约', ord: '芝加哥', par: '巴黎',
        sao: '圣保罗', sea: '西雅图', sfo: '旧金山', sin: '新加坡', syd: '悉尼', tok: '东京', tor: '多伦多', waw: '华沙' };
    var shownOrder = '';
    // The curve covers the last 60 seconds on a 736 by 150 drawing: its plot,
    // the samples drawn, and the pointer over it.
    var LEFT = 74, RIGHT = 728, TOP = 10, BOTTOM = 126, RX_COLOR = '#338ced', TX_COLOR = '#e76624';
    var charted = [], hoverX = null, tipLine = null;

    function node(id) { return doc.getElementById(id); }
    function plain(value, limit) {
        return typeof value === 'string' || typeof value === 'number' ? String(value).slice(0, limit || 2048) : '';
    }
    function text(id, value) { var el = node(id); if (el) { el.textContent = plain(value, 8192); } }
    function visible(id, show) { var el = node(id); if (el) { el.style.display = show ? '' : 'none'; } }
    function connectionNotice() {
        var notice = [configNotice, statusNotice].filter(Boolean).join('\n');
        text('connection_notice', notice);
        visible('connection_notice', !!notice);
    }
    function strings(value) { return Array.isArray(value) ? value.filter(function (item) { return typeof item === 'string'; }) : []; }
    // A task's name, state and reason stand above the tabs; its log has its own.
    function taskState(state, message) {
        text('job_state', state);
        text('log_state', state);
        text('job_message', message || '');
    }
    function taskTitle(title) {
        text('job_title', title);
        text('log_title', title);
        visible('task_line', true);
    }
    // Sizes count in 1024s: whole bytes, two decimals from KB on.
    function bytes(value) {
        var units = ['B', 'KB', 'MB', 'GB', 'TB'], i = 0;
        if (typeof value !== 'number' || !isFinite(value) || value < 0) { return '—'; }
        while (i < 4 && Number(value.toFixed(i ? 2 : 0)) >= 1024) { value /= 1024; i++; }
        return value.toFixed(i ? 2 : 0) + ' ' + units[i];
    }
    function rate(value) { return typeof value === 'number' ? bytes(value) + '/s' : '—'; }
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
        if (!stamp || stamp === '0') { return '无记录'; }
        if (!/^[0-9]{1,11}$/.test(stamp)) { return '时间不可用'; }
        date = new Date(Number(stamp) * 1000);
        if (isNaN(date.getTime())) { return '时间不可用'; }
        return date.getFullYear() + '-' + two(date.getMonth() + 1) + '-' + two(date.getDate()) + ' ' +
            two(date.getHours()) + ':' + two(date.getMinutes());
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
        return labels[code] || (code ? '操作返回错误：' + code + '。请查看日志。' : '请查看日志，确认详情后重试。');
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
        showTab('share');
        routesRefused = true;
        routesNotice = message || errorMessage('invalid_custom_routes');
        if (index && (item = rows[Number(index[1]) - 1])) {
            item.input.setAttribute('aria-invalid', 'true'); item.error.textContent = routesNotice;
        }
    }
    function restoreDraft(task) {
        if (task.method !== 'tailscale_config' || typeof task.draft !== 'string' || !draftPattern.test(task.draft)) { return; }
        keys.forEach(function (key, index) { node(key).checked = task.draft.charAt(index) === '1'; });
        if (typeof task.routes === 'string') { setRoutes(task.routes); }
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
        for (i = 0; i < keys.length; i++) { if (node(keys[i])) { node(keys[i]).disabled = locked; } }
        // A sub-option applies only with its parent.
        node('tailscale_accept_routes_lan').disabled = locked || !node('tailscale_accept_routes').checked;
        node('tailscale_app_connector_periodic').disabled = locked || !node('tailscale_app_connector').checked;
        routeRows.forEach(function (item) { item.input.disabled = locked; item.button.disabled = locked; });
        ['tailscale_port', 'tailscale_relay_port'].forEach(function (key) { if (node(key)) { node(key).disabled = locked; } });
        if (node('custom_routes_add')) { node('custom_routes_add').disabled = locked || routeRows.length >= 32; }
        // A refused list shows its fields even while its switch is off, until
        // that switch is used or the router's own settings are shown again.
        visible('custom_routes_editor', !!node('tailscale_custom_routes_enable').checked || routesRefused);
        for (i = 0; i < buttons.length; i++) { if (node(buttons[i])) { node(buttons[i]).disabled = locked; } }
        if (node('core_update')) { node('core_update').disabled = locked || !statusGood || !canUpdate || keepWant !== null || keepCheck !== null; }
        if (node('core_rollback')) { node('core_rollback').disabled = locked || !statusGood || !canRollback; }
        if (node('core_cleanup')) { node('core_cleanup').disabled = locked || !statusGood || !canCleanup; }
        if (node('core_keep_previous')) { node('core_keep_previous').disabled = locked || !statusGood || keepWant !== null || keepCheck !== null; }
        visible('job_resume', jobPaused);
        // The settings are on the first two tabs. An edit waiting there keeps
        // the button in sight on the others.
        visible('apply_bar', tab === 'share' || tab === 'conn' || dirty || !!settingTask);
        text('settings_notice', settingTask ? (jobPaused ? '设置结果尚未确认' : pending || submitted ? '正在提交设置…' : job.confirmed ? '正在应用设置…' : '正在确认设置结果…') :
            !configReady ? (configNotice ? '读取设置失败，正在重试…' : '正在读取设置…') : routesNotice || (dirty ? '有改动还没应用' : ''));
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
            var result = unpack(response), data = result && result[0];
            if (error || !data || typeof data !== 'object') {
                configDue = clock() + 3000;
                configNotice = readError(error, response, '设置');
                connectionNotice();
                controls();
                return;
            }
            baseline = keys.map(function (key) { return configured(data[key], key); }).join('');
            baselineRoutes = typeof data.tailscale_custom_routes === 'string' ? data.tailscale_custom_routes : '';
            if (!dirty) {
                keys.forEach(function (key, index) { if (node(key)) { node(key).checked = baseline.charAt(index) === '1'; } });
                setRoutes(baselineRoutes);
                routesRefused = false;
            }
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
    // The learned addresses the status lists, each once.
    function learned(appc) {
        var addresses = [], seen = Object.create(null), map = appc && appc.learned;
        if (map && typeof map === 'object' && !Array.isArray(map)) {
            Object.keys(map).forEach(function (domain) {
                strings(map[domain]).forEach(function (address) { if (!seen[address]) { seen[address] = true; addresses.push(address); } });
            });
        }
        return addresses;
    }
    function renderConnector(data, changing) {
        var appc = data.app_connector, message = '', domains, addresses, total;
        if (data.enabled === false || (appc && appc.advertise === false)) { visible('app_connector_status', false); return; }
        if ((!appc || appc.advertise === null) && (changing || refreshingStatus)) { message = changing ? '等待操作完成' : '正在刷新状态…'; }
        else if (!appc || appc.error || appc.advertise !== true) { message = '无法读取应用连接器状态'; }
        else if (!Array.isArray(appc.tags) || !appc.tags.length) {
            message = '本机没有标签，不能作为应用连接器。请在管理控制台为本机添加应用使用的标签。';
        } else {
            domains = strings(appc.assigned_domains);
            if (!domains.length) { message = '后台没有给本机的标签分配应用，请检查管理控制台的 Apps 设置。'; }
            else {
                // The status lists the addresses only when there are few.
                addresses = learned(appc);
                total = Math.max(addresses.length, Number(appc.learned_total) || 0);
                message = '已分配：' + domains.join('、') + '；已学习 ' + total + ' 个地址' +
                    (total && total <= 8 && addresses.length === total ? '：' + addresses.join('、') : '');
            }
        }
        text('app_connector_status', message);
        visible('app_connector_status', true);
    }
    // One sentence: the service, its connection and the memory it holds.
    function stateSentence(data, changing) {
        var states = { Running: data.online === true ? '已连接 Tailnet' : data.online === false ? '未连接 Tailnet' : '', NeedsLogin: '等待登录',
            NeedsMachineAuth: '等待设备授权，请在管理控制台批准', Stopped: '已断开 Tailnet', Starting: '正在连接 Tailnet', NoState: '尚未就绪', InUseOtherUser: '被其他用户占用' };
        var state = data.backend_state, memory = data.memory_kb;
        if (changing) { return changing; }
        if (refreshingStatus) { return '正在刷新状态…'; }
        if (data.enabled === false) { return '未启用'; }
        if (state === 'Unavailable') { return '暂时无法读取'; }
        if (!Object.prototype.hasOwnProperty.call(states, state)) { return '状态未知（' + plain(state, 64) + '）'; }
        return ['运行中', states[state], typeof memory === 'number' && memory > 0 ? '占用内存 ' + Math.max(1, Math.round(memory / 1024)) + ' MB' : '']
            .filter(Boolean).join('，');
    }
    function renderAddresses(value) {
        var cell = node('own_addresses'), ips = strings(value).slice(0, 8);
        if (!cell) { return; }
        cell.textContent = ips.length ? '' : '—';
        ips.forEach(function (ip, index) {
            var part = doc.createElement('span');
            part.textContent = plain(ip, 64);
            part.className = 'ts_ib' + (index ? ' ts_gap' : '');
            cell.appendChild(part);
        });
    }
    // A route is in effect when the control plane made this device its primary
    // router. The list leaves out what the connector learned, which has its own
    // line.
    function renderRoutes(data) {
        var routes = data.routes || {}, primary = strings(routes.primary), effective = [], waiting = [];
        strings(routes.advertised).forEach(function (route) {
            (primary.indexOf(route) < 0 ? waiting : effective).push(route);
        });
        text('routes_effective', effective.join('、'));
        visible('routes_effective_row', !!effective.length);
        text('routes_waiting', waiting.join('、'));
        visible('routes_waiting_row', !!waiting.length);
    }
    function renderStatus(data) {
        var core = data.core || {}, watchdog = data.watchdog || {}, traffic = data.traffic || {}, changing = transition();
        var health = strings(data.health_messages).slice(0, 12).join('\n');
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
        text('core_rollback_target', canRollback && previous ? '可回退到 ' + previous : '');
        visible('core_rollback_target', canRollback && !!previous);
        text('daemon_state', stateSentence(data, changing));
        renderAddresses(data.ips);
        text('traffic_rx', bytes(traffic.rx));
        text('traffic_tx', bytes(traffic.tx));
        text('lan_cidr', plain(data.lan, 64) || '本机局域网');
        text('watchdog_recovery', recoveryTime(watchdog.last_recovery));
        renderRoutes(data);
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
        watchControl();
        controls();
    }
    function renderCompat(data, changing) {
        var compat = data.proxy_compat && typeof data.proxy_compat === 'object' ? data.proxy_compat : {}, message = '';
        if (compat.enabled === true && compat.supported === false) {
            message = '当前核心不支持，需要 1.106 或更新的核心。';
        } else if (compat.enabled === true && compat.src_valid_mark === 1 && data.enabled === true && !changing && !refreshingStatus) {
            message = '没有生效：内核参数 src_valid_mark 被改回了 1，重新应用设置后恢复。';
        }
        text('proxy_compat_state', message);
        visible('proxy_compat_state', !!message);
    }
    function renderRelay(data, changing) {
        var relay = data.relay && typeof data.relay === 'object' ? data.relay : {}, message = '';
        if (relay.enabled === true && !changing && !refreshingStatus) {
            if (relay.supported === false) {
                message = '当前核心不支持对等中继，需要 1.86 或更新的核心。';
            } else if (relay.listening === true && typeof relay.port === 'number') {
                message = '正在监听 UDP 端口 ' + relay.port + (typeof relay.sessions === 'number' ? '，当前中继会话 ' + relay.sessions + ' 个' : '');
            } else if (relay.listening === false && data.enabled === true && data.backend_state === 'Running') {
                message = '中继没有在监听；端口可能被其他程序占用，请查看日志或生成诊断摘要。';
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
                // The link may have expired; only a new status brings one.
                if (lastStatus) { lastStatus.auth_url = ''; refreshStatus(); }
                else {
                    ['plugin_version', 'core_current', 'daemon_state', 'watchdog_recovery'].forEach(function (field) {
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
        taskTitle(action.title);
        taskState(uncertain ? '正在确认操作是否已接收…' : '已接收，正在处理…', uncertain ? '连接暂时中断。正在查询同一任务，请勿重复提交。' : '');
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
                taskState('操作未被接收', routesNotice);
                refreshStatus();
                controls();
                return;
            }
            if (!error && result && result.accepted === false) {
                savePending(null);
                busy = false;
                if (result.error === 'invalid_custom_routes') { routeError(result.detail); }
                else if (/^(?:invalid_port|invalid_relay_port|relay_port_conflict)$/.test(result.error)) { showTab('conn'); }
                taskState(result.error === 'busy' ? '有其他操作正在进行，请稍后重试。' : '操作未被接收',
                    result.error === 'busy' ? '' : result.error === 'invalid_custom_routes' ? routesNotice : errorMessage(result.error));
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
                taskState('任务结果无法确认', '未找到任务记录。当前没有操作正在运行，请核对设置和状态后按需重试。');
                refreshStatus();
                controls();
                return;
            }
            if (error || !data || data.schema !== 1 || String(data.id) !== expected || !/^(running|success|failed|rolled_back)$/.test(data.state)) {
                jobDue = clock() + 3000;
                text('job_message', '任务状态暂不可用，正在重试。请勿重复提交。');
                return;
            }
            terminal = data.state !== 'running';
            job.phase = plain(data.phase);
            job.confirmed = true;
            savePending(job);
            // The state says it all once a task succeeded or was undone, and
            // before its first step.
            taskState({ running: '正在处理…', success: '操作完成', failed: '操作失败', rolled_back: '核心切换未完成，已恢复上一核心' }[data.state],
                data.state === 'failed' ? plain(data.message) || '原因见日志' :
                    data.state === 'rolled_back' || (data.state === 'running' && job.phase !== 'accepted') ? plain(data.message) : '');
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
    function showTab(name) {
        if (tab !== name) { visit++; }
        tab = name;
        tabs.forEach(function (item) {
            visible('pane_' + item, item === name);
            if (node('tab_' + item)) { node('tab_' + item).setAttribute('aria-selected', String(item === name)); }
        });
        // Opening the live view may pick a device; a choice made stays.
        choosing = choosing || name !== 'watch';
        watchControl();
        controls();
    }
    // The live view asks only while it is on screen and the service is on.
    function watching() {
        return tab === 'watch' && !stopped && doc.hidden !== true && !!lastStatus && lastStatus.enabled === true;
    }
    function watchControl() {
        if (!watching()) {
            watchDue = Infinity;
            if (tab === 'watch' && lastStatus && lastStatus.enabled === false) {
                devices = {}; deviceOrder = []; selected = '';
                renderDevices('启用 Tailscale 后才能观测。');
            } else if (tab === 'watch' && lastStatus && lastStatus.enabled !== true && clock() - watchRead > WATCH_GAP) {
                forgetRates();
                renderDevices('暂时读不到 Tailscale 是否启用，正在重试…');
            }
        } else if (watchDue === Infinity) {
            watchDue = 0;
            schedule(0);
        }
    }
    function readDevices() {
        var asked = selected, turn = choice, since = clock(), seen = visit;
        rpc('tailscale_peers', asked ? [asked] : [], '', null, function (error, response) {
            var data = unpack(response);
            // Asked for before this tab was left and opened again: this visit
            // picks its device from a read of its own.
            if (seen !== visit) { watchDue = watching() ? clock() : Infinity; return; }
            if (error || !data || data.schema !== 1 || !Array.isArray(data.peers) || typeof data.at !== 'number') {
                if (clock() - watchRead > WATCH_GAP) { forgetRates(); }
                renderDevices('暂时无法读取设备，正在重试…');
            } else {
                watchRead = clock();
                // An answer to an earlier choice says nothing about this one,
                // even when both chose the same device.
                updateDevices(data, turn === choice ? asked : '');
                renderDevices(data.backend_state !== 'Running' ? '还没连上 Tailnet。' : !deviceOrder.length ? 'Tailnet 里没有其他设备。' :
                    '点一台设备看它的曲线和延迟。每 3 秒刷新一次，离开这个标签页就停。' + (Number(data.more) > 0 ? '另有 ' + Math.floor(Number(data.more)) + ' 台没有列出。' : ''));
            }
            // A device chosen meanwhile is asked for at once.
            watchDue = !watching() ? Infinity : turn !== choice ? clock() : Math.max(clock(), since + WATCH_INTERVAL);
        });
    }
    // What was read this long ago is not "now" any more.
    function forgetRates() {
        deviceOrder.forEach(function (id) {
            var item = devices['n:' + id];
            item.now = null;
            item.samples = [];
            if (item.pings) { item.pings.last = null; item.pings.late = false; }
        });
    }
    // A rate is the difference between two reads of the core's counters. A
    // counter that fell started again at zero. A gap that is not some seconds,
    // as after the router set its clock, gives no rate and a new curve.
    function updateDevices(data, asked) {
        var known = devices, gap = data.at - watchAt, usable = gap > 0 && gap <= WATCH_GAP;
        function grown(now, before) { return (now >= before ? now - before : now) * 1000 / gap; }
        devices = {};
        deviceOrder = [];
        watchAt = data.at;
        data.peers.forEach(function (peer) {
            var id = peer ? plain(peer.id, 64) : '', old, item;
            if (!/^[A-Za-z0-9]+$/.test(id) || devices['n:' + id]) { return; }
            old = known['n:' + id];
            item = { id: id, name: plain(peer.name, 80), path: plain(peer.path, 16), region: plain(peer.region, 32), rx: Number(peer.rx) || 0, tx: Number(peer.tx) || 0,
                now: null, samples: [], pings: old ? old.pings : null };
            if (old && usable) {
                item.now = { at: data.at, rx: grown(item.rx, old.rx), tx: grown(item.tx, old.tx) };
                item.samples = old.samples.filter(function (sample) { return data.at - sample.at <= WATCH_SPAN; }).concat(item.now);
            }
            devices['n:' + id] = item;
            deviceOrder.push(id);
        });
        if (selected && (!devices['n:' + selected] || (choosing && devices['n:' + selected].path === 'offline'))) { selected = ''; }
        if (choosing && !selected) {
            deviceOrder.some(function (id) {
                if (!/^(?:direct|relay|derp)$/.test(devices['n:' + id].path)) { return false; }
                choose(id);
                return true;
            });
        }
        choosing = false;
        if (asked && asked === selected) { countPing(devices['n:' + asked], data.ping); }
    }
    function choose(id) {
        selected = id;
        choice++;
        devices['n:' + id].pings = { last: null, late: false, warm: false, sent: 0, lost: 0, sum: 0 };
    }
    // The first round trip after choosing a device also opens the connection
    // to it, so it is shown but counts neither as average nor as loss.
    function countPing(item, ping) {
        var pings = item.pings, ms = ping && ping.id === item.id && typeof ping.ms === 'number' ? ping.ms : null;
        if (!ping || ping.id !== item.id) { pings.last = null; pings.late = false; return; }
        pings.last = ms;
        pings.late = ms === null;
        if (!pings.warm) { pings.warm = true; return; }
        pings.sent++;
        if (ms === null) { pings.lost++; } else { pings.sum += ms; }
    }
    function pathLabel(item) {
        var labels = { direct: '直连', relay: '对等中继', idle: '空闲', offline: '离线' };
        if (item.path === 'derp') { return 'DERP ' + (Object.prototype.hasOwnProperty.call(DERP, item.region) ? DERP[item.region] : item.region); }
        return Object.prototype.hasOwnProperty.call(labels, item.path) ? labels[item.path] : '未知';
    }
    function deviceRow(id) {
        var row = doc.createElement('tr'), i, cell;
        for (i = 0; i < 4; i++) { cell = doc.createElement('td'); row.appendChild(cell); }
        function pick() {
            var item = devices['n:' + id];
            if (!item || item.path === 'offline' || selected === id) { return; }
            choose(id);
            watchDue = watching() ? 0 : Infinity;
            renderDevices();
            schedule(0);
        }
        // Not through jQuery: the firmware's version keeps such handlers for as
        // long as the page is open, also those of rows replaced since.
        row.onclick = pick;
        row.onkeydown = function (event) { if (event && (event.which === 13 || event.which === 32)) { if (event.preventDefault) { event.preventDefault(); } pick(); } };
        return row;
    }
    // Rows are rebuilt only when the devices or their order changed, so a
    // click never lands on a row that was just replaced.
    function renderDevices(notice) {
        var body = node('peers_body'), order = deviceOrder.join(' ');
        if (!body) { return; }
        if (notice !== undefined) { text('peers_notice', notice); }
        if (order !== shownOrder) {
            while (body.firstChild) { body.removeChild(body.firstChild); }
            deviceOrder.forEach(function (id) { body.appendChild(deviceRow(id)); });
            shownOrder = order;
        }
        deviceOrder.forEach(function (id, index) {
            var item = devices['n:' + id], row = body.children[index], off, values;
            if (!item) { return; }
            off = item.path === 'offline';
            values = [item.name, pathLabel(item), off ? '—' : rate(item.now && item.now.rx), off ? '—' : rate(item.now && item.now.tx)];
            values.forEach(function (value, cell) { row.children[cell].textContent = value; });
            row.className = off ? 'ts_off' : '';
            row.setAttribute('aria-selected', String(id === selected));
            if (off) { row.removeAttribute('tabindex'); } else { row.setAttribute('tabindex', '0'); }
        });
        renderDevice();
    }
    function renderDevice() {
        var item = selected && devices['n:' + selected], pings = item && item.pings;
        visible('peer_detail', !!item);
        if (!item) { return; }
        text('peer_name', item.name);
        text('peer_latency', pings.late ? '没有回应' : pings.last === null ? '—' : pings.last.toFixed(1) + ' ms');
        text('peer_average', pings.sent > pings.lost ? (pings.sum / (pings.sent - pings.lost)).toFixed(1) + ' ms' : '—');
        text('peer_loss', pings.sent ? pings.lost + ' / ' + pings.sent : '—');
        drawChart(item.samples);
    }
    function chartX(at) { return RIGHT - (watchAt - at) / WATCH_SPAN * (RIGHT - LEFT); }
    function niceTop(most) {
        var unit = 1, steps = [1, 2, 5, 10, 20, 50, 100, 200, 500, 1000], i;
        if (!(most > 1024)) { return 1024; }
        while (most / unit > 1024) { unit *= 1024; }
        for (i = 0; i < steps.length; i++) { if (most / unit <= steps[i]) { return steps[i] * unit; } }
        return 1024 * unit;
    }
    function shape(parent, name, attributes, label) {
        var el = doc.createElementNS('http://www.w3.org/2000/svg', name);
        Object.keys(attributes).forEach(function (key) { el.setAttribute(key, attributes[key]); });
        if (label !== undefined) { el.textContent = label; }
        parent.appendChild(el);
        return el;
    }
    function drawChart(samples) {
        var svg = node('peer_chart'), top = 0;
        if (!svg) { return; }
        while (svg.firstChild) { svg.removeChild(svg.firstChild); }
        samples.forEach(function (sample) { top = Math.max(top, sample.rx, sample.tx); });
        top = niceTop(top);
        charted = samples;
        [0, 0.5, 1].forEach(function (part) {
            var y = BOTTOM - (BOTTOM - TOP) * part;
            shape(svg, 'line', { x1: LEFT, x2: RIGHT, y1: y, y2: y, stroke: '#4b585c', 'stroke-width': 1 });
            shape(svg, 'text', { x: LEFT - 8, y: y + 4, 'text-anchor': 'end', fill: '#d4d8da', 'font-size': 11 }, part ? bytes(top * part).replace('.00', '') + '/s' : '0');
        });
        [['60 秒前', LEFT, 'start'], ['30 秒前', (LEFT + RIGHT) / 2, 'middle'], ['现在', RIGHT, 'end']].forEach(function (mark) {
            shape(svg, 'text', { x: mark[1], y: 144, 'text-anchor': mark[2], fill: '#d4d8da', 'font-size': 11 }, mark[0]);
        });
        [['rx', RX_COLOR], ['tx', TX_COLOR]].forEach(function (line) {
            var path = samples.map(function (sample, index) {
                return (index ? 'L' : 'M') + chartX(sample.at).toFixed(1) + ' ' + (BOTTOM - (BOTTOM - TOP) * sample[line[0]] / top).toFixed(1);
            });
            // One sample alone is a dot: a line back to itself with round ends.
            if (path.length === 1) { path.push(path[0].replace('M', 'L')); }
            if (path.length) { shape(svg, 'path', { d: path.join(''), fill: 'none', stroke: line[1], 'stroke-width': 2, 'stroke-linejoin': 'round', 'stroke-linecap': 'round' }); }
        });
        tipLine = null;
        chartTip();
    }
    // Shows the sample nearest to the pointer, also after the curve moved on
    // below a pointer at rest.
    function chartTip() {
        var tip = node('peer_tip'), svg = node('peer_chart'), sample = null, x;
        if (hoverX !== null) {
            charted.forEach(function (item) { if (!sample || Math.abs(chartX(item.at) - hoverX) < Math.abs(chartX(sample.at) - hoverX)) { sample = item; } });
        }
        if (tipLine) { svg.removeChild(tipLine); tipLine = null; }
        tip.style.display = sample ? 'block' : 'none';
        if (!sample) { return; }
        x = chartX(sample.at);
        tipLine = shape(svg, 'line', { x1: x, x2: x, y1: TOP, y2: BOTTOM, stroke: '#d4d8da', 'stroke-width': 1 });
        while (tip.firstChild) { tip.removeChild(tip.firstChild); }
        [Math.round((watchAt - sample.at) / 1000) + ' 秒前', '接收 ' + rate(sample.rx), '发送 ' + rate(sample.tx)].forEach(function (value) {
            var line = doc.createElement('div');
            line.textContent = value;
            tip.appendChild(line);
        });
        tip.style.left = (x > 560 ? x - 158 : x + 12) + 'px';
    }
    function chartHover(event) {
        var box = node('peer_chart').getBoundingClientRect();
        hoverX = (event.clientX - box.left) * 736 / (box.width || 736);
        chartTip();
    }
    function pump() {
        var now = clock(), due, next = null;
        if (stopped || !started || inFlight) { return; }
        // An operation that waited to be sent while the browser had put the
        // page aside may no longer be wanted.
        if (pending && now - pending.startedAt > SEND_WINDOW) {
            pending = null;
            busy = false;
            taskState('操作没有提交', '离开页面时还没有发出。需要的话，请重新操作。');
            refreshStatus();
            controls();
        }
        if (pending) { submit(pending); return; }
        if (job && !jobPaused && now - jobStarted >= JOB_WINDOW) {
            jobPaused = true;
            text('job_message', '操作耗时较长，暂未确认结果。可继续查询任务进度。');
            refreshStatus();
            controls();
        }
        // Select the oldest due request so a slow, failing endpoint cannot starve
        // the others. Ties retain save/task/config/status/device order.
        due = Infinity;
        [[keepWant !== null ? keepDue : Infinity, saveKeep],
            [job && !jobPaused ? jobDue : Infinity, readJob], [logTarget ? logDue : Infinity, readLog],
            [configDue, readConfig], [statusDue, readStatus], [watchDue, readDevices]].forEach(function (entry) {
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
        if (node('task_log')) { node('task_log').value = ''; }
        taskTitle(title);
        taskState('正在提交…');
        text('log_notice', '');
        visible('log_retry', false);
        refreshStatus();
        controls();
        schedule(0);
        return true;
    }
    function apply() {
        var params, port = portDraft(), relayPort = relayPortDraft(), valid;
        if (busy || !configReady) { return false; }
        // Check both, so each marks its field, and show the tab they are on.
        valid = portHint();
        valid = relayPortHint() && valid;
        if (!valid) { showTab('conn'); return false; }
        // httpdb writes fields before dispatch. Keep the snapshot in params so
        // only the locked backend operation can change persisted settings.
        clearRouteErrors();
        params = ['web_submit', snapshot(), routesWire(routesDraft())];
        // Only a changed port is sent: an unchanged one stays as saved, even
        // if another page changed it meanwhile. "-" keeps the UDP port when
        // only the relay port changed.
        if (port !== baselinePort) { params.push(port); }
        if (relayPort !== baselineRelayPort) {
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
                // Switched off by hand, the route list is put away.
                if (key === 'tailscale_custom_routes_enable') { routesRefused = false; }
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
            if (!busy && canRollback && statusGood && ask('回退核心可能短暂中断 Tailscale 连接。回退成功后将删除现在的核心，需要时可以重新更新。是否继续？')) { action('tailscale_core', ['rollback'], '回退核心'); }
        });
        bind('core_cleanup', 'click', function () {
            if (!busy && canCleanup && statusGood && ask('将删除当前核心以外的所有旧版核心，之后无法回退。是否继续？')) { action('tailscale_core', ['cleanup'], '清理旧版核心'); }
        });
        tabs.forEach(function (name) { bind('tab_' + name, 'click', function () { showTab(name); }); });
        bind('show_log', 'click', function () { showTab('log'); });
        // The browser reports a page put in the background; the live view rests.
        $(doc).on('visibilitychange', watchControl);
        bind('peer_chart', 'mousemove', chartHover);
        bind('peer_chart', 'mouseleave', function () { hoverX = null; chartTip(); });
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
        showTab('share');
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
        watchDue = Infinity;
    }
    function resume() {
        if (!started || !stopped) { return; }
        stopped = false;
        statusGood = false;
        controls();
        statusDue = 0;
        watchControl();
        schedule(0);
    }
    return { init: init, stop: stop, resume: resume, apply: apply, safeAuth: safeAuth };
}));
