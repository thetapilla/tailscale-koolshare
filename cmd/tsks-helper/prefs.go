package main

import (
	"bytes"
	"cmp"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/netip"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"time"
)

// RelayServerPort exists from 1.84, but Tailscale supports peer relays from
// 1.86, so the plugin writes it only from 1.86.
const relayMajor, relayMinor = 1, 86

var coreVersionPattern = regexp.MustCompile(`^([0-9]{1,4})\.([0-9]{1,4})\.[0-9]`)

// coreAtLeast reports whether a Tailscale version, short or long, is at least
// major.minor. A version it cannot read counts as older.
func coreAtLeast(version string, major, minor int) bool {
	m := coreVersionPattern.FindStringSubmatch(version)
	if m == nil {
		return false
	}
	a, _ := strconv.Atoi(m[1])
	b, _ := strconv.Atoi(m[2])
	return a > major || a == major && b >= minor
}

// relayPort reads the RELAY argument: "off", or a port in canonical decimal.
func relayPort(s string) (uint16, error) {
	if s == "off" {
		return 0, nil
	}
	n, err := strconv.ParseUint(s, 10, 16)
	if err != nil || n == 0 || strconv.FormatUint(n, 10) != s {
		return 0, errors.New("invalid relay port")
	}
	return uint16(n), nil
}

// advertisedForSet orders routes as `tailscale set --advertise-routes` stores
// them: shorter prefixes first, then by address, with both exit defaults
// exactly when EXIT is set. An empty list is nil, as the CLI sends it.
func advertisedForSet(list []netip.Prefix, exit bool) []netip.Prefix {
	var out []netip.Prefix
	for _, p := range list {
		if p.Bits() != 0 {
			out = append(out, p)
		}
	}
	if exit {
		out = append(out, netip.MustParsePrefix("0.0.0.0/0"), netip.MustParsePrefix("::/0"))
	}
	slices.SortFunc(out, func(a, b netip.Prefix) int {
		if c := cmp.Compare(a.Bits(), b.Bits()); c != 0 {
			return c
		}
		return a.Addr().Compare(b.Addr())
	})
	return out
}

type prefsRequest struct {
	routes                       string
	exit, connector, accept, dns bool
	relay                        uint16 // 0 turns the relay server off
}

// applyPrefs writes every preference the plugin manages in one masked edit,
// as one `tailscale set` did before: netfilter on, accepted routes, DNS, the
// app connector, updater off, the advertised routes when they change, and the
// relay port on cores that support relays. tailscaled checks the merged
// preferences before it saves them, as it does for the CLI.
//
// The result is "keep" or "set" for the routes, then "on", "off" or
// "unsupported" for the relay. Exit status 3 means the current state could not
// be read and nothing was written; 4 means the edit failed; 5 means tailscaled
// refused the edit as a whole and nothing was written.
func applyPrefs(read, write *http.Client, r prefsRequest) (string, error) {
	keep, desired, err := planAdvertised(read, r.routes, r.exit, r.connector)
	if errors.Is(err, errManagedRoutes) {
		return "", err
	}
	if err != nil {
		return "", fmt.Errorf("%v: %w", err, &exitError{3})
	}
	var status struct{ Version string }
	if e := localJSON(read, "status?peers=false", &status); e != nil || status.Version == "" {
		return "", fmt.Errorf("LocalAPI version unavailable: %w", &exitError{3})
	}
	edit := map[string]any{
		"NetfilterMode": 2, "NetfilterModeSet": true,
		"RouteAll": r.accept, "RouteAllSet": true,
		"CorpDNS": r.dns, "CorpDNSSet": true,
		"AppConnector": map[string]bool{"Advertise": r.connector}, "AppConnectorSet": true,
		// Cores built without the updater refuse every edit while a saved
		// Apply=true remains, so the updater is turned off in the same edit.
		"AutoUpdate":    map[string]bool{"Check": false, "Apply": false},
		"AutoUpdateSet": map[string]bool{"CheckSet": true, "ApplySet": true},
	}
	routes := "keep"
	if !keep {
		routes = "set"
		edit["AdvertiseRoutes"] = advertisedForSet(desired, r.exit)
		edit["AdvertiseRoutesSet"] = true
	}
	relay := "unsupported"
	if coreAtLeast(status.Version, relayMajor, relayMinor) {
		relay = "off"
		edit["RelayServerPort"] = nil
		if r.relay != 0 {
			relay = "on"
			edit["RelayServerPort"] = r.relay
		}
		edit["RelayServerPortSet"] = true
	}
	if !keep {
		// tailscaled clears the connector's learned routes as soon as an edit
		// sets AdvertiseRoutes, before it checks the merged preferences, so a
		// refused edit would still lose them. Check first, as `tailscale set`
		// does.
		if e := checkPrefs(read, write, edit); e != nil {
			return "", e
		}
	}
	body, err := json.Marshal(edit)
	if err != nil {
		return "", err
	}
	req, err := http.NewRequest(http.MethodPatch, "http://local-tailscaled.sock/localapi/v0/prefs", bytes.NewReader(body))
	if err != nil {
		return "", err
	}
	req.Header.Set("Content-Type", "application/json")
	resp, err := write.Do(req)
	if err != nil {
		return "", fmt.Errorf("LocalAPI preference edit failed: %w", &exitError{4})
	}
	defer resp.Body.Close()
	// tailscaled replies once the edit is saved; a reply that stalls before
	// its end does not count as success.
	_, err = io.Copy(io.Discard, io.LimitReader(resp.Body, 2*1024*1024))
	if resp.StatusCode != http.StatusOK || err != nil {
		return "", fmt.Errorf("LocalAPI preference edit refused: %w", &exitError{4})
	}
	return routes + " " + relay, nil
}

// refusedError is tailscaled's reason for refusing an edit.
type refusedError struct{ reason string }

func (e *refusedError) Error() string { return "preferences refused: " + e.reason }

// checkPrefs asks tailscaled whether the current preferences with EDIT applied
// are acceptable, without changing anything.
func checkPrefs(read, write *http.Client, edit map[string]any) error {
	var merged map[string]any
	if err := localJSON(read, "prefs", &merged); err != nil || merged == nil {
		return fmt.Errorf("LocalAPI preferences unavailable: %w", &exitError{3})
	}
	for name, value := range edit {
		// The edit's masks name the fields it sets; no preference ends in Set.
		if !strings.HasSuffix(name, "Set") {
			merged[name] = value
		}
	}
	body, err := json.Marshal(merged)
	if err != nil {
		return err
	}
	resp, err := write.Post("http://local-tailscaled.sock/localapi/v0/check-prefs", "application/json", bytes.NewReader(body))
	if err != nil {
		return fmt.Errorf("LocalAPI preference check failed: %w", &exitError{4})
	}
	defer resp.Body.Close()
	var result struct{ Error string }
	if resp.StatusCode != http.StatusOK || json.NewDecoder(io.LimitReader(resp.Body, 64<<10)).Decode(&result) != nil {
		return fmt.Errorf("LocalAPI preference check failed: %w", &exitError{4})
	}
	if result.Error != "" {
		return &refusedError{plainText(redact(result.Error), 300)}
	}
	return nil
}

func runApplyPrefs(a []string) error {
	if len(a) != 8 {
		return errors.New("apply-prefs SOCKET LIST EXIT CONNECTOR ACCEPT DNS RELAY")
	}
	var flags [4]bool
	for i, s := range a[3:7] {
		if s != "0" && s != "1" {
			return errors.New("invalid preference options")
		}
		flags[i] = s == "1"
	}
	port, err := relayPort(a[7])
	if err != nil {
		return err
	}
	// The edit may reconfigure routing and the firewall before tailscaled
	// replies. Reads keep the usual 3 seconds; `tailscale set` had 15 in all.
	out, err := applyPrefs(localClient(a[1]), localClientTimeout(a[1], 12*time.Second), prefsRequest{
		routes: a[2], exit: flags[0], connector: flags[1], accept: flags[2], dns: flags[3], relay: port,
	})
	// A refusal prints tailscaled's reason, for the task log.
	var refused *refusedError
	if errors.As(err, &refused) {
		fmt.Println("refused " + refused.reason)
		return &exitError{5}
	}
	if err != nil {
		return err
	}
	fmt.Println(out)
	return nil
}
