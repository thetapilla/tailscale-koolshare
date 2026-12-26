package main

import (
	"cmp"
	"encoding/json"
	"errors"
	"io"
	"math"
	"net/http"
	"net/netip"
	"net/url"
	"os"
	"regexp"
	"slices"
	"strings"
	"time"
)

// maxPeers bounds the list: the software center passes it on in one piece.
const maxPeers = 200

// peerPingWait bounds the one ping. The page asks again every 3 seconds.
// Tests shorten it.
var peerPingWait = 2 * time.Second

// nodeIDPattern matches the stable node IDs control servers give out.
var nodeIDPattern = regexp.MustCompile(`^[A-Za-z0-9]{1,64}$`)

// peerStatus holds the fields of a peer in the core's status that the list
// uses. Cores before 1.86 have no PeerRelay.
type peerStatus struct {
	ID, HostName, DNSName     string
	TailscaleIPs              []string
	CurAddr, PeerRelay, Relay string
	RxBytes, TxBytes          int64
	Online, Active            bool
	ExitNode, ShareeNode      bool
	Location                  *struct{}
}

type peerRow struct {
	ID     string `json:"id"`
	Name   string `json:"name"`
	Path   string `json:"path"`
	Region string `json:"region,omitempty"`
	RX     int64  `json:"rx"`
	TX     int64  `json:"tx"`
}

// peerPing is the round trip to one device; MS is null when no answer came
// in time. A probe the core did not send is not reported at all.
type peerPing struct {
	ID string   `json:"id"`
	MS *float64 `json:"ms"`
}

type peersResult struct {
	Schema  int       `json:"schema"`
	At      int64     `json:"at"`
	Backend string    `json:"backend_state"`
	Peers   []peerRow `json:"peers"`
	More    int       `json:"more"`
	Ping    *peerPing `json:"ping,omitempty"`
}

// path says how traffic to the peer travels now: direct, relay (a peer
// relay), derp with its region's code, idle or offline. The core names a home
// DERP region for idle peers too, so only an active peer has a path.
func (p *peerStatus) path() (path, region string) {
	switch {
	case !p.Active && !p.Online:
		return "offline", ""
	case !p.Active:
		return "idle", ""
	case p.CurAddr != "":
		return "direct", ""
	case p.PeerRelay != "":
		return "relay", ""
	case p.Relay != "":
		return "derp", plainText(p.Relay, 16)
	}
	return "idle", ""
}

// name is the device's MagicDNS name without this tailnet's suffix. A device
// shared in from another tailnet keeps its full name.
func (p *peerStatus) name(suffix string) string {
	name := strings.TrimSuffix(p.DNSName, ".")
	if suffix != "" {
		name = strings.TrimSuffix(name, "."+suffix)
	}
	if name == "" {
		name = p.HostName
	}
	if name == "" && len(p.TailscaleIPs) > 0 {
		name = p.TailscaleIPs[0]
	}
	return plainText(name, 64)
}

// listed leaves out what "tailscale status" hides as well: devices known only
// because one of ours is shared with their owner, and location-based exit
// nodes that are not in use. A device without a usable ID cannot be followed
// from one read to the next.
func (p *peerStatus) listed() bool {
	return nodeIDPattern.MatchString(p.ID) && !p.ShareeNode && (p.Location == nil || p.ExitNode)
}

// readPeers lists the other devices with their traffic counters from one
// status read, the devices that can be reached first. With a NODE it also
// pings that device, unless it is offline, over the tunnel (TSMP): every
// Tailscale client answers that. Counters are the core's: they start again
// when it does, and may for a device that was idle.
func readPeers(socket, node string) (peersResult, error) {
	out := peersResult{Schema: 1, Peers: []peerRow{}}
	var s struct {
		BackendState   string
		MagicDNSSuffix string
		Peer           map[string]*peerStatus
	}
	// Each device takes 1-2 KB in the full status.
	if err := localJSONLimit(localClient(socket), "status", &s, 8*1024*1024); err != nil {
		return out, errors.New("LocalAPI unavailable")
	}
	out.At, out.Backend = time.Now().UnixMilli(), s.BackendState
	var target *peerStatus
	for _, p := range s.Peer {
		if p == nil || !p.listed() {
			continue
		}
		path, region := p.path()
		out.Peers = append(out.Peers, peerRow{p.ID, p.name(s.MagicDNSSuffix), path, region, p.RxBytes, p.TxBytes})
		if p.ID == node && path != "offline" {
			target = p
		}
	}
	slices.SortFunc(out.Peers, func(a, b peerRow) int {
		if off := a.Path == "offline"; off != (b.Path == "offline") {
			if off {
				return 1
			}
			return -1
		}
		return cmp.Or(cmp.Compare(a.Name, b.Name), cmp.Compare(a.ID, b.ID))
	})
	if n := len(out.Peers) - maxPeers; n > 0 {
		out.Peers, out.More = out.Peers[:maxPeers], n
	}
	if target != nil {
		if ip, ok := pingAddress(target.TailscaleIPs); ok {
			if ms, sent := pingPeer(localClientTimeout(socket, peerPingWait), ip); sent {
				out.Ping = &peerPing{ID: target.ID, MS: ms}
			}
		}
	}
	return out, nil
}

// pingAddress picks a device's IPv4 address, or its first one.
func pingAddress(ips []string) (string, bool) {
	var first string
	for _, s := range ips {
		ip, err := netip.ParseAddr(s)
		if err != nil {
			continue
		}
		if ip.Is4() {
			return ip.String(), true
		}
		first = cmp.Or(first, ip.String())
	}
	return first, first != ""
}

// pingPeer returns the round trip in milliseconds, or nil when no answer came
// before the client's timeout, which is how the core reports a lost probe. sent
// is false when the core refused or failed to send one.
func pingPeer(c *http.Client, ip string) (ms *float64, sent bool) {
	query := url.Values{"ip": {ip}, "type": {"TSMP"}}.Encode()
	r, err := c.Post("http://local-tailscaled.sock/localapi/v0/ping?"+query, "", nil)
	if err != nil {
		return nil, os.IsTimeout(err)
	}
	defer r.Body.Close()
	var result struct {
		Err            string
		LatencySeconds *float64
	}
	if r.StatusCode != http.StatusOK || json.NewDecoder(io.LimitReader(r.Body, 64<<10)).Decode(&result) != nil ||
		result.Err != "" || result.LatencySeconds == nil {
		return nil, false
	}
	rounded := math.Round(*result.LatencySeconds*10000) / 10
	return &rounded, true
}

func runPeers(a []string) error {
	if len(a) != 2 && len(a) != 3 {
		return errors.New("peers SOCKET [NODE_ID]")
	}
	node := ""
	if len(a) == 3 {
		if node = a[2]; !nodeIDPattern.MatchString(node) {
			return errors.New("invalid node ID")
		}
	}
	out, err := readPeers(a[1], node)
	if err != nil {
		return err
	}
	return emit(out)
}
