package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"reflect"
	"testing"
)

func TestCoreAtLeast(t *testing.T) {
	for _, tc := range []struct {
		version      string
		major, minor int
		want         bool
	}{
		{"1.106.3", 1, 106, true},
		{"1.106.3-t0123456789-g0123456789", 1, 106, true},
		{"1.107.0-dev20261201", 1, 106, true},
		{"1.105.9", 1, 106, false},
		{"1.86.0", 1, 86, true},
		{"1.85.9", 1, 86, false},
		{"1.78.3", 1, 86, false},
		{"1.100.0", 1, 86, true},
		{"2.0.0", 1, 106, true},
		{"0.200.0", 1, 86, false},
		{"", 1, 86, false},
		{"v1.106.3", 1, 86, false},
		{"1.106", 1, 86, false},
		{"99999.1.1", 1, 86, false},
	} {
		if got := coreAtLeast(tc.version, tc.major, tc.minor); got != tc.want {
			t.Errorf("coreAtLeast(%q, %d, %d) = %v", tc.version, tc.major, tc.minor, got)
		}
	}
}

func TestRelayPortArgument(t *testing.T) {
	for s, want := range map[string]uint16{"off": 0, "22913": 22913, "1": 1, "65535": 65535} {
		if got, err := relayPort(s); err != nil || got != want {
			t.Errorf("relayPort(%q) = %d, %v", s, got, err)
		}
	}
	for _, s := range []string{"", "0", "65536", "022913", "+1", "-1", " 1", "1 ", "1e3", "on", "OFF"} {
		if _, err := relayPort(s); err == nil {
			t.Errorf("relayPort(%q) accepted", s)
		}
	}
}

type prefsFixture struct {
	prefs, info, version, refuse    string
	prefsCode, patchCode, checkCode int
	patched, checked                []byte
	patches, checks                 int
}

func (f *prefsFixture) client(t *testing.T) *http.Client { return connectFixture(t, f.handler(t)) }

// serve answers on a LocalAPI socket of its own and returns its path.
func (f *prefsFixture) serve(t *testing.T) string {
	t.Helper()
	socket := testSocket(t)
	ln, err := net.Listen("unix", socket)
	if err != nil {
		t.Fatal(err)
	}
	srv := &http.Server{Handler: f.handler(t)}
	go srv.Serve(ln)
	t.Cleanup(func() { srv.Close() })
	return socket
}

func (f *prefsFixture) handler(t *testing.T) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		switch r.Method + " " + r.URL.Path {
		case "GET /localapi/v0/prefs":
			if f.prefsCode != 0 {
				w.WriteHeader(f.prefsCode)
			}
			fmt.Fprint(w, f.prefs)
		case "GET /localapi/v0/appc-route-info":
			fmt.Fprint(w, f.info)
		case "GET /localapi/v0/status":
			if r.URL.RawQuery != "peers=false" {
				t.Errorf("status query %q", r.URL.RawQuery)
			}
			fmt.Fprintf(w, `{"Version":%q}`, f.version)
		case "POST /localapi/v0/check-prefs":
			f.checks++
			f.checked, _ = io.ReadAll(r.Body)
			if f.checkCode != 0 {
				w.WriteHeader(f.checkCode)
				return
			}
			json.NewEncoder(w).Encode(map[string]string{"Error": f.refuse})
		case "PATCH /localapi/v0/prefs":
			f.patches++
			if r.Header.Get("Content-Type") != "application/json" {
				t.Errorf("content type %q", r.Header.Get("Content-Type"))
			}
			f.patched, _ = io.ReadAll(r.Body)
			if f.patchCode != 0 {
				w.WriteHeader(f.patchCode)
				fmt.Fprint(w, `{"error":"refused"}`)
				return
			}
			fmt.Fprint(w, "{}")
		default:
			t.Errorf("unexpected %s %s", r.Method, r.URL)
		}
	}
}

func jsonValue(t *testing.T, b []byte) any {
	t.Helper()
	var v any
	if err := json.Unmarshal(b, &v); err != nil {
		t.Fatalf("invalid JSON %s: %v", b, err)
	}
	return v
}

// The edit carries the same fields `tailscale set` sent, under the
// ipn.MaskedPrefs names that tailscaled 1.78 to 1.106 share.
func TestApplyPrefsWritesOneMaskedEdit(t *testing.T) {
	const base = `"NetfilterMode":2,"NetfilterModeSet":true,"RouteAll":%v,"RouteAllSet":true,"CorpDNS":%v,"CorpDNSSet":true,` +
		`"AppConnector":{"Advertise":%v},"AppConnectorSet":true,` +
		`"AutoUpdate":{"Check":false,"Apply":false},"AutoUpdateSet":{"CheckSet":true,"ApplySet":true}`
	for _, tc := range []struct {
		name, prefs, info, version string
		req                        prefsRequest
		want, body                 string
	}{
		{"routes-exit-relay", `{"AdvertiseRoutes":["192.0.2.0/24"]}`, "", "1.106.3",
			prefsRequest{routes: "2001:db8::/64,192.0.2.0/24", exit: true, accept: true, relay: 22913},
			"set on", "{" + fmt.Sprintf(base, true, false, false) +
				`,"AdvertiseRoutes":["0.0.0.0/0","::/0","192.0.2.0/24","2001:db8::/64"],"AdvertiseRoutesSet":true,"RelayServerPort":22913,"RelayServerPortSet":true}`},
		{"keep-relay-off", `{"AdvertiseRoutes":["192.0.2.0/24"]}`, "", "1.86.0-t0123456789-g0123456789",
			prefsRequest{routes: "192.0.2.0/24", dns: true},
			"keep off", "{" + fmt.Sprintf(base, false, true, false) + `,"RelayServerPort":null,"RelayServerPortSet":true}`},
		{"legacy-core-never-gets-relay", `{"AdvertiseRoutes":null}`, "", "1.78.3",
			prefsRequest{relay: 22913},
			"keep unsupported", "{" + fmt.Sprintf(base, false, false, false) + "}"},
		{"cleared-routes-are-null", `{"AdvertiseRoutes":["192.0.2.0/24"]}`, "", "1.85.1",
			prefsRequest{},
			"set unsupported", "{" + fmt.Sprintf(base, false, false, false) + `,"AdvertiseRoutes":null,"AdvertiseRoutesSet":true}`},
		{"connector-keeps-learned", `{"AdvertiseRoutes":["192.0.2.0/24","198.51.100.7/32"]}`, `{"Domains":{"a.test":["198.51.100.7"]}}`, "1.104.1",
			prefsRequest{routes: "192.0.2.0/24", connector: true},
			"keep off", "{" + fmt.Sprintf(base, false, false, true) + `,"RelayServerPort":null,"RelayServerPortSet":true}`},
	} {
		t.Run(tc.name, func(t *testing.T) {
			f := &prefsFixture{prefs: tc.prefs, info: tc.info, version: tc.version}
			c := f.client(t)
			got, err := applyPrefs(c, c, tc.req)
			if err != nil || got != tc.want {
				t.Fatalf("got %q, %v", got, err)
			}
			if f.patches != 1 || !reflect.DeepEqual(jsonValue(t, f.patched), jsonValue(t, []byte(tc.body))) {
				t.Fatalf("%d edits, body %s\nwant %s", f.patches, f.patched, tc.body)
			}
			// Only an edit that sets the routes is checked first.
			if wantChecks := map[bool]int{true: 1, false: 0}[got[:3] == "set"]; f.checks != wantChecks {
				t.Fatalf("%d checks", f.checks)
			}
		})
	}
}

// tailscaled clears the connector's learned routes for any edit that sets
// AdvertiseRoutes, before it refuses the edit; the merged preferences are
// checked first, and a refused edit is never sent.
func TestApplyPrefsChecksAnEditThatSetsRoutes(t *testing.T) {
	prefs := `{"AdvertiseRoutes":["192.0.2.0/24"],"Hostname":"keep-me","ExitNodeID":"n1","CorpDNS":true,"AutoUpdate":{"Check":true,"Apply":null}}`
	f := &prefsFixture{prefs: prefs, version: "1.106.3"}
	c := f.client(t)
	if got, err := applyPrefs(c, c, prefsRequest{routes: "192.0.2.0/24", exit: true}); err != nil || got != "set off" {
		t.Fatalf("got %q, %v", got, err)
	}
	want := `{"AdvertiseRoutes":["0.0.0.0/0","::/0","192.0.2.0/24"],"Hostname":"keep-me","ExitNodeID":"n1","CorpDNS":false,` +
		`"NetfilterMode":2,"RouteAll":false,"AppConnector":{"Advertise":false},"AutoUpdate":{"Check":false,"Apply":false},"RelayServerPort":null}`
	if f.checks != 1 || !reflect.DeepEqual(jsonValue(t, f.checked), jsonValue(t, []byte(want))) {
		t.Fatalf("%d checks, body %s\nwant %s", f.checks, f.checked, want)
	}
	// A refusal leaves everything as it is and gives tailscaled's reason.
	f = &prefsFixture{prefs: prefs, version: "1.106.3", refuse: "Cannot advertise an exit node and use an exit node at the same time.\n"}
	c = f.client(t)
	got, err := applyPrefs(c, c, prefsRequest{routes: "192.0.2.0/24", exit: true})
	var refused *refusedError
	if got != "" || !errors.As(err, &refused) || refused.reason != "Cannot advertise an exit node and use an exit node at the same time." {
		t.Fatalf("got %q, %v", got, err)
	}
	if f.patches != 0 {
		t.Fatalf("a refused edit was sent")
	}
	// Through the command: exit status 5 and the reason on standard output.
	out, err := runCaptured(t, []string{"apply-prefs", f.serve(t), "192.0.2.0/24", "1", "0", "0", "0", "off"})
	if exitCode(err) != 5 || out != "refused Cannot advertise an exit node and use an exit node at the same time.\n" {
		t.Fatalf("%q, %v", out, err)
	}
}

func exitCode(err error) int {
	var e *exitError
	if errors.As(err, &e) {
		return e.code
	}
	return -1
}

func TestApplyPrefsFailures(t *testing.T) {
	for _, tc := range []struct {
		name string
		f    prefsFixture
		req  prefsRequest
		code int
	}{
		{"prefs-unreadable", prefsFixture{prefs: "{}", prefsCode: 500, version: "1.106.3"}, prefsRequest{}, 3},
		{"routes-missing", prefsFixture{prefs: "{}", version: "1.106.3"}, prefsRequest{}, 3},
		{"learning-unreadable", prefsFixture{prefs: `{"AdvertiseRoutes":[]}`, info: "oops", version: "1.106.3"}, prefsRequest{connector: true}, 3},
		{"version-missing", prefsFixture{prefs: `{"AdvertiseRoutes":[]}`}, prefsRequest{}, 3},
		{"bad-managed-route", prefsFixture{prefs: `{"AdvertiseRoutes":[]}`, version: "1.106.3"}, prefsRequest{routes: "0.0.0.0/0"}, -1},
		{"edit-refused", prefsFixture{prefs: `{"AdvertiseRoutes":[]}`, version: "1.106.3", patchCode: 400}, prefsRequest{}, 4},
		// A check without an answer stops the edit.
		{"check-failed", prefsFixture{prefs: `{"AdvertiseRoutes":[]}`, version: "1.106.3", checkCode: 500}, prefsRequest{routes: "192.0.2.0/24"}, 4},
	} {
		t.Run(tc.name, func(t *testing.T) {
			f := tc.f
			c := f.client(t)
			got, err := applyPrefs(c, c, tc.req)
			if code := exitCode(err); code != tc.code || got != "" {
				t.Fatalf("got %q, %v (exit %d)", got, err, code)
			}
			if wantPatches := map[bool]int{true: 1, false: 0}[tc.name == "edit-refused"]; f.patches != wantPatches {
				t.Fatalf("%d edits", f.patches)
			}
		})
	}
	if _, err := applyPrefs(localClient("/missing-tsks-prefs-socket"), localClient("/missing-tsks-prefs-socket"), prefsRequest{}); exitCode(err) != 3 {
		t.Fatalf("missing socket: %v", err)
	}
}

func TestApplyPrefsArguments(t *testing.T) {
	for _, args := range [][]string{
		{"apply-prefs"},
		{"apply-prefs", "s", "", "0", "0", "0", "0"},
		{"apply-prefs", "s", "", "0", "0", "0", "0", "off", "extra"},
		{"apply-prefs", "s", "", "true", "0", "0", "0", "off"},
		{"apply-prefs", "s", "", "0", "", "0", "0", "off"},
		{"apply-prefs", "s", "", "0", "0", "2", "0", "off"},
		{"apply-prefs", "s", "", "0", "0", "0", "1 ", "off"},
		{"apply-prefs", "s", "", "0", "0", "0", "0", "0"},
		{"apply-prefs", "s", "", "0", "0", "0", "0", "022913"},
	} {
		if err := run(args); err == nil || exitCode(err) != -1 {
			t.Errorf("run(%q) = %v", args, err)
		}
	}
}
