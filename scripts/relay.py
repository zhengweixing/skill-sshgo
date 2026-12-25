#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""relay.py - TCP relay for sshd_lite reverse connections.

Runs on a public host. A customer machine running sshd_lite in --connect mode
dials OUT here and registers an id; no port mapping on the customer side is
needed. The agent dials in with the same id and is bridged byte-for-byte to the
customer's SSH server, so the SSH protocol (and auth) stays end-to-end - the
relay never sees credentials.

Protocol - one newline-terminated line, then raw bytes:
  client -> relay:  CLIENT <id> <token>\\n
  relay  -> client: OK\\n                    (registered, waiting for an agent)
  agent  -> relay:  AGENT  <id> <token>\\n
  relay  -> agent:  OK\\n / ERR <msg>\\n      (paired / failed)
  after OK, both sockets are piped in both directions until either closes.

The relay holds no secret. Each client registers with its own token, and an agent
is paired only if it presents the same token for that id. Which ids may register
(and be reached) is limited by [relay] allow_clients, a list of regexes. sshd_lite
trusts the relay in reverse mode, so a client token is effectively that machine's
login password: use a long random value per machine.
"""

from __future__ import annotations

import argparse
import hmac
import logging
import os
import re
import socket
import sys
import threading
import time

import relay_config

LOG = logging.getLogger("relay")
MAX_LINE = 4096


def read_line(sock, timeout=15.0):
    """Read one newline-terminated line byte-by-byte (never over-reads)."""
    sock.settimeout(timeout)
    buf = bytearray()
    try:
        while len(buf) < MAX_LINE:
            ch = sock.recv(1)
            if not ch:
                return None
            if ch == b"\n":
                return bytes(buf).decode("utf-8", "replace")
            if ch != b"\r":
                buf += ch
        return None
    except (socket.timeout, OSError):
        return None
    finally:
        sock.settimeout(None)


def send_line(sock, text):
    sock.sendall((text + "\n").encode("utf-8", "replace"))


def set_keepalive(sock):
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    except OSError:
        pass


MIN_TOKEN_LEN = 16
PLACEHOLDER_PREFIX = "CHANGE_ME"


class Relay:
    def __init__(self, ttl, agent_wait, allow, max_pending):
        self.ttl = ttl
        self.agent_wait = agent_wait
        self.allow = allow              # list of compiled regexes; empty = any id
        self.max_pending = max_pending
        self.pending = {}               # id -> [(socket, registered_at, token)]
        self.lock = threading.Lock()

    def allowed(self, cid):
        return not self.allow or any(p.search(cid) for p in self.allow)

    def _purge(self):
        now = time.time()
        with self.lock:
            for cid, items in list(self.pending.items()):
                kept = []
                for item in items:
                    if now - item[1] > self.ttl:
                        self._close(item[0])
                    else:
                        kept.append(item)
                if kept:
                    self.pending[cid] = kept
                else:
                    self.pending.pop(cid, None)

    def _register(self, cid, sock, token):
        """Add a registration. An older one with the same id + token is a connection
        the client has already dropped (it keeps only one open), so close it.
        Registrations with other tokens are left alone, so squatting an id can't
        push the real machine out."""
        stale = []
        with self.lock:
            total = sum(len(v) for v in self.pending.values())
            items = self.pending.setdefault(cid, [])
            keep = []
            for item in items:
                if hmac.compare_digest(item[2], token):
                    stale.append(item[0])
                else:
                    keep.append(item)
            if total - len(stale) >= self.max_pending:
                self.pending[cid] = items
                if not items:
                    self.pending.pop(cid, None)
                return False
            keep.append((sock, time.time(), token))
            self.pending[cid] = keep
        for old in stale:
            self._close(old)
        return True

    def _take(self, cid, token):
        """Pop the newest registration for cid whose token matches."""
        with self.lock:
            items = self.pending.get(cid) or []
            for i in range(len(items) - 1, -1, -1):
                if hmac.compare_digest(items[i][2], token):
                    sock = items.pop(i)[0]
                    if not items:
                        self.pending.pop(cid, None)
                    return sock
        return None

    def _take_wait(self, cid, token):
        """Wait up to agent_wait for a matching client (it may be re-registering).
        A wrong token also just waits and fails, so guessing is slow."""
        deadline = time.time() + self.agent_wait
        while True:
            self._purge()
            sock = self._take(cid, token)
            if sock is not None:
                return sock
            if time.time() >= deadline:
                return None
            time.sleep(0.2)

    def handle(self, sock, addr):
        set_keepalive(sock)
        line = read_line(sock)
        if not line:
            self._close(sock)
            return
        parts = line.split()
        if len(parts) != 3 or parts[0] not in ("CLIENT", "AGENT"):
            self._reply_close(sock, "ERR bad request")
            return
        verb, cid, token = parts
        if not self.allowed(cid):
            self._reply_close(sock, "ERR client not allowed")
            LOG.warning("%s for %s rejected: id not in allow_clients (from %s)",
                        verb.lower(), cid, addr)
            return

        self._purge()
        if verb == "CLIENT":
            if len(token) < MIN_TOKEN_LEN or token.startswith(PLACEHOLDER_PREFIX):
                self._reply_close(sock, f"ERR weak token (need {MIN_TOKEN_LEN}+ chars, not a placeholder)")
                LOG.warning("client %s rejected: weak token (from %s)", cid, addr)
                return
            if not self._register(cid, sock, token):
                self._reply_close(sock, "ERR relay full")
                LOG.warning("client %s rejected: %d pending registrations (from %s)",
                            cid, self.max_pending, addr)
                return
            send_line(sock, "OK")
            LOG.info("client registered: %s from %s", cid, addr)
            # leave the socket open; the bridge owns it once an agent attaches
            return

        # AGENT
        client = self._take_wait(cid, token)
        if client is None:
            self._reply_close(sock, "ERR no client online")
            LOG.info("agent for %s: no matching client online (from %s)", cid, addr)
            return
        send_line(sock, "OK")
        LOG.info("paired agent %s with client %s", addr, cid)
        self._bridge(client, sock, cid)

    def _bridge(self, a, b, cid):
        done = threading.Event()

        def stop_all():
            done.set()
            for s in (a, b):
                try:
                    s.close()
                except OSError:
                    pass

        def pipe(src, dst):
            src.settimeout(1.0)
            try:
                while not done.is_set():
                    try:
                        data = src.recv(65536)
                    except socket.timeout:
                        continue
                    except OSError:
                        break
                    if not data:
                        break
                    try:
                        dst.sendall(data)
                    except OSError:
                        break
            finally:
                stop_all()

        ta = threading.Thread(target=pipe, args=(a, b), daemon=True)
        tb = threading.Thread(target=pipe, args=(b, a), daemon=True)
        ta.start()
        tb.start()
        ta.join()
        tb.join()
        LOG.info("session closed: %s", cid)

    @staticmethod
    def _close(sock):
        try:
            sock.close()
        except OSError:
            pass

    def _reply_close(self, sock, msg):
        try:
            send_line(sock, msg)
        except OSError:
            pass
        self._close(sock)


def parse_allow(values):
    """Regex list from config lines and/or repeated CLI flags. Blank/# lines skipped."""
    pats = []
    for value in values:
        for line in (value or "").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                try:
                    pats.append(re.compile(line))
                except re.error as exc:
                    sys.exit(f"bad allow_clients regex {line!r}: {exc}")
    return pats


def main():
    ap = argparse.ArgumentParser(description="TCP relay for sshd_lite reverse SSH.")
    ap.add_argument("--config", help="INI config file (default: sshgo.conf in the project root)")
    ap.add_argument("--bind", help="listen address (default 0.0.0.0)")
    ap.add_argument("--port", type=int, help="listen port (default 7000)")
    ap.add_argument("--allow-client", action="append", metavar="REGEX",
                    help="client id allowed to register (regex, repeatable; "
                         "default: [relay] allow_clients, empty = any id)")
    ap.add_argument("--ttl", type=int, help="discard a waiting client after N seconds (default 3600)")
    ap.add_argument("--agent-wait", type=int,
                    help="seconds an agent waits for a client to (re)register (default 15)")
    ap.add_argument("--max-pending", type=int,
                    help="max waiting registrations in total (default 1000)")
    ap.add_argument("--log-level", choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    args = ap.parse_args()

    cfg = relay_config.load(args.config)
    S = "relay"
    bind = relay_config.pick(args.bind, relay_config.get(cfg, S, "bind"), "0.0.0.0")
    port = int(relay_config.pick(args.port, relay_config.get(cfg, S, "port"), 7000))
    allow = parse_allow(args.allow_client or [relay_config.get(cfg, S, "allow_clients")])
    ttl = int(relay_config.pick(args.ttl, relay_config.get(cfg, S, "ttl"), 3600))
    agent_wait = int(relay_config.pick(args.agent_wait,
                                       relay_config.get(cfg, S, "agent_wait"), 15))
    max_pending = int(relay_config.pick(args.max_pending,
                                        relay_config.get(cfg, S, "max_pending"), 1000))
    log_level = relay_config.pick(args.log_level,
                                  relay_config.get(cfg, S, "log_level"), "INFO")
    logging.basicConfig(level=getattr(logging, log_level),
                        format="%(asctime)s %(levelname)s %(message)s")
    if relay_config.get(cfg, S, "token"):
        LOG.warning("[relay] token is no longer used (each client has its own token); ignoring it")
    if allow:
        LOG.info("allow_clients: %s", ", ".join(p.pattern for p in allow))
    else:
        LOG.warning("allow_clients is empty: any client id may register")

    relay = Relay(ttl, agent_wait, allow, max_pending)
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        srv.bind((bind, port))
    except OSError as exc:
        sys.exit(f"cannot bind {bind}:{port}: {exc}")
    srv.listen(32)
    LOG.info("relay listening on %s:%d", bind, port)
    try:
        while True:
            sock, addr = srv.accept()
            threading.Thread(target=relay.handle, args=(sock, addr), daemon=True).start()
    except KeyboardInterrupt:
        LOG.info("stopping")
    finally:
        srv.close()


if __name__ == "__main__":
    main()
