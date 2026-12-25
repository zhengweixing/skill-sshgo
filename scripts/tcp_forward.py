#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tcp_forward.py - plain TCP / UDP port forwarding (no SSH, no authentication).

Rules come from the [forward] section of the config file, one per line:

  [forward]
  allow = 10.0.0.0/8, 1.2.3.4        ; optional source whitelist, empty = anyone
  web   = 0.0.0.0:8080 -> 10.0.0.5:80
  rdp   = 13389 -> 192.168.1.10:3389 ; a bare port listens on 127.0.0.1
  dns   = udp:5353 -> 8.8.8.8:53     ; "udp:" prefix = UDP (default is TCP, "tcp:" optional)

Standard library only. Used by sshd_lite (direct mode) and runnable on its own:
  python3 tcp_forward.py --config sshgo.conf
"""

from __future__ import annotations

import argparse
import ipaddress
import logging
import os
import socket
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import relay_config

LOG = logging.getLogger("tcp_forward")
BUF = 65536
UDP_IDLE = 60  # seconds before an idle UDP session is dropped
CONNECT_TIMEOUT = 10


def parse_addr(text: str, default_host: str):
    text = text.strip()
    host, sep, port = text.rpartition(":")
    if not sep:
        host, port = default_host, text
    if not port.isdigit() or not 0 < int(port) < 65536:
        raise ValueError(f"bad port in {text!r}")
    return (host.strip() or default_host), int(port)


def parse_rule(name: str, value: str):
    left, sep, right = value.partition("->")
    if not sep:
        raise ValueError(f"rule {name!r}: expected 'listen -> target', got {value!r}")
    left = left.strip()
    proto = "tcp"
    for p in ("tcp", "udp"):
        if left.lower().startswith(p + ":"):
            proto, left = p, left[len(p) + 1:]
            break
    listen = parse_addr(left, "127.0.0.1")
    target = parse_addr(right, "")
    if not target[0]:
        raise ValueError(f"rule {name!r}: target needs host:port")
    return name, listen, target, proto


def parse_allow(text: str):
    nets = []
    for item in (text or "").replace(";", ",").split(","):
        item = item.strip()
        if item:
            nets.append(ipaddress.ip_network(item, strict=False))
    return nets


def load_rules(cfg):
    rules, allow = [], []
    if not cfg.has_section("forward"):
        return rules, allow
    for key, value in cfg.items("forward"):
        value = value.split(" ;")[0].strip()
        if key == "allow":
            allow = parse_allow(value)
        elif value:
            rules.append(parse_rule(key, value))
    return rules, allow


def _pipe(src, dst):
    try:
        while True:
            data = src.recv(BUF)
            if not data:
                break
            dst.sendall(data)
    except OSError:
        pass
    finally:
        try:
            dst.shutdown(socket.SHUT_WR)
        except OSError:
            pass


def _handle(client, addr, name, target, allow):
    try:
        if allow:
            ip = ipaddress.ip_address(addr[0])
            if not any(ip in net for net in allow):
                LOG.warning("[%s] rejected %s (not in allow list)", name, addr[0])
                client.close()
                return
        try:
            upstream = socket.create_connection(target, timeout=CONNECT_TIMEOUT)
        except OSError as exc:
            LOG.warning("[%s] cannot connect to %s:%d: %s", name, *target, exc)
            client.close()
            return
        upstream.settimeout(None)
        LOG.info("[%s] %s -> %s:%d", name, addr[0], *target)
        t = threading.Thread(target=_pipe, args=(upstream, client), daemon=True)
        t.start()
        _pipe(client, upstream)
        t.join()
    finally:
        for s in (client,):
            try:
                s.close()
            except OSError:
                pass


def _allowed(ip_text, allow):
    if not allow:
        return True
    ip = ipaddress.ip_address(ip_text)
    return any(ip in net for net in allow)


def _serve_udp(name, target, allow, srv):
    """One upstream socket per client address; replies are relayed back to that client."""
    sessions = {}  # client addr -> [upstream socket, last_active]
    lock = threading.Lock()

    def reply_loop(addr, up):
        while True:
            up.settimeout(UDP_IDLE)
            try:
                data = up.recv(BUF)
            except OSError:  # timeout or closed
                break
            with lock:
                ent = sessions.get(addr)
                if ent:
                    ent[1] = time.time()
            try:
                srv.sendto(data, addr)
            except OSError:
                break
        with lock:
            ent = sessions.get(addr)
            if ent and ent[0] is up:
                del sessions[addr]
        up.close()

    while True:
        try:
            data, addr = srv.recvfrom(BUF)
        except OSError:
            return
        if not _allowed(addr[0], allow):
            LOG.warning("[%s] rejected %s (not in allow list)", name, addr[0])
            continue
        with lock:
            ent = sessions.get(addr)
            if ent is None:
                try:
                    up = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                    up.connect(target)
                except OSError as exc:
                    LOG.warning("[%s] cannot reach %s:%d: %s", name, *target, exc)
                    continue
                ent = sessions[addr] = [up, time.time()]
                LOG.info("[%s] udp %s:%d -> %s:%d", name, addr[0], addr[1], *target)
                threading.Thread(target=reply_loop, args=(addr, up), daemon=True).start()
            ent[1] = time.time()
        try:
            ent[0].send(data)
        except OSError:
            pass


def _serve(name, listen, target, allow, srv):
    while True:
        try:
            client, addr = srv.accept()
        except OSError:
            return
        threading.Thread(target=_handle, args=(client, addr, name, target, allow),
                         daemon=True).start()


def start(rules, allow):
    """Bind every rule and serve in background threads. Returns the listening sockets."""
    socks = []
    for name, listen, target, proto in rules:
        udp = proto == "udp"
        srv = socket.socket(socket.AF_INET, socket.SOCK_DGRAM if udp else socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            srv.bind(listen)
        except OSError as exc:
            sys.exit(f"[forward] {name}: cannot listen on {listen[0]}:{listen[1]}: {exc}")
        if not udp:
            srv.listen(64)
        LOG.info("[forward] %s: %s %s:%d -> %s:%d%s", name, proto, *listen, *target,
                 "" if allow else "  (WARNING: no allow list, anyone can connect)")
        threading.Thread(target=_serve_udp if udp else _serve,
                         args=(name, target, allow, srv) if udp else (name, listen, target, allow, srv),
                         daemon=True).start()
        socks.append(srv)
    return socks


def main():
    ap = argparse.ArgumentParser(description="Plain TCP/UDP forwarder driven by [forward] in the config.")
    ap.add_argument("--config", help="INI config file (default env SSHGO_RELAY_CONFIG or ~/.ssh/sshgo_relay.conf)")
    ap.add_argument("--log-level", default="INFO", choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    args = ap.parse_args()
    logging.basicConfig(level=getattr(logging, args.log_level),
                        format="%(asctime)s %(levelname)s %(message)s")
    try:
        rules, allow = load_rules(relay_config.load(args.config))
    except ValueError as exc:
        sys.exit(f"[forward] config error: {exc}")
    if not rules:
        sys.exit("no rules: add lines like  web = 0.0.0.0:8080 -> 10.0.0.5:80  under [forward]")
    start(rules, allow)
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        LOG.info("stopping")


if __name__ == "__main__":
    main()
