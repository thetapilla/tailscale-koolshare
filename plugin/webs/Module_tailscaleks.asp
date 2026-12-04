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
<script type="text/javascript" src="/res/tailscale3.js?v=3.6.0"></script>
<style type="text/css">
.FormTitle, .FormTable, .FormTable th, .FormTable td, .FormTable_table, .FormTable_table th, .FormTable_table td {
    font-size:14px; font-family:Roboto-Light,"Microsoft JhengHei",sans-serif;
}
.FormTable th { width:35%; }
.formfonttitle { font-size:18px; margin-left:5px; }
.SimpleNote { padding:5px; line-height:1.7; }
.ts_section { margin-top:12px; }
.ts_help { font-size:12px; color:#d4d8da; line-height:1.6; padding-top:4px; }
.ts_notice { color:#ffdc86; white-space:pre-wrap; overflow-wrap:break-word; line-height:1.6; }
.ts_saving { font-size:12px; margin-left:6px; }
.ts_value { white-space:pre-wrap; overflow-wrap:break-word; }
.ts_actions input { margin:3px 5px 3px 0; }
.ts_actions a { display:inline-block; margin:3px 5px 3px 0; }
.ts_badge { font-size:12px; color:#ddd; margin-left:8px; }
.ts_advanced { display:inline-block; margin-left:12px; }
.ts_route_row { margin:8px 0; }
.ts_route_input { box-sizing:border-box; width:calc(100% - 76px); min-width:180px; }
.ts_route_input::placeholder { color:#c4d0d4; opacity:1; }
.ts_route_delete { min-width:60px; width:60px; margin-left:6px; }
.ts_route_hint { font-size:12px; }
.ts_route_input[aria-invalid=true], #tailscale_port[aria-invalid=true], #tailscale_relay_port[aria-invalid=true] { border:1px solid #ffb95c; outline:1px solid #ffb95c; }
#return_btn { cursor:pointer; float:right; margin:0 10px; }
#task_log { box-sizing:border-box; width:100%; min-height:180px; resize:vertical; background:rgba(0,0,0,.25); color:#fff; border:1px solid #818181; padding:10px; font:12px/1.6 monospace; }
#task_panel { padding:12px; border:1px solid #818181; }
#job_state { font-weight:bold; }
#job_title { font-size:15px; font-weight:bold; }
#interfaces_body td { word-break:break-all; }
#tailscale_tcnets th { color:#f1f3f4; }
#app[skin=ASUSWRT] .ts_box { outline:none; }
#app[skin=ROG] .ts_box { outline:1px solid #91071f; }
#app[skin=TUF] .ts_box { outline:1px solid #ffa523; }
#app[skin=TS] .ts_box { outline:1px solid #2ed9c3; }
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
<img id="return_btn" onclick="reload_Soft_Center();" title="返回软件中心" alt="返回软件中心" src="/images/backprev.png" onmouseover="this.src='/images/backprevclick.png'" onmouseout="this.src='/images/backprev.png'" />
<div class="formfonttitle">Tailscale <span class="ts_badge">插件 <span id="plugin_version">正在读取…</span></span></div>
<div style="margin:10px 5px;" class="splitLine"></div>
<div class="SimpleNote">通过 Tailscale 将路由器加入您的专属网络（Tailnet）。</div>
<div id="connection_notice" class="SimpleNote ts_notice" role="status" aria-live="polite"></div>
<div id="tailscale_main" class="ts_box">
<table width="100%" border="1" cellpadding="4" cellspacing="0" class="FormTable">
<thead><tr><td colspan="2">连接与设置</td></tr></thead>
<tr><th><label for="tailscale_enable">启用 Tailscale</label></th><td>
<div class="switch_field" style="display:table-cell;">
<label for="tailscale_enable"><input id="tailscale_enable" class="switch" type="checkbox" style="display:none;" disabled="disabled" />
<div class="switch_container"><div class="switch_bar"></div><div class="switch_circle transition_style"><div></div></div></div></label></div>
</td></tr>
<tr><th>运行状态</th><td><span id="daemon_state">正在读取…</span></td></tr>
<tr><th>Tailnet 连接</th><td><span id="tailnet_state">正在读取…</span>
<a id="auth_link" class="ks_btn" style="display:none;margin-left:8px;" target="_blank" rel="noopener noreferrer">登录并授权</a></td></tr>
<tr id="health_row" style="display:none;"><th>连接提示</th><td><div id="health_messages" class="ts_value"></div></td></tr>
<tr><th>Tailscale 控制台</th><td><a class="ks_btn" href="https://login.tailscale.com/admin" target="_blank" rel="noopener noreferrer">打开管理控制台</a></td></tr>
<tr><th>连接检查</th><td class="ts_actions">
<input id="run_status" class="button_gen" type="button" value="连接详情" disabled="disabled" />
<input id="run_netcheck" class="button_gen" type="button" value="网络检查" disabled="disabled" />
<input id="run_diagnostics" class="button_gen" type="button" value="生成诊断摘要" disabled="disabled" />
</td></tr>
<tr><th>直连协议</th><td>
<label for="tailscale_ipv4_enable">IPv4</label> <input id="tailscale_ipv4_enable" type="checkbox" disabled="disabled" />
<label for="tailscale_ipv6_enable" style="margin-left:12px;">IPv6</label> <input id="tailscale_ipv6_enable" type="checkbox" disabled="disabled" />
<div class="ts_help">允许 Tailscale 通过所选协议进行直连通信，使用下面的 UDP 端口。关闭可能影响设备直连。</div></td></tr>
<tr><th><label for="tailscale_port">UDP 端口</label></th><td><input id="tailscale_port" class="input_6_table" type="text" maxlength="5" inputmode="numeric" spellcheck="false" disabled="disabled" />
<div id="tailscale_port_hint" class="ts_notice ts_route_hint" aria-live="polite"></div>
<div class="ts_help">Tailscale 收发直连数据用的端口，可填 1024–65535，默认 22893。已被其他程序占用的端口不能使用。</div></td></tr>
<tr><th><label for="tailscale_proxy_compat" title="Tailscale 1.98 起会把内核参数 src_valid_mark 设为 1，透明代理的 Tproxy 模式因此被内核丢包。开启后插件让这个参数保持 0。">透明代理兼容模式</label></th><td><input id="tailscale_proxy_compat" type="checkbox" checked="checked" disabled="disabled" />
<div class="ts_help">和 MC2 等透明代理插件一起使用时保持开启，否则这些插件的 Tproxy 模式会失效。需要 1.106 或更新的核心。</div>
<div id="proxy_compat_state" class="ts_help ts_value" aria-live="polite"></div></td></tr>
<tr><th><label for="tailscale_relay_enable">对等中继</label></th><td><input id="tailscale_relay_enable" type="checkbox" disabled="disabled" />
<div class="ts_help">让本机为 Tailnet 中无法直连的设备中转流量，通常比经 DERP 服务器中转更快。需要 1.86 或更新的核心，并在管理控制台的访问控制里授权。按上面勾选的「直连协议」放行。</div>
<div id="relay_status" class="ts_help ts_value" style="display:none;" aria-live="polite"></div></td></tr>
<tr><th><label for="tailscale_relay_port">中继端口</label></th><td><input id="tailscale_relay_port" class="input_6_table" type="text" maxlength="5" inputmode="numeric" spellcheck="false" disabled="disabled" />
<div id="tailscale_relay_port_hint" class="ts_notice ts_route_hint" aria-live="polite"></div>
<div class="ts_help">对等中继收发数据用的 UDP 端口，可填 1024–65535，默认 22913，不能与 UDP 端口相同。路由器没有公网 IP 时，要在上级路由器上转发这个端口。</div></td></tr>
<tr><th><label for="tailscale_advertise_routes">共享本地局域网</label></th><td><input id="tailscale_advertise_routes" type="checkbox" disabled="disabled" />
<label class="ts_advanced" for="tailscale_custom_routes_enable"><input id="tailscale_custom_routes_enable" type="checkbox" disabled="disabled" /> 高级：自定义网段</label>
<div class="ts_help">允许 Tailnet 中的其他设备访问本机局域网。启用后，需在管理控制台批准此子网路由。</div>
<div id="custom_routes_editor" style="display:none;">
<div id="custom_routes_rows"></div>
<input id="custom_routes_add" class="button_gen" type="button" value="添加网段" disabled="disabled" />
<div class="ts_help">向 Tailnet 宣告额外的网段，例如其他 VLAN，或需要经本机访问的单个地址。每条都需要在管理控制台批准。多台路由器的局域网网段相同时，不要同时共享局域网。不支持 0.0.0.0/0，请使用「提供互联网出口」。</div>
<div class="ts_help">最多 32 条。自定义网段可独立启用；关闭后保留列表，仍由局域网共享或应用连接器负责的条目会继续宣告。</div>
</div>
<div id="routes_status" class="ts_help" style="display:none;">
<div>已宣告：<span id="routes_advertised" class="ts_value"></span></div>
<div>列表可能包含应用连接器自动加入的地址。</div>
<div>本机主路由：<span id="routes_primary" class="ts_value"></span></div>
<div>本机主路由表示当前由本机承担的网段。批准状态请在管理控制台查看。</div>
</div></td></tr>
<tr><th><label for="tailscale_accept_routes">接受远程路由</label></th><td><input id="tailscale_accept_routes" type="checkbox" disabled="disabled" />
<label class="ts_advanced" for="tailscale_accept_routes_lan"><input id="tailscale_accept_routes_lan" type="checkbox" checked="checked" disabled="disabled" /> 局域网设备也使用</label>
<div class="ts_help">使用 Tailnet 中其他设备宣告的网段，包括它们共享的局域网和应用连接器学到的地址。各处局域网应使用不同网段，避免路由冲突。</div>
<div class="ts_help">勾选「局域网设备也使用」时，局域网设备也能经本机访问这些网段，对方看到的来源是本机；固件不支持 IPv6 地址转换时，IPv6 网段除外。取消后只有本机使用，局域网设备访问这些网段时不经过 Tailnet。</div></td></tr>
<tr><th><label for="tailscale_accept_dns">使用 Tailscale DNS</label></th><td><input id="tailscale_accept_dns" type="checkbox" disabled="disabled" />
<div class="ts_help">开启后，路由器自身的域名解析经过 Tailscale，可解析 Tailnet 设备名；局域网设备的解析不受影响。默认关闭，此时使用固件的 DNS 设置。</div></td></tr>
<tr><th><label for="tailscale_exit_node">提供互联网出口</label></th><td><input id="tailscale_exit_node" type="checkbox" disabled="disabled" />
<div class="ts_help">允许其他设备通过此路由器访问互联网。需先在管理控制台批准，再由其他设备选择此出口节点。</div></td></tr>
<tr><th><label for="tailscale_app_connector">提供应用连接器</label></th><td><input id="tailscale_app_connector" type="checkbox" disabled="disabled" />
<label class="ts_advanced" for="tailscale_app_connector_periodic"><input id="tailscale_app_connector_periodic" type="checkbox" disabled="disabled" /> 定期学习</label>
<div class="ts_help">让 Tailnet 中的设备按域名经本机访问互联网。域名在管理控制台的 Apps 中配置；本机需带有应用指定的标签，并为该标签设置自动批准。只在需要作为出口的那台路由器上开启。</div>
<div class="ts_help">本机只从经过它的 DNS 查询中学习地址，再对 Tailnet 宣告。开启 Tailscale DNS 的设备查询这些域名时会经过本机；没开 Tailscale DNS 的设备和没装 Tailscale 的局域网设备自己解析域名，拿到的地址不一定已被学到。</div>
<div class="ts_help">勾选「定期学习」后，本机每 30 分钟自己查询一次分配的域名，域名换了地址也能学到。本机查到的地址可能与其他设备查到的不同；通配域名无法这样学习。</div>
<div id="app_connector_migration" class="ts_help" style="display:none;">服务启动后才能读取并更改此选项；本次应用会保留原设置。</div>
<div id="app_connector_status" class="ts_help ts_value" style="display:none;" aria-live="polite"></div></td></tr>
<tr><th><label for="tailscale_watchdog_enable">自动恢复连接</label></th><td><input id="tailscale_watchdog_enable" type="checkbox" disabled="disabled" />
<div class="ts_help">检测服务异常，并在满足恢复条件时尝试重启。关闭 Tailscale 后不会自动启动。</div>
<div id="watchdog_state" class="ts_help"></div>
<div class="ts_help">状态监测：<span id="monitoring_state">正在读取…</span></div>
<div class="ts_help">最近恢复尝试：<span id="watchdog_recovery">正在读取…</span></div></td></tr>
</table></div>
<div class="apply_gen ts_actions"><input id="apply_settings" class="button_gen" type="button" value="应用设置" disabled="disabled" />
<span id="settings_notice" class="ts_notice" aria-live="polite"></span></div>
<div class="SimpleNote ts_help">调整启用状态和其他选项后，点击“应用设置”统一生效。应用设置、更新或回退核心可能短暂中断 Tailscale 连接。</div>
<div id="tailscale_core" class="ts_box ts_section">
<table width="100%" border="1" cellpadding="4" cellspacing="0" class="FormTable">
<thead><tr><td colspan="2">核心管理</td></tr></thead>
<tr><th>当前核心</th><td id="core_current" class="ts_value">正在读取…</td></tr>
<tr><th>更新源版本</th><td id="core_latest" class="ts_value">暂无检查结果</td></tr>
<tr><th>核心操作</th><td class="ts_actions">
<input id="core_check" class="button_gen" type="button" value="检查更新" disabled="disabled" />
<input id="core_update" class="button_gen" type="button" value="更新核心" disabled="disabled" />
<input id="core_rollback" class="button_gen" type="button" value="回退上一核心" disabled="disabled" />
<input id="core_cleanup" class="button_gen" type="button" value="清理旧版核心" disabled="disabled" />
<div id="core_rollback_target" class="ts_help" style="display:none;"></div>
<div class="ts_help">先检查更新，再安装更新源提供的核心。保留有上一版本时，可手动回退。</div>
</td></tr>
<tr><th><label for="core_keep_previous">更新时保留旧核心</label></th><td><input id="core_keep_previous" type="checkbox" checked="checked" disabled="disabled" /><span id="core_keep_notice" class="ts_notice ts_saving" role="status" aria-live="polite"></span>
<div class="ts_help">勾选时，更新后保留被替换的核心，可用「回退上一核心」换回。取消勾选可节省存储空间：更新成功后删除旧核心，之后无法回退。改动后立即保存，不需要点「应用设置」。</div>
<div class="ts_help">「清理旧版核心」会立即删除当前核心以外的所有核心。</div></td></tr></table></div>
<div id="task_panel" class="ts_box ts_section" style="display:none;" role="region" aria-label="操作进度">
<div><span id="job_title"></span><span class="ts_badge">任务 <span id="job_id"></span></span></div>
<div id="job_state" class="SimpleNote" role="status" aria-live="polite"></div>
<div id="job_message" class="SimpleNote ts_value"></div>
<div class="ts_actions"><input id="job_resume" class="button_gen" type="button" value="继续查询进度" style="display:none;" /></div>
<label for="task_log" class="ts_help">操作日志</label>
<textarea id="task_log" rows="10" readonly="readonly" wrap="off" spellcheck="false"></textarea>
<div id="log_notice" class="ts_help"></div>
<input id="log_retry" class="button_gen" type="button" value="重新读取日志" style="display:none;" />
</div>
<div id="tailscale_tcnets" class="ts_box ts_section">
<table width="100%" border="1" cellpadding="4" cellspacing="0" class="FormTable_table">
<thead><tr><td colspan="4">Tailscale 网络接口</td></tr>
<tr><th>接口</th><th>IP 地址</th><th>累计接收（字节）</th><th>累计发送（字节）</th></tr></thead>
<tbody id="interfaces_body"></tbody></table>
<div id="interfaces_notice" class="SimpleNote ts_help">正在读取…</div></div>
<div>&nbsp;</div>
</td></tr></table>
</td></tr></table></td><td width="10"></td>
</tr></table>
<div id="footer"></div>
</body></html>
