#!/usr/bin/env node
'use strict';
// Browser contract check against an isolated real httpdb served by smoke_httpdb.py.
// Firmware assets remain local inputs and are never copied into the repository.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const crypto = require('node:crypto');
const { chromium } = require('playwright');
const args = process.argv.slice(2);
function option(name, fallback) {
    const at = args.indexOf(name);
    return at < 0 ? fallback : args[at + 1];
}
const root = path.resolve(__dirname, '..');
const version = fs.readFileSync(path.join(root, 'VERSION'), 'utf8').trim();
const plugin = path.resolve(option('--plugin-root', path.join(root, 'plugin')));
const screenshots = path.resolve(option('--screenshots', path.join(root, 'build/ui-smoke')));
fs.mkdirSync(screenshots, { recursive: true });
const firmware = option('--firmware-root');
const upstream = new URL(option('--upstream', 'http://127.0.0.1:33030'));
if (!firmware || !fs.existsSync(path.join(firmware, 'www/js/jquery.js'))) {
    throw new Error('--firmware-root must point to an extracted firmware root with www/js/jquery.js');
}
if (!['127.0.0.1', 'localhost', '[::1]'].includes(upstream.hostname)) {
    throw new Error('The test backend must be a loopback address');
}
const jquery = fs.readFileSync(path.join(firmware, 'www/js/jquery.js'));
const source = fs.readFileSync(path.join(plugin, 'webs/Module_tailscaleks.asp'), 'utf8');
const html = skin => source.replace(/<%\s*nvram_get\("sc_skin"\);\s*%>/g, skin);
// A minimal Shell/httpdb export is insufficient for visual interaction tests.
// Missing styles can hide the switch while still allowing JavaScript tests to run.
for (const match of source.matchAll(/href="(\/[^"?]+\.css)"/g)) {
    const asset = path.join(firmware, match[1].startsWith('/res/') ? 'rom/etc/koolshare' : 'www', match[1]);
    if (!fs.existsSync(asset) || !fs.statSync(asset).size) {
        throw new Error('Missing required page stylesheet; use the full extracted firmware root: ' + match[1]);
    }
}
let fault = '', faultUsed = false;
const calls = [], scriptErrors = [];
// Delayed lifecycle responses isolate the browser's transition semantics. The
// ordinary scenarios below still exercise the extracted firmware's real httpdb.
const lifecycle = { config: { tailscale_enable: '0', tailscale_ipv4_enable: '1', tailscale_ipv6_enable: '1',
    tailscale_advertise_routes: '0', tailscale_accept_routes: '0', tailscale_exit_node: '0', tailscale_watchdog_enable: '0',
    tailscale_accept_dns: '0', tailscale_custom_routes_enable: '0', tailscale_app_connector: '0',
    tailscale_accept_routes_lan: '1', tailscale_app_connector_periodic: '0', tailscale_proxy_compat: '1', tailscale_relay_enable: '0',
    tailscale_relay_port: '22913', tailscale_custom_routes: '' },
    task: null, failNext: false, unavailableReads: 0 };
// Status overlays cover signed-descriptor identities, connector states and delayed authorization
// without downloading cores or registering a device on a real tailnet.
const identity = { enabled: true, backend_state: 'Running', online: true, error: '', monitoring_available: true,
    core_version: '1.104.1', auth_url: '', core: {
    installed: '1.104.1', installed_build: 'r1', available: '1.104.1', available_build: 'r2',
    update_available: true, can_rollback: true, previous: '1.102.4', previous_build: 'legacy'
} };
const connector = { value: { advertise: false, tags: [], assigned_domains: [], learned: {}, error: '' } };
function lifecycleResponse(url, body) {
    if (url.pathname === '/_api/tailscale_') { return { result: [lifecycle.config] }; }
    const call = JSON.parse(body.toString());
    const task = lifecycle.task;
    let data;
    if (call.method === 'tailscale_config') {
        lifecycle.task = { id: String(call.id), started: Date.now(), bits: call.params[1], routes: Buffer.from(call.params[2].slice(4), 'base64url').toString('utf8'), fail: lifecycle.failNext, state: 'running' };
        lifecycle.failNext = false;
        data = { accepted: true, job_id: String(call.id) };
    } else if (call.method === 'tailscale_job') {
        if (task && Date.now() - task.started >= 8500) {
            task.state = task.fail ? 'failed' : 'success';
            if (!task.fail) {
                Object.keys(lifecycle.config).slice(0, task.bits.length).forEach((key, index) => { lifecycle.config[key] = task.bits[index]; });
                lifecycle.config.tailscale_custom_routes = task.routes;
            }
        }
        data = { schema: 1, id: task.id, state: task.state, phase: task.state === 'running' ? 'accepted' : 'complete',
            message: task.fail && task.state === 'failed' ? '服务启动失败' : '' };
    } else if (call.method === 'tailscale_fettle') {
        const changing = task && task.state === 'running';
        const unavailable = changing || (task && task.state === 'failed');
        if (changing) { lifecycle.unavailableReads++; }
        data = { schema: 1, plugin_version: version, core_version: '1.104.1', enabled: unavailable ? true : lifecycle.config.tailscale_enable === '1',
            backend_state: unavailable ? 'Unavailable' : 'Running', online: unavailable ? null : true,
            monitoring_available: !unavailable, error: unavailable ? 'local_api_unavailable' : '',
            app_connector: { advertise: unavailable ? null : lifecycle.config.tailscale_app_connector === '1', tags: [], assigned_domains: [], learned: {}, error: unavailable ? 'local_api_unavailable' : '' },
            core: { installed: '1.104.1' }, watchdog: { enabled: false, count_24h: 0 }, health_messages: [] };
    } else { throw new Error('Unexpected lifecycle request: ' + call.method); }
    return { result: JSON.stringify(data) };
}
const server = http.createServer((req, res) => {
    const url = new URL(req.url, 'http://127.0.0.1');
    if (url.pathname.startsWith('/_api/') || url.pathname.startsWith('/_temp/')) {
        const chunks = [];
        req.on('data', c => chunks.push(c));
        req.on('end', () => {
            const body = Buffer.concat(chunks);
            let method = '', requestData;
            try { requestData = JSON.parse(body.toString()); method = requestData.method; } catch (_) { /* GET */ }
            calls.push({ method, path: req.url, contentType: req.headers['content-type'], params: requestData && requestData.params, fields: requestData && requestData.fields });
            const scenario = new URL(req.headers.referer || 'http://127.0.0.1').searchParams.get('scenario');
            if (scenario === 'lifecycle') {
                res.writeHead(200, { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' });
                res.end(url.pathname.startsWith('/_temp/') ? 'fixture task log' : JSON.stringify(lifecycleResponse(url, body)));
                return;
            }
            const outbound = http.request(new URL(req.url, upstream), { method: req.method,
                headers: { 'content-type': req.headers['content-type'] || 'application/json', 'content-length': body.length } }, response => {
                const received = [];
                response.on('data', c => received.push(c));
                response.on('end', () => {
                    let data = Buffer.concat(received);
                    let status = response.statusCode;
                    const scenario = new URL(req.headers.referer || 'http://127.0.0.1').searchParams.get('scenario');
                    // The settings flows below keep the service off. Views of a
                    // running one report it as on; the rest of the status is real.
                    if (scenario === 'running' && method === 'tailscale_fettle') {
                        const wrapped = JSON.parse(data.toString());
                        wrapped.result = JSON.stringify({ ...JSON.parse(wrapped.result), enabled: true, memory_kb: 66560 });
                        data = Buffer.from(JSON.stringify(wrapped));
                    }
                    // By then the settings flows have stopped the fixture's service,
                    // and the page shows a connector only while one runs.
                    if (scenario === 'connector' && method === 'tailscale_fettle') {
                        const wrapped = JSON.parse(data.toString());
                        wrapped.result = JSON.stringify({ ...JSON.parse(wrapped.result), enabled: true, backend_state: 'Running', online: true, error: '', app_connector: connector.value });
                        data = Buffer.from(JSON.stringify(wrapped));
                    }
                    if (scenario === 'identity' && method === 'tailscale_fettle') {
                        const wrapped = JSON.parse(data.toString());
                        const statusData = JSON.parse(wrapped.result);
                        Object.assign(statusData, identity);
                        wrapped.result = JSON.stringify(statusData);
                        data = Buffer.from(JSON.stringify(wrapped));
                    }
                    if (fault && scenario === fault && !faultUsed && method === 'tailscale_fettle') {
                        faultUsed = true;
                        if (fault === 'malformed') {
                            const wrapped = JSON.parse(data.toString());
                            // Reproduce the legacy unescaped response envelope at the HTTP boundary.
                            data = Buffer.from('{"result": "' + wrapped.result + '"}');
                        } else if (fault === 'login') { data = Buffer.from('<html><body>Sign in</body></html>'); }
                        else { status = 503; data = Buffer.from('Unavailable'); }
                    }
                    res.writeHead(status, { 'Content-Type': url.pathname.startsWith('/_api/') ? 'application/json' : 'text/plain', 'Cache-Control': 'no-store' });
                    res.end(data);
                });
            });
            outbound.on('error', error => { res.writeHead(502); res.end(String(error)); });
            outbound.end(body);
        });
        return;
    }
    let data = '', contentType = 'application/javascript';
    if (url.pathname === '/' || url.pathname === '/Module_tailscaleks.asp') { data = html(url.searchParams.get('skin') || 'ASUSWRT'); contentType = 'text/html; charset=utf-8'; }
    else if (url.pathname === '/js/jquery.js') { data = jquery; }
    else if (url.pathname === '/res/tailscale3.js') { data = fs.readFileSync(path.join(plugin, 'res/tailscale3.js')); }
    else if (url.pathname === '/res/softcenter.js') { data = fs.readFileSync(path.join(firmware, 'rom/etc/koolshare/res/softcenter.js')); }
    else if (url.pathname === '/state.js') {
        // Router navigation is outside this plugin. Preserve the plugin init/menu hook call.
        // The firmware draws its menu in #tabMenu, and two skins pull that menu up
        // over their taller banner. Nothing is drawn here, so nothing moves.
        data = 'var tabtitle=[[]],tablink=[[]];function show_menu(hook){hook();document.getElementById("tabMenu").style.margin="0";}';
    } else if (/\.(css|png|ico|gif|jpg|jpeg|svg|woff|woff2|ttf|eot)$/.test(url.pathname)) {
        const base = path.resolve(firmware, url.pathname.startsWith('/res/') ? 'rom/etc/koolshare' : 'www');
        const asset = path.resolve(base, '.' + url.pathname);
        if (asset.startsWith(base + path.sep) && fs.existsSync(asset) && fs.statSync(asset).isFile()) { data = fs.readFileSync(asset); }
        const own = path.resolve(plugin, '.' + url.pathname);
        if (url.pathname.startsWith('/res/') && own.startsWith(plugin + path.sep) && fs.existsSync(own) && fs.statSync(own).isFile()) { data = fs.readFileSync(own); }
        const mime = { css: 'text/css', png: 'image/png', ico: 'image/x-icon', gif: 'image/gif', jpg: 'image/jpeg', jpeg: 'image/jpeg',
            svg: 'image/svg+xml', woff: 'font/woff', woff2: 'font/woff2', ttf: 'font/ttf', eot: 'application/vnd.ms-fontobject' };
        contentType = mime[path.extname(url.pathname).slice(1)];
    }
    res.writeHead(200, { 'Content-Type': contentType, 'Cache-Control': 'no-store' });
    res.end(data);
});

(async () => {
    await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
    const url = 'http://127.0.0.1:' + server.address().port + '/Module_tailscaleks.asp';
    const browser = await chromium.launch({ headless: true, executablePath: option('--chromium') });
    const context = await browser.newContext();
    await context.route('**/*', route => {
        const target = new URL(route.request().url());
        return target.hostname === '127.0.0.1' ? route.continue() : route.abort();
    });
    const page = await context.newPage();
    page.on('pageerror', e => scriptErrors.push(e.message));
    page.on('dialog', dialog => dialog.accept());
    const waitEnabled = id => page.waitForFunction(id => !document.getElementById(id).disabled, id, { timeout: 25000 });
    const text = id => page.locator('#' + id).textContent();
    // A setting is used where the user finds it: on its tab.
    const tab = name => page.locator('#tab_' + name).click();
    // The device rows appear with the first answer, their rates with the second.
    const rates = () => page.waitForFunction(() => {
        const cell = document.querySelector('#peers_body td:nth-child(3)');
        return cell && /^[\d.]+ [KM]?B\/s$/.test(cell.textContent);
    }, null, { timeout: 20000 });
    async function ready() {
        await page.waitForFunction(version => document.getElementById('plugin_version').textContent === version, version, { timeout: 20000 });
        await waitEnabled('apply_settings');
        for (const id of ['plugin_version', 'core_current', 'daemon_state', 'watchdog_recovery', 'lan_cidr']) {
            assert.doesNotMatch(await text(id), /正在读取|暂时无法读取/, id);
        }
    }
    async function report(checks, initialLoadMs) {
        const result = { playwright: require('playwright/package.json').version, chromium: browser.version(),
            jquery: await page.evaluate(() => jQuery.fn.jquery), jquery_sha256: crypto.createHash('sha256').update(jquery).digest('hex'),
            plugin_js_sha256: crypto.createHash('sha256').update(fs.readFileSync(path.join(plugin, 'res/tailscale3.js'))).digest('hex'),
            script_url: await page.locator('script[src*="tailscale3.js"]').getAttribute('src'),
            environment: 'isolated fixture with extracted firmware userspace', real_httpdb: upstream.origin, requests: calls.length, initial_load_ms: initialLoadMs,
            lifecycle_transport: checks.includes('delayed start/stop status') ? 'deterministic delayed HTTP responses at local proxy' : 'not exercised',
            identity_transport: checks.includes('core build identities') ? 'status overlays on real HTTP/DBus replies at local proxy' : 'not exercised',
            connector_transport: checks.includes('connector status states') ? 'synthetic connector status overlays on real HTTP/DBus replies at local proxy' : 'not exercised',
            result: 'passed', checks };
        fs.writeFileSync(path.join(screenshots, 'result.json'), JSON.stringify(result, null, 2) + '\n');
        console.log(JSON.stringify(result));
    }
    async function job(button, expected) {
        const home = { run: 'log', cor: 'core' }[button.slice(0, 3)];
        if (home) { await tab(home); }
        await waitEnabled(button);
        const before = calls.length;
        await page.locator('#' + button).click();
        await page.waitForFunction(() => /^(操作完成|操作失败|核心切换未完成)/.test(document.getElementById('job_state').textContent), null, { timeout: 35000 });
        const state = await text('job_state');
        assert.match(state, expected);
        await waitEnabled('apply_settings');
        assert.ok(calls.slice(before).some(call => call.method === 'tailscale_job'), 'Job completion must come from its status endpoint');
        assert.ok(await page.locator('#task_line').isVisible() && await text('job_title'));
        return state;
    }
    try {
        const start = Date.now();
        await page.goto(url + '?scenario=running');
        await ready();
        assert.match(await page.evaluate(() => jQuery.fn.jquery), /^(1\.10\.2|3\.7\.1)$/);
        assert.equal(await text('daemon_state'), '运行中，已连接 Tailnet，占用内存 65 MB');
        assert.equal(await text('own_addresses'), '100.64.0.1fd7a:115c:a1e0::1');
        assert.deepEqual([await text('traffic_rx'), await text('traffic_tx'), await text('lan_cidr')], ['41.19 MB', '3.73 MB', '192.0.2.0/24']);
        assert.deepEqual(scriptErrors, []);
        const initialLoadMs = Date.now() - start;
        await page.screenshot({ path: path.join(screenshots, 'loaded.png'), fullPage: true });
        console.log(JSON.stringify({ phase: 'initial state', result: 'passed', milliseconds: initialLoadMs }));
        if (args.includes('--initial-only')) { await report(['initial state'], initialLoadMs); return; }
        // Every tab in every skin: one pane at a time, inside the page, with
        // tab labels that stay readable on their background.
        const skins = ['ASUSWRT', 'ROG', 'TUF', 'TS'], names = ['share', 'conn', 'core', 'log', 'watch'], heights = {};
        for (const skin of skins) {
            await page.goto(url + '?scenario=running&skin=' + skin); await ready();
            assert.equal(await page.locator('#app').getAttribute('skin'), skin);
            for (const name of names) {
                await tab(name);
                assert.deepEqual(await page.evaluate(names => names.filter(name => document.getElementById('pane_' + name).offsetParent), names), [name]);
                assert.equal(await page.locator('#apply_bar').isVisible(), name === 'share' || name === 'conn');
                if (name === 'watch') { await rates(); }
                const layout = await page.evaluate(name => {
                    const luminance = color => { const [r, g, b] = color.match(/[\d.]+/g).slice(0, 3).map(v => { v /= 255; return v <= 0.04045 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); }); return 0.2126 * r + 0.7152 * g + 0.0722 * b; };
                    const behind = el => { for (; el; el = el.parentElement) { const color = getComputedStyle(el).backgroundColor; if (!/rgba\(.*, 0\)|transparent/.test(color)) { return color; } } return 'rgb(33, 51, 61)'; };
                    const frame = document.getElementById('FormTitle').getBoundingClientRect(), pane = document.getElementById('pane_' + name).getBoundingClientRect();
                    const contrast = [...document.querySelectorAll('.ts_tab')].map(el => { const pair = [luminance(getComputedStyle(el).color), luminance(behind(el))].sort((a, b) => b - a); return (pair[0] + 0.05) / (pair[1] + 0.05); });
                    return { height: Math.round(frame.height), inside: pane.left >= frame.left && pane.right <= frame.right + 1, contrast: Math.min(...contrast) };
                }, name);
                assert.ok(layout.inside, skin + ' ' + name + ' leaves the page frame');
                assert.ok(layout.contrast >= 4.5, skin + ' tab contrast ' + layout.contrast.toFixed(2));
                if (skin === 'ASUSWRT') { heights[name] = layout.height; }
                await page.screenshot({ path: path.join(screenshots, 'tab-' + name + '-' + skin + '.png'), fullPage: true });
            }
        }
        console.log(JSON.stringify({ phase: 'five tabs in four skins', result: 'passed', page_heights: heights }));
        // The live view against the firmware's httpdb: rates, a ping for the
        // device chosen, the pointer's tip, and silence once it is left.
        await page.goto(url + '?scenario=running'); await ready(); await tab('watch');
        const devices = page.locator('#peers_body tr');
        await rates();
        assert.deepEqual(await devices.evaluateAll(rows => rows.map(row => [...row.children].slice(0, 2).map(cell => cell.textContent))),
            [['device-000', '直连'], ['device-001', '对等中继'], ['device-002', 'DERP 香港'], ['device-003', '空闲'], ['device-004', '离线']]);
        assert.equal(await text('peer_name'), 'device-000');
        await devices.nth(1).click();
        assert.equal(await text('peer_name'), 'device-001');
        await page.waitForFunction(() => /^0 \/ [1-9]/.test(document.getElementById('peer_loss').textContent), null, { timeout: 25000 });
        assert.deepEqual([await text('peer_latency'), await text('peer_average')], ['12.3 ms', '12.3 ms']);
        assert.ok(calls.some(call => call.method === 'tailscale_peers' && call.params[0] === 'nFixture1CNTRL'));
        await devices.nth(4).click();
        assert.equal(await text('peer_name'), 'device-001', 'An offline device cannot be chosen');
        await page.locator('#peer_chart').hover({ position: { x: 600, y: 60 } });
        assert.match(await text('peer_tip'), /^\d+ 秒前接收 [\d.]+ [KM]?B\/s发送 [\d.]+ [KM]?B\/s$/);
        await page.screenshot({ path: path.join(screenshots, 'live-view.png'), fullPage: true });
        await tab('share');
        await page.waitForTimeout(1500);
        const left = calls.length;
        await page.waitForTimeout(7000);
        assert.equal(calls.slice(left).filter(call => call.method === 'tailscale_peers').length, 0, 'The live view must stop when its tab is left');
        console.log(JSON.stringify({ phase: 'live view: paths, rates, chosen device, tip, silence after leaving', result: 'passed' }));
        await page.goto(url); await ready();
        assert.equal(await text('daemon_state'), '未启用');
        await job('run_diagnostics', /^操作完成$/);
        await job('run_status', /^操作完成$/);
        await job('run_netcheck', /^操作完成$/);
        await tab('share');
        await page.locator('#show_log').click();
        assert.equal(await page.locator('#pane_log').isVisible(), true);
        assert.ok((await page.locator('#task_log').inputValue()).includes('Tailscale 网络探测结果'));
        await tab('share');
        await page.locator('#tailscale_accept_routes').uncheck();
        await job('apply_settings', /^操作完成$/);
        await page.waitForFunction(() => !document.getElementById('tailscale_accept_routes').checked && !document.getElementById('apply_settings').disabled);
        const routesAt = calls.length;
        await page.locator('#tailscale_advertise_routes').uncheck();
        await tab('conn'); await page.locator('#tailscale_accept_dns').check(); await tab('share');
        await page.locator('#tailscale_custom_routes_enable').check();
        await page.locator('#custom_routes_editor').waitFor({ state: 'visible' });
        const routeInputs = page.locator('.ts_route_input');
        while (await routeInputs.count() > 1) { await page.locator('.ts_route_delete').last().click(); }
        await routeInputs.nth(0).fill(' 192.168.60.0/24 ');
        await page.locator('#custom_routes_add').click();
        await routeInputs.nth(1).fill('2001:DB8:1::/64');
        await page.locator('#custom_routes_add').click();
        assert.equal(await routeInputs.count(), 3);
        await job('apply_settings', /^操作完成$/);
        const routeSave = calls.slice(routesAt).find(call => call.method === 'tailscale_config');
        assert.match(routeSave.params[1], /^[01]{7}11[01]{5}$/);
        assert.equal(routeSave.params[1][3], '0');
        assert.equal(routeSave.params[2], 'b64.' + Buffer.from('192.168.60.0/24,2001:DB8:1::/64').toString('base64url'));
        assert.deepEqual(routeSave.fields, {});
        assert.deepEqual(await routeInputs.evaluateAll(inputs => inputs.map(input => input.value)), ['192.168.60.0/24', '2001:db8:1::/64']);
        await page.screenshot({ path: path.join(screenshots, 'custom-routes.png'), fullPage: true });
        await page.locator('#custom_routes_add').click();
        await page.locator('#custom_routes_add').click();
        await routeInputs.nth(3).fill('192.168.60.1/24');
        // The refusal arrives while another tab is open and brings its own forward.
        await tab('conn'); await page.locator('#apply_settings').click();
        await page.waitForFunction(() => document.getElementById('settings_notice').textContent.includes('192.168.60.1/24'));
        assert.equal(await page.locator('#pane_share').isVisible(), true);
        assert.equal(await routeInputs.nth(3).getAttribute('aria-invalid'), 'true');
        assert.equal(await routeInputs.nth(2).getAttribute('aria-invalid'), null);
        assert.equal(await routeInputs.nth(3).inputValue(), '192.168.60.1/24');
        assert.equal(await page.locator('#apply_settings').isDisabled(), false);
        await page.screenshot({ path: path.join(screenshots, 'route-error.png'), fullPage: true });
        await routeInputs.nth(3).fill('1'.repeat(2048));
        const oversizedAt = calls.length;
        await page.locator('#apply_settings').click();
        await page.waitForFunction(() => /过长.*未接收/.test(document.getElementById('settings_notice').textContent));
        assert.equal(await page.locator('#apply_settings').isDisabled(), false);
        assert.equal(await text('job_state'), '操作未被接收');
        assert.equal(await routeInputs.nth(3).inputValue(), '1'.repeat(2048));
        assert.equal(await routeInputs.nth(3).getAttribute('aria-invalid'), null);
        assert.equal(calls.slice(oversizedAt).filter(call => call.method === 'tailscale_job').length, 0);
        await page.locator('.ts_route_delete').nth(3).click();
        await page.locator('.ts_route_delete').nth(2).click();
        assert.equal(await routeInputs.count(), 2);
        assert.equal(await text('settings_notice'), '');
        for (let count = 2; count < 32; count++) { await page.locator('#custom_routes_add').click(); }
        assert.equal(await routeInputs.count(), 32);
        assert.equal(await page.locator('#custom_routes_add').isDisabled(), true);
        await page.locator('.ts_route_delete').nth(31).click();
        assert.equal(await page.locator('#custom_routes_add').isDisabled(), false);
        await page.locator('#tailscale_custom_routes_enable').uncheck();
        assert.equal(await page.locator('#custom_routes_editor').isVisible(), false);
        await job('apply_settings', /^操作完成$/);
        await page.reload(); await ready();
        assert.equal(await page.locator('#tailscale_accept_dns').isChecked(), true);
        assert.equal(await page.locator('#tailscale_custom_routes_enable').isChecked(), false);
        assert.deepEqual(await routeInputs.evaluateAll(inputs => inputs.map(input => input.value)), ['192.168.60.0/24', '2001:db8:1::/64']);
        const connectorAt = calls.length;
        await page.locator('#tailscale_app_connector').check();
        assert.equal(calls.slice(connectorAt).filter(call => call.method === 'tailscale_config').length, 0);
        assert.equal(await page.locator('#tailscale_accept_dns').isChecked(), true);
        await job('apply_settings', /^操作完成$/);
        const connectorSave = calls.slice(connectorAt).find(call => call.method === 'tailscale_config');
        assert.match(connectorSave.params[1], /^[01]{9}1[01]{4}$/);
        await page.reload(); await ready();
        assert.equal(await page.locator('#tailscale_app_connector').isChecked(), true);
        for (const draft of ['01000000100001', '0100000']) {
            // A draft of the present width is restored; an older page's is not.
            const whole = draft.length === 14;
            const task = { id: String(999999999999980 + draft.length), title: '应用设置', method: 'tailscale_config', draft, routes: '10.20.0.0/16', reloadConfig: true };
            await page.evaluate(task => sessionStorage.setItem('tailscale3_pending', JSON.stringify(task)), task);
            await page.reload(); await ready();
            assert.equal(await text('job_state'), '任务结果无法确认');
            assert.equal(await text('settings_notice'), whole ? '有改动还没应用' : '');
            assert.equal(await page.locator('#tailscale_accept_dns').isChecked(), !whole);
            assert.equal(await page.locator('#tailscale_relay_enable').isChecked(), whole);
            assert.equal(await page.locator('#tailscale_app_connector').isChecked(), !whole);
            assert.deepEqual(await routeInputs.evaluateAll(inputs => inputs.map(input => input.value)), whole ? ['10.20.0.0/16'] : ['192.168.60.0/24', '2001:db8:1::/64']);
        }
        await page.reload(); await ready();
        console.log(JSON.stringify({ phase: 'DNS and custom routes: save, normalization, validation, row limit, disabled preservation, draft recovery', result: 'passed' }));
        await job('core_check', /^(操作完成|操作失败)$/);
        assert.equal(await page.locator('#core_update').isDisabled(), true, 'An offline fixture must not offer an unverified update');
        const required = ['tailscale_fettle', 'tailscale_peers', 'tailscale_diagnostics', 'tailscale_status', 'tailscale_ncheck', 'tailscale_config', 'tailscale_core', 'tailscale_job'];
        for (const method of required) { assert.ok(calls.some(call => call.method === method), method); }
        console.log(JSON.stringify({ phase: 'settings and task flows', result: 'passed' }));
        for (const kind of ['malformed', 'login', 'unavailable']) {
            fault = kind; faultUsed = false;
            await page.goto(url + '?scenario=' + kind);
            await page.waitForFunction(() => document.getElementById('daemon_state').textContent === '暂时无法读取', null, { timeout: 15000 });
            assert.doesNotMatch(await text('core_current'), /正在读取/);
            assert.match(await text('connection_notice'), /重试/);
            if (kind === 'malformed') { await page.screenshot({ path: path.join(screenshots, 'read-error.png'), fullPage: true }); }
            await ready();
            console.log(JSON.stringify({ phase: kind + ' response recovery', result: 'passed' }));
        }
        fault = '';
        await page.goto(url + '?scenario=lifecycle'); await ready();
        async function lifecycleApply(enabled, fail) {
            await waitEnabled('apply_settings');
            const before = calls.length;
            if (await page.locator('#tailscale_enable').isChecked() !== enabled) { await page.locator('.switch_container').click(); }
            assert.equal(await page.locator('#tailscale_enable').isChecked(), enabled);
            assert.equal(await text('settings_notice'), '有改动还没应用');
            assert.equal(calls.slice(before).filter(call => call.method === 'tailscale_config').length, 0);
            lifecycle.failNext = fail;
            const reads = lifecycle.unavailableReads;
            await page.locator('#apply_settings').click();
            await page.waitForFunction(() => document.getElementById('settings_notice').textContent === '正在应用设置…');
            assert.equal(await text('daemon_state'), enabled ? '正在启动…' : '正在停止…');
            const until = Date.now() + 12000;
            while (lifecycle.unavailableReads === reads && Date.now() < until) { await new Promise(resolve => setTimeout(resolve, 50)); }
            assert.ok(lifecycle.unavailableReads > reads, 'The browser must receive the injected missing-LocalAPI response during the transition');
            assert.equal(await text('connection_notice'), '');
            assert.equal(await text('app_connector_status'), '等待操作完成');
            assert.equal(await page.locator('#connection_notice').isVisible(), false);
            assert.doesNotMatch(await text('settings_notice'), /还没应用/);
            await page.screenshot({ path: path.join(screenshots, fail ? 'starting-failure.png' : enabled ? 'starting.png' : 'stopping.png'), fullPage: true });
            await page.waitForFunction(() => /^(操作完成|操作失败)$/.test(document.getElementById('job_state').textContent), null, { timeout: 20000 });
            await waitEnabled('apply_settings');
            assert.equal(await text('job_state'), fail ? '操作失败' : '操作完成');
            assert.equal(calls.slice(before).filter(call => call.method === 'tailscale_config').length, 1);
            if (fail) {
                await page.waitForFunction(() => document.getElementById('connection_notice').textContent.includes('诊断摘要'));
                assert.equal(await text('settings_notice'), '有改动还没应用');
                assert.equal(await page.locator('#tailscale_enable').isChecked(), enabled);
            } else { assert.equal(await text('settings_notice'), ''); }
        }
        await lifecycleApply(true, false);
        await lifecycleApply(false, false);
        await lifecycleApply(true, true);
        console.log(JSON.stringify({ phase: 'delayed lifecycle responses: start, stop, failed start', result: 'passed' }));
        const identityAt = calls.length;
        await page.goto(url + '?scenario=identity'); await ready();
        assert.equal(await text('core_current'), '1.104.1 (r1)');
        assert.equal(await text('core_latest'), '1.104.1 (r2)');
        assert.equal(await page.locator('#core_update').isDisabled(), false);
        assert.equal(await text('core_rollback_target'), '可回退到 1.102.4（原版核心）');
        identity.core.installed_build = 'r2';
        identity.core.update_available = false;
        identity.core.previous = '1.104.1';
        identity.core.previous_build = 'r1';
        await page.waitForFunction(() => document.getElementById('core_current').textContent === '1.104.1 (r2)');
        assert.equal(await text('core_latest'), '1.104.1 (r2)（与当前核心相同）');
        assert.equal(await page.locator('#core_update').isDisabled(), true);
        assert.equal(await text('core_rollback_target'), '可回退到 1.104.1 (r1)');
        await tab('core');
        await page.screenshot({ path: path.join(screenshots, 'core-builds.png'), fullPage: true });
        identity.core_version = '1.102.4';
        await page.waitForFunction(() => document.getElementById('core_current').textContent === '1.102.4');
        identity.core.installed = '1.102.4';
        identity.core.installed_build = 'legacy';
        identity.core.update_available = true;
        await page.waitForFunction(() => document.getElementById('core_current').textContent === '1.102.4（原版核心）');
        assert.equal(await page.locator('#core_update').isDisabled(), false);
        assert.equal(await page.locator('#auth_link').isVisible(), false);
        identity.auth_url = 'https://login.tailscale.com/a/delayed-browser-test';
        identity.backend_state = 'NeedsLogin';
        identity.online = false;
        await page.locator('#auth_link').waitFor({ state: 'visible', timeout: 15000 });
        assert.equal(await page.locator('#auth_link').getAttribute('href'), identity.auth_url);
        assert.ok(calls.slice(identityAt).every(call => !call.method || call.method === 'tailscale_fettle'),
            'Identity changes and authorization links must arrive through read-only polling');
        console.log(JSON.stringify({ phase: 'core build identities, update eligibility and delayed authorization', result: 'passed' }));
        const connectorBase = { advertise: true, tags: ['tag:app-egress'], assigned_domains: ['app.example.test', 'files.example.test'], learned: {}, error: '' };
        const connectorCases = [
            [{ ...connectorBase, advertise: false }, null],
            [{ ...connectorBase, error: 'local_api_unavailable' }, '无法读取应用连接器状态'],
            [{ ...connectorBase, tags: [] }, '本机没有标签，不能作为应用连接器。请在管理控制台为本机添加应用使用的标签。'],
            [{ ...connectorBase, assigned_domains: [] }, '后台没有给本机的标签分配应用，请检查管理控制台的 Apps 设置。'],
            [{ ...connectorBase, learned: { 'app.example.test': ['198.51.100.9'], 'files.example.test': ['198.51.100.9'] } }, '已分配：app.example.test、files.example.test；已学习 1 个地址：198.51.100.9'],
            [{ ...connectorBase, assigned_domains: ['<img src=x onerror=alert(1)>'], learned: { x: ['<b>untrusted</b>'] } }, '已分配：<img src=x onerror=alert(1)>；已学习 1 个地址：<b>untrusted</b>'],
            [{ ...connectorBase, learned: { 'app.example.test': Array.from({ length: 9 }, (_, index) => '198.51.100.' + (index + 1)) } }, '已分配：app.example.test、files.example.test；已学习 9 个地址']
        ];
        for (const [value, expected] of connectorCases) {
            connector.value = value;
            await page.goto(url + '?scenario=connector'); await ready();
            assert.equal(await page.locator('#app_connector_status').isVisible(), expected !== null);
            if (expected !== null) { assert.equal(await text('app_connector_status'), expected); }
            assert.equal(await page.locator('#app_connector_status *').count(), 0);
            if (expected && expected.includes('已学习 1 个地址：198')) {
                await page.screenshot({ path: path.join(screenshots, 'app-connector.png'), fullPage: true });
            }
        }
        console.log(JSON.stringify({ phase: 'connector checkbox, save, status states and text safety', result: 'passed' }));
        await page.goto(url); await ready();
        await page.evaluate(() => sessionStorage.setItem('tailscale3_pending', JSON.stringify({ id: '999999999999999', title: '应用设置', reloadConfig: true })));
        const resumeAt = calls.length;
        await page.reload(); await ready();
        assert.equal(await text('job_state'), '任务结果无法确认');
        assert.equal(await page.evaluate(() => sessionStorage.getItem('tailscale3_pending')), null);
        assert.ok(calls.slice(resumeAt).every(call => !call.method || ['tailscale_job', 'tailscale_fettle'].includes(call.method)));
        await page.screenshot({ path: path.join(screenshots, 'recovered.png'), fullPage: true });
        assert.deepEqual(scriptErrors, []);
        await report(['initial state', 'settings', 'DNS setting', 'custom route normalization', 'route validation and error rows', 'oversized request rejection', '32 row limit', 'disabled route preservation', 'draft recovery', 'five tabs in four skins', 'live view', 'connector status states', 'connector text safety', 'connector learned address deduplication', 'diagnostic jobs', 'offline core check', 'malformed envelope recovery', 'login response recovery', 'HTTP failure recovery', 'missing task recovery', 'draft-only enable switch', 'delayed start/stop status', 'failed apply draft recovery', 'core build identities', 'backend update eligibility', 'delayed authorization link'], initialLoadMs);
    } catch (error) {
        await page.screenshot({ path: path.join(screenshots, 'failure.png'), fullPage: true }).catch(() => {});
        console.error(JSON.stringify({ script_errors: scriptErrors, requests: calls, page_state: await page.evaluate(() => ({
            version: document.getElementById('plugin_version').textContent,
            notice: document.getElementById('connection_notice').textContent,
            settings: document.getElementById('settings_notice').textContent,
            task: document.getElementById('job_state').textContent
        })) }));
        throw error;
    } finally {
        await context.close(); await browser.close(); await new Promise(resolve => server.close(resolve));
    }
})().catch(error => { console.error(error); server.close(); process.exitCode = 1; });
