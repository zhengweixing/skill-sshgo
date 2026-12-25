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

Token is shared: both roles must present it (from --token or env
SSHGO_RELAY_TOKEN). Use a strong random value and firewall the relay port to
known addresses where possible.
"""

from __future__ import annotations

import argparse
import hmac
import logging
import os
import secrets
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


class Relay:
    def __init__(self, token, ttl, agent_wait):
        self.token = token
        self.ttl = ttl
        self.agent_wait = agent_wait
        self.pending = {}   # id -> [(socket, registered_at)]
        self.lock = threading.Lock()

    def _purge(self):
        now = time.time()
        with self.lock:
            for cid, items in list(self.pending.items()):
                kept = []
                for sock, ts in items:
                    if now - ts > self.ttl:
                        try:
                            sock.close()
                        except OSError:
                            pass
                    else:
                        kept.append((sock, ts))
                if kept:
                    self.pending[cid] = kept
                else:
                    self.pending.pop(cid, None)

    def _take(self, cid):
        with self.lock:
            items = self.pending.get(cid)
            if not items:
                return None
            sock, _ts = items.pop(0)
            if not items:
                self.pending.pop(cid, None)
            return sock

    def _take_wait(self, cid):
        """Pop a waiting client, giving a just-disconnected client time to re-register."""
        deadline = time.time() + self.agent_wait
        while True:
            self._purge()
            sock = self._take(cid)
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
        if not hmac.compare_digest(token, self.token):
            self._reply_close(sock, "ERR bad token")
            LOG.warning("bad token from %s", addr)
            return

        self._purge()
        if verb == "CLIENT":
            with self.lock:
                self.pending.setdefault(cid, []).append((sock, time.time()))
            send_line(sock, "OK")
            LOG.info("client registered: %s from %s", cid, addr)
            # leave the socket open; the bridge owns it once an agent attaches
            return

        # AGENT
        client = self._take_wait(cid)
        if client is None:
            self._reply_close(sock, "ERR no client online")
            LOG.info("agent for %s: no client online", cid)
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


PLACEHOLDER_TOKEN = "CHANGE_ME_USE_A_LONG_RANDOM_STRING"


def main():
    ap = argparse.ArgumentParser(description="TCP relay for sshd_lite reverse SSH.")
    ap.add_argument("--config", help="INI config file (default env SSHGO_RELAY_CONFIG or ~/.ssh/sshgo_relay.conf)")
    ap.add_argument("--bind", help="listen address (default 0.0.0.0)")
    ap.add_argument("--port", type=int, help="listen port (default 7000)")
    ap.add_argument("--token", help="shared token (default env SSHGO_RELAY_TOKEN)")
    ap.add_argument("--ttl", type=int, help="discard a waiting client after N seconds (default 3600)")
    ap.add_argument("--agent-wait", type=int,
                    help="seconds an agent waits for a client to (re)register (default 15)")
    ap.add_argument("--log-level", choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    args = ap.parse_args()

    cfg = relay_config.load(args.config)
    S = "relay"
    bind = relay_config.pick(args.bind, None, relay_config.get(cfg, S, "bind"), "0.0.0.0")
    port = relay_config.pick(args.port, None, relay_config.get(cfg, S, "port"), 7000)
    token = relay_config.pick(args.token, os.environ.get("SSHGO_RELAY_TOKEN"),
                              relay_config.get(cfg, S, "token"), None)
    ttl = relay_config.pick(args.ttl, None, relay_config.get(cfg, S, "ttl"), 3600)
    agent_wait = relay_config.pick(args.agent_wait, None,
                                   relay_config.get(cfg, S, "agent_wait"), 15)
    log_level = relay_config.pick(args.log_level, None,
                                  relay_config.get(cfg, S, "log_level"), "INFO")
    port = int(port)
    ttl = int(ttl)
    agent_wait = int(agent_wait)
    if not token:
        sys.exit("token required: --token, env SSHGO_RELAY_TOKEN, or [relay] token in config")
    if token == PLACEHOLDER_TOKEN:
        token = secrets.token_urlsafe(32)
        print("=" * 60)
        print("Token is still the placeholder; generated a random one for this run:")
        print(f"  {token}")
        print("Use it for sshd_lite (relay_token) and sshgo (token). It changes on restart;")
        print("set a fixed [relay] token in sshgo.conf to keep it.")
        print("=" * 60, flush=True)
    logging.basicConfig(level=getattr(logging, log_level),
                        format="%(asctime)s %(levelname)s %(message)s")

    relay = Relay(token, ttl, agent_wait)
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
