package main

import (
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"reflect"
	"slices"
	"strings"
	"testing"
	"time"
)

// peersAPI serves a status with PEERS, the JSON members of its Peer object,
// and answers pings with PING after DELAY. It records the ping queries.
func peersAPI(t *testing.T, peers, ping string, delay time.Duration) (socket string, pings func() []string) {
	t.Helper()
	socket = testSocket(t)
	ln, err := net.Listen("unix", socket)
	if err != nil {
		t.Fatal(err)
	}
	asked := make(chan string, 16)
	srv := &http.Server{Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.Method + " " + r.URL.Path {
		case "GET /localapi/v0/status":
			if r.URL.RawQuery != "" {
				t.Errorf("status query %q, want the peers included", r.URL.RawQuery)
			}
			fmt.Fprintf(w, `{"BackendState":"Running","MagicDNSSuffix":"tail1.ts.net","Self":{"ID":"nSelf","PublicKey":"nodekey:self"},"Peer":{%s}}`, peers)
		case "POST /localapi/v0/ping":
			asked <- r.URL.RawQuery
			select {
			case <-time.After(delay):
			case <-r.Context().Done():
				return
			}
			if ping == "" {
				w.WriteHeader(500)
			}
			io.WriteString(w, ping)
		default:
			w.WriteHeader(404)
		}
	})}
	go srv.Serve(ln)
	t.Cleanup(func() { srv.Close() })
	return socket, func() []string {
		var out []string
		for {
			select {
			case q := <-asked:
				out = append(out, q)
			default:
				return out
			}
		}
	}
}

// capturePeers runs the command as the script does and decodes its line.
func capturePeers(t *testing.T, args ...string) (map[string]any, string, error) {
	t.Helper()
	read, write, err := os.Pipe()
	if err != nil {
		t.Fatal(err)
	}
	// Read while the command writes: a pipe may hold as little as 8 KiB.
	line := make(chan []byte)
	go func() {
		b, _ := io.ReadAll(read)
		line <- b
	}()
	old := os.Stdout
	os.Stdout = write
	runErr := run(append([]string{"peers"}, args...))
	os.Stdout = old
	write.Close()
	b := <-line
	var v map[string]any
	if runErr == nil {
		if err := json.Unmarshal(b, &v); err != nil {
			t.Fatalf("%v: %q", err, b)
		}
	}
	return v, string(b), runErr
}

func peerJSON(key, body string) string { return `"nodekey:` + key + `":{` + body + `}` }

func TestPeersRowsPathsAndNames(t *testing.T) {
	peers := strings.Join([]string{
		// The core reports a home DERP region for idle peers too.
		peerJSON("a", `"ID":"nIdle","HostName":"Mac","DNSName":"macbook.tail1.ts.net.","Relay":"tok","Online":true,"RxBytes":7,"TxBytes":8`),
		peerJSON("b", `"ID":"nDirect","DNSName":"zz-router.tail1.ts.net.","CurAddr":"198.51.100.9:22893","Relay":"tok","Active":true,"Online":true,"RxBytes":43195698,"TxBytes":3914488`),
		peerJSON("c", `"ID":"nRelay","DNSName":"nas.tail1.ts.net.","PeerRelay":"198.51.100.7:22913:vni:4","Relay":"hkg","Active":true,"Online":true`),
		peerJSON("d", `"ID":"nDerp","DNSName":"phone.tail1.ts.net.","Relay":"hkg","Active":true,"Online":true`),
		peerJSON("e", `"ID":"nOff","DNSName":"aa-ipad.tail1.ts.net.","Relay":"tok","Online":false`),
		// Traffic still flows to a device whose control connection is down.
		peerJSON("f", `"ID":"nLost","DNSName":"lost.tail1.ts.net.","CurAddr":"198.51.100.8:41641","Active":true,"Online":false`),
		// Active, but no path is known yet.
		peerJSON("g", `"ID":"nNew","DNSName":"newcomer.tail1.ts.net.","Active":true,"Online":true`),
		// Shared in from another tailnet: the full name tells it apart.
		peerJSON("h", `"ID":"nShared","DNSName":"nas.tail2.ts.net.","Online":true`),
		peerJSON("i", `"ID":"nHost","HostName":"no dns name","Online":true`),
		peerJSON("j", `"ID":"nAddr","TailscaleIPs":["100.64.0.10","fd7a:115c:a1e0::10"],"Online":true`),
		// Devices the list leaves out: one that only exists because a device
		// here is shared with its owner, a location-based exit node that is not
		// in use, and one without an identity to follow between two reads.
		peerJSON("k", `"ID":"nSharee","DNSName":"sharee.tail3.ts.net.","ShareeNode":true,"Online":true`),
		peerJSON("l", `"ID":"nMullvad","DNSName":"se-got-wg-001.mullvad.ts.net.","ExitNodeOption":true,"Location":{"Country":"Sweden"},"Online":true`),
		peerJSON("m", `"ID":"","DNSName":"anonymous.tail1.ts.net.","Online":true`),
		peerJSON("n", `"ID":"../etc","DNSName":"odd.tail1.ts.net.","Online":true`),
		peerJSON("o", `"ID":"nExit","DNSName":"us-nyc-wg-301.mullvad.ts.net.","ExitNodeOption":true,"ExitNode":true,"Location":{"Country":"USA"},"CurAddr":"198.51.100.3:51820","Active":true,"Online":true`),
	}, ",")
	socket, pings := peersAPI(t, peers, "", 0)
	before := time.Now().UnixMilli()
	got, line, err := capturePeers(t, socket)
	if err != nil {
		t.Fatal(err)
	}
	if got["schema"] != 1.0 || got["backend_state"] != "Running" || got["more"] != 0.0 || got["ping"] != nil {
		t.Fatalf("envelope: %s", line)
	}
	if at := int64(got["at"].(float64)); at < before || at > time.Now().UnixMilli() {
		t.Fatalf("at %d is not the time of the read", at)
	}
	var rows [][]string
	for _, r := range got["peers"].([]any) {
		p := r.(map[string]any)
		region, _ := p["region"].(string)
		rows = append(rows, []string{p["id"].(string), p["name"].(string), p["path"].(string), region})
	}
	want := [][]string{
		{"nAddr", "100.64.0.10", "idle", ""},
		{"nLost", "lost", "direct", ""},
		{"nIdle", "macbook", "idle", ""},
		{"nRelay", "nas", "relay", ""},
		{"nShared", "nas.tail2.ts.net", "idle", ""},
		{"nNew", "newcomer", "idle", ""},
		{"nHost", "no dns name", "idle", ""},
		{"nDerp", "phone", "derp", "hkg"},
		{"nExit", "us-nyc-wg-301.mullvad.ts.net", "direct", ""},
		{"nDirect", "zz-router", "direct", ""},
		{"nOff", "aa-ipad", "offline", ""},
	}
	if !reflect.DeepEqual(rows, want) {
		t.Fatalf("rows:\n got %v\nwant %v", rows, want)
	}
	direct := got["peers"].([]any)[9].(map[string]any)
	if direct["rx"] != 43195698.0 || direct["tx"] != 3914488.0 {
		t.Fatalf("counters: %v", direct)
	}
	// Neither keys nor the public addresses of other devices leave the helper.
	for _, private := range []string{"nodekey", "198.51.100.", "vni"} {
		if strings.Contains(line, private) {
			t.Fatalf("%q leaked: %s", private, line)
		}
	}
	if asked := pings(); asked != nil {
		t.Fatalf("pinged without being asked: %v", asked)
	}
}

func TestPeersPingOnlyTheNamedOnlineDevice(t *testing.T) {
	peers := peerJSON("a", `"ID":"nUp","DNSName":"up.tail1.ts.net.","TailscaleIPs":["fd7a:115c:a1e0::5","100.64.0.5"],"Online":true`) + "," +
		peerJSON("b", `"ID":"nDown","DNSName":"down.tail1.ts.net.","TailscaleIPs":["100.64.0.6"],"Online":false`) + "," +
		peerJSON("c", `"ID":"nBare","DNSName":"bare.tail1.ts.net.","Online":true`)
	for _, tc := range []struct {
		name, node, reply string
		delay             time.Duration
		want              any
		queries           []string
	}{
		{"answer", "nUp", `{"IP":"100.64.0.5","Err":"","LatencySeconds":0.0314159}`, 0, map[string]any{"id": "nUp", "ms": 31.4}, []string{"ip=100.64.0.5&type=TSMP"}},
		// No probe went out: that is no lost packet, so nothing is said.
		{"refused", "nUp", `{"Err":"no matching peer","LatencySeconds":0}`, 0, nil, []string{"ip=100.64.0.5&type=TSMP"}},
		{"garbled", "nUp", `not json`, 0, nil, []string{"ip=100.64.0.5&type=TSMP"}},
		{"failed", "nUp", "", 0, nil, []string{"ip=100.64.0.5&type=TSMP"}},
		{"late", "nUp", `{"LatencySeconds":3}`, time.Minute, map[string]any{"id": "nUp", "ms": nil}, []string{"ip=100.64.0.5&type=TSMP"}},
		{"offline", "nDown", `{"LatencySeconds":0.01}`, 0, nil, nil},
		{"gone", "nGone", `{"LatencySeconds":0.01}`, 0, nil, nil},
		{"no address", "nBare", `{"LatencySeconds":0.01}`, 0, nil, nil},
	} {
		t.Run(tc.name, func(t *testing.T) {
			socket, pings := peersAPI(t, peers, tc.reply, tc.delay)
			if tc.delay != 0 {
				defer func(d time.Duration) { peerPingWait = d }(peerPingWait)
				peerPingWait = 50 * time.Millisecond
			}
			started := time.Now()
			got, line, err := capturePeers(t, socket, tc.node)
			if err != nil {
				t.Fatal(err)
			}
			ping, said := got["ping"]
			if said != (tc.want != nil) || said && !reflect.DeepEqual(ping, tc.want) || len(got["peers"].([]any)) != 3 {
				t.Fatalf("got %s, want ping %v", line, tc.want)
			}
			if asked := pings(); !slices.Equal(asked, tc.queries) {
				t.Fatalf("queries %v, want %v", asked, tc.queries)
			}
			if took := time.Since(started); took > 5*time.Second {
				t.Fatalf("took %v", took)
			}
		})
	}
	if peerPingWait != 2*time.Second {
		t.Fatalf("a ping waits %v", peerPingWait)
	}
}

func TestPeersListIsBounded(t *testing.T) {
	var all []string
	// 7 MiB, close to the most this read takes and far beyond other answers.
	grants := strings.Repeat("g", 32<<10)
	for i := range 230 {
		// Every third device is offline: those go first when the list is cut.
		all = append(all, peerJSON(fmt.Sprint(i), fmt.Sprintf(`"ID":"n%d","DNSName":"d%03d.tail1.ts.net.","Online":%t,"CapMap":{"%s":null}`, i, i, i%3 != 0, grants)))
	}
	long := strings.Repeat("长", 80)
	all = append(all, peerJSON("long", `"ID":"nLong","HostName":"`+long+`","Online":true`),
		peerJSON("odd", `"ID":"nOdd","HostName":"be\u0007ll\n","Online":true`))
	socket, _ := peersAPI(t, strings.Join(all, ","), "", 0)
	got, line, err := capturePeers(t, socket)
	if err != nil {
		t.Fatal(err)
	}
	rows := got["peers"].([]any)
	if len(rows) != 200 || got["more"] != 32.0 {
		t.Fatalf("%d rows, %v more", len(rows), got["more"])
	}
	online := 0
	for _, r := range rows {
		if r.(map[string]any)["path"] != "offline" {
			online++
		}
	}
	if online != 155 {
		t.Fatalf("%d of the 155 devices online are listed", online)
	}
	names := map[any]any{}
	for _, r := range rows {
		names[r.(map[string]any)["id"]] = r.(map[string]any)["name"]
	}
	if names["nLong"] != strings.Repeat("长", 64)+"…" || names["nOdd"] != "bell" {
		t.Fatalf("a long name is not cut, or keeps a control character: %q, %q", names["nLong"], names["nOdd"])
	}
	// One line, which the software center passes on inside a JSON string.
	if strings.Count(line, "\n") != 1 || len(line) > 40000 {
		t.Fatalf("%d bytes, %d lines", len(line), strings.Count(line, "\n"))
	}
}

func TestPeersErrorsAndArguments(t *testing.T) {
	socket, _ := peersAPI(t, "", "", 0)
	got, line, err := capturePeers(t, socket)
	if err != nil || len(got["peers"].([]any)) != 0 {
		t.Fatalf("no devices: %v %s", err, line)
	}
	for _, args := range [][]string{{}, {socket, "nA", "extra"}, {socket, ""}, {socket, "../x"}, {socket, "n A"}, {socket, strings.Repeat("n", 65)}} {
		if _, _, err := capturePeers(t, args...); err == nil {
			t.Fatalf("accepted %q", args)
		}
	}
	if _, line, err := capturePeers(t, socket+"-missing"); err == nil || line != "" {
		t.Fatalf("no daemon: %v %q", err, line)
	}
}
