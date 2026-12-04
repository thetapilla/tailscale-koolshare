package main

import (
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

func TestJSONVarsMatchesJSONGetAndQuotesForShell(t *testing.T) {
	dir := t.TempDir()
	status := filepath.Join(dir, "status.json")
	descriptor := filepath.Join(dir, "descriptor.json")
	os.WriteFile(status, []byte(`{"ok":true,"backend_state":"Running","online":null,"ips":["100.64.0.1","fd7a::1"],
		"health_messages":["it's <fine> & \"quoted\""],"version":"1.106.3\n\n","weird":"a'b\nc\u0000d","routes":{"advertised":[],"primary":[]}}`), 0600)
	os.WriteFile(descriptor, []byte(`{"version":"1.106.3","build":"r3"}`), 0600)
	out, err := jsonVars([]string{"@" + status, "ok=ok", "state=backend_state", "online=online", "ip=ips.1",
		"messages=health_messages", "version=version", "weird=weird", "routes=routes", "missing=nope", "past=ips.9",
		"@" + filepath.Join(dir, "absent.json"), "lost=version",
		"@" + descriptor, "installed=version", "build=build"})
	if err != nil {
		t.Fatal(err)
	}
	want := strings.Join([]string{
		"ok='true'", "state='Running'", "online='null'", "ip='fd7a::1'",
		`messages='["it'\''s \u003cfine\u003e \u0026 \"quoted\""]'`,
		"version='1.106.3'", "weird='a'\\''b\ncd'", `routes='{"advertised":[],"primary":[]}'`,
		"installed='1.106.3'", "build='r3'", ""}, "\n")
	if out != want {
		t.Fatalf("got\n%s\nwant\n%s", out, want)
	}
	// The shell must read back exactly what json-get would have printed.
	script := out + `printf '%s|%s|%s|%s' "$weird" "$messages" "$ok" "$ip"`
	got, err := exec.Command("sh", "-c", script).Output()
	if err != nil {
		t.Fatal(err)
	}
	if string(got) != "a'b\ncd|[\"it's \\u003cfine\\u003e \\u0026 \\\"quoted\\\"\"]|true|fd7a::1" {
		t.Fatalf("shell read %q", got)
	}
}

func TestJSONVarsRejectsUnsafeNamesAndOrphanFields(t *testing.T) {
	dir := t.TempDir()
	file := filepath.Join(dir, "x.json")
	os.WriteFile(file, []byte(`{"a":"1"}`), 0600)
	for _, args := range [][]string{
		{"a=a"},                // no file selected yet
		{"@" + file, "PATH=a"}, // uppercase could replace the environment
		{"@" + file, "IFS=a"},  // nor field splitting
		{"@" + file, "_x=a"},   // nor a reserved-looking name
		{"@" + file, "x-y=a"},  // not an identifier
		{"@" + file, "x="},     // no field
		{"@" + file, "a"},      // no assignment
		{"@" + file, "x;rm=a"}, // never shell syntax
		{"@" + file, strings.Repeat("a", 33) + "=a"},
	} {
		if out, err := jsonVars(args); err == nil {
			t.Fatalf("%q accepted: %q", args, out)
		}
	}
	if out, err := jsonVars([]string{"@" + file, "value=a", "list_9=a"}); err != nil || out != "value='1'\nlist_9='1'\n" {
		t.Fatalf("valid names rejected: %q %v", out, err)
	}
}

func TestJSONVarsSkipsUnparsableDocuments(t *testing.T) {
	dir := t.TempDir()
	broken := filepath.Join(dir, "broken.json")
	good := filepath.Join(dir, "good.json")
	os.WriteFile(broken, []byte(`{"a":`), 0600)
	os.WriteFile(good, []byte(`{"a":"ok"}`), 0600)
	out, err := jsonVars([]string{"@" + broken, "a=a", "@" + dir, "b=a", "@" + good, "c=a"})
	if err != nil || out != "c='ok'\n" {
		t.Fatalf("got %q %v", out, err)
	}
}
