package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"strconv"
	"strings"
	"syscall"
	"time"
)

func main() {
	if err := run(os.Args[1:]); err != nil {
		fmt.Fprintln(os.Stderr, err)
		var e *exitError
		if errors.As(err, &e) {
			os.Exit(e.code)
		}
		os.Exit(1)
	}
}

type exitError struct{ code int }

func (e *exitError) Error() string { return fmt.Sprintf("command exited %d", e.code) }
func emit(v any) error             { return json.NewEncoder(os.Stdout).Encode(v) }
func run(a []string) error {
	if len(a) == 0 {
		return errors.New("command required")
	}
	switch a[0] {
	case "apply-prefs":
		return runApplyPrefs(a)
	case "appc-prime":
		if len(a) != 2 {
			return errors.New("appc-prime SOCKET")
		}
		result, err := appcPrime(localClient(a[1]), nil, defaultPrimeTiming)
		if err != nil {
			return err
		}
		return emit(result)
	case "routes", "routes-wire":
		if len(a) != 2 {
			return fmt.Errorf("%s LIST", a[0])
		}
		parse := customRoutes
		if a[0] == "routes-wire" {
			parse = wireRoutes
		}
		list, e := parse(a[1])
		if e != nil {
			return e
		}
		fmt.Println(list)
		return nil
	case "sha256":
		if len(a) != 2 {
			return errors.New("sha256 FILE")
		}
		digest, e := fileSHA256(a[1])
		if e != nil {
			return e
		}
		fmt.Println(digest)
		return nil
	case "check-tree":
		if len(a) != 2 {
			return errors.New("check-tree ROOT")
		}
		return checkTree(a[1])
	case "fifo":
		if len(a) != 2 {
			return errors.New("fifo PATH")
		}
		return syscall.Mkfifo(a[1], 0600)
	case "temp":
		if len(a) != 2 {
			return errors.New("temp TEMPLATE")
		}
		path, e := temporaryFile(a[1])
		if e != nil {
			return e
		}
		fmt.Println(path)
		return nil
	case "elf":
		if len(a) != 3 {
			return errors.New("elf BINARY ARCH")
		}
		return checkELF(a[1], a[2])
	case "atomic-link":
		if len(a) != 3 {
			return errors.New("atomic-link TARGET LINK")
		}
		return atomicLink(a[1], a[2])
	case "log":
		if len(a) != 3 {
			return errors.New("log PATH MAX_BYTES")
		}
		n, e := strconv.ParseInt(a[2], 10, 64)
		if e != nil || n < 65536 || n > 4*1024*1024 {
			return errors.New("invalid log limit")
		}
		return logStream(os.Stdin, a[1], n)
	case "quote":
		if len(a) != 2 {
			return errors.New("quote STRING")
		}
		return emit(a[1])
	case "json-get":
		if len(a) != 3 {
			return errors.New("json-get FILE FIELD")
		}
		b, e := os.ReadFile(a[1])
		if e != nil {
			return e
		}
		var v any
		if e = json.Unmarshal(b, &v); e != nil {
			return e
		}
		if v, e = jsonField(v, a[2]); e != nil {
			return e
		}
		if s, ok := v.(string); ok {
			fmt.Println(s)
			return nil
		}
		return emit(v)
	case "json-vars":
		out, e := jsonVars(a[1:])
		if e != nil {
			return e
		}
		_, e = io.WriteString(os.Stdout, out)
		return e
	case "timeout":
		if len(a) < 3 {
			return errors.New("timeout SECONDS COMMAND...")
		}
		n, e := strconv.Atoi(a[1])
		if e != nil || n < 1 || n > 1800 {
			return errors.New("invalid deadline")
		}
		// The wrapped command gets this process's standard input, so a
		// bounded iptables-restore can read its rules from it.
		return deadlineCommandInput(time.Duration(n)*time.Second, a[2:], nil, os.Stdin, os.Stdout, os.Stderr)
	case "version":
		if len(a) != 2 {
			return errors.New("version BINARY")
		}
		var out strings.Builder
		if e := deadlineCommand(5*time.Second, []string{a[1], "version"}, append(os.Environ(), "TS_BE_CLI=1"), &out, io.Discard); e != nil {
			return e
		}
		fields := strings.Fields(out.String())
		if len(fields) == 0 || !versionRE.MatchString(fields[0]) {
			return errors.New("invalid core version")
		}
		fmt.Println(fields[0])
		return nil
	case "status":
		return runStatus(a[1:])
	case "netcheck":
		return runNetcheck(a)
	case "peers":
		return runPeers(a)
	case "connect":
		if len(a) != 2 {
			return errors.New("connect SOCKET")
		}
		result, err := connectLocal(localClient(a[1]))
		if err != nil {
			return err
		}
		return emit(result)
	case "fetch":
		if len(a) != 4 {
			return errors.New("fetch URL DEST MAX_BYTES")
		}
		n, e := strconv.ParseInt(a[3], 10, 64)
		if e != nil || n < 1 || n > maxArchive {
			return errors.New("invalid download limit")
		}
		return fetch(a[1], a[2], n)
	case "verify":
		if len(a) != 4 {
			return errors.New("verify ENVELOPE PUBKEY ARCH")
		}
		d, e := verifyFile(a[1], a[2], a[3])
		if e != nil {
			return e
		}
		return emit(d)
	case "extract":
		if len(a) != 4 {
			return errors.New("extract ARCHIVE DESCRIPTOR DEST")
		}
		return extract(a[1], a[2], a[3])
	case "keygen":
		if len(a) != 3 {
			return errors.New("keygen PRIVATE PUBLIC")
		}
		return keygen(a[1], a[2])
	case "sign":
		if len(a) != 4 {
			return errors.New("sign PAYLOAD PRIVATE ENVELOPE")
		}
		return signFile(a[1], a[2], a[3])
	case "compare":
		if len(a) != 3 {
			return errors.New("compare VERSION VERSION")
		}
		n, e := compareVersion(a[1], a[2])
		if e != nil {
			return e
		}
		fmt.Println(n)
		return nil
	case "udp-free":
		// One line per port, in order. A start of the service checks the
		// direct and the relay port with one helper start.
		if len(a) != 2 && len(a) != 3 {
			return errors.New("udp-free PORT [PORT]")
		}
		var out strings.Builder
		for _, value := range a[1:] {
			port, e := udpPort(value)
			if e != nil {
				return e
			}
			taken, e := udpPortTaken(port)
			if e != nil {
				return e
			}
			if len(taken) == 0 {
				out.WriteString("free\n")
			} else {
				out.WriteString("busy ")
				out.WriteString(strings.Join(taken, " "))
				out.WriteString("\n")
			}
		}
		_, e := io.WriteString(os.Stdout, out.String())
		return e
	case "cidr":
		if len(a) != 3 {
			return errors.New("cidr IP NETMASK")
		}
		s, e := ipv4CIDR(a[1], a[2])
		if e != nil {
			return e
		}
		fmt.Println(s)
		return nil
	}
	return errors.New("unknown command")
}
func deadlineCommand(d time.Duration, args, env []string, out, errOut io.Writer) error {
	return deadlineCommandInput(d, args, env, nil, out, errOut)
}

// deadlineCommandInput is deadlineCommand with the child's standard input:
// nil gives it /dev/null, an *os.File is passed on as the descriptor itself.
func deadlineCommandInput(d time.Duration, args, env []string, in io.Reader, out, errOut io.Writer) error {
	cmd := exec.Command(args[0], args[1:]...)
	cmd.Stdin = in
	cmd.Stdout = out
	cmd.Stderr = errOut
	cmd.Env = env
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	if e := cmd.Start(); e != nil {
		return e
	}
	done := make(chan error, 1)
	go func() { done <- cmd.Wait() }()
	timer := time.NewTimer(d)
	defer timer.Stop()
	select {
	case e := <-done:
		if e == nil {
			return nil
		}
		var ex *exec.ExitError
		if errors.As(e, &ex) {
			n := ex.ExitCode()
			if n < 0 {
				n = 1
			}
			return &exitError{n}
		}
		return e
	case <-timer.C:
		_ = syscall.Kill(-cmd.Process.Pid, syscall.SIGTERM)
		select {
		case <-done:
		case <-time.After(500 * time.Millisecond):
			_ = syscall.Kill(-cmd.Process.Pid, syscall.SIGKILL)
			<-done
		}
		return &exitError{124}
	}
}
