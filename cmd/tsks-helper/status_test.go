package main

import (
	"encoding/json"
	"io"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
)

func TestSanitizedLocalAPI(t *testing.T) {
	socket := testSocket(t)
	ln, e := net.Listen("unix", socket)
	if e != nil {
		t.Fatal(e)
	}
	mux := http.NewServeMux()
	mux.HandleFunc("/localapi/v0/status", func(w http.ResponseWriter, r *http.Request) {
		w.Write([]byte(`{"Version":"1.104.1-t9a522a978","BackendState":"Running","Self":{"Online":false,"TailscaleIPs":["100.1.2.3"],"PrimaryRoutes":["192.0.2.0/24","2001:DB8::/64","::/0","0.0.0.0/0","invalid",null,17]},"Health":["warning"],"AuthURL":"javascript:alert(1)","PrivateKey":"never-export-me"}`))
	})
	mux.HandleFunc("/localapi/v0/prefs", func(w http.ResponseWriter, r *http.Request) {
		w.Write([]byte(`{"WantRunning":true,"LoggedOut":false,"Sync":null,"AdvertiseRoutes":["192.0.2.0/24","2001:db8::/64","198.51.100.0/24","::/0","0.0.0.0/0","192.0.2.1/24","<script>",{}],"Persist":{"PrivateNodeKey":"never-export-me"}}`))
	})
	mux.HandleFunc("/localapi/v0/watch-ipn-bus", func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Query().Get("mask") != "130" {
			t.Error("wrong health mask")
		}
		w.Write([]byte(`{"Health":{"Warnings":{"not-in-map-poll":{"Text":"test"}}}}`))
	})
	srv := &http.Server{Handler: mux}
	go srv.Serve(ln)
	defer srv.Close()
	s := readStatus(socket)
	if !s.OK || !s.Monitoring || s.Online == nil || *s.Online || s.AuthURL != "" || len(s.Codes) != 1 {
		t.Fatalf("%+v", s)
	}
	if s.Version != "1.104.1" || s.VersionLong != "1.104.1-t9a522a978" {
		t.Fatalf("version contract: %+v", s)
	}
	if !reflect.DeepEqual(s.Routes.Advertised, []string{"192.0.2.0/24", "2001:db8::/64", "198.51.100.0/24"}) || !reflect.DeepEqual(s.Routes.Primary, []string{"192.0.2.0/24", "2001:db8::/64"}) {
		t.Fatalf("route contract: %+v", s.Routes)
	}
	b, _ := json.Marshal(s)
	if strings.Contains(string(b), "never-export") {
		t.Fatal("secret leaked")
	}
}

func TestRelayStatus(t *testing.T) {
	for _, tc := range []struct {
		name, prefs, sessions string
		status                int
		want                  string
	}{
		{"off", `{"RelayServerPort":null}`, "", 0, `{"port":null,"listening":false,"sessions":null}`},
		{"absent", `{}`, "", 0, `{"port":null,"listening":false,"sessions":null}`},
		{"listening", `{"RelayServerPort":22913}`,
			`{"UDPPort":22913,"Sessions":[{"Client1":{"Endpoints":["198.51.100.7:41641"]}},{"Client1":{}}]}`, 200,
			`{"port":22913,"listening":true,"sessions":2}`},
		// Not on the port the firewall opens for it.
		{"elsewhere", `{"RelayServerPort":22913}`, `{"UDPPort":30000,"Sessions":[]}`, 200,
			`{"port":22913,"listening":false,"sessions":0}`},
		{"not-running", `{"RelayServerPort":22913}`, `{"UDPPort":null,"Sessions":null}`, 200,
			`{"port":22913,"listening":false,"sessions":0}`},
		{"no-endpoint", `{"RelayServerPort":22913}`, "404 page not found", 404,
			`{"port":22913,"listening":null,"sessions":null}`},
	} {
		t.Run(tc.name, func(t *testing.T) {
			socket := testSocket(t)
			ln, err := net.Listen("unix", socket)
			if err != nil {
				t.Fatal(err)
			}
			asked := false
			srv := &http.Server{Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				switch r.URL.Path {
				case "/localapi/v0/status":
					w.Write([]byte(`{"Version":"1.106.3","BackendState":"Running"}`))
				case "/localapi/v0/prefs":
					w.Write([]byte(tc.prefs))
				case "/localapi/v0/debug-peer-relay-sessions":
					asked = true
					w.WriteHeader(tc.status)
					w.Write([]byte(tc.sessions))
				default:
					w.WriteHeader(404)
				}
			})}
			go srv.Serve(ln)
			defer srv.Close()
			s := readStatus(socket)
			b, _ := json.Marshal(s.Relay)
			if string(b) != tc.want {
				t.Fatalf("relay = %s, want %s", b, tc.want)
			}
			// Only a core with a relay port is asked about its sessions.
			if asked != (tc.status != 0) {
				t.Fatalf("sessions endpoint asked: %v", asked)
			}
			// Peer addresses never leave the helper.
			if all, _ := json.Marshal(s); strings.Contains(string(all), "198.51.100.7") {
				t.Fatalf("peer endpoint leaked: %s", all)
			}
		})
	}
	// Without the preferences the relay is unknown.
	b, _ := json.Marshal(readStatus(filepath.Join(t.TempDir(), "missing")).Relay)
	if string(b) != `{"port":null,"listening":null,"sessions":null}` {
		t.Fatalf("unavailable relay: %s", b)
	}
}

func TestReleaseVersion(t *testing.T) {
	for _, tt := range []struct{ long, short string }{
		{"1.104.1", "1.104.1"},
		{"1.104.1-t9a522a978", "1.104.1"},
		{"1.104.1-t9a522a978-g123456abc", "1.104.1"},
		{"1.104.10-t9a522a978", "1.104.10"},
		{"1.104.1-12-t9a522a978", "1.104.1-12-t9a522a978"},
		{"1.104.1-dev20261008-t9a522a978", "1.104.1-dev20261008-t9a522a978"},
		{"1.104.1-t9a522a978-dirty", "1.104.1-t9a522a978-dirty"},
		{"1.104.1-rc1", "1.104.1-rc1"},
		{"1.104.1evil", "1.104.1evil"},
		{"1.104.1-t9a522a97", "1.104.1-t9a522a97"},
		{"1.104.1-t9a522a9786", "1.104.1-t9a522a9786"},
		{"1.104.1-t9a522a97z", "1.104.1-t9a522a97z"},
		{"1.104.1-t9a522a978\n", "1.104.1-t9a522a978\n"},
		{"", ""},
	} {
		t.Run(tt.long, func(t *testing.T) {
			if got := releaseVersion(tt.long); got != tt.short {
				t.Fatalf("releaseVersion(%q) = %q, want %q", tt.long, got, tt.short)
			}
		})
	}
}
func TestUnavailableSocket(t *testing.T) {
	s := readStatus(filepath.Join(t.TempDir(), "missing"))
	if s.OK || s.Monitoring || s.Online != nil || s.Backend != "Unavailable" {
		t.Fatalf("%+v", s)
	}
	b, _ := json.Marshal(s)
	if !strings.Contains(string(b), `"routes":{"advertised":[],"primary":[]}`) {
		t.Fatalf("unavailable routes must be empty arrays: %s", b)
	}
}

func TestHealthAvailabilityWithoutControlMap(t *testing.T) {
	for _, tc := range []struct {
		name, health       string
		timeout, available bool
	}{
		{"snapshot", `{"Health":{"Warnings":{}}}`, false, true},
		{"state-store", `{"Health":{"Warnings":{"state-store-health":{}}}}`, false, true},
		{"missing", `{}`, false, false},
		{"null", `{"Health":null}`, false, false},
		{"invalid", `invalid JSON`, false, false},
		{"timeout", "", true, false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			socket := testSocket(t)
			ln, err := net.Listen("unix", socket)
			if err != nil {
				t.Fatal(err)
			}
			srv := &http.Server{Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				switch r.URL.Path {
				case "/localapi/v0/status":
					w.Write([]byte(`{"Version":"1.104.1","BackendState":"NoState","HaveNodeKey":true}`))
				case "/localapi/v0/prefs":
					w.Write([]byte(`{"WantRunning":true,"LoggedOut":false,"Sync":null}`))
				case "/localapi/v0/watch-ipn-bus":
					if tc.timeout {
						<-r.Context().Done()
						return
					}
					w.Write([]byte(tc.health))
				default:
					t.Errorf("unexpected endpoint: %s", r.URL.Path)
					w.WriteHeader(404)
				}
			})}
			go srv.Serve(ln)
			defer srv.Close()
			status := readStatus(socket)
			if !status.OK || status.Backend != "NoState" || status.Online != nil || status.Monitoring || status.HealthReady != tc.available {
				t.Fatalf("unexpected monitoring capabilities: %+v", status)
			}
			if tc.name == "state-store" && (len(status.Codes) != 1 || status.Codes[0] != "state-store-health") {
				t.Fatalf("missing storage warning: %+v", status)
			}
		})
	}
}

// runCaptured runs a helper command and returns what it printed.
func runCaptured(t *testing.T, args []string) (string, error) {
	t.Helper()
	reader, writer, err := os.Pipe()
	if err != nil {
		t.Fatal(err)
	}
	original := os.Stdout
	os.Stdout = writer
	err = run(args)
	writer.Close()
	os.Stdout = original
	out, readErr := io.ReadAll(reader)
	reader.Close()
	if readErr != nil {
		t.Fatal(readErr)
	}
	return string(out), err
}

func TestStatusVarsWritesTheSampleAndReadsItsFields(t *testing.T) {
	socket := testSocket(t)
	ln, err := net.Listen("unix", socket)
	if err != nil {
		t.Fatal(err)
	}
	mux := http.NewServeMux()
	mux.HandleFunc("/localapi/v0/status", func(w http.ResponseWriter, r *http.Request) {
		w.Write([]byte(`{"Version":"1.106.3","BackendState":"Running","Self":{"TailscaleIPs":["100.64.0.1","fd7a:115c:a1e0::1"]}}`))
	})
	mux.HandleFunc("/localapi/v0/prefs", func(w http.ResponseWriter, r *http.Request) {
		w.Write([]byte(`{"WantRunning":true,"AdvertiseRoutes":[]}`))
	})
	srv := &http.Server{Handler: mux}
	go srv.Serve(ln)
	defer srv.Close()
	dir := t.TempDir()
	file, other := filepath.Join(dir, "sample.json"), filepath.Join(dir, "other.json")
	os.WriteFile(other, []byte(`{"version":"1.106.3","build":"r3"}`), 0600)
	out, err := runCaptured(t, []string{"status", socket, "--require-ok", "--vars", file,
		"state=backend_state", "ip1=ips.1", "missing=nope", "@" + other, "build=build"})
	if want := "state='Running'\nip1='fd7a:115c:a1e0::1'\nbuild='r3'\n"; err != nil || out != want {
		t.Fatalf("%q, %v", out, err)
	}
	// The file holds what status prints, readable only by its owner.
	b, _ := os.ReadFile(file)
	var sample statusResult
	if json.Unmarshal(b, &sample) != nil || !sample.OK || sample.Backend != "Running" {
		t.Fatalf("%s", b)
	}
	if info, err := os.Stat(file); err != nil || info.Mode().Perm() != 0o600 {
		t.Fatal(info, err)
	}
	if _, err := os.Stat(file + ".tmp"); !os.IsNotExist(err) {
		t.Fatal("temporary file left")
	}
	if printed, err := runCaptured(t, []string{"status", socket}); err != nil || printed != string(b) {
		t.Fatalf("printed sample differs: %q, %v", printed, err)
	}
}

func TestStatusVarsWithoutLocalAPI(t *testing.T) {
	dir := t.TempDir()
	file, missing := filepath.Join(dir, "sample.json"), filepath.Join(dir, "no-socket")
	// A sample that must be ok but is not is neither written nor read.
	out, err := runCaptured(t, []string{"status", missing, "--require-ok", "--vars", file, "state=backend_state"})
	if out != "" || exitCode(err) != 3 {
		t.Fatalf("%q, %v", out, err)
	}
	if _, statErr := os.Stat(file); !os.IsNotExist(statErr) {
		t.Fatal("sample written")
	}
	// Otherwise the unavailable sample is written and read as usual.
	out, err = runCaptured(t, []string{"status", missing, "--vars", file, "ok=ok", "state=backend_state"})
	if err != nil || out != "ok='false'\nstate='Unavailable'\n" {
		t.Fatalf("%q, %v", out, err)
	}
	// A sample that cannot be written assigns nothing.
	out, err = runCaptured(t, []string{"status", missing, "--vars", filepath.Join(dir, "absent", "sample.json"), "ok=ok"})
	if out != "" || err == nil || exitCode(err) != -1 {
		t.Fatalf("%q, %v", out, err)
	}
	for _, args := range [][]string{{"status"}, {"status", missing, "--vars"}, {"status", missing, "--vars", ""},
		{"status", missing, "--bogus"}, {"status", missing, "--require-ok", "--bogus", file}} {
		if _, err := runCaptured(t, args); err == nil || exitCode(err) != -1 {
			t.Errorf("run(%q) = %v", args, err)
		}
	}
}
