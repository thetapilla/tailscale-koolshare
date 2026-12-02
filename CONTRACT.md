# 架构与接口约定

本文写给维护后台、前端、构建工具，或做第三方集成的开发者。用户操作见[使用指南](docs/USER-GUIDE.md)，发布流程见[构建与发布](docs/BUILD.md)。

| 信息 | 以哪里为准 |
| --- | --- |
| 插件版本 | [VERSION](VERSION) |
| 预装核心的版本 | [tools/bundled_core.json](tools/bundled_core.json) |
| 核心的编译选项和对官方源码的改动 | [tools/core_recipe.json](tools/core_recipe.json) |
| 核心的精确源码和工具链 | 对应核心发布的依赖锁 |

## 组件与运行环境

| 组件 | 职责 |
| --- | --- |
| `tailscale_lib.sh` | 后台库，以路由器的 BusyBox ash 为目标，负责生命周期、操作锁、配置、任务、防火墙和自动恢复。 |
| `tailscale_core_lib.sh` | 管理核心版本和持久化的更新事务。 |
| `tsks-helper` | Go 辅助程序，负责有时间或大小上限的本地操作、签名校验和安全解包。 |
| 插件页面 | 原生的软件中心页面，经 httpdb 调用脚本，用结构化的任务结果显示操作进度。 |

安装器与运行时后台共用生命周期锁，防止应用设置、切换核心和安装同时修改状态。

## 目录与文件

默认根目录为 `/koolshare`。测试可以设置 `TSKS_ROOT`、`TSKS_RUN`、`TSKS_WEB`、`TSKS_PROC` 和 `TSKS_SYSFS`，指向隔离的目录。

| 名称 | 默认路径与约定 |
| --- | --- |
| 插件数据 | `/koolshare/tailscale`，下文记为 `DATA` |
| 核心版本 | `DATA/cores/<version>-<build>-<arch>/` |
| 核心指针 | `DATA/current`、`DATA/previous`，是指向 `cores/...` 的相对符号链接 |
| 设备身份 | `/koolshare/configs/tailscale/tailscaled.state`，生命周期操作保留这个文件 |
| 恢复次数记录 | `/koolshare/configs/tailscale/watchdog-ledger` |
| 运行目录 | `/tmp/tailscale3`，下文记为 `RUN` |
| LocalAPI socket | `RUN/tailscaled.sock` |
| 生命周期锁 | `RUN/operation.lock`，使用非阻塞的 `flock`；固件发起的生命周期请求每秒重试一次 |
| 辅助程序 | `/koolshare/bin/tsks-helper` |
| 发布公钥 | `DATA/release.pub` |
| 前端 | `/koolshare/webs/Module_tailscaleks.asp` 和 `/koolshare/res/tailscale3.js` |
| 软件中心模块名 | `tailscaleks`；登记键为 `softcenter_module_tailscaleks_<字段>` |
| 公开任务结果 | `/tmp/upload/tailscale3_<job-id>.json` 和 `.log`，浏览器经 `/_temp/` 读取 |

每个核心目录包含 `tailscale.combined`、`descriptor.json`，以及名为 `tailscale` 和 `tailscaled` 的相对入口链接。公开任务目录只存放状态和脱敏后的日志；身份文件、核心事务快照和密钥放在私有目录。

## 请求与任务协议

- httpdb 把请求 ID 放在脚本的 `$1`，方法参数从 `$2` 开始。生命周期和核心方法也支持在命令行直接调用，这时动作放在 `$1`。
- 前端的请求 ID 限定在 `1` 到 `99999999`，到上限后从 `1` 重新开始，以免软件中心拒绝九位的 ID。
- 后端校验任务 ID 时接受最多 15 位十进制数字，用于查询已有任务；恢复任务时仍生成新的、不超过八位的传输 ID。

| 方法 | 参数 | 用途 |
| --- | --- | --- |
| `tailscale_config` | `web_submit`、`start`、`stop`、`restart`、`start_nat` | 配置及服务生命周期 |
| `tailscale_fettle` | 无 | 结构化状态 |
| `tailscale_status` | 无 | 连接详情任务 |
| `tailscale_tsnets` | `1` | 接口地址与流量 |
| `tailscale_ncheck` | 无 | 网络检查任务 |
| `tailscale_core` | `check`、`update [0\|1]`、`rollback`、`cleanup`、`keep 0\|1` | 核心管理任务；`keep` 只保存旧核心保留选择 |
| `tailscale_job` | 任务 ID | 查询已有任务 |
| `tailscale_diagnostics` | 无 | 诊断摘要任务 |

异步操作取得锁并创建任务后返回：

```json
{"accepted":true,"job_id":"12345"}
```

锁冲突返回 `{"accepted":false,"error":"busy"}`。响应丢失时，前端先按原任务 ID 查询结果，避免重复提交变更。

### 固件发起的请求

固件的 WAN 和 NAT 钩子各自在后台运行，可能同时进入插件，失败后也没有调用方重试。因此：

- 不带请求 ID 的 `start`、`stop`、`restart` 在锁被占用时每秒重试取锁，最长 120 秒，取得锁后记录等了多久；超时返回 `busy` 并写入固件系统日志。带请求 ID 的页面请求仍立即返回 `busy`。
- `start_nat` 不等待，而是留下 `RUN/nat-pending`，由下一次每分钟维护补做。
- 固件发起的生命周期请求最终失败时，包括因未完成的核心事务没能恢复而没有执行的情况，以 `tailscale-plugin` 标签写入固件系统日志，路由器重启后仍可排查。

### 回复编码

脚本的回复统一经过 `ts_reply`，回调为 `POST /_resp/<请求 ID>`。软件中心的 httpdb 会把回调正文原样放进外层 JSON 的一个字符串字段，所以正文回传前必须先做 JSON 字符串转义，再去掉结果最外层的引号。转义由辅助程序完成，curl 以二进制正文发送，换行、反斜杠和 Unicode 的编码都保持不变。

浏览器先解析 HTTP 响应，再把 `response.result` 字符串解析为插件结果；前端也接受对象形式的结果。`GET /_api/tailscale_` 直接返回配置对象数组，不经过脚本回调。在命令行直接调用、没有请求 ID 时，`ts_reply` 把原始的插件 JSON 写到标准输出。

### 任务记录

任务 JSON 以原子方式写入，字段如下：

| 字段 | 含义 |
| --- | --- |
| `schema` | 协议版本，当前为 `1` |
| `id` | 十进制任务 ID 字符串 |
| `state` | `running`、`success`、`failed` 或 `rolled_back` |
| `phase` | 当前执行阶段 |
| `message` | 可以显示的结果或进度信息 |
| `updated_at` | Unix 时间戳 |

查不到任务时，查询接口返回 `state: "unknown"`。后台会尝试取得操作锁，在锁内再查一次；确认任务仍不存在、也没有正在执行的操作，才返回 `operation_busy: false`。客户端核对任务 ID 后停止跟踪这条失效记录，重新读取设置和状态；它不把任务缺失当作成功，也不自动重发变更。`operation_busy` 为 `true` 或缺失时继续跟踪。日志只作为独立文本显示，不用来判断成功或失败。

插件写的每条日志都追加到 `RUN/events.log`，即插件事件，超过 32 KiB 时保留最后 16 KiB；有任务 ID 时同时写进这个任务的日志。每分钟维护、定期学习等没有页面任务的后台操作，只写插件事件。诊断摘要列出最近 20 条插件事件、IPv4 和 IPv6 优先级 5200–5299 的策略路由规则，以及近期的服务日志；摘要本身只写进它的任务日志，不算插件事件。

### 状态与接口

`tailscale_fettle` 返回的状态：

- 字段：`schema`、`enabled`、`plugin_version`、`core_version`、`core_version_long`、`backend_state`、`online`、`health_codes`、`health_messages`、`auth_url`、`monitoring_available`、`routes`，以及 `watchdog` 和 `core` 两个对象。`online` 可以是布尔值或 `null`。读取状态出错时可以附带 `error`。
- `core_version`：用于展示和与发布版本比较的版本号；LocalAPI 不可用时取已安装描述符中的版本。`core_version_long`：daemon 上报的完整版本字符串，用于诊断；还没取得 LocalAPI 版本时为空字符串。版本规范化规则见[辅助程序接口](#辅助程序接口)。
- `watchdog`：`enabled`、`last_recovery`、`count_24h`；恢复记录表示的是尝试次数。
- `core`：`installed`、`available`、`can_rollback`、`installed_build`、`available_build`、`update_available`、`previous`、`previous_build`、`can_cleanup`、`keep_previous`、`arch`。
  - 构建号来自对应的描述符，可以是 `rN`、`legacy` 或空字符串。页面只在运行版本与已安装版本相符时，才附上已安装的构建号。
  - `update_available` 只在有有效的更新结果、且目标 `cores/<version>-<build>-<arch>` 与当前指针不同时为 `true`，与更新事务判断目标的方式一致。
  - `can_cleanup` 表示核心目录里有当前核心以外的条目。
  - `keep_previous` 是保存的旧核心保留选择，未设置或值无效时为 `true`。
  - `arch` 是已安装描述符中的架构 `arm` 或 `arm64`，读不到或不是这两个值时为空字符串。页面据此注明 32 位或 64 位。
- `routes`：`{"advertised": [], "primary": []}`。辅助程序从偏好的 `AdvertiseRoutes` 和状态的 `Self.PrimaryRoutes` 读取，过滤非法前缀、主机位和默认路由，规范化并去重。`primary` 表示控制面选定由本机承担的网段，某个网段不在其中不等于未批准。

接口流量的响应为 `{"interfaces":[{"if":"tailscale0","ip":"...","rx":0,"tx":0}]}`，`rx`、`tx` 是字节数。连接详情任务通过有时间上限的 CLI 调用生成状态文本，经日志脱敏后显示。

## 配置提交

前端用 `GET /_api/tailscale_` 读取配置。所有选项、网段列表和端口都先改页面草稿，点「应用设置」才提交：调用 `tailscale_config`，参数为 `["web_submit", "<十二位配置快照>", "<编码后的网段列表>"]`，端口改动时再加第 4 个参数 `"<端口>"`。请求的 `fields` 保持为空对象。

### 配置快照

快照匹配 `^[01]{12}$`，各位依次对应：

1. `tailscale_enable`
2. `tailscale_ipv4_enable`
3. `tailscale_ipv6_enable`
4. `tailscale_advertise_routes`
5. `tailscale_accept_routes`
6. `tailscale_exit_node`
7. `tailscale_watchdog_enable`
8. `tailscale_accept_dns`（默认 `0`）
9. `tailscale_custom_routes_enable`（默认 `0`）
10. `tailscale_app_connector`（未设置时沿用核心当前的值）
11. `tailscale_accept_routes_lan`：局域网设备是否也使用远程路由（默认 `1`），见[局域网设备与远程路由](#局域网设备与远程路由)
12. `tailscale_app_connector_periodic`：连接器的定期学习（默认 `0`），见[宣告列表归属](#宣告列表归属)

### 网段列表

- `tailscale_custom_routes` 保存规范 CIDR 的逗号分隔明文，默认为空；关闭自定义开关时保留列表。列表最多 32 项、2048 个 UTF-8 字节。
- 线上的第三个参数是 `b64.` 加上无填充 base64url 编码的 UTF-8 列表，空列表为 `b64.`。真实固件的 httpdb 会丢弃空参数，所以不能直接传空字符串。最长的合法输入（32 条 IPv6）已经过实际传输验证。
- 部分固件会把过长的编码请求拒绝为 `result: -6`。前端把它显示为明确的拒绝，保留草稿并解锁，不去查询并不存在的任务。

### UDP 端口

- `tailscale_port` 保存 tailscaled 的 `--port`，即 WireGuard 和直连收发外层 UDP 数据的端口。合法值是 1024–65535 的十进制数，不带符号、空白和前导零。未设置时为 22893：它在 Linux 临时端口段（32768–60999）以下，服务启动时不会被其他程序的临时连接占着。值无效时按设置无效处理，服务不启动。
- 安装器在这个键为空时写入 22893，全新安装、升级和从原版迁移都是。
- 页面只在端口改动时发送它；不带端口的提交保持原值，另一个页面期间改过的端口不会被覆盖回去。
- tailscaled 遇到被占用的端口不会报错，而是改用随机端口，这时「直连协议」的规则管不到它。所以端口有变化时，后台取锁后先用辅助程序的 `udp-free` 检查新端口：被占用，或检查没有给出明确结果时，任务失败，不写入任何设置。端口没变化时不检查，它正被本机服务占用。
- 服务启动前也检查一次。tailscaled 的 IPv4 和 IPv6 分别绑定，某个地址族的端口被占时，只有这个地址族改用随机端口。被占用时写一条插件事件，并把端口和被占的地址族记在 `RUN/port-taken`：在下次启动或停止之前，「直连协议」不在这些地址族上对这个端口加拦截规则。这时 tailscaled 不在这个端口上，规则只会拦到占用它的程序。

### 旧格式与校验

- 十二位、十位和九位快照必须带编码后的列表，之后可以再带端口。十位快照只更新前十个开关和列表；九位快照只更新前九个开关和列表，保留连接器键。没有更新的键保持原值。
- 七位快照只能带快照这一个参数，只更新原来的七个开关，其余键保持原值。
- 不带快照的旧式 `web_submit` 仍然兼容。
- 快照、列表和端口在受理前同步校验，失败时不创建任务、不写 DBus：快照格式或参数个数不对返回 `{"accepted":false,"error":"invalid_config_snapshot"}`；列表校验失败返回 `{"accepted":false,"error":"invalid_custom_routes","detail":"序号 条目：原因"}`；端口不合法返回 `{"accepted":false,"error":"invalid_port"}`。

### 应用与失败恢复

- 后台取得生命周期锁后才应用配置。
- 备份和恢复包括网段列表字符串；恢复时空值表示删除对应的键。字符串保存在单独的私有文件里，按实际的 DBus 协议只去掉一个记录结尾的换行。
- 提交带端口时，备份和恢复也包括 `tailscale_port`，原值无效也照原样恢复。
- 连接器新键原本不存在、而十位或十二位提交已经改动了核心时，失败恢复会把写入前读到的核心开关保存为迁移值。这样无论原服务处于停用状态，还是到了下次启动，都不会沿用失败操作的新值。
- 正常恢复会重新校验。旧值本来就已损坏时，允许合法的新提交修复它；新提交失败时，只把这份不可信的数据原样恢复并明确告警，启动时仍拒绝使用它。
- 网段列表的值从不作为 Shell 源码执行。
- 查询和核心更新请求不带 DBus 写入字段。

### 页面草稿

- 前端按任务 ID 保存方法、操作意图、目标启用状态、配置快照、明文网段草稿和改动过的端口，刷新页面后继续查询同一个任务。
- 判断草稿有没有改动时，比较十二位快照、网段列表和端口。端口未设置时，页面按 22893 显示；显示的端口不合法时，包括路由器上保存的值本身不合法，页面提示范围，不提交。失败的任务恢复草稿时，带端口的恢复端口，不带的读取路由器上的值。旧的七位草稿只恢复前七个开关；旧的九位、十位草稿恢复对应数量的开关和列表。其余字段取当前配置。
- `tailscale_accept_routes_lan` 未设置时，页面按开启显示，与后台默认值一致。两个子项只在对应的开关勾选时可以修改；开关取消后，子项的值照常提交。
- 连接器键还没迁移时，页面优先采用已读到的核心开关；核心也读不到时，这一项保持待迁移状态，提交九位快照来保留它。这时排在它后面的两个子项也不能修改。
- 提交和执行期间显示进度，失败后保留草稿；网段错误的详情以文本显示，并定位到对应的行。
- 应用设置引起的生命周期变化，以及已进入 `switching` 阶段的核心任务，显示过渡状态，暂不显示预期中的 `local_api_unavailable`；HTTP 请求错误、配置错误、任务失败或结果长期无法确认时照常提示。诊断、更新检查和下载阶段不使用过渡状态。

### 网段与防火墙

- IPv4/IPv6 开关控制外层 UDP 端口（`tailscale_port`）的防火墙规则。
- 插件负责的非默认条目，由启用的本机 LAN 网段和启用的自定义列表按顺序合并、去重；两者都关闭时这部分为空。LAN 加 32 个不同的自定义网段最多合并为 33 条。出口节点的默认路由由单独的选项控制。
- Tailscale 自身的 netfilter 保持启用；自定义网段沿用现有的转发和 NAT 路径。插件的 NAT 链放在已有的 Fullcone 等 POSTROUTING 钩子之后。

### 局域网设备与远程路由

| 术语 | 含义 |
| --- | --- |
| 远程路由 | 本机接受的、其他设备宣告的网段，包括子网路由和应用连接器加入的地址；由 `--accept-routes` 控制，页面名为「接受远程路由」 |
| 局域网 | 固件 LAN 设置对应的接口 `lan_ifname`（通常是 `br0`）和它的子网，不含访客网络 |
| 表 52 | tailscaled 的路由表；优先级 5270 的规则让流量查这张表，转发的局域网流量也不例外 |
| 来源改写 | 把局域网设备进入隧道的连接改写为本机的 Tailscale 地址 |

对端的 WireGuard 只接受两类来源：发送方的 Tailscale 地址，以及发送方已获批准的网段。局域网设备的地址一般两者都不是，不改写就会在对端被丢弃。

- 插件始终改写局域网进入隧道的流量。IPv4 是 nat 表 `TSKS_POSTROUTING` 里的 `-s <LAN 子网> -o tailscale0 -j MASQUERADE`。IPv6 没有固件设置可读，取 LAN 接口当前的全局地址，每个地址连同前缀长度写一条同样的规则，放在 ip6tables 的 nat 表。地址最多 8 个，去重，排除 `fd7a:115c:a1e0::/48` 和格式不对的项；列表记在 `RUN/firewall-lan6`，IPv6 改写全部完成时另建 `RUN/firewall-nat6`。内核没有 IPv6 NAT 表时跳过 IPv6 改写。读不到 LAN 接口的地址时，按 IPv6 改写没有完成处理，列表记为 `unknown`，之后读到地址的那一分钟重新应用。IPv6 改写失败时，用 `ip6tables -t nat -S POSTROUTING` 判断原因：退出码 3 表示内核没有这张表，不再重试；其他失败（例如防火墙正忙）由每分钟维护重试。
- 以下情况，插件为局域网接口加一套策略路由，让局域网流量跳过表 52，Tailnet 地址除外：
  - 「接受远程路由」开启且 `tailscale_accept_routes_lan` 为 `0`：IPv4 和 IPv6 各一套；
  - 「接受远程路由」开启，而 IPv6 改写没有全部完成：只加 IPv6 的一套。

| 优先级 | 规则（按 `ip rule show` 的写法） | 作用 |
| --- | --- | --- |
| 5268 | `to <Tailnet 地址段> iif <LAN 接口> goto 5270` | 去往 Tailnet 地址的流量转到 5270，照常查表 52 |
| 5269 | `iif <LAN 接口> goto 5271` | 其余局域网流量越过 5270，即 tailscaled 查表 52 的那一条 |
| 5271 | `nop` | 跳转目标；之后按原有规则继续选路 |

- Tailnet 地址段：IPv4 为 `100.64.0.0/10`，IPv6 为 `fd7a:115c:a1e0::/48`。
- 被越过的只有两次跳转之间的规则：去往 Tailnet 地址的流量从 5268 转到 5270，越过 5268 上排在插件规则之后的规则和 5269 的规则；其余局域网流量从 5269 转到 5271，越过 5269 上排在插件跳转之后的规则和 5270 的规则。tailscaled 的规则在 5210、5230、5250 和 5270，按它的说明，中间的编号留给管理员插入自己的规则。其他程序的策略路由，例如 VPN Director，用的是别的编号，照常生效；5270 是 tailscaled 的优先级，其他程序不应使用。
- 只有完整写法与上表相同的规则才算插件的。规则里没有表号，给表 52 起了名字也不影响识别。
- 删除时写全上表的条件。内核删除第一条具备这些条件的规则，不比较请求里没写的条件（例如 fwmark）和跳转目标。所以，如果同一优先级上有其他程序的规则同样具备这些条件、并且排在插件的规则前面，插件不删除，记为失败：否则被删的会是那条规则。跳转因此留下时，它依赖的例外和跳转目标也一起留下。读列表之后、删除之前，如果其他程序恰好删掉了插件的规则，删除请求仍会落到排在后面的同条件规则上；插件无法排除这个时间窗。
- 添加时内核回复规则已存在（EEXIST），算添加失败。内核判断重复时不比较跳转目标，也不比较请求里没写的来源和目标，所以这只说明有其他程序的规则占着同样的条件；插件的规则在不在，读列表时已经知道。
- 每次应用插件规则时，先读 `ip rule show`，与需要的规则比较：多余的删除，先删跳转；缺少的补上，最后加跳转；已有的保持不动；同一条有多份时只留一份。加规则失败时撤掉跳转，撤之前重新读一次列表，只删仍在的跳转，不会对已删的规则再发一次删除请求。读不到规则列表时不做改动，记为失败：之前的设置留下的规则可能还要删。内核不支持这个地址族的策略路由时（列表命令报 not supported），这个地址族用不到任何规则，算成功。失败只写日志，本次应用照常完成，由每分钟维护重试（见[防火墙规则维护](#防火墙规则维护)）。成功后把这次就位的规则按地址族记在 `RUN/firewall-rules`，供每分钟维护比较；记的是应有的规则，而不是之后再读的列表，所以刚应用完就被其他程序改动，也能在下一分钟发现。
- 5268、5269、5271 在 5200–5299 之内。这个范围内的规则被删除时，tailscaled 会重新添加它自己的规则，并记一行日志 `somebody (likely systemd-networkd) deleted ip rules; restoring Tailscale's`；插件的规则不受影响。插件只在规则需要变化时删除；更改设置和停止服务时 daemon 已经先停下，不会记这行日志，只有 daemon 运行期间删除才会，例如 IPv6 改写由不可用变为可用。
- 启动时，如果子项关闭，先加好这两套规则，再启动 daemon。这样 daemon 装好远程路由时，规则已经在了。
- 停止服务或关闭插件时删除这些规则。读不到列表时规则先留下，下次应用时再处理。卸载时停止服务之后再试一次，仍然删不掉就提示，规则留到路由器重启；这时 tailscaled 已停止，5270 没有规则，这些规则不再改变流量的去向。
- 只匹配局域网接口和 `-o tailscale0`，不碰 WAN 出口和局域网内的回环：Fullcone 插件按流量能否到达它的规则判断运行状态，这些规则不影响它的判断；Loopback 插件在 PREROUTING 把连接改写到本机，本机地址先由 local 表处理，不经过表 52。
- 「直连协议」只在本机的 `INPUT`、`OUTPUT` 里拦截外层 UDP 端口，不碰转发的局域网流量。局域网设备访问 Tailnet 地址和远程路由时，经过的规则只取决于「接受远程路由」和它的子项，与勾选了哪种直连协议无关；外层连接改走另一种协议或 DERP 中继。
- 子项关闭时，对端网段里的设备主动连入本机局域网、且对端没有改写来源时，局域网设备的回应也会跳过表 52，连接不通。两地局域网要互访时应保持子项开启。

## 防火墙规则维护

| 术语 | 含义 |
| --- | --- |
| 固件重建 | 固件用 `iptables-restore` 整表替换 filter 或 nat 表，表里原有的规则和自定义链全部消失 |
| NAT 事件 | 固件应用 nat 表后调用的 `start_nat`；在同一轮重建中，它可能在 filter 表被替换之前就运行 |
| 插件规则 | 插件创建的 `TSKS_*` 链，以及它们在内置链上的跳转 |
| daemon 规则 | tailscaled 创建的 `ts-input`、`ts-forward`、`ts-postrouting` 链及跳转；tailscaled 只在首次配置路由时安装，被清除后不会重装 |
| 规则列表 | `iptables -t filter -S` 与 `iptables -t nat -S` 的成功输出 |

插件以规则列表为准判断规则在不在，不依赖事件的先后顺序。列表命令失败或超时视为未知，这一轮不做判断。只检查 IPv4：固件在同一轮重建中也会处理 IPv6 的 filter 表，重新应用时两个地址族一起处理。固件不重建 IPv6 的 nat 表，但其他程序可能单独替换它，所以 IPv6 改写已经建立（有 `RUN/firewall-nat6`）时，另外读 `ip6tables -t nat -S POSTROUTING`，检查到 `TSKS_POSTROUTING` 的跳转；这条命令失败同样视为未知。

每分钟维护在取得状态采样后读取规则列表：

- daemon 规则的三个跳转（`INPUT`→`ts-input`、`FORWARD`→`ts-forward`、nat 表的 `POSTROUTING`→`ts-postrouting`）任一缺失，且后端状态为 `Running`、主 WAN 已连接时，以自动启动的方式重启服务，由 tailscaled 重新安装。重启沿用持久化的连接意图，不消耗自动恢复的限额，也不受自动恢复开关影响。
- 其他后端状态下 tailscaled 还没安装规则，不算丢失。WAN 未连接时重启会让 daemon 失去网络映射，所以推迟。
- `RUN/netfilter-repairs` 记录连续重启的次数：
  - 看到三个跳转都在时清零；
  - 取得操作锁的 `start`、`stop`、`restart`、`web_submit` 和 `start_nat` 也会清零；
  - 因锁被占用而推迟的 NAT 事件，补做时清零一次；
  - 达到 3 次后停止重启，并记录一次日志；
  - 每次重启前先写入并读回计数，无法记录时不重启。

插件规则在以下任一情况下重新应用：Tailscale 地址与上次成功应用时不同；存在 `RUN/nat-pending`；规则列表中缺少插件的跳转；LAN 接口的 IPv6 地址列表与 `RUN/firewall-lan6` 不同；某个地址族的局域网策略路由与 `RUN/firewall-rules` 记录的不同。后四种情况不要求已经取得 Tailscale 地址。IPv6 前缀可能在 WAN 的 NAT 事件之后才下发到 LAN，所以由每分钟维护跟进。读不到地址时视为未知，不算不同；读不到某个地址族的策略路由时，这个地址族视为未知，另一个照常比较。固件重建不碰策略路由，但其他程序可能删除或改动它。

一次应用中，局域网策略路由设置失败、或 IPv6 改写因可能消失的原因失败时，插件在 `RUN/firewall-retry` 记下已重试的次数，之后每分钟重新应用一次，每次应用后的失败最多重试 3 次。应用时第一次失败写一次日志，两种失败各有一条，重试不再重复；重试成功时写一次「已补上之前未能设置的防火墙规则」。

把插件链挂到 `POSTROUTING` 最后时，插件先删掉已有的跳转再追加。删除最多 16 次：其他程序一直把跳转加回来时，这次应用记为失败，不会一直占着操作锁。

`start_nat` 只重新应用插件规则，从不重启服务。固件在一轮重建中可能多次触发 NAT 事件，事件还可能早于 filter 表被替换；如果每次都重启，会在规则仍被清除的期间就把重启次数用完。daemon 规则交给随后的每分钟维护恢复。新的一轮重建可以解释新的丢失，所以 `start_nat` 会把 `RUN/netfilter-repairs` 清零。

## 宣告列表归属

| 术语 | 含义 |
| --- | --- |
| 连接器 | tailscaled 内置的 App Connector 功能 |
| 域名清单 | 管理控制台分配给本机标签的应用域名 |
| 学习记录 | 连接器记录的域名与地址的对应关系；能否持久保存取决于控制面的 `AppCStoreRoutes` |
| 宣告列表 | `Prefs.AdvertiseRoutes`，包括出口默认条目、LAN、自定义网段和连接器加入的地址 |
| 连接器加入的地址 | 当前宣告列表与学习记录的交集；学习记录中有、但没有实际宣告的地址不算 |
| 批准 | 控制台允许使用宣告的网段；`Self.PrimaryRoutes` 只反映由本机承担主路径的那部分 |
| 转发条目 | 接受子网的设备为获准的前缀在本地安装的条目 |
| 路由参数 | `set` 的 `--advertise-routes` 和 `--advertise-exit-node`，两者都会设置 `AdvertiseRoutesSet` |
| 清空 | 核心收到路由参数后，清除连接器的学习记录和内存中的域名清单 |
| 清空后的学习失效 | 域名清单还没重新下发时，DNS 接口仍可能应答，但连接器学不到新地址 |
| 自查 | 以本机身份查询本机的 peerAPI DNS 接口，让连接器学习已分配的精确域名 |
| 定期学习 | 连接器开启时，每 30 分钟执行一次自查 |

连接器只从经过它 peerAPI DNS 接口的查询学习地址。开启 Tailscale DNS 的设备查询分配的域名时会经过它；没装 Tailscale 的局域网设备、关闭 Tailscale DNS 的设备和路由器自己解析域名，不会让连接器学习，解析到的地址也不一定已被学到。定期学习只保证连接器自己的解析结果进入学习记录。

设 P 为当前宣告列表，D 为插件负责的 LAN、自定义和出口条目，L 为学习地址转成的 `/32`、`/128` 加上 `appc-route-info.Control`：

- 连接器开启时，目标为 `D ∪ (P ∩ L)`；关闭时，目标为 D。学习记录中还没实际宣告的地址，不会仅因为启动而被加入。
- 所有前缀先按 `netip.Prefix.Masked()` 规范化，再按集合比较，忽略顺序和重复。
- 两条默认前缀只由出口开关负责，不从连接器的 Control 条目继承。

只有 P 与目标不同时，那唯一的一次 `tailscale set` 才带上两个路由参数。非默认条目先按插件的输入顺序排列，再接上排序后的连接器条目；出口的两条默认前缀由出口开关处理。这样核心不会因为重复写入 `AdvertiseRoutesSet` 而清空学习记录和内存中的域名清单。`--advertise-connector` 每次都写入；DNS 开关与连接器开关互不相关。

- 连接器键不存在时，启动从已有的就绪状态采样中读取核心开关，确认是布尔值后保存下来；读取失败时停止应用。键已存在时以配置为准。
- 连接器保持开启、目标不变时，保留学习记录；开启连接器或改变它的宣告列表后，尽力执行一次自查。
- 计划计算或配置写入失败，会让本次操作失败；自查失败只写警告。
- 定期学习由每分钟维护执行：连接器和定期学习都开启、后端状态为 `Running`，且距上次至少 1800 秒（或时钟回拨到上次之前）时，在操作锁内执行一次自查，Shell 上限 20 秒。`RUN/appc-periodic` 记录时间、上次写进日志的地址数和提示状态。地址数变化时写一次日志；查询失败或被拒，各在连续出现时只写一次。查询了精确域名，却没有一个让连接器学到地址（`primed` 为 0），也算失败。只有通配域名时不查询，也不报地址数。它不受自动恢复开关影响。关闭定期学习或连接器后，应用设置时（包括同一次提交停用服务）、或每分钟维护发现它们已关闭时删除记录；重新开启后的下一分钟就会执行。
- 标签、域名分配和访问规则由管理控制台管理。

## 核心事务与自动恢复

### 更新与清理

旧核心保留选择保存在 `tailscale_core_keep_previous`（`1` 保留，`0` 不保留）。这个键不属于配置快照，不经「应用设置」提交。

- `tailscale_core keep 0|1` 只写入这个键，不取锁，也不创建任务。更新开始时确定这次的选择：请求带参数时用参数，否则读取保存的值；之后另一个页面保存的选择，从下一次更新起生效。写入成功时返回 `{"accepted":true,"keep_previous":<布尔值>}`，写入失败返回 `{"accepted":false,"error":"save_failed"}`，参数不对返回 `invalid_action`。
- 页面在复选框改动后立即调用 `keep`。等待回复期间，复选框和「更新核心」不可用，旁边显示「保存中…」。请求被拒绝时，复选框恢复为已保存的值，并说明原因。
- 请求没有明确结果时不重发：另一个页面可能已经保存了更新的选择，重发会把它改回去。页面改为读一次运行状态，复选框显示路由器上保存的值；与这次的选择不同时，说明没能确认是否已保存。确认之前，复选框和「更新核心」不可用。请求发出后页面被暂停，也这样处理；还在排队、没有发出的请求，恢复后照常发送。
- 页面的「更新核心」请求带上确认框所依据的选择，即 `update 0` 或 `update 1`。另一个页面在此之后保存了不同的值，也按这个页面提示过的执行，不会在没有提示的情况下删除旧核心。
- `tailscale_core update` 可以带一个参数 `0` 或 `1`，供页面和命令行在同一次操作中指定。参数在取锁前校验；受理时立即写入同一个键，早于恢复中断的操作、下载等耗时步骤，所以之后另一个页面保存的选择不会被它覆盖。写入失败就不执行更新。不带参数时使用更新开始时保存的值，未设置或值无效时按保留处理。

更新依次执行签名校验、资源预检、下载解包、原子切换指针和本地健康检查。`DATA/update.txn` 记录事务阶段，`DATA/update.state` 保存切换前的身份快照。切换成功时记录上一核心；失败时尝试恢复原来的指针和状态。事务提交并清除记录后，才按保留选择删除核心：保留时，删除 `current` 和 `previous` 都不指向的核心目录；不保留时，另外删除 `previous` 及其目标。删除失败只写警告，更新结果仍为成功。资源预检空间不足时，按同样的规则先删除没有指针指向的核心，仍不足再删除上一核心。

`cleanup` 删除 `DATA/cores` 下当前核心以外的全部条目，并移除 `previous`。删除回退目标之前，先校验当前核心的哈希和版本，校验不通过就不删除。有未完成的事务或没有持有锁时拒绝删除；只处理 `DATA/cores` 的直接子项，遇到符号链接只删除链接本身。

显式的生命周期或核心操作，会先恢复未完成的事务；自动恢复任务遇到未完成的事务时跳过；安装和卸载则拒绝继续。

### 切换后的自检

核心切换后的自检比较规范化后的发布版本；版本带源码提交后缀时，另外核对签名描述符中的源码提交前缀。自检对本地接口和设备信息的短暂不可用做有限次重试；已授权的设备重新要求登录、已知身份改变、版本或源码不符时，仍判定失败。控制面还没同步设备 ID，但原节点密钥仍在、且本地生命周期为 `Starting` 或 `Running` 时，可以完成切换，等待之后的同步。

### 自动恢复

自动恢复在服务启用期间每分钟检查一次。启动后有 180 秒宽限期；本地服务连续三次检查失败，或控制连接异常持续至少 600 秒、且 WAN 与经验证的 HTTPS 都可达时，才进入恢复判断。恢复前再确认一次本地状态。等待登录、等待设备审批、明确停用和关闭同步等状态不触发恢复。

恢复尝试先写入持久记录，再重启插件服务。自动恢复沿用 daemon 持久化的连接意图，保留主动断开、登出或等待登录的状态；手动启动则在应用托管的偏好后，通过辅助程序的 `connect` 请求连接。两次尝试至少间隔 1800 秒，任意连续 24 小时内最多两次。地址与防火墙的维护、应用连接器的定期学习不受自动恢复开关影响。

### 启动时应用的偏好

启动时用同一次 `tailscale set` 应用路由等托管偏好、页面指定的 `--accept-dns=true|false`，以及 `--auto-update=false --update-check=false`。

- DNS 默认关闭，已有的身份也按开关执行；CLI 的临时改动会在下次应用或启动时被托管配置覆盖。其他未托管的偏好保持不变。
- 自动更新偏好在同一次编辑中归一，兼容切换和回退核心。
- `have_node_key` 继续用于身份和健康检查，不用状态文件的大小判断身份。
- 自动启动不调用 `connect`；手动连接失败时进入原有的配置恢复流程。

离线冷启动可能在拿到控制面信息之前一直处于 `NoState`。只有在 LocalAPI 正常、节点密钥存在、运行意图为真、没有登出、结构化健康信息可读，并且没有 `state-store-health` 警告时，启动和核心自检才把它视为等待控制面同步；其余的 `NoState` 不算启动成功。这个判断不改变看门狗对监测能力的要求。

## 辅助程序接口

| 命令 | 行为 |
| --- | --- |
| `sha256 FILE` | 流式计算常规文件的 SHA-256，输出十六进制摘要 |
| `check-tree ROOT` | 验证安装清单、文件哈希和目录完整性，拒绝越界路径、重复条目和符号链接 |
| `elf BINARY ARCH` | 检查常规文件的 ELF 标识、字节序和 ARM 架构，不执行被检查的程序 |
| `fifo PATH` | 创建权限为 `0600` 的日志管道，不覆盖已有路径 |
| `temp TEMPLATE` | 按以 `XXXXXX` 结尾的模板独占创建权限为 `0600` 的临时文件，输出路径 |
| `timeout SECONDS COMMAND [ARGS...]` | 直接执行参数，不经过 shell；保留退出码，超时返回 `124` |
| `version BINARY` | 设置 `TS_BE_CLI=1`，在 5 秒内读取 CLI 输出的第一个字段，要求是纯 `X.Y.Z` 发布版本 |
| `status SOCKET` | 通过受限的 LocalAPI 请求返回状态、健康信息和身份存在标志；不返回原始 state |
| `connect SOCKET` | 读取 prefs，必要时只 PATCH `WantRunning`，再读取状态；只在 `NeedsLogin` 时请求交互式登录。请求失败时以非零码退出 |
| `routes LIST` | 校验逗号分隔的 CIDR，规范化、去重并保序输出；最多 32 项、2048 字节，失败时输出单条 TSV 原因 |
| `routes-wire ENCODED` | 严格解码 `b64.` + 无填充 base64url 的 UTF-8 数据，再做同样的网段校验 |
| `routes-plan SOCKET LIST EXIT CONNECTOR` | 读取偏好，按需读取学习记录，按归属规则输出 `keep` 或 `set<TAB>非默认条目列表`；失败时退出码为 1，并输出固定的英文原因 |
| `appc-prime SOCKET` | 查询分配给本机的精确域名并等待学习，输出分配、查询、学习的计数和拒绝标志；本地读取出错时退出码为 1，部分查询失败时仍返回统计 |
| `fetch URL DEST MAX_BYTES` | 有大小和时间上限的 HTTPS 下载，只接受允许的发布、CDN 和镜像主机；发布地址失败后改用镜像，由镜像完成时输出 `mirror` |
| `verify ENVELOPE PUBKEY ARCH` | 校验签名和清单，输出所选架构的扁平描述符 |
| `extract ARCHIVE DESCRIPTOR DEST` | 校验归档和核心的哈希、大小、结构和 ELF 架构，安全解包 |
| `keygen PRIVATE_FILE PUBLIC_FILE` | 生成十六进制的 Ed25519 密钥文件，供构建主机使用 |
| `sign PAYLOAD PRIVATE_FILE ENVELOPE` | 签名核心清单，供构建主机或 CI 使用 |
| `json-get FILE FIELD` | 读取点分字段或数组的数字索引 |
| `quote STRING` | 输出 JSON 字符串编码 |
| `atomic-link TARGET LINK` | 原子替换指向 `cores/...` 的相对链接，并同步父目录 |
| `log PATH MAX_BYTES` | 从标准输入读取日志，脱敏凭据，并按上限轮转 |
| `udp-free PORT` | 分别试绑 IPv4 和 IPv6 的 UDP 端口后立即关闭。都没被占用时输出 `free`，否则输出 `busy` 加上被占的地址族，例如 `busy ipv6`、`busy ipv4 ipv6`。只有“地址已被占用”算被占；内核不提供的地址族不算。端口格式不对或出现其他错误时以非零码退出 |

### 版本规范化

`status SOCKET` 的 `version_long` 原样保留 LocalAPI 的 `Version`。`version` 只把正式发布格式 `X.Y.Z-t<9 位小写十六进制>`（可选再带 `-g<9 位小写十六进制>` 后缀）规范化为 `X.Y.Z`，例如 `1.104.1-t9a522a978` 对应 `1.104.1`。纯数字的发布版本保持不变；带开发版、dirty 或其他未知后缀的版本保持原值，不能借此通过与纯数字发布版本的相等检查。

辅助程序的 `health_available` 只表示结构化的健康快照读取成功，不依赖控制面提供的 `Self` 信息。`monitoring_available` 仍要求完整的连接状态和运行意图数据，供自动恢复判断使用。结构化健康信息读不到时，不能只凭密钥存在就把 `NoState` 认定为正常等待。

### `connect`

`connect` 只访问固定的端点：`GET /localapi/v0/prefs`、必要时的 `PATCH /localapi/v0/prefs`、`GET /localapi/v0/status?peers=false`，以及按状态决定是否调用的 `POST /localapi/v0/login-interactive`。PATCH 的请求体固定为 `{"WantRunning":true,"WantRunningSet":true}`，要求返回 HTTP 200；登录请求要求 2xx。每个请求限时 3 秒，不接受调用者提供的路径或请求体。输出包含 `ok`、`want_running_set`、`login_requested`、`backend_state`。

### `routes`

`routes` 拒绝空白、主机位、默认路由，以及与 Tailscale 地址空间（含 4via6）、环回、组播、链路本地、未指定和 IPv4 映射 IPv6 范围重叠的前缀。有主机位时给出建议的网络地址，但不自动更正。错误是单条 `序号<TAB>条目<TAB>原因` 记录，控制字符转义为可见形式，过长的错误条目会被截断；经 JSON 转义后由页面以文本显示。

### 应用连接器

`status.app_connector` 包含 `advertise`、`tags`、`assigned_domains`、`wildcards`、`learned` 和 `error`。

- `advertise` 来自本次读取的 prefs，未知时为 `null`；标签和应用配置来自读取到的 Self。
- 连接器开启时才额外请求一次 `appc-route-info`。
- 应用的 `connectors` 包含 `*` 或本机标签时，视为分配给本机，结果去重；学习地址来自 `Domains`，页面只作文本展示。
- 读取学习记录失败，不会把已知的开启值改成关闭。

`appc-prime` 只接受 LocalAPI 给出的 peerAPI 地址，主机必须是本机的 Tailscale IP，优先使用 IPv4，禁止跳转到其他主机。每个精确域名发送 A 和 AAAA 两个 RFC 8484 GET 查询；`*.` 通配域名只计数。查询和轮询都有总时限，Shell 另外设了 20 秒上限。输出为 `{"assigned":N,"primed":M,"learned":K,"wildcards":W,"denied":false}`；没能全部学到或收到 403 时，服务照常启动并记录警告。这个操作不修改设备标签或身份。

## 签名清单与核心归档

稳定源为 [core-stable/manifest.json](https://github.com/thetapilla/tailscale-koolshare/releases/download/core-stable/manifest.json)。外层 JSON 包含 `payload` 和 `signature` 两个 Base64 字符串；Ed25519 签名覆盖解码后的原始 payload 字节。

payload 包含：

- `schema: 1`、`channel: "stable"`。
- `version`、`build`、`source_commit`、`recipe_sha256`，以及 RFC 3339 格式的 `created_at`。
- `artifacts.arm` 和 `artifacts.arm64`，各自包含 `url`、`size`、`sha256`、`unpacked_size` 和 `binary_sha256`。

使用依赖锁的构建，把完整的源码与工具链锁的哈希写入 `recipe_sha256`，锁本身随 `build-metadata.json` 发布。锁包含源码归档和官方 Go 归档的 SHA-256，以及静态构建配方的哈希。配方里对官方源码的改动（`source_edits`）计入这个哈希，也完整写进 `build-metadata.json`。签名前核对锁、总体元数据、每种架构的构建记录和实际文件；重用已发布的锁时，先验证签名描述符，防止未经认证的元数据改变重建的输入。

验证后的描述符把所选架构的 artifact 与 `version`、`build`、`arch`、`source_commit`、`recipe_sha256` 合在一起。核心文件的 URL 格式为：

```text
https://github.com/thetapilla/tailscale-koolshare/releases/download/core-v<VERSION>-<BUILD>/tailscale-core_<VERSION>_<BUILD>_<ARCH>.tar.gz
```

清单上限 64 KiB，归档上限 13 MiB，核心上限 12 MiB。核心归档只包含一个普通文件 `tailscale.combined`，权限为 `0755`；入口链接由安装器或更新器创建。

带版本的核心 Release 及其资源保持不可变，`core-stable` 只承载可以更新的签名清单。稳定源检查拒绝版本或构建号倒退；用户在本地显式回退另行处理。

核心配方包含 `ts_omit_clientupdate`，在编译期去掉内置的更新入口。版本发现和核心替换都由插件的签名通道负责。

从 r3 起，配方把 `wgengine/magicsock/derp.go` 里的 `derpWriteQueueDepth` 从 32 改为 256：tailscaled 往每个 DERP 区域发包的队列最多放 256 个包，满了照旧丢掉最旧的包。

## 下载镜像

| 术语 | 含义 |
| --- | --- |
| 发布地址 | `https://github.com/thetapilla/tailscale-koolshare/releases/download/` 下的文件 |
| 镜像 | 辅助程序 `mirrorHost` 常量指定的 HTTPS 主机，按发布地址之后的相对路径保存同一文件的副本 |
| 稳定清单 | `core-stable/manifest.json`，签名的更新清单 |

镜像只是第二条下载线路，不参与信任：清单的签名和归档的哈希仍由插件用公钥校验，镜像内容被替换只会导致更新失败。镜像只接受稳定清单和 `core-v<VERSION>-<BUILD>/tailscale-core_<VERSION>_<BUILD>_<ARCH>.tar.gz` 两类路径，不接受查询参数、端口和重定向；清单中签名的下载地址仍是发布地址。

`fetch` 先请求发布地址，允许重定向到 GitHub 的资源主机，总时限 180 秒。连接失败、状态码不是 200、超出大小上限、30 秒收不到数据或超过总时限时，改为请求镜像：总时限 480 秒，同样在 30 秒收不到数据时放弃。两处都失败时返回两处的原因，不写入目标文件。请求的 `User-Agent` 为 `tsks-helper`。

核心发布工作流的 `mirror` 任务在稳定清单更新后运行 `tools/mirror_core.py`：验证清单签名，按清单核对每个归档的大小和 SHA-256，先上传归档、最后上传清单，所以镜像上的清单不会指向还没上传的归档。归档以不可变的缓存策略保存，清单要求每次重新验证。已存在且大小相符的归档不重复上传。

## 插件包约定

`tools/bundled_core.json` 单独指定安装包预装的核心版本和构建号。`prepare_bundle.py` 从对应的不可变核心 Release 读取原签名清单和两种架构的归档，验证签名、哈希、结构、架构和共同来源后，导入打包输入。插件打包复用原来的签名封装，不重新签名核心；安装器升级时仍优先保留已有的有效核心。

安装包只有一个 `tailscaleks/` 根目录，包含插件文件、版本、公钥、签名的核心清单、`manifest.sha256` 和 `payload/<arch>/`。每种架构的 payload 包含核心、辅助程序和描述符。通用包包含两种架构和五个平台标记，平台包只含对应的架构；安装器只安装所选的架构。

`.valid` 列出安装包适用的平台。软件中心用 `grep -E <平台>` 做子串匹配，HND 机型的平台名是 `hnd`，所以 `_hnd64` 包的标记 `hnd64` 也能通过软件中心的检查。安装器按整行匹配：

- HND 机型遇到 `hnd64` 标记，先用 `uname -m` 确认 Linux 内核是 `aarch64`，再执行包里的任何程序，否则拒绝安装。BusyBox ash 遇到内核无法执行的程序会把它当脚本运行，所以这一步不能靠试运行。之后选 `arm64`。
- 通用包不带 `hnd64` 标记。它在 HND 机型上沿用已装核心的架构：`DATA/current` 指向 `*-arm64` 且内核是 `aarch64` 时选 `arm64`，其余情况选 `arm`，所以不会触发换架构。
- `_hnd` 或通用包在 `aarch64` 内核上装 `arm` 核心时，安装日志提示可以改用 `_hnd64`。

### 换架构

安装器选定的架构与已装核心不同时，即为换架构。已装核心的架构取自 `current` 指向的描述符；插件市场原版留下的 `bin/tailscale.combined` 用辅助程序的 `elf` 分别对照两种架构。

- 「启用 Tailscale」已勾选、读不到这项设置，或者有插件或原版的 tailscaled 进程时，在任何改动之前失败，提示先停用插件。
- 否则依次完成空间预检和预装核心的签名、哈希、版本校验，这一步会实际运行一次新核心；然后先删除 `current`、`previous`、`available.json`、`available.signed.json`，再删除 `DATA/cores` 下的全部条目和原版的 `bin/tailscale.combined`。之后安装与全新安装相同，用安装包附带的核心，不启动服务。
- 删除之后的步骤失败时，插件没有核心，重新安装即可。删除过程被打断时也不会留下指向已删目录的 `current`，重新安装按全新安装处理：没有 `current` 和原版核心、`DATA/cores` 里却还有条目时，这些没人指向的核心一并删除。设备身份和设置不受影响。
- 只有确实是另一种架构的核心才会被替换：`current` 指向的目录名、描述符和程序本身的 ELF 三者架构不一致时，在任何改动之前失败。

### 软件中心登记

软件中心在运行 `install.sh` 之前删除 `softcenter_module_<模块名>_version`，`install.sh` 以退出码 1 结束时再删除 `softcenter_module_<模块名>_install`，前端随即不再把插件列为已安装。安装器一开始就记下 `install` 键是否存在和 `tailscale_version`。没有完成安装时，原来已登记的补回版本登记，并以退出码 2 结束；补回失败或没有记录旧版本号时提示，插件仍留在列表中。全新安装失败仍以退出码 1 结束。

软件中心按模块名把已安装的插件与在线目录对应起来，并按 `_` 拆分登记键，所以模块名不能含下划线和连字符，且必须与安装包根目录、`webs/Module_<模块名>.asp`、`res/icon-<模块名>.png` 和 `scripts/uninstall_<模块名>.sh` 一致。3.3.0 及更早的版本使用插件市场原版的模块名 `tailscale`；安装器把旧的登记键和旧文件纳入事务，成功后移除，失败时恢复。设置键（`tailscale_*`）、`DATA`、设备身份和脚本文件名不随模块名改变。登记的字段为 `version`、`install`、`name`、`title`、`description`、`author` 和 `link`；软件中心插件详情里的「官网 / GitHub」按钮打开 `link` 指向的本仓库。

安装器先检查清单路径和目录中的链接，再选择本机的辅助程序。执行辅助程序之前，用固件的 `sha256sum` 或 OpenSSL 核对它在清单中的摘要；两者都不可用时停止安装。通过这一步引导校验后，由辅助程序验证整个安装目录，再加载后台库。核心安装、更新和回滚的 SHA-256 校验直接使用辅助程序。

升级失败时，安装器先用候选版本的 `ts_stop` 停止 daemon、删除它加的全部规则，再还原文件、DBus 和身份快照。原来处于启用状态的，安装器释放生命周期锁后，执行还原出来的 `init.d/S96tailscale.sh start`，限时 180 秒。这是固件开机时运行的入口，还原的版本用它自己的脚本、规则和端口启动；插件市场原版也有这个入口。还原没有全部完成时，保留安装备份并报告失败；还原的版本没能启动时，报告失败但不保留备份。

平台对应关系：`hnd`、`qca`、`ipq32` → `arm`；`hnd64`、`ipq64`、`mtk` → `arm64`。规范的输出目录为仓库旁边的 `../dist/`，文件名为 `tailscaleks_<VERSION>_<PLATFORM>.tar.gz`，共七个安装包加 `SHA256SUMS`。包内版本在归档前写入；页面的脚本 URL 附带内容哈希，同版本替换脚本后，浏览器的缓存标识也会更新。文件的排序、权限、所有者和时间戳统一规范化。
