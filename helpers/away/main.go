// airgrab-away: AirGrabber's "use it away from home" helper.
//
// A small Tailscale node (tsnet, userspace networking: no driver, no service, no admin rights)
// that makes this PC reachable from the person's own phones on their own tailnet. AirGrabber
// starts it as a subprocess and talks to it in JSON lines (docs/companion/2026-11-30-old-window-contract.md, part 38):
//
//	stdin:  {"cmd":"login"} | {"cmd":"logout"} | {"cmd":"stop"}   (stdin closing also stops it)
//	stdout: {"event":"ready"} {"event":"state","state":...} {"event":"login_url","url":...}
//	        {"event":"running","ips":[...],"name":...,"expires":unix} {"event":"connected"}
//	        {"event":"error","code":...} {"event":"stopped"}
//
// Every connection that comes in over the tailnet is checked (the sender must be a device of the
// node's own account: not tagged, not shared in), then handed to AirGrabber's own listener on
// 127.0.0.1 behind a one-line PROXY header that names the tailnet address, so AirGrabber never
// takes a remote phone for the PC itself. TLS is AirGrabber's own and is never touched here.
//
// Nothing is logged: no addresses, no URLs, no names, no account. Tailscale's own log upload is
// off (TS_NO_LOGS_NO_SUPPORT).
package main

import (
	"bufio"
	"context"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"net"
	"net/netip"
	"os"
	"strconv"
	"strings"
	"sync"
	"time"

	"tailscale.com/client/local"
	"tailscale.com/ipn"
	"tailscale.com/tailcfg"
	"tailscale.com/tsnet"
)

type forward struct {
	port  int    // the port on the tailnet
	local string // AirGrabber's ingress listener (127.0.0.1:port)
}

type forwards []forward

func (f *forwards) String() string { return fmt.Sprint(*f) }

func (f *forwards) Set(value string) error {
	port, target, ok := strings.Cut(value, "=")
	if !ok {
		return fmt.Errorf("want PORT=HOST:PORT")
	}
	number, err := strconv.Atoi(port)
	if err != nil || number < 1 || number > 65535 {
		return fmt.Errorf("bad port")
	}
	host, targetPort, err := net.SplitHostPort(target)
	if err != nil || host != "127.0.0.1" {
		return fmt.Errorf("the target must be on 127.0.0.1")
	}
	if p, err := strconv.Atoi(targetPort); err != nil || p < 1 || p > 65535 {
		return fmt.Errorf("bad target port")
	}
	*f = append(*f, forward{port: number, local: target})
	return nil
}

var (
	outMu sync.Mutex
	out   = json.NewEncoder(os.Stdout)
)

func emit(fields map[string]any) {
	outMu.Lock()
	defer outMu.Unlock()
	_ = out.Encode(fields)
}

func fail(code string) { emit(map[string]any{"event": "error", "code": code}) }

// A tailnet address: Tailscale's 100.64.0.0/10 or its fd7a:115c:a1e0::/48.
var (
	tailnet4 = netip.MustParsePrefix("100.64.0.0/10")
	tailnet6 = netip.MustParsePrefix("fd7a:115c:a1e0::/48")
)

func inTailnet(a netip.Addr) bool {
	a = a.Unmap()
	return tailnet4.Contains(a) || tailnet6.Contains(a)
}

type helper struct {
	srv       *tsnet.Server
	lc        *local.Client
	forwards  forwards
	mu        sync.Mutex
	selfUser  tailcfg.UserID
	listening bool
}

func (h *helper) setSelf(id tailcfg.UserID) {
	h.mu.Lock()
	h.selfUser = id
	h.mu.Unlock()
}

func (h *helper) self() tailcfg.UserID {
	h.mu.Lock()
	defer h.mu.Unlock()
	return h.selfUser
}

// running tells AirGrabber the node is up (its addresses, the account's display name, when its key expires).
func (h *helper) running(ctx context.Context) {
	status, err := h.lc.StatusWithoutPeers(ctx)
	if err != nil || status.Self == nil {
		fail("status")
		return
	}
	h.setSelf(status.Self.UserID)
	ips := []string{}
	for _, ip := range status.Self.TailscaleIPs {
		ips = append(ips, ip.String())
	}
	name := ""
	if profile, ok := status.User[status.Self.UserID]; ok {
		name = profile.DisplayName
		if name == "" {
			name = profile.LoginName
		}
	}
	var expires int64
	if status.Self.KeyExpiry != nil {
		expires = status.Self.KeyExpiry.Unix()
	}
	emit(map[string]any{"event": "running", "ips": ips, "name": name, "expires": expires})
	h.listen()
}

// listen opens the tailnet ports once the node is up (and keeps them across a new sign-in).
func (h *helper) listen() {
	h.mu.Lock()
	if h.listening {
		h.mu.Unlock()
		return
	}
	h.listening = true
	h.mu.Unlock()
	for _, f := range h.forwards {
		ln, err := h.srv.Listen("tcp", ":"+strconv.Itoa(f.port))
		if err != nil {
			fail("listen")
			continue
		}
		go h.accept(ln, f)
	}
}

func (h *helper) accept(ln net.Listener, f forward) {
	for {
		conn, err := ln.Accept()
		if err != nil {
			return
		}
		go h.handle(conn, f)
	}
}

// allowed: the peer is a device of this node's own account (not tagged, not shared in).
func (h *helper) allowed(ctx context.Context, remote string) bool {
	ap, err := netip.ParseAddrPort(remote)
	if err != nil || !inTailnet(ap.Addr()) {
		return false
	}
	who, err := h.lc.WhoIs(ctx, remote)
	if err != nil || who.Node == nil || who.UserProfile == nil {
		return false
	}
	if who.Node.IsTagged() {
		return false
	}
	own := h.self()
	return own != 0 && who.UserProfile.ID == own
}

// handle hands one tailnet connection to AirGrabber: a PROXY line first, then AirGrabber's one-byte
// "K" says it accepted the address, and only then do the bytes (the phone's TLS) flow.
func (h *helper) handle(conn net.Conn, f forward) {
	defer conn.Close()
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	remote := conn.RemoteAddr().String()
	if !h.allowed(ctx, remote) {
		return
	}
	src, err1 := netip.ParseAddrPort(remote)
	dst, err2 := netip.ParseAddrPort(conn.LocalAddr().String())
	if err1 != nil || err2 != nil {
		return
	}
	var dialer net.Dialer
	back, err := dialer.DialContext(ctx, "tcp", f.local)
	if err != nil {
		fail("ingress")
		return
	}
	defer back.Close()
	family := "TCP4"
	if src.Addr().Unmap().Is6() {
		family = "TCP6"
	}
	line := fmt.Sprintf("PROXY %s %s %s %d %d\r\n", family, src.Addr().Unmap(), dst.Addr().Unmap(), src.Port(), dst.Port())
	_ = back.SetDeadline(time.Now().Add(5 * time.Second))
	if _, err := io.WriteString(back, line); err != nil {
		return
	}
	ack := make([]byte, 1)
	if _, err := io.ReadFull(back, ack); err != nil || ack[0] != 'K' {
		return
	}
	_ = back.SetDeadline(time.Time{})
	emit(map[string]any{"event": "connected"})
	done := make(chan struct{}, 2)
	pipe := func(to, from net.Conn) {
		_, _ = io.Copy(to, from)
		if c, ok := to.(interface{ CloseWrite() error }); ok {
			_ = c.CloseWrite()
		}
		done <- struct{}{}
	}
	go pipe(back, conn)
	go pipe(conn, back)
	<-done // one side finished (everything it sent is copied): both ends close
}

func main() {
	var (
		dir      = flag.String("dir", "", "state folder")
		hostname = flag.String("hostname", "airgrabber", "this PC's name on the tailnet")
		list     forwards
	)
	flag.Var(&list, "forward", "PORT=127.0.0.1:PORT: a tailnet port and AirGrabber's listener for it (repeatable)")
	flag.Parse()
	if *dir == "" || len(list) == 0 {
		fail("usage")
		os.Exit(2)
	}
	os.Setenv("TS_NO_LOGS_NO_SUPPORT", "true")

	h := &helper{forwards: list}
	h.srv = &tsnet.Server{
		Dir:      *dir,
		Hostname: *hostname,
		Logf:     func(string, ...any) {},
		UserLogf: func(format string, args ...any) {
			// Fallback for the sign-in link; BrowseToURL (below) normally brings it first.
			for _, word := range strings.Fields(fmt.Sprintf(format, args...)) {
				if strings.HasPrefix(word, "https://") {
					emit(map[string]any{"event": "login_url", "url": word})
				}
			}
		},
	}
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	if err := h.srv.Start(); err != nil {
		fail("start")
		os.Exit(1)
	}
	defer h.srv.Close()
	lc, err := h.srv.LocalClient()
	if err != nil {
		fail("start")
		os.Exit(1)
	}
	h.lc = lc
	emit(map[string]any{"event": "ready"})

	go h.watch(ctx)
	h.commands(ctx, cancel)
	emit(map[string]any{"event": "stopped"})
}

func (h *helper) watch(ctx context.Context) {
	watcher, err := h.lc.WatchIPNBus(ctx, ipn.NotifyInitialState)
	if err != nil {
		fail("watch")
		return
	}
	defer watcher.Close()
	for {
		n, err := watcher.Next()
		if err != nil {
			return
		}
		if n.BrowseToURL != nil && *n.BrowseToURL != "" {
			emit(map[string]any{"event": "login_url", "url": *n.BrowseToURL})
		}
		if n.State != nil {
			switch *n.State {
			case ipn.NeedsLogin:
				emit(map[string]any{"event": "state", "state": "needs_login"})
			case ipn.NeedsMachineAuth:
				emit(map[string]any{"event": "state", "state": "needs_machine_auth"})
			case ipn.Starting:
				emit(map[string]any{"event": "state", "state": "starting"})
			case ipn.Stopped:
				emit(map[string]any{"event": "state", "state": "stopped"})
			case ipn.Running:
				h.running(ctx)
			}
		}
	}
}

func (h *helper) commands(ctx context.Context, cancel context.CancelFunc) {
	scanner := bufio.NewScanner(os.Stdin)
	for scanner.Scan() {
		var command struct {
			Cmd string `json:"cmd"`
		}
		if json.Unmarshal(scanner.Bytes(), &command) != nil {
			continue
		}
		switch command.Cmd {
		case "login":
			if err := h.lc.StartLoginInteractive(ctx); err != nil {
				fail("login")
			}
		case "logout":
			if err := h.lc.Logout(ctx); err != nil {
				fail("logout")
			} else {
				h.setSelf(0)
				emit(map[string]any{"event": "state", "state": "signed_out"})
			}
		case "stop":
			cancel()
			return
		}
	}
	cancel() // stdin closed: AirGrabber is gone
}

