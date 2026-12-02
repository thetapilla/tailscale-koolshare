package main

import (
	"errors"
	"net"
	"strconv"
	"syscall"
)

// udpPort parses a decimal UDP port written without sign, spaces or leading
// zeros, the only form the plugin stores.
func udpPort(value string) (int, error) {
	n, err := strconv.Atoi(value)
	if err != nil || n < 1 || n > 65535 || strconv.Itoa(n) != value {
		return 0, errors.New("invalid UDP port")
	}
	return n, nil
}

// udpPortTaken lists the address families, "ipv4" and "ipv6", in which another
// socket holds the UDP port. tailscaled does not fail on a taken port: in each
// family it quietly listens on a random one instead. A family the kernel does
// not provide is not taken.
func udpPortTaken(port int) ([]string, error) {
	var taken []string
	for _, family := range []struct{ network, name string }{{"udp4", "ipv4"}, {"udp6", "ipv6"}} {
		conn, err := net.ListenUDP(family.network, &net.UDPAddr{Port: port})
		if err == nil {
			conn.Close()
			continue
		}
		switch {
		case errors.Is(err, syscall.EADDRINUSE):
			taken = append(taken, family.name)
			continue
		case errors.Is(err, syscall.EAFNOSUPPORT), errors.Is(err, syscall.EPROTONOSUPPORT), errors.Is(err, syscall.EADDRNOTAVAIL):
			continue
		}
		return nil, err
	}
	return taken, nil
}
