package main

import (
	"errors"
	"io"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// fakeCLI writes an executable that checks its arguments like the core's CLI
// and prints OUT to standard output and ERR to standard error, then exits
// with CODE. SLEEP delays it first.
func fakeCLI(t *testing.T, socket, out, errText string, code int, sleep string) string {
	t.Helper()
	dir := t.TempDir()
	for name, text := range map[string]string{"out": out, "err": errText} {
		if err := os.WriteFile(filepath.Join(dir, name), []byte(text), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	script := "#!/bin/sh\n" +
		`[ "$TS_BE_CLI" = 1 ] && [ "$#" = 3 ] && [ "$1" = "--socket=` + socket + `" ] && [ "$2" = netcheck ] && [ "$3" = --format=json ] || exit 64` + "\n" +
		"sleep " + sleep + "\n" +
		"cat '" + filepath.Join(dir, "out") + "'\n" +
		"cat '" + filepath.Join(dir, "err") + "' >&2\n" +
		"exit " + string(rune('0'+code)) + "\n"
	path := filepath.Join(dir, "tailscale")
	if err := os.WriteFile(path, []byte(script), 0o700); err != nil {
		t.Fatal(err)
	}
	return path
}

// derpMapAPI serves a DERP map on a LocalAPI socket.
func derpMapAPI(t *testing.T, body string) string {
	t.Helper()
	socket := testSocket(t)
	ln, err := net.Listen("unix", socket)
	if err != nil {
		t.Fatal(err)
	}
	srv := &http.Server{Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/localapi/v0/derpmap" || body == "" {
			w.WriteHeader(404)
			return
		}
		w.Write([]byte(body))
	})}
	go srv.Serve(ln)
	t.Cleanup(func() { srv.Close() })
	return socket
}

const derpMap = `{"Regions":{"1":{"RegionID":1,"RegionCode":"nyc","RegionName":"New York City"},` +
	`"7":{"RegionID":7,"RegionCode":"tok","RegionName":"Tokyo"},"9":{"RegionID":9,"RegionCode":"hkg","RegionName":"Hong Kong"},` +
	`"12":{"RegionID":12,"RegionCode":"sea","RegionName":"Seattle"}}}`

func TestNetcheckSummarizesTheReport(t *testing.T) {
	socket := derpMapAPI(t, derpMap)
	report := `{"Now":"2026-12-04T10:00:00Z","UDP":true,"IPv4":true,"IPv6":true,"IPv4CanSend":true,"IPv6CanSend":true,` +
		`"OSHasIPv6":true,"MappingVariesByDestIP":false,"UPnP":false,"PMP":true,"PCP":null,"PreferredDERP":7,` +
		`"RegionLatency":{"7":35200000,"9":52100000,"1":180000000},"RegionV4Latency":{"7":35200000,"9":52100000,"1":180000000},` +
		`"RegionV6Latency":{"7":37000000},"GlobalV4":"203.0.113.5:50123","GlobalV6":"[2001:db8::5]:50124","CaptivePortal":false}`
	cli := fakeCLI(t, socket, report, "# Warning: this JSON format is not yet considered a stable interface\n", 0, "0")
	log := filepath.Join(t.TempDir(), "job.log")
	if err := run([]string{"netcheck", socket, cli, log}); err != nil {
		t.Fatal(err)
	}
	got, _ := os.ReadFile(log)
	want := strings.Join([]string{
		"Tailscale 网络探测结果",
		"UDP：可用",
		"IPv4：可用，公网地址 203.0.113.5（探测连接在公网上的端口为 50123）",
		"IPv6：可用，公网地址 2001:db8::5（探测连接在公网上的端口为 50124）",
		"NAT 映射：不随目标地址变化，有利于直连",
		"端口映射：上级网关支持 NAT-PMP，Tailscale 会自动向它请求端口映射，有利于直连",
		"强制门户：未检测到",
		"首选 DERP：Tokyo（tok）",
		"DERP 区域延迟（从低到高）：",
		"  Tokyo（tok）：IPv4 35.2 ms，IPv6 37.0 ms",
		"  Hong Kong（hkg）：IPv4 52.1 ms，IPv6 无回应",
		"  New York City（nyc）：IPv4 180.0 ms，IPv6 无回应",
		"未测到延迟的区域（探测测够区域后会提前结束，不一定连不上）：Seattle（sea）",
	}, "\n") + "\n"
	if string(got) != want {
		t.Fatalf("got:\n%s\nwant:\n%s", got, want)
	}
}

func TestNetcheckExplainsPortMapping(t *testing.T) {
	no, yes := false, true
	public := []net.Addr{&net.IPNet{IP: net.ParseIP("192.168.50.1"), Mask: net.CIDRMask(24, 32)},
		&net.IPNet{IP: net.ParseIP("203.0.113.5").To4(), Mask: net.CIDRMask(24, 32)}}
	private := public[:1]
	for _, tc := range []struct {
		name          string
		upnp, pmp, pc *bool
		ownUPnP       bool
		addrs         []net.Addr
		want          string
	}{
		// A router with the public address on its WAN port: the core skips
		// the probe and reports none, and none is needed.
		{"public", &no, &no, &no, false, public, "端口映射：不需要。公网 IPv4 地址就在本机的网卡上，上面没有别的 NAT"},
		// Behind a carrier's or modem's NAT that offers none.
		{"none above", &no, &no, &no, false, private, "端口映射：上级网关（光猫或运营商的设备）不支持 UPnP、NAT-PMP、PCP，无法自动映射端口。这与本机给局域网设备提供的 UPnP 无关"},
		{"some above", &yes, &no, &yes, false, private, "端口映射：上级网关支持 UPnP、PCP，Tailscale 会自动向它请求端口映射，有利于直连"},
		// The router's own UPnP for its LAN answered the probe's multicast.
		{"own upnp", &yes, &no, &no, true, private, "端口映射：上级网关（光猫或运营商的设备）不支持 UPnP、NAT-PMP、PCP，无法自动映射端口。探测收到的 UPnP 回应来自本机自己的 UPnP 服务，它是给局域网设备用的"},
		{"own upnp and pcp above", &yes, &no, &yes, true, private, "端口映射：上级网关支持 PCP，Tailscale 会自动向它请求端口映射，有利于直连"},
		{"not probed", nil, nil, nil, false, public, "端口映射（UPnP、NAT-PMP、PCP）：未检查"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			saved := localAddrs
			defer func() { localAddrs = saved }()
			localAddrs = func() ([]net.Addr, error) { return tc.addrs, nil }
			r := netcheckReport{UDP: true, IPv4: true, GlobalV4: "203.0.113.5:41641", UPnP: tc.upnp, PMP: tc.pmp, PCP: tc.pc, ownUPnP: tc.ownUPnP}
			if got := portMapping(r); got != tc.want {
				t.Fatalf("got %q, want %q", got, tc.want)
			}
		})
	}
	// Unreadable interfaces or a missing address tell nothing.
	saved := localAddrs
	defer func() { localAddrs = saved }()
	localAddrs = func() ([]net.Addr, error) { return nil, errors.New("no interfaces") }
	if ownsAddress("203.0.113.5:41641") || ownsAddress("") {
		t.Fatal("an address was counted as this machine's without its interfaces")
	}
}

func TestNetcheckTellsTheRoutersOwnUPnPFromTheGateways(t *testing.T) {
	socket := derpMapAPI(t, derpMap)
	report := `{"UDP":true,"IPv4":true,"IPv4CanSend":true,"MappingVariesByDestIP":false,"UPnP":true,"PMP":false,"PCP":false,` +
		`"PreferredDERP":7,"RegionLatency":{"7":35200000},"RegionV4Latency":{"7":35200000},"GlobalV4":"203.0.113.5:50123"}`
	saved := localAddrs
	defer func() { localAddrs = saved }()
	localAddrs = func() ([]net.Addr, error) {
		return []net.Addr{&net.IPNet{IP: net.ParseIP("192.168.50.1").To4(), Mask: net.CIDRMask(24, 32)},
			&net.IPNet{IP: net.ParseIP("172.16.5.6").To4(), Mask: net.CIDRMask(32, 32)}}, nil
	}
	reply := func(host string) string {
		return "2026/12/04 12:00:19 portmap: [v1] UPnP reply {Location:http://" + host + ":45243/rootDesc.xml " +
			"Server:AsusWRT/4.19.183 UPnP/1.1 MiniUPnPd/2.3.11 USN:uuid:x::urn:schemas-upnp-org:device:InternetGatewayDevice:1}, " +
			"\"HTTP/1.1 200 OK\\r\\n\"\n"
	}
	notGateway := "2026/12/04 12:00:19 portmap: UPnP discovery response from 192.168.50.1, but gateway IP is 172.16.0.1\n"
	warning := "# Warning: this JSON format is not yet considered a stable interface\n"
	for _, tc := range []struct{ name, stderr, want string }{
		// As 1.106.3 logs a router's own MiniUPnPd answering, twice.
		{"own", warning + notGateway + reply("192.168.50.1") + notGateway + reply("192.168.50.1"),
			"端口映射：上级网关（光猫或运营商的设备）不支持 UPnP、NAT-PMP、PCP，无法自动映射端口。探测收到的 UPnP 回应来自本机自己的 UPnP 服务，它是给局域网设备用的"},
		{"gateway too", warning + notGateway + reply("192.168.50.1") + reply("172.16.0.1"),
			"端口映射：上级网关支持 UPnP，Tailscale 会自动向它请求端口映射，有利于直连"},
		// Without the core's log the report stands.
		{"no log", warning, "端口映射：上级网关支持 UPnP，Tailscale 会自动向它请求端口映射，有利于直连"},
		{"unreadable", warning + "2026/12/04 12:00:19 portmap: [v1] UPnP reply {Location: Server:x}\n",
			"端口映射：上级网关支持 UPnP，Tailscale 会自动向它请求端口映射，有利于直连"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			cli := fakeCLI(t, socket, report, tc.stderr, 0, "0")
			log := filepath.Join(t.TempDir(), "job.log")
			if err := run([]string{"netcheck", socket, cli, log}); err != nil {
				t.Fatal(err)
			}
			got, _ := os.ReadFile(log)
			if !strings.Contains(string(got), "\n"+tc.want+"\n") {
				t.Fatalf("missing %q in:\n%s", tc.want, got)
			}
		})
	}
}

func TestNetcheckDescribesWhatIsMissing(t *testing.T) {
	yes := true
	for _, tc := range []struct {
		name    string
		report  netcheckReport
		regions map[int]derpRegion
		want    []string
	}{
		{"udp blocked", netcheckReport{IPv4CanSend: true, OSHasIPv6: true, MappingVariesByDestIP: &yes, CaptivePortal: &yes,
			RegionLatency: map[int]time.Duration{3: 90 * time.Millisecond}}, nil, []string{
			"UDP：没有收到 DERP 服务器的回应，公网上的 UDP 可能被拦截。这时与外网设备通常无法直连，要经 DERP 中转（走 HTTPS）；同一局域网里的设备不受影响",
			"IPv4：能发出探测，但没有收到回应",
			"IPv6：系统支持 IPv6，但探测没有收到回应",
			"NAT 映射：随目标地址变化。本机不容易与其他设备直连，对方也是这种 NAT 时，连接通常要经 DERP 或对等中继中转；本机提供对等中继时，其他设备可能连不上它",
			"端口映射（UPnP、NAT-PMP、PCP）：未检查",
			"强制门户：检测到。网络可能要求先在网页上登录，登录前 Tailscale 无法正常连接",
			// Without a family's latencies the overall one is shown, with the region's number.
			"  区域 3：90.0 ms",
		}},
		{"nothing answered", netcheckReport{UDP: true, IPv4: true}, map[int]derpRegion{1: {"nyc", "New York City"}}, []string{
			"IPv4：可用，但没有取得公网地址",
			"IPv6：系统没有可用的 IPv6",
			"NAT 映射：未能判断",
			"DERP：这次探测没有测到任何区域的延迟。服务已建立的 DERP 连接不一定受影响，可以稍后再检查一次",
			"DERP 地图中的区域：New York City（nyc）",
		}},
		// Text from the control plane is kept to one short line.
		{"odd names", netcheckReport{UDP: true, PreferredDERP: 5, RegionLatency: map[int]time.Duration{5: time.Millisecond}},
			map[int]derpRegion{5: {"x\ny", "Name\twith\x1b controls"}}, []string{"首选 DERP：Namewith controls（xy）"}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			lines := describeNetcheck(tc.report, tc.regions)
			for _, want := range tc.want {
				found := false
				for _, line := range lines {
					found = found || line == want
				}
				if !found {
					t.Fatalf("missing %q in:\n%s", want, strings.Join(lines, "\n"))
				}
			}
		})
	}
}

func TestNetcheckReportsFailures(t *testing.T) {
	socket := derpMapAPI(t, "")
	for _, tc := range []struct {
		name, out, err string
		code           int
		want           string
		exit           int
	}{
		{"failed", "", "# Warning: this JSON format is not yet considered a stable interface\nnetcheck: no DERP map\n\n", 1,
			"网络探测失败：netcheck: no DERP map\n", 1},
		{"silent", "", "", 2, "网络探测失败：核心没有给出原因\n", 1},
		{"not json", "Report:\n", "", 0, "网络探测失败：无法读取核心给出的结果\n", 1},
	} {
		t.Run(tc.name, func(t *testing.T) {
			cli := fakeCLI(t, socket, tc.out, tc.err, tc.code, "0")
			log := filepath.Join(t.TempDir(), "job.log")
			err := run([]string{"netcheck", socket, cli, log})
			got, _ := os.ReadFile(log)
			if exitCode(err) != tc.exit || string(got) != tc.want {
				t.Fatalf("exit %d, log %q", exitCode(err), got)
			}
		})
	}
	// "-" prints the summary instead, redacted like the task log.
	cli := fakeCLI(t, socket, "", "netcheck: failed https://login.tailscale.com/a/0123456789 authkey=secret\n", 1, "0")
	out, err := runCaptured(t, []string{"netcheck", socket, cli, "-"})
	if exitCode(err) != 1 || out != "网络探测失败：netcheck: failed [authorization link redacted] [credential redacted]\n" {
		t.Fatalf("%q, %v", out, err)
	}
	for _, args := range [][]string{{"netcheck"}, {"netcheck", socket, cli}, {"netcheck", socket, cli, "-", "extra"}} {
		if err := run(args); err == nil || exitCode(err) != -1 {
			t.Fatalf("run(%q) = %v", args, err)
		}
	}
}

// os/exec copies a child's output with io.Copy, which uses a destination's
// ReadFrom when it has one; the buffer has none, so its limit holds.
func TestNetcheckOutputIsBounded(t *testing.T) {
	b := &cappedBuffer{limit: 10}
	if _, ok := any(b).(io.ReaderFrom); ok {
		t.Fatal("cappedBuffer must not implement io.ReaderFrom")
	}
	if n, err := io.Copy(b, strings.NewReader(strings.Repeat("x", 100))); n != 100 || err != nil || b.String() != "xxxxxxxxxx" {
		t.Fatalf("%d, %v, %q", n, err, b.String())
	}
	// A core that prints far more than a report is cut at the limit.
	socket := derpMapAPI(t, "")
	dir := t.TempDir()
	script := filepath.Join(dir, "tailscale")
	os.WriteFile(script, []byte("#!/bin/sh\nhead -c 3000000 /dev/zero | tr '\\0' x\nexit 1\n"), 0o700)
	log := filepath.Join(dir, "job.log")
	if err := run([]string{"netcheck", socket, script, log}); exitCode(err) != 1 {
		t.Fatalf("exit %d", exitCode(err))
	}
	if got, _ := os.ReadFile(log); string(got) != "网络探测失败：核心没有给出原因\n" {
		t.Fatalf("log %q", got)
	}
}

func TestNetcheckTimesOut(t *testing.T) {
	defer func(d time.Duration) { netcheckDeadline = d }(netcheckDeadline)
	netcheckDeadline = time.Second
	socket := derpMapAPI(t, "")
	cli := fakeCLI(t, socket, "{}", "", 0, "60")
	log := filepath.Join(t.TempDir(), "job.log")
	started := time.Now()
	err := run([]string{"netcheck", socket, cli, log})
	got, _ := os.ReadFile(log)
	if exitCode(err) != 124 || string(got) != "网络探测超时：1 秒内没有完成，请检查联网状态后重试\n" {
		t.Fatalf("exit %d, log %q", exitCode(err), got)
	}
	// The probe and what it started are ended at the deadline.
	if elapsed := time.Since(started); elapsed > 5*time.Second {
		t.Fatalf("took %v", elapsed)
	}
}
