#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Shared config loader for the sshgo reverse relay.

Config file is INI. Default path: env SSHGO_RELAY_CONFIG or ~/.ssh/sshgo_relay.conf.

Sections / keys (all optional):
  [relay]   bind, port, token, ttl, agent_wait, log_level
  [client]  connect, client_id, relay_token, relay_retry
  [agent]   relay, token

Priority for every value: CLI flag > environment variable > config file > built-in default.
Environment variables:
  SSHGO_RELAY_CONFIG   path to config file
  SSHGO_RELAY_TOKEN    shared token
  SSHGO_RELAY_ADDR     relay host:port
  SSHGO_CLIENT_ID      client id
"""

import configparser
import os

DEFAULT_PATH = "~/.ssh/sshgo_relay.conf"


def path():
    return os.path.expanduser(os.environ.get("SSHGO_RELAY_CONFIG") or DEFAULT_PATH)


def load(path_override=None):
    p = os.path.expanduser(path_override) if path_override else path()
    cfg = configparser.ConfigParser()
    if os.path.isfile(p):
        cfg.read(p, encoding="utf-8")
    return cfg


def get(cfg, section, key, default=None):
    try:
        return cfg.get(section, key)
    except (configparser.NoSectionError, configparser.NoOptionError):
        return default


def pick(cli, env, cfg_val, default):
    """First non-empty value wins: CLI > env > config file > default."""
    for value in (cli, env, cfg_val):
        if value is not None and value != "":
            return value
    return default
