package main

import (
	"io"
	"net"
	"os"
	"strconv"
	"strings"
	"testing"
)

func TestUDPPortParsing(t *testing.T) {
	for _, value := range []string{"1", "1024", "22893", "65535"} {
		if n, err := udpPort(value); err != nil || strconv.Itoa(n) != value {
			t.Fatalf("%q: %d, %v", value, n, err)
		}
	}
	for _, value := range []string{"", "0", "65536", "022893", "+22893", "-1", " 22893", "22893 ", "2e4", "0x5975", "99999999999999999999"} {
		if _, err := udpPort(value); err == nil {
			t.Fatalf("accepted %q", value)
		}
	}
}

func udpFreeOutput(t *testing.T, port string) (string, error) {
	t.Helper()
	reader, writer, err := os.Pipe()
	if err != nil {
		t.Fatal(err)
	}
	original := os.Stdout
	os.Stdout = writer
	err = run([]string{"udp-free", port})
	writer.Close()
	os.Stdout = original
	output, readErr := io.ReadAll(reader)
	reader.Close()
	if readErr != nil {
		t.Fatal(readErr)
	}
	return string(output), err
}

func TestUDPFreeFindsATakenPortInEitherFamily(t *testing.T) {
	for _, family := range []struct {
		network string
		ip      net.IP
		name    string
	}{{"udp4", net.IPv4zero, "ipv4"}, {"udp6", net.IPv6unspecified, "ipv6"}} {
		conn, err := net.ListenUDP(family.network, &net.UDPAddr{IP: family.ip})
		if err != nil {
			if family.network == "udp6" {
				t.Logf("no IPv6 on this host: %v", err)
				continue
			}
			t.Fatal(err)
		}
		port := strconv.Itoa(conn.LocalAddr().(*net.UDPAddr).Port)
		output, err := udpFreeOutput(t, port)
		// Only the family that holds the port is reported.
		if err != nil || output != "busy "+family.name+"\n" {
			conn.Close()
			t.Fatalf("%s holder: output=%q err=%v", family.network, output, err)
		}
		conn.Close()
		output, err = udpFreeOutput(t, port)
		if err != nil || output != "free\n" {
			t.Fatalf("%s released: output=%q err=%v", family.network, output, err)
		}
	}
}

func TestUDPFreeReportsBothFamilies(t *testing.T) {
	four, err := net.ListenUDP("udp4", &net.UDPAddr{IP: net.IPv4zero})
	if err != nil {
		t.Fatal(err)
	}
	defer four.Close()
	port := four.LocalAddr().(*net.UDPAddr).Port
	six, err := net.ListenUDP("udp6", &net.UDPAddr{IP: net.IPv6unspecified, Port: port})
	if err != nil {
		t.Skipf("no IPv6 socket on port %d: %v", port, err)
	}
	defer six.Close()
	output, err := udpFreeOutput(t, strconv.Itoa(port))
	if err != nil || output != "busy ipv4 ipv6\n" {
		t.Fatalf("output=%q err=%v", output, err)
	}
}

func TestUDPFreeAnswersEachPortInOrder(t *testing.T) {
	conn, err := net.ListenUDP("udp4", &net.UDPAddr{IP: net.IPv4zero})
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	taken := strconv.Itoa(conn.LocalAddr().(*net.UDPAddr).Port)
	probe, err := net.ListenUDP("udp4", &net.UDPAddr{IP: net.IPv4zero})
	if err != nil {
		t.Fatal(err)
	}
	free := strconv.Itoa(probe.LocalAddr().(*net.UDPAddr).Port)
	probe.Close()
	for _, tc := range []struct {
		args []string
		want []string
	}{{[]string{free, taken}, []string{"free", "busy ipv4"}}, {[]string{taken, free}, []string{"busy ipv4", "free"}}} {
		output, err := runCaptured(t, append([]string{"udp-free"}, tc.args...))
		// Another program may take a family of the free port meanwhile; only
		// the order and the held port are certain.
		lines := strings.Split(strings.TrimSuffix(output, "\n"), "\n")
		if err != nil || len(lines) != 2 {
			t.Fatalf("%q: output=%q err=%v", tc.args, output, err)
		}
		for i, want := range tc.want {
			if strings.HasPrefix(want, "busy") && !strings.HasPrefix(lines[i], want) {
				t.Fatalf("%q: line %d = %q, want %q", tc.args, i, lines[i], want)
			}
		}
	}
}

func TestUDPFreeRejectsInvalidArguments(t *testing.T) {
	for _, args := range [][]string{{"udp-free"}, {"udp-free", "0"}, {"udp-free", "65536"}, {"udp-free", "022893"},
		{"udp-free", "22893", "extra"}, {"udp-free", "22893", "22913", "22914"}} {
		// Nothing is printed for a request with any invalid port.
		if output, err := runCaptured(t, args); err == nil || output != "" {
			t.Fatalf("accepted %q: %q", args, output)
		}
	}
}
