<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Transitional//EN" "http://www.w3.org/TR/xhtml1/DTD/xhtml1-transitional.dtd">
<html xmlns="http://www.w3.org/1999/xhtml">
<head>
<meta http-equiv="X-UA-Compatible" content="IE=Edge" />
<meta http-equiv="Content-Type" content="text/html; charset=utf-8" />
<meta http-equiv="Pragma" content="no-cache" />
<meta http-equiv="Expires" content="-1" />
<link rel="shortcut icon" href="/images/favicon.png" />
<title>软件中心 - Tailscale</title>
<link rel="stylesheet" type="text/css" href="/index_style.css" />
<link rel="stylesheet" type="text/css" href="/form_style.css" />
<link rel="stylesheet" type="text/css" href="/css/element.css" />
<link rel="stylesheet" type="text/css" href="/js/table/table.css" />
<link rel="stylesheet" type="text/css" href="/res/softcenter.css" />
<script type="text/javascript" src="/js/jquery.js"></script>
<script type="text/javascript" src="/state.js"></script>
<script type="text/javascript" src="/general.js"></script>
<script type="text/javascript" src="/popup.js"></script>
<script type="text/javascript" src="/validator.js"></script>
<script type="text/javascript" src="/res/softcenter.js"></script>
<script type="text/javascript" src="/res/tailscale3.js?v=3.7.0"></script>
<style type="text/css">
.FormTitle, .FormTable, .FormTable th, .FormTable td, .FormTable_table, .FormTable_table th, .FormTable_table td {
    font-size:14px; font-family:Roboto-Light,"Microsoft JhengHei",sans-serif;
}
.FormTable th { width:35%; }
.formfonttitle { font-size:18px; margin-left:5px; }
.SimpleNote { padding:5px; line-height:1.7; }
.ts_top { display:flex; align-items:center; justify-content:space-between; }
.ts_links { display:flex; align-items:center; padding-right:8px; }
.ts_links a { color:#fff; font-size:13px; text-decoration:underline; margin-right:16px; }
#return_btn { width:34px; cursor:pointer; }
.ts_badge { font-size:12px; color:#ddd; margin-left:8px; }
.ts_ib { display:inline-block; }
.ts_gap { margin-left:22px; }
.ts_help { font-size:12px; color:#d4d8da; line-height:1.6; padding-top:4px; }
.ts_inline { display:inline-block; margin-left:14px; padding:0; }
.FormTable td .ts_help span { color:#FC0; }
.ts_notice { color:#ffdc86; white-space:pre-wrap; overflow-wrap:break-word; line-height:1.6; }
.ts_saving { font-size:12px; margin-left:6px; }
.ts_value { white-space:pre-wrap; overflow-wrap:break-word; }
.ts_advanced { display:inline-block; margin-left:12px; }
#app #auth_link { display:inline-block; width:auto; margin-left:12px; padding:4px 12px; font-size:12px; line-height:1.4; }
#task_line { display:flex; align-items:center; margin-top:10px; padding:6px 12px; border:1px solid #818181; font-size:13px; color:#fff; line-height:1.6; }
#task_line span { color:#FC0; margin-left:14px; overflow-wrap:anywhere; }
#app #task_line .ks_btn { width:auto; padding:4px 12px; margin-left:14px; flex:none; font-size:12px; line-height:1.4; cursor:pointer; }
#ts_tabs { margin-top:14px; font-size:0; }
.ts_tab { font-size:14px; font-family:inherit; color:#fff; padding:10px 9px; margin:0 4px 0 0; border:1px solid #67767d; border-bottom:none; border-radius:5px 5px 0 0; background:#67767d; cursor:pointer; }
.ts_tab[aria-selected=true] { background:#2f3a3e; border-color:#2f3a3e; }
.ts_actions input { margin:3px 5px 3px 0; }
.ts_four input { min-width:0; width:112px; padding:0 4px; margin:3px 5px 3px 0; }
.ts_route_row { margin:8px 0; }
.ts_route_input { box-sizing:border-box; width:calc(100% - 76px); min-width:180px; }
.ts_route_input::placeholder { color:#c4d0d4; opacity:1; }
.ts_route_delete { min-width:60px; width:60px; margin-left:6px; }
.ts_route_hint { font-size:12px; }
.ts_route_input[aria-invalid=true], #tailscale_port[aria-invalid=true], #tailscale_relay_port[aria-invalid=true] { border:1px solid #ffb95c; outline:1px solid #ffb95c; }
.ts_logtitle { padding:2px 2px 8px; }
.ts_logtitle span { margin-left:12px; }
#task_log { box-sizing:border-box; width:100%; min-height:300px; resize:vertical; background:rgba(0,0,0,.25); color:#fff; border:1px solid #818181; padding:10px; font:12px/1.6 monospace; }
#peers { margin-top:0; }
#peers th { height:24px; font-size:13px; color:#f1f3f4; }
#peers td { height:24px; font-size:13px; color:#fff; overflow-wrap:anywhere; }
#peers tbody tr { cursor:pointer; }
#peers tr[aria-selected=true] td { background:#2f3a3e; color:#FC0; }
#peers tr.ts_off { cursor:default; }
#peers tr.ts_off td { opacity:.55; }
#peer_detail { border:1px solid #222; border-top:none; background:#2f3a3e; padding:10px 6px 4px; color:#fff; font-size:13px; }
.ts_peerline { display:flex; align-items:center; flex-wrap:wrap; padding:0 8px 8px; }
.ts_peerline > div { margin-right:22px; }
.ts_peerline span { color:#FC0; }
#peer_name { font-size:14px; font-weight:bold; overflow-wrap:anywhere; }
.ts_peerline > .ts_legend { margin:0 0 0 auto; }
.ts_key { display:inline-block; width:16px; height:2px; margin:0 6px 4px 10px; }
#peer_chart_box { position:relative; }
#peer_chart { display:block; max-width:100%; }
#peer_tip { display:none; position:absolute; top:14px; width:126px; padding:6px 9px; background:#1b2224; border:1px solid #67767d; font-size:12px; line-height:1.6; color:#fff; pointer-events:none; }
.ts_pane { margin-top:-1px; }
#apply_bar { padding-top:12px; background:none; }
#apply_bar .ts_help { padding-top:6px; }
#settings_notice { margin-left:10px; }
#app[skin=ASUSWRT] .ts_box { outline:none; }
#app[skin=ROG] .ts_box { outline:1px solid #91071f; }
#app[skin=TUF] .ts_box { outline:1px solid #ffa523; }
#app[skin=TS] .ts_box { outline:1px solid #2ed9c3; }
#app[skin=ROG] .ts_tab { background:none; border-color:#91071f; }
#app[skin=ROG] .ts_tab[aria-selected=true] { background:#91071f; }
#app[skin=TUF] .ts_tab { background:none; border-color:#92650F; }
#app[skin=TUF] .ts_tab[aria-selected=true] { background:#92650F; }
#app[skin=TS] .ts_tab { background:none; border-color:#0a7264; }
#app[skin=TS] .ts_tab[aria-selected=true] { background:#0a7264; }
input:disabled { opacity:.5; cursor:default; }
</style>
<script type="text/javascript">
var tailscalePage;
function menu_hook(title, tab) {
    tabtitle[tabtitle.length - 1] = new Array('', 'Tailscale');
    tablink[tablink.length - 1] = new Array('', 'Module_tailscaleks.asp');
}
function init() {
    show_menu(menu_hook);
    var skin = '<% nvram_get("sc_skin"); %>';
    if (/^(ASUSWRT|ROG|TUF|TS)$/.test(skin)) { document.getElementById('app').setAttribute('skin', skin); }
    var storage;
    try { storage = window.sessionStorage; } catch (ignored) { storage = null; }
    tailscalePage = TailscaleUI.create({ $: jQuery, document: document, storage: storage,
        confirm: function (message) { return window.confirm(message); } });
    tailscalePage.init();
    jQuery(window).on('pagehide unload', function () { tailscalePage.stop(); });
    jQuery(window).on('pageshow', function () { tailscalePage.resume(); });
}
</script>
</head>
<body id="app" skin="ASUSWRT" onload="init();">
<div id="TopBanner"></div>
<div id="Loading" class="popup_bg"></div>
<table class="content" align="center" cellpadding="0" cellspacing="0"><tr>
<td width="17">&nbsp;</td>
<td valign="top" width="202"><div id="mainMenu"></div><div id="subMenu"></div></td>
<td valign="top"><div id="tabMenu" class="submenuBlock"></div>
<table width="98%" border="0" align="left" cellpadding="0" cellspacing="0"><tr><td align="left" valign="top">
<table width="760" border="0" cellpadding="5" cellspacing="0" class="FormTitle" id="FormTitle"><tr><td bgcolor="#4D595D" valign="top">
<div>&nbsp;</div>
<div class="ts_top"><div class="formfonttitle">Tailscale <span class="ts_badge">插件 <span id="plugin_version">正在读取…</span></span></div>
<div class="ts_links"><a href="https://github.com/thetapilla/tailscale-koolshare/blob/main/docs/USER-GUIDE.md" target="_blank" rel="noopener noreferrer">使用说明</a><a href="https://login.tailscale.com/admin" target="_blank" rel="noopener noreferrer">管理控制台</a><img id="return_btn" onclick="reload_Soft_Center();" title="返回软件中心" alt="返回软件中心" src="/images/backprev.png" onmouseover="this.src='/images/backprevclick.png'" onmouseout="this.src='/images/backprev.png'" /></div></div>
<div style="margin:10px 5px;" class="splitLine"></div>
<div id="connection_notice" class="SimpleNote ts_notice" role="status" aria-live="polite" style="display:none;"></div>
<table width="100%" border="1" cellpadding="4" cellspacing="0" class="FormTable ts_box">
<tr><th><label for="tailscale_enable">启用 Tailscale</label></th><td>
<div class="switch_field" style="display:table-cell;">
<label for="tailscale_enable"><input id="tailscale_enable" class="switch" type="checkbox" style="display:none;" disabled="disabled" />
<div class="switch_container"><div class="switch_bar"></div><div class="switch_circle transition_style"><div></div></div></div></label></div>
</td></tr>
<tr><th>运行状态</th><td><span id="daemon_state">正在读取…</span><a id="auth_link" class="ks_btn" style="display:none;" target="_blank" rel="noopener noreferrer">登录并授权</a></td></tr>
<tr id="health_row" style="display:none;"><th>连接提示</th><td><div id="health_messages" class="ts_value"></div></td></tr>
<tr><th>本机地址</th><td id="own_addresses">—</td></tr>
<tr><th>累计流量</th><td>接收 <span id="traffic_rx">—</span><div class="ts_ib ts_gap">发送 <span id="traffic_tx">—</span></div><div class="ts_help ts_inline">服务重启后重新计算</div></td></tr>
</table>
<div id="task_line" style="display:none;" role="region" aria-label="操作进度"><div id="job_title" class="ts_ib"></div><span id="job_state" role="status" aria-live="polite"></span><span id="job_message"></span><input id="job_resume" class="ks_btn" type="button" value="继续查询进度" style="display:none;" /><input id="show_log" class="ks_btn" type="button" value="查看日志" /></div>
<div id="ts_tabs" role="tablist" aria-label="Tailscale 设置"><input type="button" class="ts_tab" id="tab_share" role="tab" aria-controls="pane_share" aria-selected="true" value="网络共享" /><input type="button" class="ts_tab" id="tab_conn" role="tab" aria-controls="pane_conn" aria-selected="false" value="连接设置" /><input type="button" class="ts_tab" id="tab_core" role="tab" aria-controls="pane_core" aria-selected="false" value="核心管理" /><input type="button" class="ts_tab" id="tab_log" role="tab" aria-controls="pane_log" aria-selected="false" value="检查与日志" /><input type="button" class="ts_tab" id="tab_watch" role="tab" aria-controls="pane_watch" aria-selected="false" value="连接观测" /></div>
<table width="100%" border="1" cellpadding="4" cellspacing="0" class="FormTable ts_pane ts_box" id="pane_share" role="tabpanel" aria-labelledby="tab_share">
<tr><th>共享本地局域网</th><td><label for="tailscale_advertise_routes"><input id="tailscale_advertise_routes" type="checkbox" disabled="disabled" /> <span id="lan_cidr">本机局域网</span></label>
<label class="ts_advanced" for="tailscale_custom_routes_enable"><input id="tailscale_custom_routes_enable" type="checkbox" disabled="disabled" /> 自定义网段</label>
<div class="ts_help">让 Tailnet 里的设备访问，需在管理控制台批准。</div>
<div id="custom_routes_editor" style="display:none;">
<div id="custom_routes_rows"></div>
<input id="custom_routes_add" class="button_gen" type="button" value="添加网段" disabled="disabled" /><div class="ts_help ts_inline">可填其他网段或单个地址，最多 32 条</div>
</div>
<div id="routes_effective_row" class="ts_help" style="display:none;">已宣告并生效：<span id="routes_effective" class="ts_value"></span></div>
<div id="routes_waiting_row" class="ts_help" style="display:none;">已宣告，还没生效：<span id="routes_waiting" class="ts_value"></span>。可能还没批准，或由其他设备承担。</div></td></tr>
<tr><th><label for="tailscale_accept_routes">接受远程路由</label></th><td><input id="tailscale_accept_routes" type="checkbox" disabled="disabled" />
<label class="ts_advanced" for="tailscale_accept_routes_lan"><input id="tailscale_accept_routes_lan" type="checkbox" checked="checked" disabled="disabled" /> 局域网设备也使用</label>
<div class="ts_help">访问其他设备共享的网段。各处局域网的网段不能相同。</div></td></tr>
<tr><th><label for="tailscale_exit_node">提供互联网出口</label></th><td><input id="tailscale_exit_node" type="checkbox" disabled="disabled" />
<div class="ts_help">让其他设备经这台路由器上网，需在管理控制台批准。</div></td></tr>
<tr><th><label for="tailscale_app_connector">提供应用连接器</label></th><td><input id="tailscale_app_connector" type="checkbox" disabled="disabled" />
<label class="ts_advanced" for="tailscale_app_connector_periodic"><input id="tailscale_app_connector_periodic" type="checkbox" disabled="disabled" /> 定期学习</label>
<div class="ts_help">让其他设备按域名经这台路由器访问网站，域名在管理控制台的 Apps 里设置。</div>
<div id="app_connector_status" class="ts_help ts_value" style="display:none;" aria-live="polite"></div></td></tr>
</table>
<table width="100%" border="1" cellpadding="4" cellspacing="0" class="FormTable ts_pane ts_box" id="pane_conn" role="tabpanel" aria-labelledby="tab_conn" style="display:none;">
<tr><th>直连协议</th><td><label for="tailscale_ipv4_enable"><input id="tailscale_ipv4_enable" type="checkbox" disabled="disabled" /> IPv4</label>
<label class="ts_advanced" for="tailscale_ipv6_enable"><input id="tailscale_ipv6_enable" type="checkbox" disabled="disabled" /> IPv6</label></td></tr>
<tr><th><label for="tailscale_port">UDP 端口</label></th><td><input id="tailscale_port" class="input_6_table" type="text" maxlength="5" inputmode="numeric" spellcheck="false" disabled="disabled" /><div class="ts_help ts_inline">直连用，1024–65535</div>
<div id="tailscale_port_hint" class="ts_notice ts_route_hint" aria-live="polite"></div></td></tr>
<tr><th><label for="tailscale_relay_enable">对等中继</label></th><td><input id="tailscale_relay_enable" type="checkbox" disabled="disabled" />
<label class="ts_advanced" for="tailscale_relay_port">端口 <input id="tailscale_relay_port" class="input_6_table" type="text" maxlength="5" inputmode="numeric" spellcheck="false" disabled="disabled" /></label>
<div id="tailscale_relay_port_hint" class="ts_notice ts_route_hint" aria-live="polite"></div>
<div class="ts_help">替无法直连的设备中转流量，需先在管理控制台授权。</div>
<div id="relay_status" class="ts_help ts_value" style="display:none;" aria-live="polite"></div></td></tr>
<tr><th><label for="tailscale_proxy_compat">透明代理兼容模式</label></th><td><input id="tailscale_proxy_compat" type="checkbox" checked="checked" disabled="disabled" />
<div class="ts_help">和 MC2 等透明代理插件一起用时保持开启。</div>
<div id="proxy_compat_state" class="ts_notice ts_route_hint" style="display:none;" aria-live="polite"></div></td></tr>
<tr><th><label for="tailscale_accept_dns">使用 Tailscale DNS</label></th><td><input id="tailscale_accept_dns" type="checkbox" disabled="disabled" />
<div class="ts_help">只影响路由器自己，用来解析 Tailnet 里的设备名。</div></td></tr>
<tr><th><label for="tailscale_watchdog_enable">自动恢复连接</label></th><td><input id="tailscale_watchdog_enable" type="checkbox" disabled="disabled" />
<div class="ts_help">服务异常时自动重启。上次恢复：<span id="watchdog_recovery">正在读取…</span></div></td></tr>
</table>
<table width="100%" border="1" cellpadding="4" cellspacing="0" class="FormTable ts_pane ts_box" id="pane_core" role="tabpanel" aria-labelledby="tab_core" style="display:none;">
<tr><th>当前核心</th><td id="core_current" class="ts_value">正在读取…</td></tr>
<tr><th>更新源版本</th><td id="core_latest" class="ts_value">暂无检查结果</td></tr>
<tr><th>核心操作</th><td class="ts_four"><input id="core_check" class="button_gen" type="button" value="检查更新" disabled="disabled" /><input id="core_update" class="button_gen" type="button" value="更新核心" disabled="disabled" /><input id="core_rollback" class="button_gen" type="button" value="回退上一核心" disabled="disabled" /><input id="core_cleanup" class="button_gen" type="button" value="清理旧版核心" disabled="disabled" />
<div id="core_rollback_target" class="ts_help" style="display:none;"></div></td></tr>
<tr><th><label for="core_keep_previous">更新时保留旧核心</label></th><td><input id="core_keep_previous" type="checkbox" checked="checked" disabled="disabled" /><span id="core_keep_notice" class="ts_notice ts_saving" role="status" aria-live="polite"></span>
<div class="ts_help">取消后，更新成功就删除旧核心，省空间但不能回退。</div></td></tr>
</table>
<table width="100%" border="1" cellpadding="4" cellspacing="0" class="FormTable ts_pane ts_box" id="pane_log" role="tabpanel" aria-labelledby="tab_log" style="display:none;">
<tr><th>检查</th><td class="ts_actions"><input id="run_status" class="button_gen" type="button" value="连接详情" disabled="disabled" /><input id="run_netcheck" class="button_gen" type="button" value="网络检查" disabled="disabled" /><input id="run_diagnostics" class="button_gen" type="button" value="生成诊断摘要" disabled="disabled" /></td></tr>
<tr><td colspan="2"><div class="ts_logtitle"><div id="log_title" class="ts_ib">还没有操作</div><span id="log_state"></span></div>
<textarea id="task_log" rows="16" readonly="readonly" wrap="off" spellcheck="false" aria-label="操作日志"></textarea>
<div id="log_notice" class="ts_help"></div>
<input id="log_retry" class="button_gen" type="button" value="重新读取日志" style="display:none;" /></td></tr>
</table>
<div id="pane_watch" class="ts_pane ts_box" role="tabpanel" aria-labelledby="tab_watch" style="display:none;">
<table width="100%" border="1" cellpadding="4" cellspacing="0" class="FormTable_table" id="peers"><thead><tr><th style="width:36%">设备</th><th style="width:24%">路径</th><th>接收</th><th>发送</th></tr></thead><tbody id="peers_body"></tbody></table>
<div id="peer_detail" style="display:none;"><div class="ts_peerline"><div id="peer_name"></div><div>延迟 <span id="peer_latency"></span></div><div>平均 <span id="peer_average"></span></div><div>丢包 <span id="peer_loss"></span></div>
<div class="ts_legend"><div class="ts_key" style="background:#338ced;"></div>接收<div class="ts_key" style="background:#e76624;"></div>发送</div></div>
<div id="peer_chart_box"><svg id="peer_chart" width="736" height="150" viewBox="0 0 736 150" role="img" aria-label="最近 60 秒的接收和发送速率"></svg><div id="peer_tip"></div></div></div>
<div id="peers_notice" class="SimpleNote ts_help" aria-live="polite"></div>
</div>
<div id="apply_bar" class="apply_gen"><input id="apply_settings" class="button_gen" type="button" value="应用设置" disabled="disabled" /><span id="settings_notice" class="ts_notice" aria-live="polite"></span>
<div class="ts_help">应用时会重启服务，连接中断约 10 秒。</div></div>
<div>&nbsp;</div>
</td></tr></table>
</td></tr></table></td><td width="10"></td>
</tr></table>
<div id="footer"></div>
</body></html>
