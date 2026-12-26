package main

import (
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"
)

func TestAtomicCorePointer(t *testing.T) {
	dir := t.TempDir()
	for _, v := range []string{"old", "new"} {
		os.MkdirAll(filepath.Join(dir, "cores", v), 0700)
	}
	p := filepath.Join(dir, "current")
	if e := atomicLink("cores/old", p); e != nil {
		t.Fatal(e)
	}
	if e := atomicLink("cores/new", p); e != nil {
		t.Fatal(e)
	}
	v, e := os.Readlink(p)
	if e != nil || v != "cores/new" {
		t.Fatal(v, e)
	}
	if e = atomicLink("../outside", p); e == nil {
		t.Fatal("unsafe link accepted")
	}
}
func TestLogRedactionAndBounds(t *testing.T) {
	dir := t.TempDir()
	p := filepath.Join(dir, "daemon.log")
	input := strings.Repeat("safe line\n", 10000) + "https://login.tailscale.com/a/test-token tskey-auth-private token=private-value\n" + strings.Repeat("x", 100000) + "\nend\n"
	if e := logStream(strings.NewReader(input), p, 65536); e != nil {
		t.Fatal(e)
	}
	for _, file := range []string{p, p + ".1"} {
		b, e := os.ReadFile(file)
		if e != nil {
			t.Fatal(e)
		}
		if len(b) > 65536 || strings.Contains(string(b), "test-token") || strings.Contains(string(b), "auth-private") || strings.Contains(string(b), "private-value") {
			t.Fatal("unbounded or sensitive log")
		}
	}
	b, _ := os.ReadFile(p)
	if !strings.Contains(string(b), "end") || !strings.Contains(string(b), "oversized") {
		t.Fatal("reader did not recover after oversized line")
	}
}

func TestCredentialsAreRedactedInTheFormsLogsUse(t *testing.T) {
	for _, s := range []string{
		"Authorization: Bearer secret-part.eyJhbGciOi_1~x+/==",
		`{"access_token":"secret-part","expires_in":3600}`,
		`body {\"id_token\": \"secret-part\"}`,
		"password=secret-part&next=1",
		// A value ends at its closing quote, not at a character it escapes.
		`{"password":"pre\\secret-part"}`, `{"password":"pre\"secret-part"}`, `{"password":"\u0070secret-part"}`,
		`body {\"token\":\"pre\\\"secret-part\"}`, `body {\"token\":\"pre\\\\secret-part\"}`, `body {\"token\":\"\\u0070secret-part\"}`,
		`password="pass secret-part"`, `password="pass\" secret-part"`, `password='pass secret-part'`, `password=\"pass secret-part\"`,
		// A header names its scheme, so the credential may be of any length.
		"Authorization: Bearer secret-part", "Proxy-Authorization: Basic secret-part==", `"Authorization":["Bearer secret-part"]`,
	} {
		if got := redact(s); strings.Contains(got, "secret-part") || !strings.Contains(got, "[credential redacted]") {
			t.Errorf("%s -> %s", s, got)
		}
	}
	// Words that only resemble one stay readable.
	for _, s := range []string{"a bearer of news", `{"token":null}`, "the token expired", "token: 3 left", "needs machine authorization: visit the console"} {
		if got := redact(s); got != s {
			t.Errorf("%s -> %s", s, got)
		}
	}
}

func TestALineThatGrowsWithRedactionKeepsTheLimit(t *testing.T) {
	p := filepath.Join(t.TempDir(), "daemon.log")
	if e := logStream(strings.NewReader(strings.Repeat("token=a ", 8000)+"\nend\n"), p, 65536); e != nil {
		t.Fatal(e)
	}
	b, e := os.ReadFile(p)
	if e != nil || string(b) != "[oversized log entry omitted]\nend\n" {
		t.Fatalf("%d bytes, %v", len(b), e)
	}
}

func TestFirmwareFilePrimitives(t *testing.T) {
	dir := t.TempDir()
	t.Setenv("PATH", dir)
	seen := map[string]bool{}
	for range 32 {
		name, e := temporaryFile(filepath.Join(dir, ".status.XXXXXX"))
		if e != nil || seen[name] || filepath.Dir(name) != dir {
			t.Fatal(name, e)
		}
		seen[name] = true
		st, e := os.Lstat(name)
		if e != nil || !st.Mode().IsRegular() || st.Mode().Perm() != 0600 || st.Size() != 0 {
			t.Fatal(st, e)
		}
	}
	for _, template := range []string{filepath.Join(dir, "plain"), filepath.Join(dir, "missing", "xXXXXXX")} {
		if _, e := temporaryFile(template); e == nil {
			t.Fatal("invalid template accepted", template)
		}
	}
	fifo := filepath.Join(dir, "daemon.pipe")
	if e := run([]string{"fifo", fifo}); e != nil {
		t.Fatal(e)
	}
	st, e := os.Lstat(fifo)
	if e != nil || st.Mode()&os.ModeNamedPipe == 0 || st.Mode().Perm() != 0600 {
		t.Fatal(st, e)
	}
	if e := run([]string{"fifo", fifo}); e == nil {
		t.Fatal("existing FIFO replaced")
	}
	file := filepath.Join(dir, "keep")
	os.WriteFile(file, []byte("preserved"), 0600)
	link := filepath.Join(dir, "link")
	os.Symlink(file, link)
	for _, path := range []string{file, link} {
		if e := run([]string{"fifo", path}); e == nil {
			t.Fatal("existing path replaced", path)
		}
	}
	b, _ := os.ReadFile(file)
	if string(b) != "preserved" {
		t.Fatal("existing data modified")
	}
	for _, args := range [][]string{{"fifo"}, {"temp"}, {"temp", "invalid"}} {
		if e := run(args); e == nil {
			t.Fatal("invalid command accepted", args)
		}
	}
}

func TestLogNeverFollowsALinkOrWaitsOnAFIFO(t *testing.T) {
	dir := t.TempDir()
	target := filepath.Join(dir, "unrelated")
	os.WriteFile(target, []byte("keep\n"), 0o600)
	link := filepath.Join(dir, "job.log")
	if err := os.Symlink(target, link); err != nil {
		t.Fatal(err)
	}
	if err := logStream(strings.NewReader("line\n"), link, 65536); err == nil {
		t.Fatal("wrote through a link")
	}
	if b, _ := os.ReadFile(target); string(b) != "keep\n" {
		t.Fatalf("link target changed: %q", b)
	}
	fifo := filepath.Join(dir, "fifo.log")
	if err := syscall.Mkfifo(fifo, 0o600); err != nil {
		t.Fatal(err)
	}
	done := make(chan error, 1)
	go func() { done <- logStream(strings.NewReader("line\n"), fifo, 65536) }()
	select {
	case err := <-done:
		if err == nil {
			t.Fatal("wrote to a FIFO")
		}
	case <-time.After(5 * time.Second):
		t.Fatal("blocked on a FIFO")
	}
	// A regular file is appended to as before.
	file := filepath.Join(dir, "ok.log")
	if err := logStream(strings.NewReader("one\ntwo\n"), file, 65536); err != nil {
		t.Fatal(err)
	}
	if b, _ := os.ReadFile(file); string(b) != "one\ntwo\n" {
		t.Fatalf("%q", b)
	}
}
