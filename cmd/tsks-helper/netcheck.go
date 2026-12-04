package main

import (
	"bytes"
	"cmp"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"net/http"
	"net/netip"
	"net/url"
	"os"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"time"
	"unicode"
)

// netcheckDeadline bounds the CLI's probe. Without a DERP map from tailscaled
// it fetches one over HTTPS for up to 10 seconds before probing. Tests
// shorten it.
var netcheckDeadline = 25 * time.Second

// netcheckReport holds the fields of the CLI's "netcheck --format=json" report
// that the summary uses. The optional booleans are null when not checked.
type netcheckReport struct {
	UDP, IPv4, IPv6, IPv4CanSend, OSHasIPv6         bool
	MappingVariesByDestIP, UPnP, PMP, PCP           *bool
	CaptivePortal                                   *bool
	PreferredDERP                                   int
	RegionLatency, RegionV4Latency, RegionV6Latency map[int]time.Duration
	GlobalV4, GlobalV6                              string
	// ownUPnP: every UPnP answer the probe counted came from this machine,
	// as a router's own UPnP service for its LAN answers the probe's
	// multicast. Read from the CLI's log, not part of its report.
	ownUPnP bool
}

type derpRegion struct {
	RegionCode, RegionName string
}

// cappedBuffer keeps the first limit bytes written to it and drops the rest.
// It has no ReadFrom, so os/exec copies a child's output through Write.
type cappedBuffer struct {
	buf   bytes.Buffer
	limit int
}

func (b *cappedBuffer) Write(p []byte) (int, error) {
	if room := b.limit - b.buf.Len(); room > 0 {
		b.buf.Write(p[:min(room, len(p))])
	}
	return len(p), nil
}

func (b *cappedBuffer) Bytes() []byte  { return b.buf.Bytes() }
func (b *cappedBuffer) String() string { return b.buf.String() }

// runNetcheck runs the core's network check and appends a summary in Chinese
// to LOG, through the redaction and rotation of "log"; "-" prints it. The exit
// status is 124 when the check timed out and 1 when it failed.
func runNetcheck(a []string) error {
	if len(a) != 4 {
		return errors.New("netcheck SOCKET CLI LOG")
	}
	socket, cli, logPath := a[1], a[2], a[3]
	out, errOut := &cappedBuffer{limit: 1 << 20}, &cappedBuffer{limit: 64 << 10}
	err := deadlineCommand(netcheckDeadline, []string{cli, "--socket=" + socket, "netcheck", "--format=json"},
		append(os.Environ(), "TS_BE_CLI=1"), out, errOut)
	var lines []string
	var code int
	var report netcheckReport
	var ex *exitError
	switch {
	case errors.As(err, &ex) && ex.code == 124:
		lines, code = []string{fmt.Sprintf("网络探测超时：%d 秒内没有完成，请检查联网状态后重试", int(netcheckDeadline/time.Second))}, 124
	case err != nil:
		lines, code = []string{"网络探测失败：" + netcheckFailure(errOut.String())}, 1
	case json.Unmarshal(out.Bytes(), &report) != nil:
		lines, code = []string{"网络探测失败：无法读取核心给出的结果"}, 1
	default:
		report.ownUPnP = onlyOwnUPnP(errOut.String())
		lines = describeNetcheck(report, readDERPRegions(localClient(socket)))
	}
	text := strings.Join(lines, "\n") + "\n"
	if logPath == "-" {
		// The same redaction as the task log's.
		_, err = os.Stdout.WriteString(redact(text))
	} else {
		err = logStream(strings.NewReader(text), logPath, 65536)
	}
	if err != nil {
		return err
	}
	if code != 0 {
		return &exitError{code}
	}
	return nil
}

// upnpReply is how the core's port mapper logs each UPnP answer it counts,
// from 1.78 through 1.106: "portmap: [v1] UPnP reply {Location:URL Server:…".
var upnpReply = regexp.MustCompile(`UPnP reply \{Location:(\S+)`)

// onlyOwnUPnP tells whether every UPnP answer the CLI logged names one of
// this machine's own addresses as its location. Without a logged answer, or
// with one it cannot read, it says no and the core's report stands.
func onlyOwnUPnP(stderr string) bool {
	matches := upnpReply.FindAllStringSubmatch(stderr, -1)
	if len(matches) == 0 {
		return false
	}
	for _, m := range matches {
		u, err := url.Parse(m[1])
		if err != nil {
			return false
		}
		ip, err := netip.ParseAddr(u.Hostname())
		if err != nil || !ownsIP(ip) {
			return false
		}
	}
	return true
}

// netcheckFailure is the last line the CLI wrote to standard error, which
// names the reason, without its comment lines.
func netcheckFailure(stderr string) string {
	lines := strings.Split(stderr, "\n")
	for _, line := range slices.Backward(lines) {
		if line = strings.TrimSpace(line); line != "" && !strings.HasPrefix(line, "#") {
			return plainText(line, 300)
		}
	}
	return "核心没有给出原因"
}

// plainText drops control characters and limits s to n characters, so text
// from the core or the control plane stays one short line.
func plainText(s string, n int) string {
	s = strings.Map(func(r rune) rune {
		if unicode.IsControl(r) {
			return -1
		}
		return r
	}, s)
	if r := []rune(s); len(r) > n {
		return string(r[:n]) + "…"
	}
	return s
}

// readDERPRegions reads the DERP map tailscaled uses, the one the CLI probed.
// Without it regions are named by number.
func readDERPRegions(c *http.Client) map[int]derpRegion {
	var m struct{ Regions map[int]derpRegion }
	if localJSON(c, "derpmap", &m) != nil {
		return nil
	}
	return m.Regions
}

func describeNetcheck(r netcheckReport, regions map[int]derpRegion) []string {
	lines := []string{"Tailscale 网络探测结果"}
	if r.UDP {
		lines = append(lines, "UDP：可用")
	} else {
		lines = append(lines, "UDP：没有收到 DERP 服务器的回应，公网上的 UDP 可能被拦截。这时与外网设备通常无法直连，要经 DERP 中转（走 HTTPS）；同一局域网里的设备不受影响")
	}
	switch {
	case r.GlobalV4 != "":
		lines = append(lines, "IPv4：可用，"+globalAddress(r.GlobalV4))
	case r.IPv4:
		lines = append(lines, "IPv4：可用，但没有取得公网地址")
	case r.IPv4CanSend:
		lines = append(lines, "IPv4：能发出探测，但没有收到回应")
	default:
		lines = append(lines, "IPv4：不可用")
	}
	switch {
	case r.GlobalV6 != "":
		lines = append(lines, "IPv6：可用，"+globalAddress(r.GlobalV6))
	case r.IPv6:
		lines = append(lines, "IPv6：可用，但没有取得公网地址")
	case r.OSHasIPv6:
		lines = append(lines, "IPv6：系统支持 IPv6，但探测没有收到回应")
	default:
		lines = append(lines, "IPv6：系统没有可用的 IPv6")
	}
	switch {
	case r.MappingVariesByDestIP == nil:
		lines = append(lines, "NAT 映射：未能判断")
	case *r.MappingVariesByDestIP:
		lines = append(lines, "NAT 映射：随目标地址变化。本机不容易与其他设备直连，对方也是这种 NAT 时，连接通常要经 DERP 或对等中继中转；本机提供对等中继时，其他设备可能连不上它")
	default:
		lines = append(lines, "NAT 映射：不随目标地址变化，有利于直连")
	}
	lines = append(lines, portMapping(r))
	if r.CaptivePortal != nil {
		if *r.CaptivePortal {
			lines = append(lines, "强制门户：检测到。网络可能要求先在网页上登录，登录前 Tailscale 无法正常连接")
		} else {
			lines = append(lines, "强制门户：未检测到")
		}
	}
	// One probe without an answer says nothing of the DERP connections the
	// service already has.
	if len(r.RegionLatency) == 0 {
		lines = append(lines, "DERP：这次探测没有测到任何区域的延迟。服务已建立的 DERP 连接不一定受影响，可以稍后再检查一次")
	} else if r.PreferredDERP != 0 {
		lines = append(lines, "首选 DERP："+regionName(r.PreferredDERP, regions))
	}
	return append(lines, regionLatencies(r, regions)...)
}

// globalAddress shows the public address a probe saw. The port is the one the
// probe's own socket was mapped to, not tailscaled's UDP port.
func globalAddress(value string) string {
	ap, err := netip.ParseAddrPort(value)
	if err != nil {
		return "公网地址 " + plainText(value, 64)
	}
	return "公网地址 " + ap.Addr().String() + "（探测连接在公网上的端口为 " + strconv.Itoa(int(ap.Port())) + "）"
}

// localAddrs lists this machine's interface addresses; tests replace it.
var localAddrs = net.InterfaceAddrs

// portMapping explains the port mapping probe. The probe asks the gateway
// above this machine for a mapping. NAT-PMP and PCP ask the gateway alone;
// UPnP also asks by multicast, which a router's own UPnP service for its LAN
// answers, so an answer from this machine alone is no gateway's. With the
// public IPv4 address on one of its own interfaces, nothing above it needs
// to map a port; the core then does not probe and reports none.
func portMapping(r netcheckReport) string {
	if r.UPnP == nil && r.PMP == nil && r.PCP == nil {
		return "端口映射（UPnP、NAT-PMP、PCP）：未检查"
	}
	var found []string
	for _, p := range []struct {
		name string
		ok   bool
	}{{"UPnP", r.UPnP != nil && *r.UPnP && !r.ownUPnP}, {"NAT-PMP", r.PMP != nil && *r.PMP}, {"PCP", r.PCP != nil && *r.PCP}} {
		if p.ok {
			found = append(found, p.name)
		}
	}
	switch {
	case len(found) > 0:
		return "端口映射：上级网关支持 " + strings.Join(found, "、") + "，Tailscale 会自动向它请求端口映射，有利于直连"
	case ownsAddress(r.GlobalV4):
		return "端口映射：不需要。公网 IPv4 地址就在本机的网卡上，上面没有别的 NAT"
	case r.ownUPnP:
		return "端口映射：上级网关（光猫或运营商的设备）不支持 UPnP、NAT-PMP、PCP，无法自动映射端口。探测收到的 UPnP 回应来自本机自己的 UPnP 服务，它是给局域网设备用的"
	}
	return "端口映射：上级网关（光猫或运营商的设备）不支持 UPnP、NAT-PMP、PCP，无法自动映射端口。这与本机给局域网设备提供的 UPnP 无关"
}

// ownsAddress tells whether the public address a probe saw, as ip:port, is
// one of this machine's own.
func ownsAddress(global string) bool {
	ap, err := netip.ParseAddrPort(global)
	return err == nil && ownsIP(ap.Addr())
}

// ownsIP tells whether ip is on one of this machine's interfaces.
func ownsIP(ip netip.Addr) bool {
	addrs, err := localAddrs()
	if err != nil {
		return false
	}
	for _, a := range addrs {
		if n, ok := a.(*net.IPNet); ok {
			if own, ok := netip.AddrFromSlice(n.IP); ok && own.Unmap() == ip.Unmap() {
				return true
			}
		}
	}
	return false
}

func regionName(id int, regions map[int]derpRegion) string {
	r, ok := regions[id]
	switch {
	case !ok:
		return "区域 " + strconv.Itoa(id)
	case r.RegionCode == "":
		return plainText(r.RegionName, 64)
	}
	return plainText(r.RegionName, 64) + "（" + plainText(r.RegionCode, 16) + "）"
}

// regionLatencies lists every region that answered, fastest first, with its
// IPv4 and IPv6 latencies apart, then the regions of the map without one, or
// every region of the map when none answered.
func regionLatencies(r netcheckReport, regions map[int]derpRegion) []string {
	ids := make([]int, 0, len(r.RegionLatency))
	for id := range r.RegionLatency {
		ids = append(ids, id)
	}
	slices.SortFunc(ids, func(a, b int) int {
		return cmp.Or(cmp.Compare(r.RegionLatency[a], r.RegionLatency[b]), cmp.Compare(a, b))
	})
	var lines []string
	if len(ids) > 0 {
		lines = append(lines, "DERP 区域延迟（从低到高）：")
	}
	for _, id := range ids {
		var parts []string
		// A family no region answered in is left out, as on a router without IPv6.
		for _, family := range []struct {
			name      string
			latencies map[int]time.Duration
		}{{"IPv4", r.RegionV4Latency}, {"IPv6", r.RegionV6Latency}} {
			if len(family.latencies) == 0 {
				continue
			}
			if d, ok := family.latencies[id]; ok {
				parts = append(parts, family.name+" "+milliseconds(d))
			} else {
				parts = append(parts, family.name+" 无回应")
			}
		}
		if len(parts) == 0 {
			parts = append(parts, milliseconds(r.RegionLatency[id]))
		}
		lines = append(lines, "  "+regionName(id, regions)+"："+strings.Join(parts, "，"))
	}
	var silent []int
	for id := range regions {
		if _, ok := r.RegionLatency[id]; !ok {
			silent = append(silent, id)
		}
	}
	if len(silent) > 0 {
		slices.Sort(silent)
		names := make([]string, len(silent))
		for i, id := range silent {
			names[i] = regionName(id, regions)
		}
		if len(ids) == 0 {
			lines = append(lines, "DERP 地图中的区域："+strings.Join(names, "、"))
		} else {
			// The probe stops once enough regions answered: a region without
			// a latency is not necessarily unreachable.
			lines = append(lines, "未测到延迟的区域（探测测够区域后会提前结束，不一定连不上）："+strings.Join(names, "、"))
		}
	}
	return lines
}

func milliseconds(d time.Duration) string {
	return strconv.FormatFloat(float64(d)/float64(time.Millisecond), 'f', 1, 64) + " ms"
}
