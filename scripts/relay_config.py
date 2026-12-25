#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Shared config loader for sshgo.conf (relay / sshd_lite / tcp_forward).

Config file is INI. Default path: sshgo.conf in the project root (the parent of
scripts/); override with --config. Environment variables are not read.

Sections / keys (all optional):
  [server]  bind, port, user, password, authorized_keys, host_key, shell, log_level
  [forward] allow, <name> = listen -> target
  [relay]   bind, port, allow_clients, ttl, agent_wait, max_pending, log_level
  [client]  connect, client_id, token, relay_retry

The agent side (sshgo) does not use this file: relay connections live in
~/.ssh/config (ProxyCommand + "# sshgo-token:" comment), see sshgo add-relay.

Priority for every value: CLI flag > config file > built-in default.
"""

import configparser
import os

DEFAULT_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "sshgo.conf")


def path():
    return DEFAULT_PATH


def load(path_override=None):
    p = os.path.abspath(os.path.expanduser(path_override)) if path_override else path()
    cfg = configparser.ConfigParser()
    if os.path.isfile(p):
        cfg.read(p, encoding="utf-8")
    return cfg


def get(cfg, section, key, default=None):
    try:
        return cfg.get(section, key)
    except (configparser.NoSectionError, configparser.NoOptionError):
        return default


def pick(cli, cfg_val, default):
    """First non-empty value wins: CLI > config file > default."""
    for value in (cli, cfg_val):
        if value is not None and value != "":
            return value
    return default
