'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const create = require('../plugin/res/tailscale3.js');
const html = fs.readFileSync(path.join(__dirname, '../plugin/webs/Module_tailscaleks.asp'), 'utf8');
const wire = value => 'b64.' + Buffer.from(value, 'utf8').toString('base64url');
const source = fs.readFileSync(path.join(__dirname, '../plugin/res/tailscale3.js'), 'utf8');

function element(tag = 'div') {
    return { tag, textContent: '', value: '', checked: false, disabled: false, style: {}, attrs: {}, children: [], events: {},
        setAttribute(k, v) { this.attrs[k] = v; }, removeAttribute(k) { delete this.attrs[k]; },
        appendChild(child) { this.children.push(child); }, removeChild(child) { this.children.splice(this.children.indexOf(child), 1); },
        get firstChild() { return this.children[0]; }, getBoundingClientRect() { return { left: 0, width: 736 }; } };
}
function harness(initialStorage = {}) {
    let now = 1790000000000, timerId = 0, simultaneous = 0, maxSimultaneous = 0;
    const timers = new Map(), nodes = {}, requests = [], history = [], storage = { ...initialStorage };
    for (const match of html.matchAll(/\bid="([^"]+)"/g)) { nodes[match[1]] = element(); }
    const $ = el => ({ on(event, handler) { el.events[event] = handler; } });
    $.ajax = settings => {
        simultaneous++; maxSimultaneous = Math.max(maxSimultaneous, simultaneous);
        const record = { settings, body: settings.data && JSON.parse(settings.data), done: false };
        const finish = (error, value) => {
            if (!record.done) { record.done = true; simultaneous--; }
            if (error) { settings.error({}, error); } else { settings.success(value); }
        };
        record.finish = finish;
        requests.push(record); history.push(record);
        return { abort() { finish('abort'); } };
    };
    let confirmations = [];
    const page = { events: {}, hidden: false, getElementById: id => nodes[id], createElement: element, createElementNS: (space, tag) => element(tag) };
    const app = create({ $, document: page,
        now: () => now, setTimeout: (fn, delay) => { timers.set(++timerId, { fn, at: now + delay }); return timerId; },
        clearTimeout: id => timers.delete(id), storage: {
            getItem: key => storage[key] || null, setItem: (key, value) => { storage[key] = value; }, removeItem: key => { delete storage[key]; }
        }, confirm: message => { confirmations.push(message); return true; } });
    function advance(ms = 0) {
        const end = now + ms;
        let count = 0;
        while (true) {
            let first;
            for (const [id, timer] of timers) {
                if (timer.at <= end && (!first || timer.at < first[1].at)) { first = [id, timer]; }
            }
            if (!first) { break; }
            if (++count > 10000) { throw new Error('Unbounded timer loop'); }
            timers.delete(first[0]); now = first[1].at; first[1].fn();
        }
        now = end;
    }
    function next(method) {
        advance();
        const request = requests.shift();
        assert.ok(request, 'Expected a pending request');
        if (method) { assert.equal(request.body && request.body.method, method); }
        return request;
    }
    function reply(request, result, string = false) { request.finish(null, { result: string ? JSON.stringify(result) : result }); }
    function status(extra = {}) { return { schema: 1, enabled: true, plugin_version: '3.0.0', core_version: '1.102.4', backend_state: 'Running', online: true,
        health_codes: [], health_messages: [], auth_url: '', monitoring_available: true,
        app_connector: { advertise: false, tags: [], assigned_domains: [], learned: {}, error: '' },
        watchdog: { enabled: true, last_recovery: '', count_24h: 0 }, core: { installed: '1.102.4', available: '1.104.0', update_available: true, can_rollback: true, can_cleanup: true, keep_previous: true }, ...extra }; }
    function boot() {
        app.init();
        reply(next(), [{ tailscale_enable: '1', tailscale_ipv4_enable: '1', tailscale_ipv6_enable: '1', tailscale_watchdog_enable: '1',
            tailscale_advertise_routes: '0', tailscale_accept_routes: '0' }], true);
        reply(next('tailscale_fettle'), status());
        advance();
    }
    function click(id) { assert.equal(nodes[id].disabled, false, id + ' is disabled'); nodes[id].events.click(); advance(); }
    function change(id, value) { nodes[id].checked = value; nodes[id].events.change(); advance(); }
    function rows() { return nodes.custom_routes_rows.children.map(row => ({ input: row.children[0], remove: row.children[1], hint: row.children[2] })); }
    function editRoute(index, value) { const input = rows()[index].input; assert.equal(input.disabled, false); input.value = value; input.events.input(); advance(); }
    function removeRoute(index) { const button = rows()[index].remove; assert.equal(button.disabled, false); button.events.click(); advance(); }
    function accept(request, string = false) { reply(request, { accepted: true, job_id: String(request.body.id) }, string); }
    function finishJob(request, state, extra = {}) { reply(request, { schema: 1, id: request.body.params[0], state, phase: 'done', message: 'Result', ...extra }); }
    return { app, nodes, requests, history, storage, confirmations, advance, next, reply, status, boot, click, change, rows, editRoute, removeRoute, accept, finishJob,
        maxSimultaneous: () => maxSimultaneous, timers, page, now: () => now };
}

test('native page keeps menu, all four skins, fourteen options, two ports, and unique HTML IDs', () => {
    const ids = [...html.matchAll(/\bid="([^"]+)"/g)].map(m => m[1]);
    assert.equal(ids.length, new Set(ids).size);
    for (const key of ['enable', 'ipv4_enable', 'ipv6_enable', 'advertise_routes', 'accept_routes', 'exit_node', 'watchdog_enable', 'accept_dns', 'custom_routes_enable', 'app_connector', 'accept_routes_lan', 'app_connector_periodic', 'proxy_compat', 'relay_enable', 'port', 'relay_port']) { assert.ok(ids.includes('tailscale_' + key), key); }
    for (const skin of ['ASUSWRT', 'ROG', 'TUF', 'TS']) { assert.ok(html.includes('[skin=' + skin + ']')); }
    // Every label and tab names an element of the page.
    for (const match of html.matchAll(/\b(?:for|aria-controls|aria-labelledby)="([^"]+)"/g)) { assert.ok(ids.includes(match[1]), match[1]); }
    assert.match(html, /show_menu\(menu_hook\)/);
    assert.doesNotMatch(html + source, /vx\.link|innerHTML|\.html\(|async\s*:\s*false|eval\(|document\.write/);
    assert.equal([...html.matchAll(/target="_blank"/g)].length, [...html.matchAll(/target="_blank" rel="noopener noreferrer"/g)].length);
});

test('initial load uses bounded asynchronous same-origin requests and performs no auto update', () => {
    const h = harness(); h.boot();
    assert.equal(h.nodes.core_current.textContent, '1.102.4');
    assert.notEqual(h.nodes.core_current.textContent, h.nodes.plugin_version.textContent);
    assert.equal(h.nodes.core_update.disabled, false);
    assert.deepEqual(h.history.map(r => r.body && r.body.method), [undefined, 'tailscale_fettle']);
    for (const r of h.history) { assert.equal(r.settings.async, true); assert.equal(r.settings.timeout, 10000); }
    assert.equal(h.maxSimultaneous(), 1);
});

test('core identity includes matching builds and the rollback target', () => {
    const h = harness(); h.app.init(); h.reply(h.next(), [{}]);
    h.reply(h.next('tailscale_fettle'), h.status({ core_version: '1.104.1', core: {
        installed: '1.104.1', installed_build: 'r1', available: '1.104.1', available_build: 'r2',
        update_available: true, can_rollback: true, previous: '1.102.4', previous_build: 'legacy'
    } })); h.advance();
    assert.equal(h.nodes.core_current.textContent, '1.104.1 (r1)');
    assert.equal(h.nodes.core_latest.textContent, '1.104.1 (r2)');
    assert.equal(h.nodes.core_update.disabled, false);
    assert.equal(h.nodes.core_rollback_target.textContent, '可回退到 1.102.4（原版核心）');
    assert.equal(h.nodes.core_rollback_target.style.display, '');
});

test('same core after update is labelled and cannot be installed again', () => {
    const h = harness(); h.app.init(); h.reply(h.next(), [{}]);
    h.reply(h.next('tailscale_fettle'), h.status({ core_version: '1.104.1', core: {
        installed: '1.104.1', installed_build: 'r2', available: '1.104.1', available_build: 'r2',
        update_available: false, can_rollback: true, previous: '1.104.1', previous_build: 'r1'
    } })); h.advance();
    assert.equal(h.nodes.core_current.textContent, '1.104.1 (r2)');
    assert.equal(h.nodes.core_latest.textContent, '1.104.1 (r2)（与当前核心相同）');
    assert.equal(h.nodes.core_update.disabled, true);
    assert.equal(h.nodes.core_rollback_target.textContent, '可回退到 1.104.1 (r1)');
});

test('mismatched running versions never inherit a descriptor build and legacy builds are identified', () => {
    for (const [running, installed, build, expected] of [
        ['1.104.1', '1.102.4', 'r2', '1.104.1'],
        ['1.102.4', '1.102.4', 'legacy', '1.102.4（原版核心）'],
        ['1.104.1', '1.104.1', '', '1.104.1'],
        ['1.104.1', '1.104.1', '<img src=x>', '1.104.1']
    ]) {
        const h = harness(); h.app.init(); h.reply(h.next(), [{}]);
        h.reply(h.next('tailscale_fettle'), h.status({ core_version: running,
            core: { installed, installed_build: build, available: '', update_available: false, can_rollback: false } })); h.advance();
        assert.equal(h.nodes.core_current.textContent, expected);
        assert.equal(h.nodes.core_latest.textContent, '暂无检查结果');
        assert.equal(h.nodes.core_rollback_target.style.display, 'none');
    }
});

test('only the strict backend update decision enables installation', () => {
    for (const decision of [undefined, false, 'true', 1, null]) {
        const h = harness(); h.app.init(); h.reply(h.next(), [{}]);
        h.reply(h.next('tailscale_fettle'), h.status({ core: {
            installed: '1.104.1', installed_build: 'r1', available: '1.104.1', available_build: 'r2', update_available: decision
        } })); h.advance();
        assert.equal(h.nodes.core_update.disabled, true);
    }
});

test('an authorization URL arriving after the start task appears on the next status poll', () => {
    const h = harness(); h.app.init(); h.reply(h.next(), [{ tailscale_enable: '1' }]);
    h.reply(h.next('tailscale_fettle'), h.status({ backend_state: 'NeedsLogin', online: false, auth_url: '' }));
 h.advance();
    assert.equal(h.nodes.auth_link.style.display, 'none');
    h.advance(5000);
    h.reply(h.next('tailscale_fettle'), h.status({ backend_state: 'NeedsLogin', online: false,
        auth_url: 'https://login.tailscale.com/a/delayed-test' })); h.advance();
    assert.equal(h.nodes.auth_link.style.display, '');
    assert.equal(h.nodes.auth_link.attrs.href, 'https://login.tailscale.com/a/delayed-test');
    assert.deepEqual(h.history.filter(r => r.body).map(r => r.body.method), ['tailscale_fettle', 'tailscale_fettle']);
});

test('config errors retry; a stale status disables core changes', () => {
    const h = harness(); h.app.init();
    h.next().finish('timeout'); h.advance(3000);
    // The status poll proceeds while settings retry.
    while (h.requests[0] && h.requests[0].body) { h.reply(h.next('tailscale_fettle'), h.status()); h.advance(); }
    assert.match(h.nodes.connection_notice.textContent, /设置.*重试/);
    assert.equal(h.nodes.connection_notice.style.display, '');
    assert.match(h.nodes.settings_notice.textContent, /读取设置失败/);
    h.reply(h.next(), [{ tailscale_enable: '1' }]); h.advance();
    assert.equal(h.nodes.connection_notice.style.display, 'none');
    h.advance(5000);
    h.next('tailscale_fettle').finish('timeout'); h.advance();
    assert.equal(h.nodes.core_update.disabled, true);
    assert.match(h.nodes.connection_notice.textContent, /重试/);
    h.advance(5000);
    h.reply(h.next('tailscale_fettle'), ''); h.advance();
    assert.equal(h.nodes.core_update.disabled, true);
    assert.equal(h.maxSimultaneous(), 1);
});

test('an initial malformed response replaces loading labels and clears after valid status arrives', () => {
    const h = harness(); h.app.init(); h.reply(h.next(), [{ tailscale_enable: '1' }]);
    h.next('tailscale_fettle').finish('parsererror'); h.advance();
    for (const field of ['plugin_version', 'core_current', 'daemon_state', 'watchdog_recovery']) {
        assert.doesNotMatch(h.nodes[field].textContent, /正在读取/);
        assert.match(h.nodes[field].textContent, /无法读取/);
    }
    assert.match(h.nodes.connection_notice.textContent, /返回的状态内容无法读取/);
 h.advance(5000);
    h.reply(h.next('tailscale_fettle'), h.status()); h.advance();
    assert.equal(h.nodes.connection_notice.textContent, '');
    assert.equal(h.nodes.daemon_state.textContent, '运行中，已连接 Tailnet');
    assert.equal(h.nodes.core_update.disabled, false);
});

test('slow repeated config failures cannot starve the status poll', () => {
    const h = harness(); h.app.init();
    h.advance(10000); h.next().finish('timeout'); h.advance();
    h.reply(h.next('tailscale_fettle'), h.status()); h.advance(3000);
    h.next().finish('timeout'); h.advance(3000);
    h.reply(h.next('tailscale_fettle'), h.status());
    assert.match(h.nodes.settings_notice.textContent, /读取设置失败/);
    assert.equal(h.maxSimultaneous(), 1);
});

test('ACK is not success; one task locks every toggle and action until its matching terminal state', () => {
    const h = harness(); h.boot(); h.click('core_update');
    const write = h.next('tailscale_core');
    assert.deepEqual(write.body.params, ['update', '1']);
    assert.equal(h.confirmations.length, 1);
    for (const id of ['tailscale_enable', 'tailscale_watchdog_enable', 'apply_settings', 'core_check', 'core_update', 'run_netcheck']) { assert.equal(h.nodes[id].disabled, true); }
    h.accept(write, true);
    const poll = h.next('tailscale_job');
    assert.equal(h.nodes.job_state.textContent, '已接收，正在处理…');
    h.finishJob(poll, 'success', { id: String(write.body.id + 1) }); h.advance();
    assert.equal(h.nodes.apply_settings.disabled, true);
    assert.match(h.nodes.job_message.textContent, /重试/);
    h.advance(3000);
    h.finishJob(h.next('tailscale_job'), 'rolled_back');
    h.advance();
    assert.equal(h.nodes.job_state.textContent, '核心切换未完成，已恢复上一核心');
    assert.equal(h.nodes.apply_settings.disabled, false);
    const log = h.next(); assert.match(log.settings.url, /^\/_temp\/tailscale3_[0-9]{1,15}\.log$/);
    log.finish(null, 'restored'); h.advance();
    assert.equal(h.nodes.task_log.value, 'restored');
});

test('lost submission ACK queries same job without repeating a write; unknown jobs never imply success', () => {
    const h = harness(); h.boot(); h.click('run_diagnostics');
    const write = h.next('tailscale_diagnostics'); write.finish('timeout');
    const poll = h.next('tailscale_job');
    assert.equal(poll.body.params[0], String(write.body.id));
    h.finishJob(poll, 'unknown'); h.advance();
    assert.equal(h.nodes.apply_settings.disabled, true);
    h.advance(3000); h.finishJob(h.next('tailscale_job'), 'failed'); h.advance();
    assert.equal(h.nodes.job_state.textContent, '操作失败');
    assert.equal(h.history.filter(r => r.body && r.body.method === 'tailscale_diagnostics').length, 1);
});

test('busy rejection releases controls and preserves draft settings', () => {
    const h = harness(); h.boot(); h.change('tailscale_accept_routes', true); h.click('apply_settings');
    const write = h.next('tailscale_config');
    assert.deepEqual(write.body.fields, {});
    assert.deepEqual(write.body.params, ['web_submit', '11101010001010', 'b64.']);
    h.reply(write, { accepted: false, error: 'busy' }); h.advance();
    assert.equal(h.nodes.apply_settings.disabled, false);
    assert.equal(h.nodes.tailscale_accept_routes.checked, true);
    assert.match(h.nodes.settings_notice.textContent, /还没应用/);
    assert.equal(h.storage.tailscale3_pending, undefined);
});

test('switch only edits the draft; Apply submits once and locks concurrent changes', () => {
    const h = harness(); h.boot(); h.change('tailscale_enable', false);
    assert.equal(h.requests.length, 0);
    assert.match(h.nodes.settings_notice.textContent, /还没应用/);
    h.click('apply_settings');
    assert.equal(h.nodes.settings_notice.textContent, '正在提交设置…');
    const write = h.next('tailscale_config');
    assert.deepEqual(write.body.fields, {});
    assert.deepEqual(write.body.params, ['web_submit', '01100010001010', 'b64.']);
    assert.equal(h.app.apply(), false);
    h.accept(write); h.finishJob(h.next('tailscale_job'), 'success'); h.advance();
    const log = h.next(); log.finish(null, 'stopped');
    const cfg = h.next(); assert.equal(cfg.settings.url, '/_api/tailscale_');
    h.reply(cfg, [{ tailscale_enable: '0' }]); h.advance();
    assert.equal(h.nodes.tailscale_enable.checked, false);
    assert.equal(h.nodes.apply_settings.disabled, false);
    assert.equal(h.history.filter(r => r.body && r.body.method === 'tailscale_config').length, 1);
});

test('status, addresses, log and messages are plain text; auth URLs are tightly constrained', () => {
    const h = harness(); h.app.init(); h.reply(h.next(), [{}]);
    const xss = '<img src=x onerror=alert(1)>';
    h.reply(h.next('tailscale_fettle'), h.status({ core_version: xss, health_messages: [xss], auth_url: 'javascript:alert(1)', ips: [xss], lan: xss, backend_state: xss, traffic: { rx: xss, tx: xss }, memory_kb: xss }));
    assert.equal(h.nodes.core_current.textContent, xss);
    assert.equal(h.nodes.health_messages.textContent, xss);
    assert.equal(h.nodes.own_addresses.children[0].textContent, xss);
    assert.equal(h.nodes.lan_cidr.textContent, xss);
    assert.equal(h.nodes.traffic_rx.textContent, '—');
    assert.equal(h.nodes.daemon_state.textContent, '状态未知（' + xss + '）');
    assert.equal(h.nodes.auth_link.attrs.href, undefined);
    const good = 'https://login.tailscale.com/a/123abc';
    assert.equal(h.app.safeAuth(good), good);
    for (const unsafe of ['//login.tailscale.com/a/a', 'http://login.tailscale.com/a/a', 'https://login.tailscale.com.evil/a', 'https://login.tailscale.com@evil/a', 'https://login.tailscale.com:443/a', 'https://login.tailscale.com\\@evil/a', 'https://login.tailscale.com/a/\n', 'https://evil.com']) { assert.equal(h.app.safeAuth(unsafe), ''); }
    h.click('run_status'); const write = h.next('tailscale_status'); h.accept(write);
    h.finishJob(h.next('tailscale_job'), 'failed', { message: xss, log_url: 'https://evil.com/payload' });
    const log = h.next(); log.finish(null, xss); h.advance();
    assert.equal(h.nodes.task_log.value, xss);
    assert.equal(h.nodes.job_message.textContent, xss);
    assert.ok(h.history.every(r => /^\/_api\/(?:tailscale_)?$/.test(r.settings.url) || /^\/_temp\/tailscale3_[0-9]{1,15}\.log$/.test(r.settings.url)));
});

test('invalid or wrong ACK ID cannot switch the UI to another job', () => {
    const h = harness(); h.boot(); h.click('run_netcheck');
    const write = h.next('tailscale_ncheck'); h.reply(write, { accepted: true, job_id: '../../private' });
    const poll = h.next('tailscale_job'); assert.equal(poll.body.params[0], String(write.body.id));
    assert.match(h.nodes.job_state.textContent, /确认/);
});

test('poll request IDs remain unique, an in-flight poll queues a user action, and stale callbacks are ignored', () => {
    const h = harness(); h.boot(); h.advance(5000);
    const old = h.next('tailscale_fettle');
    h.click('core_check'); assert.equal(h.requests.length, 0);
    h.reply(old, h.status()); const check = h.next('tailscale_core');
    h.accept(check); const poll = h.next('tailscale_job');
    h.app.stop(); h.reply(poll, { schema: 1, id: poll.body.params[0], state: 'success', message: 'stale' });
    assert.notEqual(h.nodes.job_message.textContent, 'stale');
    assert.equal(h.timers.size, 0);
    h.app.resume(); h.advance();
    assert.equal(h.maxSimultaneous(), 1);
    const ids = h.history.filter(r => r.body).map(r => r.body.id);
    assert.equal(ids.length, new Set(ids).size);
    assert.ok(ids.every(id => /^[0-9]{1,15}$/.test(String(id))));
    assert.ok(ids.every(id => Number.isInteger(id) && id > 0 && id <= 99999999));
});

test('request IDs wrap within the eight-digit httpdb limit', () => {
    const random = Math.random;
    let h;
    try {
        Math.random = () => 99999998 / 99999999;
        h = harness();
    } finally { Math.random = random; }
    h.boot();
    assert.deepEqual(h.history.filter(r => r.body).map(r => r.body.id), [99999999]);
    h.click('run_status'); const request = h.next('tailscale_status');
    assert.equal(request.body.id, 1);
    h.accept(request); h.finishJob(h.next('tailscale_job'), 'success'); h.advance();
    assert.equal(h.nodes.apply_settings.disabled, false);
});

test('navigation during submission preserves the known job and resumes polling without resubmitting', () => {
    const h = harness(); h.boot(); h.click('core_check'); const write = h.next('tailscale_core');
    h.app.stop(); h.accept(write); h.app.resume();
    const resumed = h.next('tailscale_job');
    assert.equal(resumed.body.params[0], String(write.body.id));
    assert.equal(h.history.filter(r => r.body && r.body.method === 'tailscale_core').length, 1);
    const saved = h.storage.tailscale3_pending;
    const reload = harness({ tailscale3_pending: saved }); reload.app.init();
    assert.equal(reload.next('tailscale_job').body.params[0], String(write.body.id));
});

test('diagnostics completion preserves unsaved option changes and retries missing log on demand', () => {
    const h = harness(); h.boot(); h.change('tailscale_accept_routes', true); h.click('run_diagnostics');
    h.accept(h.next('tailscale_diagnostics')); h.finishJob(h.next('tailscale_job'), 'success');
    h.next().finish('error'); h.advance();
    assert.equal(h.nodes.tailscale_accept_routes.checked, true);
    assert.match(h.nodes.settings_notice.textContent, /还没应用/);
    assert.equal(h.nodes.log_retry.style.display, '');
});

test('a resumed diagnostic still loads settings correctly before it finishes', () => {
    const h = harness({ tailscale3_pending: JSON.stringify({ id: '179000000000001', title: '生成诊断摘要' }) });
    h.app.init();
    const resumed = h.next('tailscale_job');
    assert.ok(resumed.body.id > 0 && resumed.body.id <= 99999999);
    assert.deepEqual(resumed.body.params, ['179000000000001']);
    h.finishJob(resumed, 'running');
    h.next().finish(null, 'working');
    h.reply(h.next(), [{ tailscale_enable: '1', tailscale_accept_routes: '1', tailscale_watchdog_enable: '1' }]);
    h.reply(h.next('tailscale_fettle'), h.status());
 h.advance(1500);
    h.finishJob(h.next('tailscale_job'), 'success'); h.advance();
    assert.equal(h.nodes.tailscale_enable.checked, true);
    assert.equal(h.nodes.tailscale_accept_routes.checked, true);
    assert.equal(h.nodes.tailscale_watchdog_enable.checked, true);
    assert.equal(h.nodes.apply_settings.disabled, false);
});

test('a missing resumed task releases tracking only after the backend proves idle and settings reload', () => {
    const h = harness({ tailscale3_pending: JSON.stringify({ id: '34567', title: '应用设置', reloadConfig: true }) });
    h.app.init();
    h.finishJob(h.next('tailscale_job'), 'unknown', { id: '34568', operation_busy: false });
    assert.equal(h.nodes.apply_settings.disabled, true);
    h.reply(h.next(), [{ tailscale_enable: '1' }]); h.reply(h.next('tailscale_fettle'), h.status());
 h.advance(3000);
    h.finishJob(h.next('tailscale_job'), 'unknown', { operation_busy: true });
    assert.equal(h.nodes.apply_settings.disabled, true);
    h.advance(3000);
    // A due status read may run before the retrying job.
    if (h.requests[0].body.method === 'tailscale_fettle') { h.reply(h.next(), h.status()); }
    h.finishJob(h.next('tailscale_job'), 'unknown', { operation_busy: false });
    assert.equal(h.nodes.apply_settings.disabled, true);
    assert.equal(h.storage.tailscale3_pending, undefined);
    assert.equal(h.nodes.job_state.textContent, '任务结果无法确认');
    h.reply(h.next(), [{ tailscale_enable: '0' }]); h.reply(h.next('tailscale_fettle'), h.status({ enabled: false }));
 h.advance();
    assert.equal(h.nodes.apply_settings.disabled, false);
    assert.equal(h.nodes.tailscale_enable.checked, false);
    assert.ok(h.history.filter(r => r.body).every(r => ['tailscale_job', 'tailscale_fettle'].includes(r.body.method)));
});

test('long unknown task pauses with explicit resume and never unlocks writes or guesses success', () => {
    const h = harness(); h.boot(); h.click('core_check'); h.accept(h.next('tailscale_core'));
    const poll = h.next('tailscale_job'); h.advance(15 * 60 * 1000);
    poll.finish('timeout'); h.advance();
    assert.equal(h.nodes.job_resume.style.display, '');
    assert.equal(h.nodes.apply_settings.disabled, true);
    assert.match(h.nodes.job_message.textContent, /暂未确认结果/);
    h.click('job_resume');
    // A periodic status read may already be pending when the user resumes.
    if (h.requests[0] && h.requests[0].body.method === 'tailscale_fettle') { h.reply(h.next(), h.status()); }
    const resumed = h.next('tailscale_job');
    assert.equal(resumed.body.params[0], poll.body.params[0]);
    assert.equal(h.nodes.job_resume.style.display, 'none');
});

test('job success words in an ordinary log cannot complete an operation', () => {
    const h = harness(); h.boot(); h.click('core_check'); h.accept(h.next('tailscale_core'));
    h.finishJob(h.next('tailscale_job'), 'running');
    h.next().finish(null, 'success\nXU6J03M6\n{"state":"success"}'); h.advance();
    assert.equal(h.nodes.apply_settings.disabled, true);
    assert.equal(h.nodes.job_state.textContent, '正在处理…');
});


test('core management remains available when structured status says the daemon is stopped', () => {
    const h = harness(); h.app.init(); h.reply(h.next(), [{ tailscale_enable: '0' }]);
    h.reply(h.next('tailscale_fettle'), h.status({ enabled: false, backend_state: 'Unavailable', online: null, error: 'local_api_unavailable' }));
 h.advance();
    assert.equal(h.nodes.core_update.disabled, false);
    assert.equal(h.nodes.core_rollback.disabled, false);
    assert.equal(h.nodes.tailscale_enable.checked, false);
});


test('queued save snapshots every setting without exposing DBus fields to httpdb', () => {
    const h = harness(); h.boot(); h.advance(5000);
    const inFlight = h.next('tailscale_fettle');
    h.change('tailscale_advertise_routes', true);
    h.change('tailscale_exit_node', true);
    h.change('tailscale_watchdog_enable', false);
    h.click('apply_settings');
    assert.equal(h.requests.length, 0);
    h.nodes.tailscale_accept_routes.checked = true;
    h.reply(inFlight, h.status());
    const save = h.next('tailscale_config');
    assert.deepEqual(save.body.fields, {});
    assert.deepEqual(save.body.params, ['web_submit', '11110100001010', 'b64.']);
    assert.ok(h.history.filter(r => r.body).every(r => Object.keys(r.body.fields).length === 0));
});


test('display uses reported versions and formats recovery attempts as local time', () => {
    const h = harness(); h.app.init(); h.reply(h.next(), [{}]);
    const stamp = 1790000000, date = new Date(stamp * 1000);
    const two = value => String(value).padStart(2, '0');
    h.reply(h.next('tailscale_fettle'), h.status({ plugin_version: '3.2.1',
        watchdog: { enabled: true, last_recovery: String(stamp), count_24h: 2 } }));
    assert.equal(h.nodes.plugin_version.textContent, '3.2.1');
    assert.equal(h.nodes.watchdog_recovery.textContent,
        `${date.getFullYear()}-${two(date.getMonth() + 1)}-${two(date.getDate())} ${two(date.getHours())}:${two(date.getMinutes())}`);
    h.advance(5000);
    h.reply(h.next('tailscale_fettle'), h.status({ plugin_version: '',
        watchdog: { enabled: false, last_recovery: '<script>bad</script>', count_24h: 0 } }));
    assert.equal(h.nodes.plugin_version.textContent, '版本未知');
    assert.equal(h.nodes.watchdog_recovery.textContent, '时间不可用');
});

test('disabled service is explained without treating an absent daemon as a connection error', () => {
    const h = harness(); h.app.init(); h.reply(h.next(), [{ tailscale_enable: '0' }]);
    h.reply(h.next('tailscale_fettle'), h.status({ enabled: false, backend_state: 'Unavailable',
        online: null, error: 'local_api_unavailable' }));
    assert.equal(h.nodes.daemon_state.textContent, '未启用');
    assert.equal(h.nodes.connection_notice.textContent, '');
    assert.equal(h.nodes.watchdog_recovery.textContent, '无记录');
 h.advance(5000);
    h.reply(h.next('tailscale_fettle'), h.status({ backend_state: 'Unavailable', error: 'local_api_unavailable' }));
    assert.equal(h.nodes.daemon_state.textContent, '暂时无法读取');
    assert.match(h.nodes.connection_notice.textContent, /诊断摘要/);
    assert.doesNotMatch(h.nodes.connection_notice.textContent, /local_api_unavailable/);
});

test('rejected settings explain the next step and keep machine phases out of user messages', () => {
    const h = harness(); h.boot(); h.click('apply_settings');
    h.reply(h.next('tailscale_config'), { accepted: false, error: 'invalid_config_snapshot' });
    assert.match(h.nodes.job_message.textContent, /刷新页面/);
    assert.doesNotMatch(h.nodes.job_message.textContent, /invalid_config_snapshot/);
    h.click('core_check'); h.accept(h.next('tailscale_core'));
    h.finishJob(h.next('tailscale_job'), 'failed', { message: '', phase: 'internal_phase' });
    assert.equal(h.nodes.job_message.textContent, '原因见日志');
    assert.doesNotMatch(h.nodes.job_message.textContent, /internal_phase/);
});

// Advance ordinary polling while retaining deterministic control of the endpoint
// under test. Every write is still explicitly accepted by the test itself.
function reach(h, method) {
    for (let attempts = 0; attempts < 40; attempts++) {
        if (!h.requests.length) { h.advance(500); continue; }
        const request = h.next();
        if ((request.body && request.body.method === method) || request.settings.url === method) { return request; }
        if (!request.body && request.settings.url.startsWith('/_temp/')) { request.finish(null, 'working'); }
        else if (request.body && request.body.method === 'tailscale_job') { h.finishJob(request, 'running', { phase: 'accepted' }); }
        else if (request.body && request.body.method === 'tailscale_fettle') { h.reply(request, h.status()); }
        else if (request.body && request.body.method === 'tailscale_peers') { h.reply(request, { schema: 1, error: 'local_api_unavailable' }); }
        else { assert.fail('Unexpected request while awaiting ' + method + ': ' + request.settings.url); }
    }
    assert.fail('Timed out awaiting ' + method);
}
function stoppedBoot(h) {
    h.app.init(); h.reply(h.next(), [{ tailscale_enable: '0', tailscale_ipv4_enable: '1' }]);
    h.reply(h.next('tailscale_fettle'), h.status({ enabled: false, backend_state: 'Unavailable', online: null, error: 'local_api_unavailable' }));
 h.advance();
}
const unavailable = { enabled: true, backend_state: 'Unavailable', online: null, monitoring_available: false, error: 'local_api_unavailable' };

test('all draft options including enable are applied in one snapshot and reverting edits clears the notice', () => {
    const h = harness(); h.boot(); h.change('tailscale_enable', false);
    h.change('tailscale_enable', true);
    assert.equal(h.nodes.settings_notice.textContent, '');
    h.change('tailscale_enable', false); h.change('tailscale_exit_node', true);
    assert.equal(h.history.filter(r => r.body && r.body.method === 'tailscale_config').length, 0);
    assert.equal(h.nodes.daemon_state.textContent, '运行中，已连接 Tailnet');
    h.click('apply_settings');
    const write = h.next('tailscale_config');
    assert.deepEqual(write.body.params, ['web_submit', '01100110001010', 'b64.']);
    h.accept(write);
    assert.equal(h.nodes.settings_notice.textContent, '正在应用设置…');
    assert.equal(h.nodes.daemon_state.textContent, '正在停止…');
});

test('accepted configuration transitions show lifecycle progress and failed applies restore the draft', () => {
    for (const intent of ['start', 'stop', 'apply']) {
        const h = harness();
        if (intent === 'start') { stoppedBoot(h); h.change('tailscale_enable', true); }
        else { h.boot(); if (intent === 'stop') { h.change('tailscale_enable', false); } else { h.change('tailscale_exit_node', true); } }
        h.click('apply_settings'); h.accept(h.next('tailscale_config'));
        h.reply(reach(h, 'tailscale_fettle'), h.status(unavailable));
        assert.equal(h.nodes.connection_notice.textContent, '', intent);
        assert.equal(h.nodes.daemon_state.textContent, { start: '正在启动…', stop: '正在停止…', apply: '正在应用设置…' }[intent]);
        assert.equal(h.nodes.settings_notice.textContent, '正在应用设置…');
        h.finishJob(reach(h, 'tailscale_job'), 'failed');
        assert.match(h.nodes.connection_notice.textContent, /诊断摘要/);
        const config = reach(h, '/_api/tailscale_');
        assert.equal(config.settings.url, '/_api/tailscale_');
        h.reply(config, [{ tailscale_enable: intent === 'start' ? '0' : '1' }]);
        assert.equal(h.nodes.tailscale_enable.checked, intent !== 'stop');
        assert.match(h.nodes.settings_notice.textContent, /还没应用/);
    }
});

test('completed lifecycle waits for a fresh status and does not hide a continuing LocalAPI failure', () => {
    const h = harness(); stoppedBoot(h); h.change('tailscale_enable', true); h.click('apply_settings'); h.accept(h.next('tailscale_config'));
    h.reply(reach(h, 'tailscale_fettle'), h.status(unavailable));
    h.finishJob(reach(h, 'tailscale_job'), 'success');
    assert.equal(h.nodes.connection_notice.textContent, '');
    assert.equal(h.nodes.daemon_state.textContent, '正在刷新状态…');
    h.reply(reach(h, '/_api/tailscale_'), [{ tailscale_enable: '1' }]);
    h.reply(reach(h, 'tailscale_fettle'), h.status(unavailable));
    assert.match(h.nodes.connection_notice.textContent, /诊断摘要/);
    assert.equal(h.nodes.settings_notice.textContent, '');
    assert.equal(h.nodes.daemon_state.textContent, '暂时无法读取');
});

test('lifecycle progress does not hide HTTP or invalid configuration errors', () => {
    const h = harness(); stoppedBoot(h); h.change('tailscale_enable', true); h.click('apply_settings'); h.accept(h.next('tailscale_config'));
    reach(h, 'tailscale_fettle').finish('timeout');
    assert.match(h.nodes.connection_notice.textContent, /读取状态超时/);
    h.finishJob(reach(h, 'tailscale_job'), 'running');
    assert.match(h.nodes.connection_notice.textContent, /读取状态超时/);
    h.reply(reach(h, 'tailscale_fettle'), h.status({ ...unavailable, error: 'invalid_configuration' }));
    assert.match(h.nodes.connection_notice.textContent, /已保存的设置无效/);
    assert.equal(h.nodes.daemon_state.textContent, '正在启动…');
});

test('diagnostics, update checks and downloads retain LocalAPI warnings; only core switching suppresses them', () => {
    for (const button of ['run_diagnostics', 'core_check', 'core_update', 'core_rollback']) {
        const h = harness(); h.boot(); h.click(button); h.accept(h.next());
        h.finishJob(h.next('tailscale_job'), 'running', { phase: 'downloading' });
        h.reply(reach(h, 'tailscale_fettle'), h.status(unavailable));
        assert.match(h.nodes.connection_notice.textContent, /诊断摘要/, button);
        h.finishJob(reach(h, 'tailscale_job'), 'running', { phase: 'switching' });
        if (/^core_(update|rollback)$/.test(button)) {
            assert.equal(h.nodes.connection_notice.textContent, '');
            assert.equal(h.nodes.daemon_state.textContent, '正在切换核心…');
        } else { assert.match(h.nodes.connection_notice.textContent, /诊断摘要/, button); }
        h.finishJob(reach(h, 'tailscale_job'), 'rolled_back');
        assert.match(h.nodes.connection_notice.textContent, /诊断摘要/, button);
    }
});

test('reload recovers task intent and preserves a rejected draft even if intermediate settings matched it', () => {
    const first = harness(); stoppedBoot(first); first.change('tailscale_enable', true); first.click('apply_settings'); first.accept(first.next('tailscale_config'));
    const saved = JSON.parse(first.storage.tailscale3_pending);
    assert.equal(saved.method, 'tailscale_config');
    assert.equal(saved.intent, 'start');
    assert.equal(saved.targetEnabled, true);
    const h = harness({ tailscale3_pending: JSON.stringify(saved) }); h.app.init();
    h.finishJob(h.next('tailscale_job'), 'running');
    h.next().finish(null, 'starting');
    h.reply(h.next(), [{ tailscale_enable: '1', tailscale_ipv4_enable: '1' }]);
    h.reply(h.next('tailscale_fettle'), h.status(unavailable));
    assert.equal(h.nodes.daemon_state.textContent, '正在启动…');
    assert.equal(h.nodes.settings_notice.textContent, '正在应用设置…');
    h.finishJob(reach(h, 'tailscale_job'), 'failed');
    h.reply(reach(h, '/_api/tailscale_'), [{ tailscale_enable: '0', tailscale_ipv4_enable: '1' }]);
    assert.equal(h.nodes.tailscale_enable.checked, true);
    assert.equal(h.nodes.settings_notice.textContent, '有改动还没应用');
    assert.equal(h.history.filter(r => r.body && r.body.method === 'tailscale_config').length, 0);
});

test('a queued Apply retains its lifecycle intent when an earlier status response arrives late', () => {
    const h = harness(); stoppedBoot(h); h.advance(5000); const stale = h.next('tailscale_fettle');
    h.change('tailscale_enable', true); h.click('apply_settings');
    assert.equal(h.nodes.settings_notice.textContent, '正在提交设置…');
    h.reply(stale, h.status(unavailable));
    assert.equal(h.nodes.daemon_state.textContent, '正在启动…');
    assert.equal(h.nodes.connection_notice.textContent, '');
    h.reply(h.next('tailscale_config'), { accepted: false, error: 'busy' });
    assert.match(h.nodes.connection_notice.textContent, /诊断摘要/);
    assert.equal(h.nodes.settings_notice.textContent, '有改动还没应用');
});

test('unconfirmed or expired jobs cannot continue suppressing service errors', () => {
    const h = harness(); stoppedBoot(h); h.change('tailscale_enable', true); h.click('apply_settings'); h.accept(h.next('tailscale_config'));
    h.reply(reach(h, 'tailscale_fettle'), h.status(unavailable));
    const held = reach(h, 'tailscale_job'); h.advance(15 * 60 * 1000); held.finish('timeout'); h.advance();
    assert.match(h.nodes.connection_notice.textContent, /诊断摘要/);
    assert.equal(h.nodes.settings_notice.textContent, '设置结果尚未确认');
    h.click('job_resume');
    assert.match(h.nodes.connection_notice.textContent, /诊断摘要/);
    assert.equal(h.nodes.settings_notice.textContent, '正在确认设置结果…');
});

test('DNS and custom routes are independent draft settings of one submission', () => {
    const h = harness(); h.boot();
    assert.equal(h.nodes.tailscale_accept_dns.checked, false);
    assert.equal(h.nodes.custom_routes_editor.style.display, 'none');
    assert.equal(h.rows().length, 1);
    h.change('tailscale_accept_dns', true); h.change('tailscale_custom_routes_enable', true);
    assert.equal(h.nodes.tailscale_advertise_routes.checked, false);
    assert.equal(h.nodes.custom_routes_editor.style.display, '');
    h.editRoute(0, ' 192.168.60.0/24 '); h.click('custom_routes_add');
    h.editRoute(1, '2001:db8:1::/64'); h.click('custom_routes_add');
    h.editRoute(2, '   ');
    assert.equal(h.history.filter(r => r.body && r.body.method === 'tailscale_config').length, 0);
    h.click('apply_settings'); const write = h.next('tailscale_config');
    assert.deepEqual(write.body.params, ['web_submit', '11100011101010', wire('192.168.60.0/24,2001:db8:1::/64')]);
    assert.deepEqual(write.body.fields, {});
    assert.ok(h.rows().every(row => row.input.disabled && row.remove.disabled));
    assert.equal(h.nodes.custom_routes_add.disabled, true);
    h.accept(write);
    assert.equal(JSON.parse(h.storage.tailscale3_pending).routes, '192.168.60.0/24,2001:db8:1::/64');
});

test('route edits compare the trimmed nonempty list, preserve collapsed rows, and retain one empty row', () => {
    const h = harness(); h.boot(); h.change('tailscale_custom_routes_enable', true);
    h.editRoute(0, '192.168.60.0/24'); h.change('tailscale_custom_routes_enable', false);
    assert.equal(h.nodes.custom_routes_editor.style.display, 'none');
    assert.equal(h.rows()[0].input.value, '192.168.60.0/24');
    assert.equal(h.nodes.settings_notice.textContent, '有改动还没应用');
    h.change('tailscale_custom_routes_enable', true);
    assert.equal(h.rows()[0].input.value, '192.168.60.0/24');
    h.click('custom_routes_add'); h.editRoute(1, '2001:db8::/64'); h.removeRoute(0);
    assert.equal(h.rows()[0].input.value, '2001:db8::/64');
    h.removeRoute(0); assert.equal(h.rows().length, 1); assert.equal(h.rows()[0].input.value, '');
    h.change('tailscale_custom_routes_enable', false);
    assert.equal(h.nodes.settings_notice.textContent, '');
    h.editRoute(0, ' \t'); h.click('custom_routes_add');
    assert.equal(h.nodes.settings_notice.textContent, '');
});

test('at most 32 editable rows are available and deleting a row re-enables adding', () => {
    const h = harness(); h.boot(); h.change('tailscale_custom_routes_enable', true);
    assert.equal(h.rows()[0].input.attrs.placeholder, '例如 192.168.60.0/24 或 123.45.67.89/32');
    for (let i = 1; i < 32; i++) { h.click('custom_routes_add'); }
    assert.equal(h.rows().length, 32); assert.equal(h.nodes.custom_routes_add.disabled, true);
    h.nodes.custom_routes_add.events.click(); assert.equal(h.rows().length, 32);
    h.removeRoute(10); assert.equal(h.rows().length, 31); assert.equal(h.nodes.custom_routes_add.disabled, false);
    h.click('custom_routes_add'); assert.equal(h.rows().length, 32);
});

test('format hints do not block backend validation and invalid detail is safe text on the submitted row', () => {
    const h = harness(); h.boot(); h.change('tailscale_custom_routes_enable', true);
    h.editRoute(0, '192.168.60.0/24'); h.click('custom_routes_add'); h.click('custom_routes_add');
    const unsafe = '<img src=x onerror=alert(1)>';
    h.editRoute(2, unsafe);
    assert.match(h.rows()[2].hint.textContent, /CIDR/);
    h.click('apply_settings'); const write = h.next('tailscale_config');
    assert.equal(write.body.params[2], wire('192.168.60.0/24,' + unsafe));
    const detail = '2 ' + unsafe + '：不是有效的 CIDR';
    h.reply(write, { accepted: false, error: 'invalid_custom_routes', detail }); h.advance();
    assert.equal(h.nodes.settings_notice.textContent, detail);
    assert.equal(h.nodes.job_message.textContent, detail);
    assert.equal(h.rows()[2].input.attrs['aria-invalid'], 'true');
    assert.equal(h.rows()[1].input.attrs['aria-invalid'], undefined);
    assert.equal(h.rows()[2].input.value, unsafe);
    assert.equal(h.rows()[2].hint.textContent, detail);
    assert.equal(h.nodes.apply_settings.disabled, false);
    h.editRoute(2, '119.188.240.179/32');
    assert.equal(h.rows()[2].input.attrs['aria-invalid'], undefined);
    assert.equal(h.nodes.settings_notice.textContent, '有改动还没应用');
});

test('reloading a task restores its switches and route draft through failure and config reload', () => {
    const saved = { id: '64531', method: 'tailscale_config', draft: '11100011101010', routes: '192.168.60.0/24,2001:db8::/64', intent: 'apply' };
    const persisted = { tailscale_enable: '1', tailscale_accept_dns: '0', tailscale_custom_routes_enable: '0', tailscale_custom_routes: '10.20.0.0/16' };
    const h = harness({ tailscale3_pending: JSON.stringify(saved) }); h.app.init();
    h.finishJob(h.next('tailscale_job'), 'running'); h.next().finish(null, 'applying');
    h.reply(h.next(), [persisted]); h.reply(h.next('tailscale_fettle'), h.status());
    assert.equal(h.nodes.tailscale_accept_dns.checked, true);
    assert.equal(h.nodes.tailscale_custom_routes_enable.checked, true);
    assert.deepEqual(h.rows().map(row => row.input.value), ['192.168.60.0/24', '2001:db8::/64']);
    h.finishJob(reach(h, 'tailscale_job'), 'failed');
    h.reply(reach(h, '/_api/tailscale_'), [persisted]);
    assert.equal(h.nodes.tailscale_accept_dns.checked, true);
    assert.deepEqual(h.rows().map(row => row.input.value), ['192.168.60.0/24', '2001:db8::/64']);
    assert.equal(h.nodes.settings_notice.textContent, '有改动还没应用');
    h.click('apply_settings');
    assert.equal(reach(h, 'tailscale_config').body.params[1], saved.draft);
});

test('a draft of another width, left by an older page, is dropped for the saved settings', () => {
    for (const draft of ['1110001', '111000111', '1110001111', '111000111010', '111000111010101']) {
        const saved = { id: '64532', method: 'tailscale_config', draft, routes: '192.168.60.0/24', intent: 'apply' };
        const h = harness({ tailscale3_pending: JSON.stringify(saved) }); h.app.init();
        h.finishJob(h.next('tailscale_job'), 'failed'); h.next().finish(null, 'failed');
        h.reply(h.next(), [{ tailscale_enable: '0', tailscale_accept_dns: '1', tailscale_custom_routes: '10.20.0.0/16' }]); h.advance();
        assert.equal(h.nodes.tailscale_enable.checked, false, draft);
        assert.equal(h.nodes.tailscale_accept_dns.checked, true);
        assert.equal(h.rows()[0].input.value, '10.20.0.0/16');
        assert.equal(h.nodes.settings_notice.textContent, '');
    }
});

test('route baseline loads saved rows and successful normalization replaces the draft', () => {
    const h = harness(); h.app.init();
    const persisted = { tailscale_custom_routes_enable: '1', tailscale_custom_routes: '2001:db8::/64' };
    h.reply(h.next(), [persisted]); h.reply(h.next('tailscale_fettle'), h.status()); h.advance();
    assert.equal(h.nodes.settings_notice.textContent, '');
    h.editRoute(0, ' 2001:db8::/64 '); assert.equal(h.nodes.settings_notice.textContent, '');
    h.editRoute(0, '2001:DB8::/64'); assert.equal(h.nodes.settings_notice.textContent, '有改动还没应用');
    h.click('apply_settings'); h.accept(h.next('tailscale_config')); h.finishJob(h.next('tailscale_job'), 'success');
    h.reply(reach(h, '/_api/tailscale_'), [persisted]);
    assert.equal(h.rows()[0].input.value, '2001:db8::/64'); assert.equal(h.nodes.settings_notice.textContent, '');
});

test('advertised routes are split into those in effect and those waiting', () => {
    const h = harness(); h.app.init(); h.reply(h.next(), [{}]);
    const shown = () => [h.nodes.routes_effective_row.style.display === '' ? h.nodes.routes_effective.textContent : null,
        h.nodes.routes_waiting_row.style.display === '' ? h.nodes.routes_waiting.textContent : null];
    for (const [routes, expected] of [
        [{ advertised: ['192.168.60.0/24', '192.168.61.0/24'], primary: ['192.168.60.0/24', '192.168.61.0/24'] }, ['192.168.60.0/24、192.168.61.0/24', null]],
        [{ advertised: ['192.168.60.0/24', '<script>route</script>'], primary: ['192.168.60.0/24'] }, ['192.168.60.0/24', '<script>route</script>']],
        [{ advertised: ['192.168.60.0/24'], primary: [] }, [null, '192.168.60.0/24']],
        [{ advertised: [], primary: [] }, [null, null]],
        ['bad', [null, null]]
    ]) {
        h.reply(reach(h, 'tailscale_fettle'), h.status({ routes }));
        assert.deepEqual(shown(), expected, JSON.stringify(routes));
    }
    // A route without the primary role may be approved and held by another device.
    assert.match(html, /可能还没批准，或由其他设备承担/);
});

test('a backend error inside a pasted comma-separated row highlights the original input', () => {
    const h = harness(); h.boot(); h.change('tailscale_custom_routes_enable', true);
    h.editRoute(0, '192.168.60.0/24,192.168.60.1/24');
    h.click('apply_settings'); h.reply(h.next('tailscale_config'), { accepted: false, error: 'invalid_custom_routes', detail: '2\t192.168.60.1/24\t含主机位' });
    assert.equal(h.rows()[0].input.attrs['aria-invalid'], 'true');
    assert.equal(h.rows()[0].input.value, '192.168.60.0/24,192.168.60.1/24');
});

test('route transport uses UTF-8 base64url for invalid Unicode text and a nonempty empty-list marker', () => {
    const h = harness(); h.boot(); h.editRoute(0, '中文😀网段/32'); h.click('apply_settings');
    const write = h.next('tailscale_config');
    assert.equal(write.body.params[2], wire('中文😀网段/32'));
    h.reply(write, { accepted: false, error: 'invalid_custom_routes', detail: '1 中文😀网段/32：不是有效的 CIDR' });
    assert.match(h.nodes.settings_notice.textContent, /中文😀网段/);
    h.editRoute(0, ''); h.click('apply_settings');
    assert.equal(h.next('tailscale_config').body.params[2], 'b64.');
});

test('an oversized rejected draft is preserved for correction within the editor row limit', () => {
    const routes = Array.from({ length: 34 }, (_, index) => '192.168.' + index + '.0/24').join(',');
    const h = harness({ tailscale3_pending: JSON.stringify({ id: '64325', method: 'tailscale_config', draft: '11100011101010', routes }) });
    h.app.init();
    assert.equal(h.rows().length, 32);
    assert.equal(h.rows().map(row => row.input.value).join(','), routes);
});

test('httpdb explicitly rejects an oversized settings request without creating an unknown task', () => {
    const h = harness(); h.boot(); h.change('tailscale_custom_routes_enable', true);
    const draft = '1'.repeat(2048); h.editRoute(0, draft); h.click('apply_settings');
    const write = h.next('tailscale_config'); assert.equal(write.body.params[2], wire(draft));
    write.finish(null, { result: -6 }); h.advance();
    assert.equal(h.nodes.apply_settings.disabled, false);
    assert.equal(h.nodes.job_state.textContent, '操作未被接收');
    assert.match(h.nodes.settings_notice.textContent, /过长.*未接收/);
    assert.equal(h.rows()[0].input.value, draft);
    assert.equal(h.rows()[0].input.attrs['aria-invalid'], undefined);
    assert.equal(h.storage.tailscale3_pending, undefined);
    assert.equal(h.history.filter(r => r.body && r.body.method === 'tailscale_job').length, 0);
    h.editRoute(0, '192.168.60.0/24'); h.click('apply_settings');
    assert.equal(h.next('tailscale_config').body.params[2], wire('192.168.60.0/24'));
});


test('remote routes are named for what they accept and say which devices use them', () => {
    assert.match(html, /<label for="tailscale_accept_routes">接受远程路由<\/label>/);
    assert.match(html, /<input id="tailscale_accept_routes_lan" type="checkbox" checked="checked" disabled="disabled" \/> 局域网设备也使用<\/label>/);
    assert.match(html, /<input id="tailscale_app_connector_periodic" type="checkbox" disabled="disabled" \/> 定期学习<\/label>/);
    // Details live in the guide; the page links it.
    assert.match(html, /<a href="https:\/\/github\.com\/thetapilla\/tailscale-koolshare\/blob\/main\/docs\/USER-GUIDE\.md"[^>]*>使用说明<\/a>/);
    const help = [...html.matchAll(/<div class="ts_help[^"]*">([^<]*)/g)].map(m => m[1]).join('');
    assert.ok(help.length < 420, help.length + ' characters of help');
});

test('a setting that was never saved shows what the router uses for it', () => {
    // The backend's defaults, from its own source.
    const library = fs.readFileSync(path.join(__dirname, '../plugin/scripts/tailscale_lib.sh'), 'utf8');
    const reader = library.slice(library.indexOf('ts_config_read() {'), library.indexOf('ts_bits_valid() {'));
    const defaults = [...reader.matchAll(/ts_read_bool (tailscale_\w+) ([01])\)/g)].map(match => [match[1], match[2] === '1']);
    assert.equal(defaults.length, 14);
    const h = harness(); h.app.init(); h.reply(h.next(), [{}]);
    h.reply(h.next('tailscale_fettle'), h.status()); h.advance();
    assert.deepEqual(defaults.map(([key]) => [key, h.nodes[key].checked]), defaults);
    assert.equal(h.nodes.settings_notice.textContent, '');
});

test('the LAN option follows remote routes and is on unless saved off', () => {
    const h = harness(); h.app.init();
    h.reply(h.next(), [{ tailscale_enable: '1', tailscale_accept_routes: '1' }]);
    h.reply(h.next('tailscale_fettle'), h.status()); h.advance();
    // Unset reads as the backend default instead of a change waiting to apply.
    assert.equal(h.nodes.tailscale_accept_routes_lan.checked, true);
    assert.equal(h.nodes.tailscale_accept_routes_lan.disabled, false);
    assert.equal(h.nodes.settings_notice.textContent, '');
    h.change('tailscale_accept_routes_lan', false);
    assert.match(h.nodes.settings_notice.textContent, /还没应用/);
    h.change('tailscale_accept_routes', false);
    assert.equal(h.nodes.tailscale_accept_routes_lan.disabled, true);
    // The saved choice is kept while remote routes are off.
    h.click('apply_settings');
    assert.deepEqual(h.next('tailscale_config').body.params, ['web_submit', '11110010000010', 'b64.']);
    const off = harness(); off.app.init();
    off.reply(off.next(), [{ tailscale_enable: '1', tailscale_accept_routes: '1', tailscale_accept_routes_lan: '0', tailscale_app_connector: '0' }]);
    off.reply(off.next('tailscale_fettle'), off.status()); off.advance();
    assert.equal(off.nodes.tailscale_accept_routes_lan.checked, false);
    assert.equal(off.nodes.settings_notice.textContent, '');
});

test('periodic learning is available only with the connector and is the twelfth bit', () => {
    const h = harness(); h.boot();
    assert.equal(h.nodes.tailscale_app_connector_periodic.checked, false);
    assert.equal(h.nodes.tailscale_app_connector_periodic.disabled, true);
    h.change('tailscale_app_connector', true);
    assert.equal(h.nodes.tailscale_app_connector_periodic.disabled, false);
    h.change('tailscale_app_connector_periodic', true);
    assert.equal(h.requests.length, 0);
    h.click('apply_settings');
    const write = h.next('tailscale_config');
    assert.deepEqual(write.body.params, ['web_submit', '11100010011110', 'b64.']);
    assert.equal(h.nodes.tailscale_app_connector_periodic.disabled, true);
    const saved = harness(); saved.app.init();
    saved.reply(saved.next(), [{ tailscale_enable: '1', tailscale_app_connector: '1', tailscale_app_connector_periodic: '1' }]);
    saved.reply(saved.next('tailscale_fettle'), saved.status()); saved.advance();
    assert.equal(saved.nodes.tailscale_app_connector_periodic.checked, true);
    assert.equal(saved.nodes.tailscale_app_connector_periodic.disabled, false);
    assert.equal(saved.nodes.settings_notice.textContent, '');
});

test('connector edits are draft-only, independent of DNS, and become the tenth snapshot bit', () => {
    const h = harness(); h.boot(); h.change('tailscale_app_connector', true);
    assert.equal(h.nodes.tailscale_accept_dns.checked, false);
    assert.equal(h.requests.length, 0);
    assert.match(h.nodes.settings_notice.textContent, /还没应用/);
    h.click('apply_settings');
    const write = h.next('tailscale_config');
    assert.deepEqual(write.body.params, ['web_submit', '11100010011010', 'b64.']);
    assert.deepEqual(write.body.fields, {});
    assert.equal(h.nodes.tailscale_app_connector.disabled, true);
});

test('the connector setting is the saved one, off when unset, also while the daemon is stopped', () => {
    for (const [saved, bit] of [['1', '1'], ['0', '0'], [undefined, '0']]) {
        const h = harness(); h.app.init(); h.reply(h.next(), [{ tailscale_enable: '0', ...(saved ? { tailscale_app_connector: saved } : {}) }]);
        h.reply(h.next('tailscale_fettle'), h.status({ enabled: false, error: 'local_api_unavailable', app_connector: { advertise: null, error: 'local_api_unavailable' } })); h.advance();
        assert.equal(h.nodes.tailscale_app_connector.disabled, false);
        assert.equal(h.nodes.tailscale_app_connector.checked, bit === '1');
        assert.equal(h.nodes.app_connector_status.style.display, 'none');
        h.click('apply_settings'); assert.equal(h.next('tailscale_config').body.params[1], '011110100' + bit + '1010');
    }
});

test('connector status covers hidden, failed, untagged, unassigned, and learned states as plain text', () => {
    const base = { advertise: true, tags: ['tag:connector'], assigned_domains: ['app.example.test', 'files.example.test'], learned: {}, error: '' };
    const cases = [
        [{ ...base, advertise: false, error: 'ignored while disabled' }, null],
        [{ ...base, error: '<script>status failed</script>' }, '无法读取应用连接器状态'],
        [{ ...base, tags: [] }, '本机没有标签，不能作为应用连接器。请在管理控制台为本机添加应用使用的标签。'],
        [{ ...base, assigned_domains: [] }, '后台没有给本机的标签分配应用，请检查管理控制台的 Apps 设置。'],
        [{ ...base, learned: { 'app.example.test': ['198.51.100.9'], 'files.example.test': ['198.51.100.9'] } }, '已分配：app.example.test、files.example.test；已学习 1 个地址：198.51.100.9'],
        [{ ...base }, '已分配：app.example.test、files.example.test；已学习 0 个地址'],
        [{ ...base, assigned_domains: ['<img src=x onerror=alert(1)>'], learned: { x: ['<script>address</script>'] } }, '已分配：<img src=x onerror=alert(1)>；已学习 1 个地址：<script>address</script>']
    ];
    for (const [app_connector, expected] of cases) {
        const h = harness(); h.app.init(); h.reply(h.next(), [{ tailscale_app_connector: '1' }]);
        h.reply(h.next('tailscale_fettle'), h.status({ app_connector })); h.advance();
        assert.equal(h.nodes.app_connector_status.style.display, expected === null ? 'none' : '');
        if (expected !== null) { assert.equal(h.nodes.app_connector_status.textContent, expected); }
        assert.equal(h.nodes.app_connector_status.children.length, 0);
    }
});

test('connector status lists at most eight unique learned addresses and then shows only the count', () => {
    for (const count of [8, 9]) {
        const addresses = Array.from({ length: count }, (_, index) => '198.51.100.' + (index + 1));
        const h = harness(); h.app.init(); h.reply(h.next(), [{ tailscale_app_connector: '1' }]);
        h.reply(h.next('tailscale_fettle'), h.status({ app_connector: { advertise: true, tags: ['tag:connector'], assigned_domains: ['app.example.test'],
            learned: { 'app.example.test': addresses, 'another.example.test': [addresses[0]], bad: 'ignored', null: null }, error: '' } }));
        assert.match(h.nodes.app_connector_status.textContent, new RegExp('已学习 ' + count + ' 个地址'));
        if (count === 8) { assert.ok(h.nodes.app_connector_status.textContent.includes(addresses.join('、'))); }
        else { assert.doesNotMatch(h.nodes.app_connector_status.textContent, /198\.51\.100/); }
    }
    // The status counts them all and lists them only when there are few: a part of them is never shown as all.
    for (const [learned, total] of [[{}, 4001], [{ 'a.test': ['198.51.100.1'] }, 7]]) {
        const h = harness(); h.boot();
        h.reply(reach(h, 'tailscale_fettle'), h.status({ app_connector: { advertise: true, tags: ['tag:c'], assigned_domains: ['a.test'], learned, learned_total: total, error: '' } }));
        assert.equal(h.nodes.app_connector_status.textContent, '已分配：a.test；已学习 ' + total + ' 个地址');
    }
});


test('connector state uses lifecycle progress for expected startup API gaps and reports a continuing failure', () => {
    const h = harness(); h.boot(); h.change('tailscale_app_connector', true); h.click('apply_settings');
    h.accept(h.next('tailscale_config'));
    const unavailable = { backend_state: 'Unavailable', online: null, error: 'local_api_unavailable',
        app_connector: { advertise: null, error: 'local_api_unavailable' } };
    h.reply(reach(h, 'tailscale_fettle'), h.status(unavailable));
    assert.equal(h.nodes.app_connector_status.textContent, '等待操作完成');
    h.finishJob(reach(h, 'tailscale_job'), 'failed');
    assert.equal(h.nodes.app_connector_status.textContent, '无法读取应用连接器状态');
});

test('core management offers a cleanup action and a retention choice outside the settings snapshot', () => {
    assert.match(html, /id="core_cleanup"[^>]*value="清理旧版核心"/);
    assert.match(html, /<label for="core_keep_previous">更新时保留旧核心<\/label>/);
    // Unknown until the first status arrives, the page must not default to deleting.
    assert.match(html, /id="core_keep_previous" type="checkbox" checked="checked"/);
    assert.match(html, /id="core_keep_notice" class="ts_notice ts_saving"/);
    const h = harness(); h.boot();
    assert.equal(h.nodes.core_keep_previous.checked, true);
    assert.equal(h.nodes.core_keep_previous.disabled, false);
    h.change('core_keep_previous', false);
    const save = h.next('tailscale_core');
    assert.deepEqual(save.body.params, ['keep', '0']);
    assert.deepEqual(save.body.fields, {});
    h.reply(save, { accepted: true, keep_previous: false }, true); h.advance();
    assert.equal(h.nodes.settings_notice.textContent, '');
    assert.equal(h.history.filter(r => r.body && r.body.method === 'tailscale_config').length, 0);
    h.click('apply_settings');
    assert.equal(h.next('tailscale_config').body.params[1].length, 14);
});

test('the retention choice is saved as soon as it changes', () => {
    const h = harness(); h.boot();
    h.change('core_keep_previous', false);
    // The choice cannot change again, or start an update, until the router answers.
    assert.equal(h.nodes.core_keep_previous.disabled, true);
    assert.equal(h.nodes.core_update.disabled, true);
    assert.equal(h.nodes.core_keep_notice.textContent, '保存中…');
    h.change('core_keep_previous', true);
    assert.equal(h.nodes.core_keep_previous.checked, false);
    const save = h.next('tailscale_core');
    assert.deepEqual(save.body.params, ['keep', '0']);
    // A one-step save opens no task panel.
    assert.equal(h.nodes.job_title.textContent, '');
    h.reply(save, { accepted: true, keep_previous: false }, true); h.advance();
    assert.equal(h.nodes.core_keep_previous.checked, false);
    assert.equal(h.nodes.core_keep_previous.disabled, false);
    assert.equal(h.nodes.core_update.disabled, false);
    assert.equal(h.nodes.core_keep_notice.textContent, '');
    assert.equal(h.history.filter(r => r.body && r.body.method === 'tailscale_core').length, 1);
    // The page follows the saved value, including a change made elsewhere.
    h.reply(reach(h, 'tailscale_fettle'), h.status({ core: { ...h.status().core, keep_previous: false } })); h.advance();
    assert.equal(h.nodes.core_keep_previous.checked, false);
    h.reply(reach(h, 'tailscale_fettle'), h.status()); h.advance();
    assert.equal(h.nodes.core_keep_previous.checked, true);
});

test('a status read answered during saving keeps the new choice on screen', () => {
    const h = harness(); h.boot();
    h.advance(5000);
    const status = h.next('tailscale_fettle');
    h.change('core_keep_previous', false);
    h.reply(status, h.status()); h.advance();
    assert.equal(h.nodes.core_keep_previous.checked, false);
    assert.equal(h.nodes.core_keep_notice.textContent, '保存中…');
    h.reply(h.next('tailscale_core'), { accepted: true, keep_previous: false }); h.advance();
    assert.equal(h.nodes.core_keep_previous.checked, false);
    assert.equal(h.nodes.core_keep_notice.textContent, '');
});

test('a refused save restores the saved choice and says why', () => {
    const h = harness(); h.boot();
    h.change('core_keep_previous', false);
    h.reply(h.next('tailscale_core'), { accepted: false, error: 'save_failed' }, true); h.advance();
    assert.equal(h.nodes.core_keep_previous.checked, true);
    assert.equal(h.nodes.core_keep_previous.disabled, false);
    assert.equal(h.nodes.core_keep_notice.textContent, '保存失败，请检查存储空间后重试');
    h.change('core_keep_previous', false);
    assert.equal(h.nodes.core_keep_notice.textContent, '保存中…');
    h.reply(h.next('tailscale_core'), { accepted: false, error: 'invalid_action' }, true); h.advance();
    assert.equal(h.nodes.core_keep_previous.checked, true);
    assert.equal(h.nodes.core_keep_notice.textContent, '保存失败，请刷新页面后重试');
});

test('an unanswered save is not sent again; the next status read shows what was saved', () => {
    const saves = h => h.history.filter(r => r.body && r.body.method === 'tailscale_core').length;
    const h = harness(); h.boot();
    h.change('core_keep_previous', false);
    h.next('tailscale_core').finish('timeout'); h.advance();
    assert.equal(h.nodes.core_keep_notice.textContent, '正在确认保存结果…');
    assert.equal(h.nodes.core_keep_previous.disabled, true);
    assert.equal(h.nodes.core_update.disabled, true);
    // Another page may have saved a newer choice since: read, never resend.
    const status = h.next();
    assert.equal(status.body.method, 'tailscale_fettle');
    status.finish('timeout'); h.advance();
    assert.equal(h.nodes.core_keep_previous.disabled, true);
    h.reply(reach(h, 'tailscale_fettle'), h.status({ core: { ...h.status().core, keep_previous: false } })); h.advance();
    assert.equal(h.nodes.core_keep_notice.textContent, '');
    assert.equal(h.nodes.core_keep_previous.checked, false);
    assert.equal(h.nodes.core_keep_previous.disabled, false);
    assert.equal(saves(h), 1);
    // Here the router holds another choice: the page shows it and says so.
    const other = harness(); other.boot();
    other.change('core_keep_previous', false);
    other.next('tailscale_core').finish('timeout'); other.advance();
    other.reply(reach(other, 'tailscale_fettle'), other.status()); other.advance();
    assert.equal(other.nodes.core_keep_previous.checked, true);
    assert.equal(other.nodes.core_keep_previous.disabled, false);
    assert.match(other.nodes.core_keep_notice.textContent, /^未能确认是否已保存，复选框显示路由器上的设置/);
    assert.equal(saves(other), 1);
});

test('a page paused during a save checks the result instead of saving again', () => {
    const saves = h => h.history.filter(r => r.body && r.body.method === 'tailscale_core').length;
    const h = harness(); h.boot();
    h.change('core_keep_previous', false);
    h.next('tailscale_core');
    h.app.stop(); h.app.resume();
    h.reply(reach(h, 'tailscale_fettle'), h.status({ core: { ...h.status().core, keep_previous: false } })); h.advance();
    assert.equal(h.nodes.core_keep_notice.textContent, '');
    assert.equal(h.nodes.core_keep_previous.checked, false);
    assert.equal(saves(h), 1);
    // A choice still waiting for its turn was never sent, so it goes after resuming.
    const queued = harness(); queued.boot();
    queued.advance(5000);
    const status = queued.next('tailscale_fettle');
    queued.change('core_keep_previous', false);
    queued.app.stop(); queued.app.resume();
    assert.notEqual(status, null);
    assert.deepEqual(reach(queued, 'tailscale_core').body.params, ['keep', '0']);
});

test('an update carries the retention choice its prompt described', () => {
    const h = harness(); h.boot();
    h.change('core_keep_previous', false);
    h.reply(h.next('tailscale_core'), { accepted: true, keep_previous: false }); h.advance();
    h.click('core_update');
    assert.match(h.confirmations[0], /更新成功后将删除旧核心，之后无法回退。是否继续？$/);
    const write = h.next('tailscale_core');
    assert.deepEqual(write.body.params, ['update', '0']);
    assert.deepEqual(write.body.fields, {});
    assert.equal(h.nodes.core_keep_previous.disabled, true);
    // A task in progress keeps the choice fixed and sends nothing.
    h.change('core_keep_previous', true);
    assert.equal(h.nodes.core_keep_previous.checked, false);
    h.accept(write);
    h.finishJob(reach(h, 'tailscale_job'), 'success');
    const saved = { ...h.status().core, keep_previous: false, can_rollback: false, can_cleanup: false };
    h.reply(reach(h, 'tailscale_fettle'), h.status({ core: saved })); h.advance();
    assert.equal(h.nodes.core_keep_previous.checked, false);
    assert.equal(h.nodes.core_cleanup.disabled, true);
    assert.equal(h.history.filter(r => r.body && r.body.method === 'tailscale_core').length, 2);
    // A page that last read "keep" did not warn, so its update keeps the old
    // core even if another page has saved "delete" since.
    const kept = harness(); kept.boot(); kept.click('core_update');
    assert.doesNotMatch(kept.confirmations[0], /删除旧核心/);
    assert.deepEqual(kept.next('tailscale_core').body.params, ['update', '1']);
});

test('going back says that the newer core is deleted', () => {
    const h = harness(); h.boot();
    h.click('core_rollback');
    assert.equal(h.confirmations[0], '回退核心可能短暂中断 Tailscale 连接。回退成功后将删除现在的核心，需要时可以重新更新。是否继续？');
    assert.deepEqual(h.next('tailscale_core').body.params, ['rollback']);
});

test('cleanup is confirmed, runs as one core task, and is unavailable when nothing can be removed', () => {
    const h = harness(); h.boot();
    h.click('core_cleanup');
    assert.match(h.confirmations[0], /将删除当前核心以外的所有旧版核心，之后无法回退/);
    const write = h.next('tailscale_core');
    assert.deepEqual(write.body.params, ['cleanup']);
    assert.equal(h.nodes.job_title.textContent, '清理旧版核心');
    for (const id of ['core_cleanup', 'core_update', 'core_keep_previous', 'apply_settings']) { assert.equal(h.nodes[id].disabled, true); }
    h.accept(write);
    h.finishJob(reach(h, 'tailscale_job'), 'success');
    h.reply(reach(h, 'tailscale_fettle'), h.status({ core: { ...h.status().core, can_rollback: false, can_cleanup: false } })); h.advance();
    assert.equal(h.nodes.core_cleanup.disabled, true);
    assert.equal(h.nodes.core_rollback.disabled, true);
    assert.equal(h.nodes.core_update.disabled, false);
    for (const core of [{ ...h.status().core, can_cleanup: undefined }, { ...h.status().core, can_cleanup: 'true' }]) {
        const other = harness(); other.app.init(); other.reply(other.next(), [{}]);
        other.reply(other.next('tailscale_fettle'), other.status({ core })); other.advance();
        assert.equal(other.nodes.core_cleanup.disabled, true);
    }
});

function typePort(h, value) {
    const input = h.nodes.tailscale_port;
    assert.equal(input.disabled, false, 'tailscale_port is disabled');
    input.value = value; input.events.input(); h.advance();
}

test('the UDP port shows the saved value or the default and is sent only when changed', () => {
    const h = harness(); h.boot();
    assert.equal(h.nodes.tailscale_port.value, '22893');
    assert.equal(h.nodes.settings_notice.textContent, '');
    h.change('tailscale_exit_node', true);
    h.click('apply_settings');
    assert.deepEqual(h.next('tailscale_config').body.params, ['web_submit', '11100110001010', 'b64.']);

    const changed = harness(); changed.app.init();
    changed.reply(changed.next(), [{ tailscale_enable: '1', tailscale_ipv4_enable: '1', tailscale_ipv6_enable: '1', tailscale_watchdog_enable: '1', tailscale_port: '30000' }], true);
    changed.reply(changed.next('tailscale_fettle'), changed.status()); changed.advance();
    assert.equal(changed.nodes.tailscale_port.value, '30000');
    typePort(changed, '41641');
    assert.equal(changed.nodes.settings_notice.textContent, '有改动还没应用');
    typePort(changed, '30000');
    assert.equal(changed.nodes.settings_notice.textContent, '');
    typePort(changed, ' 41641 ');
    changed.click('apply_settings');
    const write = changed.next('tailscale_config');
    assert.deepEqual(write.body.params, ['web_submit', '11111010001010', 'b64.', '41641']);
    assert.equal(changed.nodes.tailscale_port.disabled, true);
});

test('an invalid UDP port is explained and never submitted', () => {
    for (const value of ['80', '1023', '65536', '022893', '2e4', '', 'abc']) {
        const h = harness(); h.boot();
        typePort(h, value);
        assert.equal(h.nodes.tailscale_port_hint.textContent, '请填写 1024–65535 之间的整数。', value);
        assert.equal(h.nodes.tailscale_port.attrs['aria-invalid'], 'true');
        h.nodes.apply_settings.events.click(); h.advance();
        assert.equal(h.history.filter(r => r.body && r.body.method === 'tailscale_config').length, 0, value);
        typePort(h, '1024');
        assert.equal(h.nodes.tailscale_port_hint.textContent, '');
        assert.equal(h.nodes.tailscale_port.attrs['aria-invalid'], undefined);
    }
});

test('a rejected port is explained and a failed apply keeps the typed port', () => {
    const rejected = harness(); rejected.boot(); typePort(rejected, '40000'); rejected.click('apply_settings');
    rejected.reply(rejected.next('tailscale_config'), { accepted: false, error: 'invalid_port' });
    assert.equal(rejected.nodes.job_message.textContent, 'UDP 端口无效，请填写 1024–65535 之间的整数。');
    assert.equal(rejected.nodes.tailscale_port.value, '40000');

    const h = harness(); h.boot(); typePort(h, '40000'); h.click('apply_settings');
    const write = h.next('tailscale_config');
    assert.equal(JSON.parse(h.storage.tailscale3_pending).port, '40000');
    h.accept(write);
    h.finishJob(reach(h, 'tailscale_job'), 'failed', { message: 'UDP 端口 40000 已被其他程序占用，未应用设置；请换一个端口' });
    h.reply(reach(h, '/_api/tailscale_'), [{ tailscale_enable: '1' }]); h.advance();
    assert.equal(h.nodes.tailscale_port.value, '40000');
    assert.match(h.nodes.settings_notice.textContent, /还没应用/);
    h.click('apply_settings');
    assert.deepEqual(reach(h, 'tailscale_config').body.params.slice(3), ['40000']);
});

test('a reloaded unfinished task restores its port draft; a task without one reads the saved port', () => {
    for (const [port, expected] of [['40000', '40000'], [undefined, '30000']]) {
        const saved = { id: '64536', method: 'tailscale_config', draft: '11100010001010', routes: '', intent: 'apply' };
        if (port) { saved.port = port; }
        const h = harness({ tailscale3_pending: JSON.stringify(saved) }); h.app.init();
        h.finishJob(h.next('tailscale_job'), 'running'); h.next().finish(null, 'applying');
        const persisted = { tailscale_enable: '1', tailscale_port: '30000' };
        h.reply(h.next(), [persisted]); h.reply(h.next('tailscale_fettle'), h.status());
        h.advance(1500); h.finishJob(reach(h, 'tailscale_job'), 'failed');
        h.reply(reach(h, '/_api/tailscale_'), [persisted]); h.advance();
        assert.equal(h.nodes.tailscale_port.value, expected, String(port));
        assert.equal(h.nodes.tailscale_port_hint.textContent, '');
    }
});

test('the current core says whether it is 32-bit or 64-bit', () => {
    for (const [arch, expected] of [['arm64', '1.104.7 (r2)，64 位'], ['arm', '1.104.7 (r2)，32 位'], ['mips', '1.104.7 (r2)'], [undefined, '1.104.7 (r2)']]) {
        const h = harness(); h.app.init(); h.reply(h.next(), [{}]);
        h.reply(h.next('tailscale_fettle'), h.status({ core_version: '1.104.7', core: {
            installed: '1.104.7', installed_build: 'r2', available: '', update_available: false, can_rollback: false, arch } })); h.advance();
        assert.equal(h.nodes.core_current.textContent, expected, String(arch));
    }
});

test('a failed task that left the port out reads the saved port instead of keeping an old edit', () => {
    const h = harness(); h.app.init();
    const first = { tailscale_enable: '1', tailscale_ipv4_enable: '1', tailscale_ipv6_enable: '1', tailscale_watchdog_enable: '1', tailscale_port: '30000' };
    h.reply(h.next(), [first], true); h.reply(h.next('tailscale_fettle'), h.status()); h.advance();
    typePort(h, '40000'); typePort(h, '30000');
    h.change('tailscale_exit_node', true);
    h.click('apply_settings');
    const write = h.next('tailscale_config');
    assert.equal(write.body.params.length, 3);
    h.accept(write);
    h.finishJob(reach(h, 'tailscale_job'), 'failed');
    // Another page saved a different port meanwhile.
    h.reply(reach(h, '/_api/tailscale_'), [{ ...first, tailscale_port: '35000' }]); h.advance();
    assert.equal(h.nodes.tailscale_port.value, '35000');
    assert.equal(h.nodes.tailscale_exit_node.checked, true);
    h.click('apply_settings');
    assert.equal(reach(h, 'tailscale_config').body.params.length, 3);
});

test('an invalid saved port is shown with the hint and blocks Apply until corrected', () => {
    const h = harness(); h.app.init();
    h.reply(h.next(), [{ tailscale_enable: '1', tailscale_ipv4_enable: '1', tailscale_ipv6_enable: '1', tailscale_watchdog_enable: '1', tailscale_port: '80' }], true);
    h.reply(h.next('tailscale_fettle'), h.status()); h.advance();
    assert.equal(h.nodes.tailscale_port.value, '80');
    assert.equal(h.nodes.tailscale_port_hint.textContent, '请填写 1024–65535 之间的整数。');
    h.change('tailscale_exit_node', true);
    h.nodes.apply_settings.events.click(); h.advance();
    assert.equal(h.history.filter(r => r.body && r.body.method === 'tailscale_config').length, 0);
    typePort(h, '30000');
    h.click('apply_settings');
    assert.deepEqual(h.next('tailscale_config').body.params.slice(3), ['30000']);
});

function typeRelayPort(h, value) {
    const input = h.nodes.tailscale_relay_port;
    assert.equal(input.disabled, false, 'tailscale_relay_port is disabled');
    input.value = value; input.events.input(); h.advance();
}

test('compatibility mode is on unless saved off, the relay is off by default, and they are the last two bits', () => {
    const h = harness(); h.boot();
    assert.equal(h.nodes.tailscale_proxy_compat.checked, true);
    assert.equal(h.nodes.tailscale_relay_enable.checked, false);
    assert.equal(h.nodes.tailscale_relay_port.value, '22913');
    assert.equal(h.nodes.settings_notice.textContent, '');
    h.change('tailscale_proxy_compat', false); h.change('tailscale_relay_enable', true);
    assert.match(h.nodes.settings_notice.textContent, /还没应用/);
    h.click('apply_settings');
    assert.deepEqual(h.next('tailscale_config').body.params, ['web_submit', '11100010001001', 'b64.']);
    for (const id of ['tailscale_proxy_compat', 'tailscale_relay_enable', 'tailscale_relay_port']) { assert.equal(h.nodes[id].disabled, true, id); }

    const saved = harness(); saved.app.init();
    saved.reply(saved.next(), [{ tailscale_enable: '1', tailscale_proxy_compat: '0', tailscale_relay_enable: '1', tailscale_relay_port: '30001', tailscale_app_connector: '0' }]);
    saved.reply(saved.next('tailscale_fettle'), saved.status()); saved.advance();
    assert.equal(saved.nodes.tailscale_proxy_compat.checked, false);
    assert.equal(saved.nodes.tailscale_relay_enable.checked, true);
    assert.equal(saved.nodes.tailscale_relay_port.value, '30001');
    assert.equal(saved.nodes.settings_notice.textContent, '');
});

test('the relay port is sent only when it changed, after "-" for an unchanged UDP port', () => {
    const h = harness(); h.boot();
    typeRelayPort(h, '30001');
    assert.equal(h.nodes.settings_notice.textContent, '有改动还没应用');
    typeRelayPort(h, '22913');
    assert.equal(h.nodes.settings_notice.textContent, '');
    typeRelayPort(h, ' 30001 ');
    h.click('apply_settings');
    assert.deepEqual(h.next('tailscale_config').body.params, ['web_submit', '11100010001010', 'b64.', '-', '30001']);
    const pending = JSON.parse(h.storage.tailscale3_pending);
    assert.equal(pending.relayPort, '30001');
    assert.equal(pending.port, undefined);
    assert.equal(h.nodes.tailscale_relay_port.disabled, true);

    const both = harness(); both.boot();
    typePort(both, '30000'); typeRelayPort(both, '30001');
    both.click('apply_settings');
    assert.deepEqual(both.next('tailscale_config').body.params.slice(3), ['30000', '30001']);
});

test('an invalid relay port, or one equal to the UDP port while the relay is on, is explained and never submitted', () => {
    for (const value of ['80', '1023', '65536', '022913', '', 'abc']) {
        const h = harness(); h.boot();
        typeRelayPort(h, value);
        assert.equal(h.nodes.tailscale_relay_port_hint.textContent, '请填写 1024–65535 之间的整数。', value);
        assert.equal(h.nodes.tailscale_relay_port.attrs['aria-invalid'], 'true');
        h.nodes.apply_settings.events.click(); h.advance();
        assert.equal(h.history.filter(r => r.body && r.body.method === 'tailscale_config').length, 0, value);
    }
    const h = harness(); h.boot();
    typeRelayPort(h, '22893');
    assert.equal(h.nodes.tailscale_relay_port_hint.textContent, '');
    h.change('tailscale_relay_enable', true);
    assert.equal(h.nodes.tailscale_relay_port_hint.textContent, '不能与 UDP 端口相同。');
    assert.equal(h.nodes.tailscale_relay_port.attrs['aria-invalid'], 'true');
    h.nodes.apply_settings.events.click(); h.advance();
    assert.equal(h.history.filter(r => r.body && r.body.method === 'tailscale_config').length, 0);
    typePort(h, '30000');
    assert.equal(h.nodes.tailscale_relay_port_hint.textContent, '');
    h.click('apply_settings');
    assert.deepEqual(h.next('tailscale_config').body.params.slice(1), ['11100010001011', 'b64.', '30000', '22893']);
});

test('rejected relay ports are explained and keep the typed port', () => {
    for (const [error, message] of [['invalid_relay_port', '中继端口无效，请填写 1024–65535 之间的整数。'],
        ['relay_port_conflict', '中继端口不能与 UDP 端口相同，请换一个端口。']]) {
        const h = harness(); h.boot(); typeRelayPort(h, '40000'); h.click('apply_settings');
        h.reply(h.next('tailscale_config'), { accepted: false, error });
        assert.equal(h.nodes.job_message.textContent, message);
        assert.equal(h.nodes.tailscale_relay_port.value, '40000');
        assert.equal(h.nodes.apply_settings.disabled, false);
    }
});

test('a fourteen-bit draft and its relay port are restored after a failed task; without one the saved port is read', () => {
    for (const [relayPort, expected] of [['40001', '40001'], [undefined, '30001']]) {
        const saved = { id: '64537', method: 'tailscale_config', draft: '11100010001001', routes: '', intent: 'apply' };
        if (relayPort) { saved.relayPort = relayPort; }
        const h = harness({ tailscale3_pending: JSON.stringify(saved) }); h.app.init();
        h.finishJob(h.next('tailscale_job'), 'running'); h.next().finish(null, 'applying');
        const persisted = { tailscale_enable: '1', tailscale_app_connector: '0', tailscale_relay_port: '30001' };
        h.reply(h.next(), [persisted]); h.reply(h.next('tailscale_fettle'), h.status());
        h.advance(1500); h.finishJob(reach(h, 'tailscale_job'), 'failed');
        h.reply(reach(h, '/_api/tailscale_'), [persisted]); h.advance();
        assert.equal(h.nodes.tailscale_relay_port.value, expected, String(relayPort));
        assert.equal(h.nodes.tailscale_proxy_compat.checked, false);
        assert.equal(h.nodes.tailscale_relay_enable.checked, true);
        h.click('apply_settings');
        const write = reach(h, 'tailscale_config');
        assert.equal(write.body.params[1], saved.draft);
        assert.deepEqual(write.body.params.slice(3), relayPort ? ['-', relayPort] : []);
    }
});

test('the compatibility mode and the relay say something only when there is something to say', () => {
    const h = harness(); h.boot();
    const show = extra => { h.reply(reach(h, 'tailscale_fettle'), h.status(extra)); h.advance(); };
    for (const [compat, expected] of [
        [{ enabled: true, supported: true, src_valid_mark: 0 }, ''],
        [{ enabled: true, supported: false, src_valid_mark: 1 }, '当前核心不支持，需要 1.106 或更新的核心。'],
        [{ enabled: true, supported: true, src_valid_mark: 1 }, '没有生效：内核参数 src_valid_mark 被改回了 1，重新应用设置后恢复。'],
        [{ enabled: false, supported: true, src_valid_mark: 1 }, ''],
        [{ enabled: true, supported: true, src_valid_mark: null }, ''],
        [{ enabled: true, supported: true, src_valid_mark: '<b>1</b>' }, '']
    ]) {
        show({ proxy_compat: compat });
        assert.equal(h.nodes.proxy_compat_state.textContent, expected, JSON.stringify(compat));
        assert.equal(h.nodes.proxy_compat_state.style.display, expected ? '' : 'none');
    }
    for (const [extra, expected] of [
        [{ relay: { enabled: false, supported: true, port: null, listening: false, sessions: null } }, ''],
        [{ relay: { enabled: true, supported: false, port: null, listening: false, sessions: null } }, '当前核心不支持对等中继，需要 1.86 或更新的核心。'],
        [{ relay: { enabled: true, supported: true, port: 22913, listening: true, sessions: 2 } }, '正在监听 UDP 端口 22913，当前中继会话 2 个'],
        [{ relay: { enabled: true, supported: true, port: 22913, listening: true, sessions: null } }, '正在监听 UDP 端口 22913'],
        [{ relay: { enabled: true, supported: true, port: 22913, listening: false, sessions: 0 } }, '中继没有在监听；端口可能被其他程序占用，请查看日志或生成诊断摘要。'],
        [{ relay: { enabled: true, supported: true, port: 22913, listening: null, sessions: null } }, ''],
        [{ enabled: false, relay: { enabled: true, supported: true, port: null, listening: false, sessions: null } }, ''],
        [{ relay: { enabled: true, supported: true, port: '<b>1</b>', listening: true, sessions: 1 } }, '']
    ]) {
        show(extra);
        assert.equal(h.nodes.relay_status.textContent, expected, JSON.stringify(extra));
        assert.equal(h.nodes.relay_status.style.display, expected ? '' : 'none');
    }
});

test('the state is one sentence: service, connection and memory', () => {
    const h = harness(); h.boot();
    const show = extra => { h.reply(reach(h, 'tailscale_fettle'), h.status(extra)); return h.nodes.daemon_state.textContent; };
    for (const [extra, expected] of [
        [{ memory_kb: 66560 }, '运行中，已连接 Tailnet，占用内存 65 MB'],
        [{ memory_kb: 66560, online: false }, '运行中，未连接 Tailnet，占用内存 65 MB'],
        [{ memory_kb: 66560, online: null }, '运行中，占用内存 65 MB'],
        [{ memory_kb: null }, '运行中，已连接 Tailnet'],
        [{ memory_kb: 100 }, '运行中，已连接 Tailnet，占用内存 1 MB'],
        [{ memory_kb: 51200, backend_state: 'NeedsLogin', online: null }, '运行中，等待登录，占用内存 50 MB'],
        [{ memory_kb: 51200, backend_state: 'NeedsMachineAuth' }, '运行中，等待设备授权，请在管理控制台批准，占用内存 50 MB'],
        [{ memory_kb: 51200, backend_state: 'Stopped' }, '运行中，已断开 Tailnet，占用内存 50 MB'],
        [{ memory_kb: 51200, backend_state: 'Starting' }, '运行中，正在连接 Tailnet，占用内存 50 MB'],
        [{ memory_kb: 51200, backend_state: 'NoState' }, '运行中，尚未就绪，占用内存 50 MB'],
        [{ memory_kb: 51200, backend_state: 'toString' }, '状态未知（toString）'],
        [{ memory_kb: 51200, backend_state: 'Unavailable', error: 'local_api_unavailable' }, '暂时无法读取'],
        [{ memory_kb: null, enabled: false, backend_state: 'Unavailable', error: 'local_api_unavailable' }, '未启用']
    ]) { assert.equal(show(extra), expected); }
    // The sign-in button stands beside it.
    show({ backend_state: 'NeedsLogin', online: false, auth_url: 'https://login.tailscale.com/a/abc' });
    assert.equal(h.nodes.auth_link.style.display, '');
    assert.match(html, /id="daemon_state">[^<]*<\/span><a id="auth_link"/);
});

test('addresses share a line, traffic counts in readable units, and the LAN stands at its checkbox', () => {
    const h = harness(); h.boot();
    const show = extra => { h.reply(reach(h, 'tailscale_fettle'), h.status(extra)); };
    show({ ips: ['100.64.0.5', 'fd7a:115c:a1e0::5', null], lan: '192.168.50.0/24', traffic: { rx: 43195698, tx: 3914488 } });
    assert.deepEqual(h.nodes.own_addresses.children.map(part => part.textContent), ['100.64.0.5', 'fd7a:115c:a1e0::5']);
    assert.equal(h.nodes.traffic_rx.textContent, '41.19 MB');
    assert.equal(h.nodes.traffic_tx.textContent, '3.73 MB');
    assert.equal(h.nodes.lan_cidr.textContent, '192.168.50.0/24');
    assert.match(html, /<input id="tailscale_advertise_routes" type="checkbox" disabled="disabled" \/> <span id="lan_cidr">/);
    for (const [value, expected] of [[0, '0 B'], [1023, '1023 B'], [1024, '1.00 KB'], [1536, '1.50 KB'], [1048575, '1.00 MB'], [1048576, '1.00 MB'],
        [5 * 2 ** 30, '5.00 GB'], [1.5 * 2 ** 40, '1.50 TB'], [2048 * 2 ** 40, '2048.00 TB'], [null, '—'], [-1, '—'], ['7', '—'], [undefined, '—']]) {
        show({ traffic: { rx: value, tx: 0 } });
        assert.equal(h.nodes.traffic_rx.textContent, expected, String(value));
    }
    show({ ips: undefined, lan: '', traffic: null });
    assert.equal(h.nodes.own_addresses.textContent, '—');
    assert.equal(h.nodes.traffic_tx.textContent, '—');
    assert.equal(h.nodes.lan_cidr.textContent, '本机局域网');
});

const shownPanes = h => ['share', 'conn', 'core', 'log', 'watch'].filter(name => h.nodes['pane_' + name].style.display !== 'none');

test('five tabs show one pane each; Apply stays with the settings and with unsaved edits', () => {
    const h = harness(); h.boot();
    assert.deepEqual(shownPanes(h), ['share']);
    for (const [name, apply] of [['conn', true], ['core', false], ['log', false], ['watch', false], ['share', true]]) {
        h.click('tab_' + name);
        assert.deepEqual(shownPanes(h), [name]);
        assert.equal(h.nodes['tab_' + name].attrs['aria-selected'], 'true');
        assert.equal(['share', 'conn', 'core', 'log', 'watch'].filter(other => h.nodes['tab_' + other].attrs['aria-selected'] === 'true').length, 1);
        assert.equal(h.nodes.apply_bar.style.display === '', apply, name);
    }
    // An edit follows to every tab until it is applied or taken back.
    h.click('tab_core'); h.change('tailscale_enable', false);
    assert.equal(h.nodes.apply_bar.style.display, '');
    assert.equal(h.nodes.settings_notice.textContent, '有改动还没应用');
    h.change('tailscale_enable', true);
    assert.equal(h.nodes.apply_bar.style.display, 'none');
});

test('a refused or invalid setting brings its own tab forward', () => {
    const h = harness(); h.boot(); h.click('tab_core');
    h.nodes.tailscale_port.value = '80'; h.nodes.tailscale_port.events.input(); h.advance();
    h.click('apply_settings');
    assert.deepEqual(shownPanes(h), ['conn']);
    assert.equal(h.nodes.tailscale_port_hint.textContent, '请填写 1024–65535 之间的整数。');
    assert.equal(h.history.filter(r => r.body && r.body.method === 'tailscale_config').length, 0);
    // Both ports are checked, so both are marked at once.
    h.nodes.tailscale_relay_port.value = 'x'; h.nodes.tailscale_relay_port.events.input(); h.advance();
    h.click('tab_share'); h.click('apply_settings');
    assert.equal(h.nodes.tailscale_port.attrs['aria-invalid'], 'true');
    assert.equal(h.nodes.tailscale_relay_port.attrs['aria-invalid'], 'true');
    for (const [reply, pane] of [[{ accepted: false, error: 'invalid_custom_routes', detail: '1 x：不是有效的 CIDR' }, 'share'],
        [{ accepted: false, error: 'relay_port_conflict' }, 'conn'], [{ accepted: false, error: 'busy' }, 'core']]) {
        const other = harness(); other.boot(); other.change('tailscale_custom_routes_enable', true); other.click('tab_core'); other.click('apply_settings');
        other.reply(other.next('tailscale_config'), reply); other.advance();
        assert.deepEqual(shownPanes(other), [pane], reply.error);
    }
});

test('the task line names the task, its state and why it failed, and opens the log', () => {
    const h = harness(); h.boot();
    assert.match(html, /<div id="task_line" style="display:none;"/);
    assert.match(html, /<input id="show_log" class="ks_btn" type="button" value="查看日志" \/>/);
    h.click('core_check'); h.accept(h.next('tailscale_core'));
    assert.equal(h.nodes.task_line.style.display, '');
    assert.equal(h.nodes.job_title.textContent, '检查核心更新');
    // Before its first step a task has nothing to add to its state.
    h.finishJob(h.next('tailscale_job'), 'running', { phase: 'accepted', message: '已接收操作请求' });
    assert.deepEqual([h.nodes.job_state.textContent, h.nodes.job_message.textContent], ['正在处理…', '']);
    h.finishJob(reach(h, 'tailscale_job'), 'running', { phase: 'checking', message: '正在检查核心更新' });
    assert.equal(h.nodes.job_message.textContent, '正在检查核心更新');
    h.finishJob(reach(h, 'tailscale_job'), 'failed', { message: '下载失败：GitHub 连接超时，镜像连接被重置。请检查网络后重试' });
    assert.deepEqual([h.nodes.job_state.textContent, h.nodes.job_message.textContent], ['操作失败', '下载失败：GitHub 连接超时，镜像连接被重置。请检查网络后重试']);
    assert.deepEqual(shownPanes(h), ['share']);
    h.click('show_log');
    assert.deepEqual(shownPanes(h), ['log']);
    assert.deepEqual([h.nodes.log_title.textContent, h.nodes.log_state.textContent], ['检查核心更新', '操作失败']);
    h.click('run_diagnostics'); h.accept(reach(h, 'tailscale_diagnostics'));
    h.finishJob(reach(h, 'tailscale_job'), 'success', { message: '诊断摘要已生成，请查看下方日志' });
    assert.deepEqual([h.nodes.log_title.textContent, h.nodes.log_state.textContent, h.nodes.job_message.textContent], ['生成诊断摘要', '操作完成', '']);
});

// The live view.
const device = (id, extra = {}) => ({ id, name: id.toLowerCase(), path: 'direct', rx: 0, tx: 0, ...extra });
function watchReply(h, peers, at, extra = {}) {
    const request = reach(h, 'tailscale_peers');
    h.reply(request, { schema: 1, at, backend_state: 'Running', more: 0, peers, ...extra }, true);
    return request;
}
const deviceTexts = h => h.nodes.peers_body.children.map(row => row.children.map(cell => cell.textContent));
const watchCalls = h => h.history.filter(r => r.body && r.body.method === 'tailscale_peers').length;

test('the live view asks every three seconds only while it is on screen', () => {
    const h = harness(); h.boot(); h.advance(60000);
    while (h.requests.length) { h.reply(h.next('tailscale_fettle'), h.status()); h.advance(5000); if (h.now() > 1790000120000) { break; } }
    assert.equal(watchCalls(h), 0);
    h.click('tab_watch');
    let at = 1000000;
    const times = [];
    for (let i = 0; i < 5; i++) {
        const request = reach(h, 'tailscale_peers');
        times.push(h.now());
        h.reply(request, { schema: 1, at: at += 3000, backend_state: 'Running', more: 0, peers: [device('nA', { path: 'idle' })] });
    }
    // Neither slower nor faster, seen in steps of 500 ms: every read starts a
    // process on the router.
    for (let i = 1; i < 5; i++) { assert.ok(times[i] - times[i - 1] >= 2500 && times[i] - times[i - 1] <= 3500, String(times)); }
    // Another tab: no request, however long it stays there.
    const quiet = stay => { const before = watchCalls(h); for (let i = 0; i < 12; i++) { h.advance(5000); while (h.requests.length) { h.reply(h.next('tailscale_fettle'), h.status()); h.advance(); } } stay(before); };
    h.click('tab_core'); quiet(before => assert.equal(watchCalls(h), before));
    h.click('tab_watch'); watchReply(h, [device('nA')], at += 60000);
    // The browser put the page in the background, then brought it back.
    h.page.hidden = true; h.page.events.visibilitychange(); quiet(before => assert.equal(watchCalls(h), before));
    h.page.hidden = false; h.page.events.visibilitychange(); watchReply(h, [device('nA')], at += 60000);
    // The page is left: nothing is asked until it comes back.
    h.app.stop(); assert.equal(h.timers.size, 0);
    h.app.resume(); watchReply(h, [device('nA')], at += 60000);
    // The service is switched off.
    h.reply(reach(h, 'tailscale_fettle'), h.status({ enabled: false, backend_state: 'Unavailable' }));
    if (h.requests.length && h.requests[0].body.method === 'tailscale_peers') { h.next().finish('error'); }
    assert.equal(h.nodes.peers_notice.textContent, '启用 Tailscale 后才能观测。');
    assert.equal(h.nodes.peers_body.children.length, 0);
    const before = watchCalls(h);
    for (let i = 0; i < 6; i++) { h.advance(5000); while (h.requests.length) { h.reply(h.next('tailscale_fettle'), h.status({ enabled: false, backend_state: 'Unavailable' })); h.advance(); } }
    assert.equal(watchCalls(h), before);
    assert.equal(h.maxSimultaneous(), 1);
});

test('rates come from two reads; a restarted counter or a changed clock never gives nonsense', () => {
    const h = harness(); h.boot(); h.click('tab_watch');
    const MB = 1048576;
    watchReply(h, [device('nA', { rx: 10 * MB, tx: 0 })], 1000000);
    assert.deepEqual(deviceTexts(h), [['na', '直连', '—', '—']]);
    watchReply(h, [device('nA', { rx: 16 * MB, tx: 1536 })], 1003000);
    assert.deepEqual(deviceTexts(h), [['na', '直连', '2.00 MB/s', '512 B/s']]);
    // The core restarted: its counters began at zero again.
    watchReply(h, [device('nA', { rx: 3 * MB, tx: 0 })], 1006000);
    assert.deepEqual(deviceTexts(h), [['na', '直连', '1.00 MB/s', '0 B/s']]);
    // The router set its clock back, then ten years ahead.
    watchReply(h, [device('nA', { rx: 4 * MB, tx: 0 })], 5000);
    assert.deepEqual(deviceTexts(h)[0].slice(2), ['—', '—']);
    watchReply(h, [device('nA', { rx: 5 * MB, tx: 0 })], 315360000000);
    assert.deepEqual(deviceTexts(h)[0].slice(2), ['—', '—']);
    watchReply(h, [device('nA', { rx: 5 * MB, tx: 3072 })], 315360003000);
    assert.deepEqual(deviceTexts(h)[0].slice(2), ['0 B/s', '1.00 KB/s']);
});

test('every path has a name, offline devices are dimmed, and names are text', () => {
    const h = harness(); h.boot(); h.click('tab_watch');
    const xss = '<img src=x>';
    watchReply(h, [device('n1'), device('n2', { path: 'relay' }), device('n3', { path: 'derp', region: 'hkg' }), device('n4', { path: 'derp', region: 'myderp' }),
        device('n5', { path: 'idle' }), device('n6', { path: xss, name: xss }), device('n7', { path: 'derp', region: 'toString' }), device('n8', { path: 'offline' }), device('n1'), { id: '../x' }, null],
        1000000, { more: 12 });
    assert.deepEqual(deviceTexts(h).map(row => row.slice(0, 2)), [['n1', '直连'], ['n2', '对等中继'], ['n3', 'DERP 香港'], ['n4', 'DERP myderp'], ['n5', '空闲'], [xss, '未知'], ['n7', 'DERP toString'], ['n8', '离线']]);
    assert.equal(h.nodes.peers_body.children[7].className, 'ts_off');
    assert.equal(h.nodes.peers_body.children[7].attrs.tabindex, undefined);
    assert.equal(h.nodes.peers_body.children[4].attrs.tabindex, '0');
    assert.match(h.nodes.peers_notice.textContent, /^点一台设备看它的曲线和延迟。每 3 秒刷新一次，离开这个标签页就停。另有 12 台没有列出。$/);
    watchReply(h, [], 1003000); assert.equal(h.nodes.peers_notice.textContent, 'Tailnet 里没有其他设备。');
    watchReply(h, [], 1006000, { backend_state: 'NeedsLogin' }); assert.equal(h.nodes.peers_notice.textContent, '还没连上 Tailnet。');
    h.reply(reach(h, 'tailscale_peers'), { schema: 1, error: 'local_api_unavailable' }, true);
    assert.equal(h.nodes.peers_notice.textContent, '暂时无法读取设备，正在重试…');
    watchReply(h, [device('n1')], 1012000); assert.match(h.nodes.peers_notice.textContent, /^点一台设备/);
});

test('opening the live view picks a device already talking, never an idle one', () => {
    const h = harness(); h.boot(); h.click('tab_watch');
    const first = watchReply(h, [device('nIdle', { path: 'idle' }), device('nBusy', { path: 'derp', region: 'tok' }), device('nOther')], 1000000);
    assert.deepEqual(first.body.params, []);
    assert.equal(h.nodes.peer_detail.style.display, '');
    assert.equal(h.nodes.peer_name.textContent, 'nbusy');
    assert.equal(h.nodes.peers_body.children[1].attrs['aria-selected'], 'true');
    // The choice is asked for at once, and is the only device pinged.
    assert.deepEqual(h.next('tailscale_peers').body.params, ['nBusy']);
    const idle = harness(); idle.boot(); idle.click('tab_watch');
    watchReply(idle, [device('nIdle', { path: 'idle' }), device('nOff', { path: 'offline' })], 1000000);
    assert.equal(idle.nodes.peer_detail.style.display, 'none');
    // One that starts talking later is left to the user.
    assert.deepEqual(watchReply(idle, [device('nIdle'), device('nOff', { path: 'offline' })], 1003000).body.params, []);
    assert.equal(idle.nodes.peer_detail.style.display, 'none');
    idle.nodes.peers_body.children[1].onclick();
    assert.equal(idle.nodes.peer_detail.style.display, 'none');
    idle.nodes.peers_body.children[0].onkeydown({ which: 13, preventDefault() {} });
    assert.equal(idle.nodes.peer_name.textContent, 'nidle');
    assert.deepEqual(reach(idle, 'tailscale_peers').body.params, ['nIdle']);
});

test('the first round trip opens the connection and counts for nothing; later ones make average and loss', () => {
    const h = harness(); h.boot(); h.click('tab_watch');
    const stats = () => [h.nodes.peer_latency.textContent, h.nodes.peer_average.textContent, h.nodes.peer_loss.textContent];
    let at = 1000000;
    watchReply(h, [device('nA'), device('nB', { path: 'idle' })], at);
    assert.deepEqual(stats(), ['—', '—', '—']);
    const ping = (id, ms) => watchReply(h, [device('nA'), device('nB', { path: 'idle' })], at += 3000, { ping: { id, ms } });
    ping('nA', 812.4); assert.deepEqual(stats(), ['812.4 ms', '—', '—']);
    ping('nA', 10); assert.deepEqual(stats(), ['10.0 ms', '10.0 ms', '0 / 1']);
    ping('nA', null); assert.deepEqual(stats(), ['没有回应', '10.0 ms', '1 / 2']);
    ping('nA', 20); assert.deepEqual(stats(), ['20.0 ms', '15.0 ms', '1 / 3']);
    // Another device starts from nothing, and a reply for the former one is ignored.
    const late = reach(h, 'tailscale_peers');
    h.nodes.peers_body.children[1].onclick();
    h.reply(late, { schema: 1, at: at += 3000, backend_state: 'Running', more: 0, peers: [device('nA'), device('nB')], ping: { id: 'nA', ms: 5 } });
    assert.deepEqual(stats(), ['—', '—', '—']);
    assert.deepEqual(h.next('tailscale_peers').body.params, ['nB']);
});

test('the curve spans the last sixty seconds and a pointer reads its samples', () => {
    const h = harness(); h.boot(); h.click('tab_watch');
    const MB = 1048576, paths = () => h.nodes.peer_chart.children.filter(el => el.tag === 'path').map(el => el.attrs);
    const labels = () => h.nodes.peer_chart.children.filter(el => el.tag === 'text').map(el => el.textContent);
    let at = 1000000, rx = 0;
    watchReply(h, [device('nA')], at);
    assert.equal(paths().length, 0);
    assert.deepEqual(labels(), ['0', '512 B/s', '1 KB/s', '60 秒前', '30 秒前', '现在']);
    for (let i = 0; i < 30; i++) { rx += 4.5 * MB; watchReply(h, [device('nA', { rx, tx: rx / 2 })], at += 3000, { ping: { id: 'nA', ms: 9 } }); }
    assert.deepEqual(labels(), ['0', '1 MB/s', '2 MB/s', '60 秒前', '30 秒前', '现在']);
    const [down, up] = paths();
    assert.deepEqual([down.stroke, up.stroke], ['#338ced', '#e76624']);
    const points = down.d.slice(1).split('L').map(point => point.split(' ').map(Number));
    assert.equal(points.length, 21);
    assert.deepEqual([points[0][0], points[20][0]], [74, 728]);
    // 1.5 of 2 MB/s on a drawing from 126 up to 10.
    assert.ok(points.every(([, y]) => Math.abs(y - 39) < 0.11), down.d);
    const tip = () => h.nodes.peer_tip.children.map(line => line.textContent);
    h.nodes.peer_chart.events.mousemove({ clientX: 402 });
    assert.equal(h.nodes.peer_tip.style.display, 'block');
    assert.deepEqual(tip(), ['30 秒前', '接收 1.50 MB/s', '发送 768.00 KB/s']);
    // The curve moves on below a pointer at rest.
    watchReply(h, [device('nA', { rx, tx: rx / 2 })], at += 3000, { ping: { id: 'nA', ms: 9 } });
    assert.deepEqual(tip()[0], '30 秒前');
    assert.equal(h.nodes.peer_chart.children.filter(el => el.tag === 'line').length, 4);
    h.nodes.peer_chart.events.mouseleave();
    assert.equal(h.nodes.peer_tip.style.display, 'none');
    assert.equal(h.nodes.peer_chart.children.filter(el => el.tag === 'line').length, 3);
    // A single sample is a dot, not nothing.
    const one = harness(); one.boot(); one.click('tab_watch');
    watchReply(one, [device('nA')], 1000000); watchReply(one, [device('nA', { rx: 3000 })], 1003000);
    const dot = one.nodes.peer_chart.children.find(el => el.tag === 'path').attrs.d;
    assert.match(dot, /^M728\.0 [\d.]+L728\.0 [\d.]+$/);
});

test('rows stay in place between reads, so a click never lands on a replaced one', () => {
    const h = harness(); h.boot(); h.click('tab_watch');
    watchReply(h, [device('nA'), device('nB')], 1000000);
    const rows = h.nodes.peers_body.children.slice();
    watchReply(h, [device('nA', { rx: 9, name: 'renamed' }), device('nB')], 1003000);
    assert.ok(h.nodes.peers_body.children.every((row, index) => row === rows[index]));
    assert.equal(deviceTexts(h)[0][0], 'renamed');
    watchReply(h, [device('nB'), device('nC')], 1006000);
    assert.deepEqual(deviceTexts(h).map(row => row[0]), ['nb', 'nc']);
    // The device followed is gone: its details go with it.
    assert.equal(h.nodes.peer_detail.style.display, 'none');
    // The firmware's jQuery keeps what is bound through it for as long as the
    // page is open, also for rows long replaced: rows carry their own handlers.
    for (const row of h.nodes.peers_body.children) {
        assert.deepEqual(Object.keys(row.events), []);
        assert.equal(typeof row.onclick, 'function');
    }
});

test('coming back to the live view leaves a device that went offline for one that talks', () => {
    const h = harness(); h.boot(); h.click('tab_watch');
    watchReply(h, [device('nA'), device('nB', { path: 'idle' })], 1000000);
    assert.equal(h.nodes.peer_name.textContent, 'na');
    h.click('tab_core'); h.requests.splice(0).forEach(request => request.finish('abort'));
    h.click('tab_watch');
    watchReply(h, [device('nA', { path: 'offline' }), device('nB')], 1060000);
    assert.equal(h.nodes.peer_name.textContent, 'nb');
    // One that is only idle stays: the user may have chosen it.
    h.click('tab_core'); h.requests.splice(0).forEach(request => request.finish('abort'));
    h.click('tab_watch');
    watchReply(h, [device('nA'), device('nB', { path: 'idle' })], 1120000);
    assert.equal(h.nodes.peer_name.textContent, 'nb');
});

test('the live view waits until the state of the service is known', () => {
    const h = harness(); h.app.init();
    h.reply(h.next(), [{ tailscale_enable: '0' }], true);
    const status = h.next('tailscale_fettle');
    h.click('tab_watch');
    status.finish('timeout');
    for (let i = 0; i < 6; i++) { h.advance(5000); if (h.requests.length) { h.next('tailscale_fettle').finish('timeout'); } }
    assert.equal(watchCalls(h), 0);
    h.advance(20000);
    h.reply(h.next('tailscale_fettle'), h.status()); h.advance();
    watchReply(h, [device('nA')], 1000000);
});

test('an answer asked for under an earlier choice of the same device does not count', () => {
    const h = harness(); h.boot(); h.click('tab_watch');
    const both = [device('nA'), device('nB')];
    watchReply(h, both, 1000000);
    const early = reach(h, 'tailscale_peers');
    assert.deepEqual(early.body.params, ['nA']);
    h.nodes.peers_body.children[1].onclick(); h.nodes.peers_body.children[0].onclick();
    h.reply(early, { schema: 1, at: 1003000, backend_state: 'Running', more: 0, peers: both, ping: { id: 'nA', ms: 700 } });
    assert.equal(h.nodes.peer_latency.textContent, '—');
    // The new choice's own first round trip is the one that opens the path.
    watchReply(h, both, 1006000, { ping: { id: 'nA', ms: 900 } });
    assert.deepEqual([h.nodes.peer_latency.textContent, h.nodes.peer_loss.textContent], ['900.0 ms', '—']);
    // No answer at all about the ping is no loss either.
    watchReply(h, both, 1009000);
    assert.deepEqual([h.nodes.peer_latency.textContent, h.nodes.peer_loss.textContent], ['—', '—']);
});

test('a refused route shows its field even when own routes are switched off', () => {
    const h = harness(); h.boot(); h.change('tailscale_custom_routes_enable', true);
    h.click('custom_routes_add'); h.editRoute(0, 'bad');
    h.change('tailscale_custom_routes_enable', false);
    assert.equal(h.nodes.custom_routes_editor.style.display, 'none');
    h.click('apply_settings');
    h.reply(h.next('tailscale_config'), { accepted: false, error: 'invalid_custom_routes', detail: '1 bad：不是有效的 CIDR' }); h.advance();
    assert.equal(h.nodes.custom_routes_editor.style.display, '');
    assert.equal(h.rows()[0].input.attrs['aria-invalid'], 'true');
    // It stays while the value is being corrected, also once it is valid.
    for (const value of ['ba', 'b', '', '1', '10.0.0.0/8']) {
        h.editRoute(0, value);
        assert.equal(h.nodes.custom_routes_editor.style.display, '', value);
    }
    // Switching own routes off by hand puts it away, whatever was refused.
    h.change('tailscale_custom_routes_enable', true);
    assert.equal(h.nodes.custom_routes_editor.style.display, '');
    h.change('tailscale_custom_routes_enable', false);
    assert.equal(h.nodes.custom_routes_editor.style.display, 'none');
    h.click('apply_settings');
    h.reply(reach(h, 'tailscale_config'), { accepted: false, error: 'invalid_custom_routes', detail: '1 10.0.0.0/8：不是有效的 CIDR' }); h.advance();
    assert.equal(h.nodes.custom_routes_editor.style.display, '');
    // A submission that got through puts it away again.
    h.click('apply_settings'); h.accept(reach(h, 'tailscale_config'));
    h.finishJob(reach(h, 'tailscale_job'), 'success');
    h.reply(reach(h, '/_api/tailscale_'), [{ tailscale_enable: '1', tailscale_custom_routes_enable: '0', tailscale_custom_routes: '10.0.0.0/8' }]); h.advance();
    assert.equal(h.nodes.custom_routes_editor.style.display, 'none');
    assert.equal(h.rows()[0].input.value, '10.0.0.0/8');
});

test('a setting the router could not read is not shown as a service that is off', () => {
    const h = harness(); h.boot(); h.click('tab_watch');
    watchReply(h, [device('nA')], 1000000);
    h.reply(reach(h, 'tailscale_fettle'), h.status({ enabled: null, error: 'invalid_configuration', memory_kb: 66560 })); h.advance();
    assert.equal(h.nodes.daemon_state.textContent, '运行中，已连接 Tailnet，占用内存 65 MB');
    assert.match(h.nodes.connection_notice.textContent, /已保存的设置无效/);
    assert.equal(h.nodes.peer_name.textContent, 'na');
    // Without a clear "on" nothing is asked, also when the field is missing.
    const other = harness(); other.app.init();
    other.reply(other.next(), [{ tailscale_enable: '1' }], true);
    const { enabled, ...rest } = other.status();
    other.reply(other.next('tailscale_fettle'), rest); other.advance(); other.click('tab_watch');
    for (let i = 0; i < 4; i++) { other.advance(5000); while (other.requests.length) { other.reply(other.next('tailscale_fettle'), rest); other.advance(); } }
    assert.equal(watchCalls(other), 0);
});

test('an answer asked for before the live view was left says nothing about this visit', () => {
    const h = harness(); h.boot(); h.click('tab_watch');
    watchReply(h, [device('nA'), device('nB', { path: 'idle' })], 1000000);
    const early = reach(h, 'tailscale_peers');
    h.click('tab_core'); h.click('tab_watch');
    h.reply(early, { schema: 1, at: 1003000, backend_state: 'Running', more: 0, peers: [device('nA'), device('nB', { path: 'idle' })] });
    // The first read of this visit picks the device, and comes at once.
    const asked = h.now();
    const request = reach(h, 'tailscale_peers');
    assert.ok(h.now() - asked <= 500);
    h.reply(request, { schema: 1, at: 1004000, backend_state: 'Running', more: 0, peers: [device('nA', { path: 'offline' }), device('nB')] });
    assert.equal(h.nodes.peer_name.textContent, 'nb');
});

test('rates and latency disappear when the devices cannot be read any more', () => {
    const h = harness(); h.boot(); h.click('tab_watch');
    watchReply(h, [device('nA')], 1000000, { ping: { id: 'nA', ms: 25 } });
    watchReply(h, [device('nA', { rx: 3 * 1048576 })], 1003000, { ping: { id: 'nA', ms: 25 } });
    const figures = () => [deviceTexts(h)[0][2], h.nodes.peer_latency.textContent, h.nodes.peer_chart.children.filter(el => el.tag === 'path').length];
    assert.deepEqual(figures(), ['1.00 MB/s', '25.0 ms', 2]);
    const failed = () => { h.reply(reach(h, 'tailscale_peers'), { schema: 1, error: 'local_api_unavailable' }); h.advance(); };
    // One read that fails is no reason to take them away.
    failed(); assert.deepEqual(figures(), ['1.00 MB/s', '25.0 ms', 2]);
    for (let i = 0; i < 12; i++) { failed(); }
    assert.deepEqual(figures(), ['—', '—', 0]);
    assert.equal(h.nodes.peers_notice.textContent, '暂时无法读取设备，正在重试…');
    assert.deepEqual(deviceTexts(h)[0].slice(0, 2), ['na', '直连']);
});

test('rates and latency disappear when it stays unknown whether the service is on', () => {
    const h = harness(); h.boot(); h.click('tab_watch');
    watchReply(h, [device('nA')], 1000000, { ping: { id: 'nA', ms: 25 } });
    watchReply(h, [device('nA', { rx: 3 * 1048576 })], 1003000, { ping: { id: 'nA', ms: 25 } });
    const figures = () => [deviceTexts(h)[0][2], h.nodes.peer_latency.textContent, h.nodes.peer_chart.children.filter(el => el.tag === 'path').length];
    const unknown = () => { h.advance(5000); while (h.requests.length) { const r = h.next(); if (r.body.method === 'tailscale_fettle') { h.reply(r, h.status({ enabled: null, error: 'invalid_configuration' })); } else { r.finish('timeout'); } h.advance(); } };
    unknown(); assert.deepEqual(figures(), ['1.00 MB/s', '25.0 ms', 2]);
    const asked = watchCalls(h);
    for (let i = 0; i < 8; i++) { unknown(); }
    assert.deepEqual(figures(), ['—', '—', 0]);
    assert.equal(h.nodes.peers_notice.textContent, '暂时读不到 Tailscale 是否启用，正在重试…');
    assert.equal(watchCalls(h), asked);
    // Known again, it asks and starts a new curve.
    h.reply(reach(h, 'tailscale_fettle'), h.status()); h.advance();
    watchReply(h, [device('nA', { rx: 9 * 1048576 })], 1060000);
    assert.equal(figures()[0], '—');
    watchReply(h, [device('nA', { rx: 12 * 1048576 })], 1063000);
    assert.equal(figures()[0], '1.00 MB/s');
});

test('a login link that could not be confirmed does not come back by itself', () => {
    const h = harness(); h.boot();
    h.reply(reach(h, 'tailscale_fettle'), h.status({ backend_state: 'NeedsLogin', online: false, auth_url: 'https://login.tailscale.com/a/old' }));
    assert.equal(h.nodes.auth_link.style.display, '');
    reach(h, 'tailscale_fettle').finish('timeout');
    assert.equal(h.nodes.auth_link.style.display, 'none');
    h.click('apply_settings');
    assert.equal(h.nodes.auth_link.style.display, 'none');
    assert.equal(h.nodes.auth_link.attrs.href, undefined);
});

test('an operation the page never sent is not sent long after it was left', () => {
    // It waited for a read to end when the browser put the page aside.
    for (const [away, sent] of [[20000, true], [3600000, false]]) {
        const h = harness(); h.boot(); h.advance(5000);
        h.next('tailscale_fettle');
        h.change('tailscale_accept_dns', true);
        h.click('apply_settings');
        h.app.stop(); h.advance(away); h.app.resume();
        const request = h.next();
        assert.equal(request.body.method, sent ? 'tailscale_config' : 'tailscale_fettle');
        if (sent) { continue; }
        h.reply(request, h.status()); h.advance();
        assert.deepEqual([h.nodes.job_state.textContent, h.nodes.job_message.textContent], ['操作没有提交', '离开页面时还没有发出。需要的话，请重新操作。']);
        // The edit is still there to be applied.
        assert.equal(h.nodes.tailscale_accept_dns.checked, true);
        assert.equal(h.nodes.settings_notice.textContent, '有改动还没应用');
        assert.equal(h.nodes.apply_settings.disabled, false);
    }
});

test('an operation is not sent late when the browser froze the page without leaving it', () => {
    for (const [frozen, sent] of [[20000, true], [1800000, false]]) {
        const h = harness(); h.boot(); h.advance(5000);
        const read = h.next('tailscale_fettle');
        h.click('core_cleanup');
        // Nothing runs meanwhile. Awake again, the page first hears that the read timed out.
        h.advance(frozen); read.finish('timeout'); h.advance();
        if (sent) { assert.deepEqual(h.next('tailscale_core').body.params, ['cleanup']); continue; }
        assert.equal(h.requests.length, 0);
        assert.equal(h.nodes.job_state.textContent, '操作没有提交');
        h.advance(5000); h.reply(h.next('tailscale_fettle'), h.status()); h.advance();
        assert.equal(h.nodes.core_cleanup.disabled, false);
        assert.equal(h.history.filter(r => r.body && r.body.method === 'tailscale_core').length, 0);
    }
});

test('a core switch that was undone says why', () => {
    const h = harness(); h.boot(); h.click('core_update'); h.accept(h.next('tailscale_core'));
    h.finishJob(h.next('tailscale_job'), 'rolled_back', { message: '核心自检失败：设备身份发生变化' });
    assert.deepEqual([h.nodes.job_state.textContent, h.nodes.job_message.textContent], ['核心切换未完成，已恢复上一核心', '核心自检失败：设备身份发生变化']);
});
