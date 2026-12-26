package main

import (
	"archive/tar"
	"compress/gzip"
	"context"
	"crypto/ed25519"
	"crypto/rand"
	"crypto/sha256"
	"crypto/tls"
	"crypto/x509"
	"encoding/base64"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"sync/atomic"
	"syscall"
	"time"
)

const maxCore int64 = 12 * 1024 * 1024
const maxArchive int64 = 13 * 1024 * 1024

// Release downloads come from GitHub. The mirror holds copies under the same
// relative path and is not trusted: the signed feed and the hashes it carries
// still decide what is accepted, so the mirror can only fail, never forge.
const releasePrefix = "https://github.com/thetapilla/tailscale-koolshare/releases/download/"
const mirrorHost = "tscore.thetapilla.xyz"

var mirrorPath = regexp.MustCompile(`^/(core-stable/manifest\.json|core-v[0-9]+\.[0-9]+\.[0-9]+-r[1-9][0-9]{0,5}/tailscale-core_[0-9]+\.[0-9]+\.[0-9]+_r[1-9][0-9]{0,5}_(arm|arm64)\.tar\.gz)$`)

// A source that stops sending is abandoned after downloadIdle so the next one
// gets its turn. The mirror is slower from some networks and has longer in total.
const downloadIdle = 30 * time.Second
const releaseTotal = 180 * time.Second
const mirrorTotal = 480 * time.Second

var versionRE = regexp.MustCompile(`^[0-9]+\.[0-9]+\.[0-9]+$`)
var buildRE = regexp.MustCompile(`^r[1-9][0-9]{0,5}$`)
var hex40 = regexp.MustCompile(`^[a-f0-9]{40}$`)
var hex64 = regexp.MustCompile(`^[a-f0-9]{64}$`)

type artifact struct {
	URL       string `json:"url"`
	Size      int64  `json:"size"`
	SHA       string `json:"sha256"`
	Unpacked  int64  `json:"unpacked_size"`
	BinarySHA string `json:"binary_sha256"`
}
type payload struct {
	Schema    int                 `json:"schema"`
	Channel   string              `json:"channel"`
	Version   string              `json:"version"`
	Build     string              `json:"build"`
	Commit    string              `json:"source_commit"`
	Recipe    string              `json:"recipe_sha256"`
	Created   string              `json:"created_at"`
	Artifacts map[string]artifact `json:"artifacts"`
}
type envelope struct {
	Payload   string `json:"payload"`
	Signature string `json:"signature"`
}
type descriptor struct {
	artifact
	Version string `json:"version"`
	Build   string `json:"build"`
	Arch    string `json:"arch"`
	Commit  string `json:"source_commit"`
	Recipe  string `json:"recipe_sha256"`
}

func compareVersion(a, b string) (int, error) {
	if !versionRE.MatchString(a) || !versionRE.MatchString(b) {
		return 0, errors.New("invalid version")
	}
	aa := strings.Split(a, ".")
	bb := strings.Split(b, ".")
	for i := range aa {
		x, e := strconv.ParseUint(aa[i], 10, 32)
		if e != nil {
			return 0, e
		}
		y, e := strconv.ParseUint(bb[i], 10, 32)
		if e != nil {
			return 0, e
		}
		if x < y {
			return -1, nil
		}
		if x > y {
			return 1, nil
		}
	}
	return 0, nil
}
func readLimited(path string, max int64) ([]byte, error) {
	f, e := os.Open(path)
	if e != nil {
		return nil, e
	}
	defer f.Close()
	b, e := io.ReadAll(io.LimitReader(f, max+1))
	if int64(len(b)) > max {
		return nil, errors.New("file too large")
	}
	return b, e
}
func readKey(path string, size int) ([]byte, error) {
	b, e := readLimited(path, 512)
	if e != nil {
		return nil, e
	}
	k, e := hex.DecodeString(strings.TrimSpace(string(b)))
	if e != nil || len(k) != size {
		return nil, errors.New("invalid signing key")
	}
	return k, nil
}
func keygen(private, public string) error {
	pub, priv, e := ed25519.GenerateKey(rand.Reader)
	if e != nil {
		return e
	}
	if e = writeExclusive(private, []byte(hex.EncodeToString(priv)+"\n"), 0600); e != nil {
		return e
	}
	return writeExclusive(public, []byte(hex.EncodeToString(pub)+"\n"), 0644)
}
func writeExclusive(path string, b []byte, mode os.FileMode) error {
	f, e := os.OpenFile(path, os.O_WRONLY|os.O_CREATE|os.O_EXCL, mode)
	if e != nil {
		return e
	}
	defer f.Close()
	if _, e = f.Write(b); e != nil {
		return e
	}
	return f.Sync()
}
func signFile(input, key, output string) error {
	b, e := readLimited(input, 32768)
	if e != nil {
		return e
	}
	var p payload
	if e = json.Unmarshal(b, &p); e != nil {
		return e
	}
	if e = validPayload(p); e != nil {
		return e
	}
	k, e := readKey(key, ed25519.PrivateKeySize)
	if e != nil {
		return e
	}
	v := envelope{base64.StdEncoding.EncodeToString(b), base64.StdEncoding.EncodeToString(ed25519.Sign(k, b))}
	out, e := json.Marshal(v)
	if e != nil {
		return e
	}
	return os.WriteFile(output, append(out, '\n'), 0644)
}
func validPayload(p payload) error {
	if p.Schema != 1 || p.Channel != "stable" || !versionRE.MatchString(p.Version) || !buildRE.MatchString(p.Build) || !hex40.MatchString(p.Commit) || !hex64.MatchString(p.Recipe) {
		return errors.New("invalid feed metadata")
	}
	if _, e := time.Parse(time.RFC3339, p.Created); e != nil {
		return errors.New("invalid feed date")
	}
	if len(p.Artifacts) != 2 {
		return errors.New("both architectures required")
	}
	for _, arch := range []string{"arm", "arm64"} {
		a, ok := p.Artifacts[arch]
		if !ok {
			return errors.New("architecture missing")
		}
		d := descriptor{a, p.Version, p.Build, arch, p.Commit, p.Recipe}
		if e := validDescriptor(d); e != nil {
			return e
		}
	}
	return nil
}
func validDescriptor(d descriptor) error {
	if !versionRE.MatchString(d.Version) || !buildRE.MatchString(d.Build) || !hex40.MatchString(d.Commit) || !hex64.MatchString(d.Recipe) || (d.Arch != "arm" && d.Arch != "arm64") {
		return errors.New("invalid core metadata")
	}
	if d.Size <= 0 || d.Size > maxArchive || d.Unpacked <= 0 || d.Unpacked > maxCore || !hex64.MatchString(d.SHA) || !hex64.MatchString(d.BinarySHA) {
		return errors.New("invalid core size or hash")
	}
	want := fmt.Sprintf("https://github.com/thetapilla/tailscale-koolshare/releases/download/core-v%s-%s/tailscale-core_%s_%s_%s.tar.gz", d.Version, d.Build, d.Version, d.Build, d.Arch)
	if d.URL != want {
		return errors.New("untrusted core URL")
	}
	return nil
}
func verifyFile(input, key, arch string) (descriptor, error) {
	var zero descriptor
	b, e := readLimited(input, 65536)
	if e != nil {
		return zero, e
	}
	var v envelope
	if e = json.Unmarshal(b, &v); e != nil {
		return zero, e
	}
	raw, e := base64.StdEncoding.DecodeString(v.Payload)
	if e != nil || len(raw) > 32768 {
		return zero, errors.New("invalid payload")
	}
	sig, e := base64.StdEncoding.DecodeString(v.Signature)
	if e != nil {
		return zero, e
	}
	pub, e := readKey(key, ed25519.PublicKeySize)
	if e != nil {
		return zero, e
	}
	if !ed25519.Verify(pub, raw, sig) {
		return zero, errors.New("signature verification failed")
	}
	var p payload
	if e = json.Unmarshal(raw, &p); e != nil {
		return zero, e
	}
	if e = validPayload(p); e != nil {
		return zero, e
	}
	a, ok := p.Artifacts[arch]
	if !ok {
		return zero, errors.New("unsupported architecture")
	}
	return descriptor{a, p.Version, p.Build, arch, p.Commit, p.Recipe}, nil
}
func trustedURL(s string, redirect bool) bool {
	u, e := url.Parse(s)
	if e != nil || u.Scheme != "https" || u.User != nil || u.Port() != "" || u.Fragment != "" {
		return false
	}
	switch u.Hostname() {
	case "github.com":
		return strings.HasPrefix(u.Path, "/thetapilla/tailscale-koolshare/releases/download/")
	case "release-assets.githubusercontent.com", "objects.githubusercontent.com":
		return redirect
	case mirrorHost:
		// Only the published files, requested directly.
		return !redirect && u.RawQuery == "" && u.RawPath == "" && mirrorPath.MatchString(u.Path)
	}
	return false
}

// mirrorURL returns the mirror copy of a release download, or "" when the
// mirror does not carry that file.
func mirrorURL(src string) string {
	if !strings.HasPrefix(src, releasePrefix) {
		return ""
	}
	m := "https://" + mirrorHost + "/" + src[len(releasePrefix):]
	if !trustedURL(m, false) {
		return ""
	}
	return m
}

type source struct {
	name     string // goes before the reason when it fails
	url      string
	redirect func(*http.Request, []*http.Request) error
	total    time.Duration
}

// downloadReason is a failure in the words the page shows after a source's name.
type downloadReason string

func (r downloadReason) Error() string { return string(r) }

const badRedirect = downloadReason("重定向到不允许的地址")
const tooLarge = downloadReason("返回的文件过大")

func releaseRedirect(r *http.Request, via []*http.Request) error {
	if len(via) > 5 || !trustedURL(r.URL.String(), true) {
		return badRedirect
	}
	return nil
}
func noRedirect(*http.Request, []*http.Request) error { return badRedirect }

// fetch downloads a release file, falling back to the mirror when GitHub fails.
// It prints "mirror" when the mirror supplied the file. Its error names both
// reasons, for the page to show.
func fetch(src, dest string, limit int64) error {
	if !trustedURL(src, false) {
		return errors.New("download URL not allowed")
	}
	sources := []source{{"GitHub ", src, releaseRedirect, releaseTotal}}
	if m := mirrorURL(src); m != "" {
		sources = append(sources, source{"镜像", m, noRedirect, mirrorTotal})
	}
	used, e := fetchFrom(sources, dest, limit, downloadIdle)
	if e == nil && used > 0 {
		fmt.Println("mirror")
	}
	return e
}

// fetchFrom stores the first complete download and reports which source gave it.
func fetchFrom(sources []source, dest string, limit int64, idle time.Duration) (int, error) {
	var failures []string
	for i, s := range sources {
		e := fetchSource(s, dest, limit, idle)
		if e == nil {
			return i, nil
		}
		failures = append(failures, s.name+downloadFailure(e))
	}
	return -1, errors.New(strings.Join(failures, "，"))
}

// fetchSource downloads from one source within its total time. The dialer
// prefers IPv6 and changes to IPv4 only as long as nothing has connected. Some
// networks let an IPv6 connection open, then reset it or drop what follows: a
// download that fails after one is tried once more over IPv4.
func fetchSource(s source, dest string, limit int64, idle time.Duration) error {
	ctx, cancel := context.WithTimeout(context.Background(), s.total)
	defer cancel()
	var ipv6 atomic.Bool
	e := download(ctx, s, "tcp", &ipv6, dest, limit, idle)
	if e != nil && ipv6.Load() {
		e = download(ctx, s, "tcp4", &ipv6, dest, limit, idle)
	}
	return e
}

// dialSource connects to a source; tests replace it.
var dialSource = (&net.Dialer{Timeout: 30 * time.Second, KeepAlive: 30 * time.Second}).DialContext

// progress postpones the stall timer whenever the body delivers data.
type progress struct {
	body  io.Reader
	stall *time.Timer
	idle  time.Duration
}

func (p *progress) Read(b []byte) (int, error) {
	n, e := p.body.Read(b)
	if n > 0 {
		p.stall.Reset(p.idle)
	}
	return n, e
}

// download makes one attempt over network, "tcp" or "tcp4", and sets ipv6 when
// it opened a connection over IPv6.
func download(ctx context.Context, s source, network string, ipv6 *atomic.Bool, dest string, limit int64, idle time.Duration) error {
	ctx, cancel := context.WithCancel(ctx)
	defer cancel()
	stall := time.AfterFunc(idle, cancel)
	defer stall.Stop()
	req, e := http.NewRequestWithContext(ctx, http.MethodGet, s.url, nil)
	if e != nil {
		return e
	}
	req.Header.Set("User-Agent", "tsks-helper")
	t := http.DefaultTransport.(*http.Transport).Clone()
	defer t.CloseIdleConnections()
	t.DialContext = func(ctx context.Context, _, addr string) (net.Conn, error) {
		c, e := dialSource(ctx, network, addr)
		if e == nil {
			if a, ok := c.RemoteAddr().(*net.TCPAddr); ok && a.IP.To4() == nil {
				ipv6.Store(true)
			}
		}
		return c, e
	}
	c := &http.Client{CheckRedirect: s.redirect, Transport: t}
	r, e := c.Do(req)
	if e != nil {
		return downloadError(ctx, e)
	}
	defer r.Body.Close()
	stall.Reset(idle)
	if r.StatusCode != 200 {
		return downloadReason("返回 HTTP " + strconv.Itoa(r.StatusCode))
	}
	if r.ContentLength > limit {
		return tooLarge
	}
	f, e := os.CreateTemp(filepath.Dir(dest), ".download-*")
	if e != nil {
		return e
	}
	name := f.Name()
	defer os.Remove(name)
	n, e := io.Copy(f, io.LimitReader(&progress{r.Body, stall, idle}, limit+1))
	if e == nil && n > limit {
		e = tooLarge
	}
	if e == nil {
		e = f.Sync()
	}
	closeErr := f.Close()
	if e != nil {
		return downloadError(ctx, e)
	}
	if closeErr != nil {
		return closeErr
	}
	return os.Rename(name, dest)
}

// downloadError names the timer that ended a transfer instead of "context canceled".
func downloadError(ctx context.Context, e error) error {
	switch ctx.Err() {
	case context.Canceled:
		return downloadReason("长时间没有传来数据")
	case context.DeadlineExceeded:
		return downloadReason("下载超时")
	}
	return e
}

// downloadFailure says in a few words why a source failed, without addresses.
func downloadFailure(e error) string {
	var reason downloadReason
	var dns *net.DNSError
	var invalid x509.CertificateInvalidError
	var cert *tls.CertificateVerificationError
	var timeout net.Error
	switch {
	case errors.As(e, &reason):
		return string(reason)
	case errors.As(e, &dns):
		return "域名解析失败"
	case errors.As(e, &invalid) && invalid.Reason == x509.Expired:
		return "证书不在有效期内（请检查系统时间）"
	case errors.As(e, &cert):
		return "证书校验失败"
	case errors.Is(e, syscall.ECONNRESET), errors.Is(e, syscall.EPIPE):
		return "连接被重置"
	case errors.Is(e, syscall.ECONNREFUSED):
		return "连接被拒绝"
	case errors.Is(e, syscall.ENETUNREACH), errors.Is(e, syscall.EHOSTUNREACH):
		return "网络不可达"
	case errors.Is(e, io.EOF), errors.Is(e, io.ErrUnexpectedEOF):
		return "连接中断"
	case errors.As(e, &timeout) && timeout.Timeout():
		return "连接超时"
	}
	// The innermost error: the ones around it carry the URL and addresses. What
	// a server sent may hold some as well, and Go quotes it.
	for inner := e; inner != nil; inner = errors.Unwrap(inner) {
		e = inner
	}
	text, _, _ := strings.Cut(e.Error(), `"`)
	return strings.TrimSuffix("出错："+strings.TrimSpace(plainText(text, 120)), "：")
}
func extract(src, meta, dest string) error {
	b, e := readLimited(meta, 65536)
	if e != nil {
		return e
	}
	var d descriptor
	if e = json.Unmarshal(b, &d); e != nil {
		return e
	}
	if e = validDescriptor(d); e != nil {
		return e
	}
	f, e := os.Open(src)
	if e != nil {
		return e
	}
	defer f.Close()
	st, e := f.Stat()
	if e != nil {
		return e
	}
	if st.Size() != d.Size {
		return errors.New("archive size mismatch")
	}
	sum := sha256.New()
	if _, e = io.Copy(sum, io.LimitReader(f, maxArchive+1)); e != nil {
		return e
	}
	if hex.EncodeToString(sum.Sum(nil)) != d.SHA {
		return errors.New("archive hash mismatch")
	}
	if _, e = f.Seek(0, 0); e != nil {
		return e
	}
	if _, e = os.Lstat(dest); !os.IsNotExist(e) {
		return errors.New("extraction destination must not exist")
	}
	if e = os.Mkdir(dest, 0700); e != nil {
		return e
	}
	ok := false
	defer func() {
		if !ok {
			_ = os.RemoveAll(dest)
		}
	}()
	gz, e := gzip.NewReader(f)
	if e != nil {
		return e
	}
	defer gz.Close()
	tr := tar.NewReader(io.LimitReader(gz, maxCore+65536))
	h, e := tr.Next()
	if e != nil {
		return e
	}
	// archive/tar already reports a legacy TypeRegA file as TypeReg.
	if h.Name != "tailscale.combined" || h.Typeflag != tar.TypeReg || h.Size != d.Unpacked || len(h.PAXRecords) != 0 {
		return errors.New("unexpected core archive member")
	}
	out, e := os.OpenFile(filepath.Join(dest, "tailscale.combined"), os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0700)
	if e != nil {
		return e
	}
	sum = sha256.New()
	_, e = io.Copy(io.MultiWriter(out, sum), tr)
	if e == nil {
		e = out.Sync()
	}
	out.Close()
	if e != nil {
		return e
	}
	if hex.EncodeToString(sum.Sum(nil)) != d.BinarySHA {
		return errors.New("binary hash mismatch")
	}
	if _, e = tr.Next(); e != io.EOF {
		return errors.New("extra archive member")
	}
	if e = checkELF(filepath.Join(dest, "tailscale.combined"), d.Arch); e != nil {
		return e
	}
	if e = os.Chmod(filepath.Join(dest, "tailscale.combined"), 0755); e != nil {
		return e
	}
	for _, name := range []string{"tailscale", "tailscaled"} {
		if e = os.Symlink("tailscale.combined", filepath.Join(dest, name)); e != nil {
			return e
		}
	}
	if e = os.WriteFile(filepath.Join(dest, "descriptor.json"), b, 0644); e != nil {
		return e
	}
	ok = true
	return nil
}

// checkELF validates a core without executing it or invoking firmware utilities.
// The installer and the update archive reader use the same architecture checks.
func checkELF(path, arch string) error {
	var wantClass byte
	var wantMachine uint16
	switch arch {
	case "arm":
		wantClass, wantMachine = 1, 40
	case "arm64":
		wantClass, wantMachine = 2, 183
	default:
		return errors.New("unsupported ELF architecture")
	}
	st, e := os.Lstat(path)
	if e != nil {
		return e
	}
	if !st.Mode().IsRegular() {
		return errors.New("ELF must be a regular file")
	}
	f, e := os.Open(path)
	if e != nil {
		return e
	}
	defer f.Close()
	var head [20]byte
	if _, e = io.ReadFull(f, head[:]); e != nil {
		return fmt.Errorf("read ELF header: %w", e)
	}
	if string(head[:4]) != "\x7fELF" || head[4] != wantClass || head[5] != 1 || binary.LittleEndian.Uint16(head[18:20]) != wantMachine {
		return errors.New("ELF architecture mismatch")
	}
	return nil
}
