package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"regexp"
	"slices"
	"strings"
	"time"
)

type statusResult struct {
	OK           bool            `json:"ok"`
	Version      string          `json:"version"`
	VersionLong  string          `json:"version_long"`
	Backend      string          `json:"backend_state"`
	Online       *bool           `json:"online"`
	Codes        []string        `json:"health_codes"`
	Messages     []string        `json:"health_messages"`
	AuthURL      string          `json:"auth_url"`
	IPs          []string        `json:"ips"`
	Routes       routeStatus     `json:"routes"`
	AppConnector connectorStatus `json:"app_connector"`
	Relay        relayStatus     `json:"relay"`
	NodeID       string          `json:"node_id"`
	HaveNodeKey  *bool           `json:"have_node_key"`
	WantRunning  *bool           `json:"want_running"`
	LoggedOut    *bool           `json:"logged_out"`
	Sync         *bool           `json:"sync_enabled"`
	HealthReady  bool            `json:"health_available"`
	Monitoring   bool            `json:"monitoring_available"`
	Error        string          `json:"error,omitempty"`
}

// relayStatus is the core's peer relay: the port its preferences give the
// relay server, whether the server listens, and how many sessions it relays.
// Each is null when unknown. The sessions hold peer addresses; only their
// number leaves the helper.
type relayStatus struct {
	Port      *int  `json:"port"`
	Listening *bool `json:"listening"`
	Sessions  *int  `json:"sessions"`
}

// readRelayStatus reads the relay server's state when the preferences give it
// a port. The server reports no port while it is not running, for example when
// it could not bind its IPv4 socket. One on another port does not listen where
// the firewall lets it be reached. Older cores, such as 1.86, lack the
// endpoint: listening and sessions stay unknown there.
func readRelayStatus(c *http.Client, port *int) relayStatus {
	var out relayStatus
	if port == nil {
		no := false
		out.Listening = &no
		return out
	}
	if *port >= 0 && *port <= 65535 {
		value := *port
		out.Port = &value
	}
	var s struct {
		UDPPort  *int
		Sessions []json.RawMessage
	}
	if localJSON(c, "debug-peer-relay-sessions", &s) == nil {
		listening, sessions := s.UDPPort != nil && *s.UDPPort == *port, len(s.Sessions)
		out.Listening, out.Sessions = &listening, &sessions
	}
	return out
}

func localClient(socket string) *http.Client { return localClientTimeout(socket, 3*time.Second) }

func localClientTimeout(socket string, timeout time.Duration) *http.Client {
	return &http.Client{Timeout: timeout, CheckRedirect: func(_ *http.Request, _ []*http.Request) error { return http.ErrUseLastResponse }, Transport: &http.Transport{DialContext: func(ctx context.Context, _, _ string) (net.Conn, error) {
		return (&net.Dialer{Timeout: 2 * time.Second}).DialContext(ctx, "unix", socket)
	}}}
}
func localJSON(c *http.Client, path string, v any) error {
	return localJSONLimit(c, path, v, 2*1024*1024)
}

// localJSONLimit decodes a LocalAPI answer of at most limit bytes.
func localJSONLimit(c *http.Client, path string, v any, limit int64) error {
	r, e := c.Get("http://local-tailscaled.sock/localapi/v0/" + path)
	if e != nil {
		return e
	}
	defer r.Body.Close()
	if r.StatusCode != 200 {
		return errors.New("LocalAPI request failed")
	}
	return json.NewDecoder(io.LimitReader(r.Body, limit)).Decode(v)
}

var authPattern = regexp.MustCompile(`https://login\.tailscale\.com/a/[^\s"<>]+`)

// Tagged Tailscale builds report version.Long through LocalAPI while the CLI
// and signed release descriptor use version.Short. Only strip the documented
// release commit stamps; development, dirty and untagged builds must not become
// indistinguishable from a release. Preserve the full string for diagnostics.
var releaseLongPattern = regexp.MustCompile(`^([0-9]+\.[0-9]+\.[0-9]+)-t[0-9a-f]{9}(?:-g[0-9a-f]{9})?$`)

func releaseVersion(version string) string {
	if match := releaseLongPattern.FindStringSubmatch(version); match != nil {
		return match[1]
	}
	return version
}

const (
	secretName = `(?:authkey|access_token|refresh_token|id_token|client_secret|token|password)`
	// Text from its opening quote up to the closing one, and the same inside
	// another quoted string, where quotes and backslashes are escaped again.
	quotedText  = `"(?:[^"\\]|\\.)+`
	escapedText = `\\"(?:[^"\\]|\\\\(?:\\.|[^"\\])|\\[^"\\])+`
)

// Credentials as they appear in logs: keys by their prefix, the credential of
// an HTTP header, a bearer token alone, a JSON member, and a parameter.
var keyPattern = regexp.MustCompile(`(?i)(tskey-[a-z0-9_-]+|(?:privkey|nodekey|machinekey):[a-f0-9]{32,}` +
	`|authorization["\\]*\s*[:=]\s*[\["\\]*(?:basic|bearer|digest)\s+[^\s"\\,\]]+` +
	`|bearer\s+[a-z0-9._~+/=-]{16,}` +
	`|"` + secretName + `"\s*:\s*` + quotedText + `|\\"` + secretName + `\\"\s*:\s*` + escapedText +
	`|` + secretName + `=(?:` + quotedText + `|` + escapedText + `|'[^']+|[^\s&"<>]+))`)

func redact(s string) string {
	return keyPattern.ReplaceAllString(authPattern.ReplaceAllString(s, "[authorization link redacted]"), "[credential redacted]")
}

// maxList is what one list may add to a status. The shell sends the status as a
// JSON string, and the software center delivers no reply of 128 KiB or more:
// the page would be left without any. Six lists can grow without end.
const maxList = 18 << 10

// fit returns list as far as maxList allows.
func fit(list []string) []string {
	room := maxList
	for i, s := range list {
		b, _ := json.Marshal(s)
		if room -= len(b) + bytes.Count(b, []byte{'"'}) + bytes.Count(b, []byte{'\\'}) + 1; room < 0 {
			return list[:i:i]
		}
	}
	return list
}

func readStatus(socket string) statusResult {
	out := statusResult{Codes: []string{}, Messages: []string{}, IPs: []string{}, Routes: routeStatus{Advertised: []string{}, Primary: []string{}}, Backend: "Unavailable", AppConnector: emptyConnectorStatus()}
	c := localClient(socket)
	var s struct {
		Version      string
		BackendState string
		Health       []string
		AuthURL      string
		HaveNodeKey  *bool
		Self         *struct {
			ID            string
			Online        *bool
			TailscaleIPs  []string
			PrimaryRoutes json.RawMessage
			connectorSelf
		}
	}
	if e := localJSON(c, "status?peers=false", &s); e != nil {
		out.Error = "LocalAPI unavailable"
		out.AppConnector.Error = "LocalAPI unavailable"
		return out
	}
	out.OK = true
	out.Version = releaseVersion(s.Version)
	out.VersionLong = s.Version
	out.Backend = s.BackendState
	out.HaveNodeKey = s.HaveNodeKey
	if s.Self != nil {
		out.Routes.Primary = statusRoutes(s.Self.PrimaryRoutes)
		out.NodeID = s.Self.ID
		out.Online = s.Self.Online
		for _, s := range s.Self.TailscaleIPs {
			if net.ParseIP(s) != nil {
				out.IPs = append(out.IPs, s)
			}
		}
	}
	for _, s := range s.Health {
		out.Messages = append(out.Messages, redact(s))
	}
	if u, e := url.Parse(s.AuthURL); e == nil && u.Scheme == "https" && u.Hostname() == "login.tailscale.com" && u.User == nil && u.Port() == "" {
		out.AuthURL = s.AuthURL
	}
	var p struct {
		WantRunning     *bool
		LoggedOut       *bool
		Sync            json.RawMessage
		AdvertiseRoutes json.RawMessage
		AppConnector    *connectorPrefs
		RelayServerPort *int
	}
	prefsOK := localJSON(c, "prefs", &p) == nil
	if prefsOK {
		out.Relay = readRelayStatus(c, p.RelayServerPort)
		out.Routes.Advertised = statusRoutes(p.AdvertiseRoutes)
		out.WantRunning = p.WantRunning
		out.LoggedOut = p.LoggedOut
		yes := true
		out.Sync = &yes
		if len(p.Sync) > 0 && string(p.Sync) != "null" {
			var v bool
			if json.Unmarshal(p.Sync, &v) == nil {
				out.Sync = &v
			} else {
				out.Sync = nil
			}
		}
	}
	var self *connectorSelf
	if s.Self != nil {
		self = &s.Self.connectorSelf
		self.TailscaleIPs = s.Self.TailscaleIPs
	}
	out.AppConnector = readConnectorStatus(c, self, p.AppConnector, prefsOK)
	out.AppConnector.boundLearned(&out.Routes)
	out.AppConnector.Tags, out.AppConnector.Assigned = fit(out.AppConnector.Tags), fit(out.AppConnector.Assigned)
	out.Routes.Advertised = fit(out.Routes.Advertised)
	// The page looks up each advertised route among the primary ones.
	listed := map[string]bool{}
	for _, route := range out.Routes.Advertised {
		listed[route] = true
	}
	out.Routes.Primary = slices.DeleteFunc(out.Routes.Primary, func(route string) bool { return !listed[route] })
	out.Messages = fit(out.Messages)
	var h struct {
		Health *struct{ Warnings map[string]json.RawMessage }
	}
	if e := localJSON(c, "watch-ipn-bus?mask=130", &h); e == nil && h.Health != nil {
		out.HealthReady = true
		for code := range h.Health.Warnings {
			if regexp.MustCompile(`^[a-z0-9-]{1,80}$`).MatchString(code) {
				out.Codes = append(out.Codes, code)
			}
		}
		out.Codes = fit(out.Codes)
		out.Monitoring = out.WantRunning != nil && out.LoggedOut != nil && out.Sync != nil && out.Online != nil
	}
	return out
}
func ipv4CIDR(ip, mask string) (string, error) {
	a := net.ParseIP(ip).To4()
	m := net.ParseIP(mask).To4()
	if a == nil || m == nil {
		return "", errors.New("invalid IPv4 subnet")
	}
	bits, total := net.IPMask(m).Size()
	if total != 32 || bits == 0 {
		return "", errors.New("invalid IPv4 mask")
	}
	n := net.IPNet{IP: a.Mask(net.IPMask(m)), Mask: net.IPMask(m)}
	return strings.TrimSpace(n.String()), nil
}

const statusUsage = "status SOCKET [--require-ok] [--vars FILE [NAME=FIELD...] [@FILE NAME=FIELD...]]"

// runStatus samples LocalAPI. Without --vars it prints the sample as JSON.
// With --vars FILE it writes the sample to FILE instead and prints, as
// json-vars would, assignments for the fields named after it: first from FILE,
// then from any @FILE documents. One helper start then serves a shell that
// needs the sample file and some of its fields.
//
// With --require-ok a sample that is not ok ends with exit status 3: printed
// as usual, or with --vars neither written nor read. A readiness poll needs
// one process per attempt.
func runStatus(a []string) error {
	if len(a) == 0 {
		return errors.New(statusUsage)
	}
	socket, a := a[0], a[1:]
	requireOK := len(a) > 0 && a[0] == "--require-ok"
	if requireOK {
		a = a[1:]
	}
	if len(a) == 0 {
		st := readStatus(socket)
		if err := emit(st); err != nil {
			return err
		}
		if requireOK && !st.OK {
			return &exitError{3}
		}
		return nil
	}
	if a[0] != "--vars" || len(a) < 2 || a[1] == "" {
		return errors.New(statusUsage)
	}
	file, fields := a[1], a[2:]
	st := readStatus(socket)
	if requireOK && !st.OK {
		return &exitError{3}
	}
	var b bytes.Buffer
	if err := json.NewEncoder(&b).Encode(st); err != nil {
		return err
	}
	if err := replaceFile(file, b.Bytes()); err != nil {
		return err
	}
	out, err := jsonVars(append([]string{"@" + file}, fields...))
	if err != nil {
		return err
	}
	_, err = io.WriteString(os.Stdout, out)
	return err
}

// replaceFile writes PATH.tmp and renames it over PATH, so a reader never
// sees part of a sample.
func replaceFile(path string, b []byte) error {
	tmp := path + ".tmp"
	err := os.WriteFile(tmp, b, 0o600)
	if err == nil {
		err = os.Rename(tmp, path)
	}
	if err != nil {
		os.Remove(tmp)
	}
	return err
}
