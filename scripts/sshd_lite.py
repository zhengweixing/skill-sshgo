#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""sshd_lite.py - a small SSH server you can run without administrator rights.

What you get
  * public-key and/or password login
  * remote commands      ssh -p 2222 user@host "dir"
  * file transfer        sftp -P 2222 user@host
  * its own host key, generated on first run

Quick start on Windows (no admin rights needed)
  python3 -m pip install paramiko
  (set [server] user / password in sshgo.conf)
  python3 sshd_lite.py --config sshgo.conf
Then forward 127.0.0.1:2222 with ToDesk and from the other side:
  ssh -p <mapped-port> <windows-user>@<mapped-host>

Quick start on Linux / macOS
  python3 -m pip install paramiko
  python3 sshd_lite.py --config sshgo.conf

Key login instead of a password: put your public key into
~/.ssh/authorized_keys (on Windows %USERPROFILE%\\.ssh\\authorized_keys).
"""

from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import hmac
import logging
import os
import re
import secrets
import select
import socket
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import relay_config
import tcp_forward

try:
    import paramiko
except ImportError:  # pragma: no cover
    sys.exit("paramiko is missing:  python3 -m pip install paramiko")

PLACEHOLDER_PASSWORD = "CHANGE_ME_USE_A_LONG_RANDOM_STRING"
LOG = logging.getLogger("sshd_lite")

IS_WIN = os.name == "nt"
NO_WINDOW = 0x08000000 if IS_WIN else 0  # subprocess.CREATE_NO_WINDOW


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
def local_path(path: str) -> str:
    """Translate an SFTP-style path (POSIX) into a path os can use."""
    if not IS_WIN:
        return path
    path = path.replace("\\", "/")
    if re.match(r"^/[A-Za-z]:", path):  # /C:/Users/... -> C:/Users/...
        path = path[1:]
    return os.path.normpath(path)


def read_line(sock: socket.socket, timeout: float = 15.0):
    """Read one newline-terminated line byte-by-byte (never over-reads)."""
    sock.settimeout(timeout)
    buf = bytearray()
    try:
        while len(buf) < 4096:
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


def send_line(sock: socket.socket, text: str) -> None:
    sock.sendall((text + "\n").encode("utf-8", "replace"))


def make_fingerprint(key: paramiko.PKey) -> str:
    digest = hashlib.sha256(key.asbytes()).digest()
    return "SHA256:" + base64.b64encode(digest).decode().rstrip("=")


def load_or_create_host_key(path: str) -> paramiko.RSAKey:
    path = os.path.expanduser(path)
    if os.path.isfile(path):
        return paramiko.RSAKey(filename=path)
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    LOG.info("generating host key %s ...", path)
    key = paramiko.RSAKey.generate(3072)
    key.write_private_key_file(path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return key


def safe_send(channel: paramiko.Channel, data: bytes) -> bool:
    try:
        channel.sendall(data)
        return True
    except (OSError, EOFError):
        return False


def finish(channel: paramiko.Channel, status: int) -> None:
    try:
        channel.send_exit_status(status)
    except Exception:  # noqa: BLE001 - channel may already be gone
        pass
    try:
        channel.shutdown_write()
    except Exception:  # noqa: BLE001
        pass
    try:
        channel.close()
    except Exception:  # noqa: BLE001
        pass


# --------------------------------------------------------------------------
# authentication
# --------------------------------------------------------------------------
class Authenticator:
    def __init__(self, user: str, password: str | None, key_file: str | None,
                 trust: bool = False):
        self.user = user
        self.password = password
        self.key_file = key_file
        # trust=True: 信任中继层的 token 认证，SSH 层接受任意用户名、无需密码
        self.trust = trust

    def check_password(self, username: str, password: str) -> bool:
        if self.trust:
            return True
        if username != self.user or not self.password:
            return False
        return hmac.compare_digest(password.encode(), self.password.encode())

    def check_key(self, username: str, key: paramiko.PKey) -> bool:
        if self.trust:
            return True
        if username != self.user or not self.key_file:
            return False
        try:
            with open(self.key_file, "r", encoding="utf-8", errors="replace") as fh:
                lines = fh.read().splitlines()
        except OSError:
            return False
        blob = key.get_base64()
        for line in lines:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if blob and blob in line:
                return True
        return False


# --------------------------------------------------------------------------
# command execution
# --------------------------------------------------------------------------
def build_argv(command: str, shell: str) -> list[str]:
    if shell == "powershell":
        prefix = "try { [Console]::OutputEncoding = [Text.Encoding]::UTF8 } catch { }; "
        return [
            "powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive",
            "-ExecutionPolicy", "Bypass", "-Command", prefix + command,
        ]
    if shell == "cmd":
        return ["cmd.exe", "/d", "/s", "/c", "chcp 65001 >nul & " + command]
    return [shell, "-c", command]


def interactive_argv(shell: str) -> list[str]:
    if shell == "powershell":
        return ["powershell.exe", "-NoLogo", "-NoProfile"]
    if shell == "cmd":
        return ["cmd.exe"]
    return [shell, "-i"]


def run_command(channel: paramiko.Channel, command: str, shell: str) -> None:
    LOG.info("exec: %s", command)
    try:
        proc = subprocess.Popen(
            build_argv(command, shell),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            creationflags=NO_WINDOW,
        )
    except Exception as exc:  # noqa: BLE001
        safe_send(channel, f"sshd_lite: cannot start command: {exc}\n".encode())
        finish(channel, 127)
        return

    def pump_stdin() -> None:
        try:
            while True:
                data = channel.recv(4096)
                if not data:
                    break
                proc.stdin.write(data)  # type: ignore[union-attr]
                proc.stdin.flush()  # type: ignore[union-attr]
        except Exception:  # noqa: BLE001
            pass
        finally:
            try:
                proc.stdin.close()  # type: ignore[union-attr]
            except Exception:  # noqa: BLE001
                pass

    threading.Thread(target=pump_stdin, daemon=True).start()
    try:
        while True:
            chunk = proc.stdout.read(8192)
            if not chunk:
                break
            if not safe_send(channel, chunk):
                proc.kill()
                break
    finally:
        status = proc.wait()
        LOG.info("exit %s: %s", status, command)
        finish(channel, status)


def run_shell(channel: paramiko.Channel, shell: str) -> None:
    try:
        proc = subprocess.Popen(
            interactive_argv(shell),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            creationflags=NO_WINDOW,
        )
    except Exception as exc:  # noqa: BLE001
        safe_send(channel, f"sshd_lite: cannot start shell: {exc}\n".encode())
        finish(channel, 127)
        return

    def pump_out() -> None:
        while True:
            chunk = proc.stdout.read(4096)
            if not chunk:
                break
            if not safe_send(channel, chunk):
                break

    threading.Thread(target=pump_out, daemon=True).start()
    try:
        while True:
            data = channel.recv(4096)
            if not data:
                break
            proc.stdin.write(data)  # type: ignore[union-attr]
            proc.stdin.flush()  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        pass
    finally:
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass
        finish(channel, 0)


# --------------------------------------------------------------------------
# SFTP
# --------------------------------------------------------------------------
class SftpHandle(paramiko.SFTPHandle):
    def stat(self):
        try:
            f = self.readfile or self.writefile
            return paramiko.SFTPAttributes.from_stat(os.fstat(f.fileno()))
        except OSError as exc:
            return paramiko.SFTPServer.convert_errno(exc.errno)


    def chattr(self, attr):
        # fsetstat on an open handle (scp/sftp set mode and mtime after an upload)
        try:
            f = self.writefile or self.readfile
            path = getattr(self, "filename", None)
            if attr.st_size is not None and self.writefile:
                self.writefile.flush()
                os.ftruncate(self.writefile.fileno(), attr.st_size)
            if path:
                if attr.st_mode is not None:
                    os.chmod(path, attr.st_mode)
                if attr.st_atime is not None or attr.st_mtime is not None:
                    st = os.fstat(f.fileno()) if f else os.stat(path)
                    os.utime(path, (
                        attr.st_atime if attr.st_atime is not None else st.st_atime,
                        attr.st_mtime if attr.st_mtime is not None else st.st_mtime,
                    ))
            return paramiko.SFTP_OK
        except OSError as exc:
            return paramiko.SFTPServer.convert_errno(exc.errno)


class SftpSubsystem(paramiko.SFTPServer):
    """paramiko closes the channel without an exit status, which makes OpenSSH's
    scp (sftp mode) report failure even though the transfer worked. Send status 0."""

    def start_subsystem(self, name, transport, channel):
        try:
            super().start_subsystem(name, transport, channel)
        finally:
            try:
                channel.send_exit_status(0)
            except Exception:
                pass


class SftpServer(paramiko.SFTPServerInterface):
    def _local(self, path: str) -> str:
        return local_path(path)

    def list_folder(self, path):
        path = self._local(path)
        try:
            out = []
            for name in os.listdir(path):
                attr = paramiko.SFTPAttributes.from_stat(
                    os.stat(os.path.join(path, name))
                )
                attr.filename = name
                out.append(attr)
            return out
        except OSError as exc:
            return paramiko.SFTPServer.convert_errno(exc.errno)

    def stat(self, path):
        try:
            return paramiko.SFTPAttributes.from_stat(os.stat(self._local(path)))
        except OSError as exc:
            return paramiko.SFTPServer.convert_errno(exc.errno)

    def lstat(self, path):
        try:
            return paramiko.SFTPAttributes.from_stat(os.lstat(self._local(path)))
        except OSError as exc:
            return paramiko.SFTPServer.convert_errno(exc.errno)

    def open(self, path, flags, attr):
        path = self._local(path)
        try:
            flags |= getattr(os, "O_BINARY", 0)
            mode = getattr(attr, "st_mode", None) or 0o666
            fd = os.open(path, flags, mode)
        except OSError as exc:
            return paramiko.SFTPServer.convert_errno(exc.errno)
        if flags & os.O_WRONLY:
            fstr = "wb"
        elif flags & os.O_RDWR:
            fstr = "r+b"
        else:
            fstr = "rb"
        try:
            fobj = os.fdopen(fd, fstr)
        except OSError as exc:
            os.close(fd)
            return paramiko.SFTPServer.convert_errno(exc.errno)
        handle = SftpHandle(flags)
        handle.filename = path
        if "r" in fstr:
            handle.readfile = fobj
        if fstr in ("wb", "r+b"):
            handle.writefile = fobj
        return handle

    def remove(self, path):
        try:
            os.remove(self._local(path))
            return paramiko.SFTP_OK
        except OSError as exc:
            return paramiko.SFTPServer.convert_errno(exc.errno)

    def rename(self, oldpath, newpath):
        try:
            os.replace(self._local(oldpath), self._local(newpath))
            return paramiko.SFTP_OK
        except OSError as exc:
            return paramiko.SFTPServer.convert_errno(exc.errno)

    def mkdir(self, path, attr):
        try:
            os.mkdir(self._local(path), getattr(attr, "st_mode", None) or 0o777)
            return paramiko.SFTP_OK
        except OSError as exc:
            return paramiko.SFTPServer.convert_errno(exc.errno)

    def rmdir(self, path):
        try:
            os.rmdir(self._local(path))
            return paramiko.SFTP_OK
        except OSError as exc:
            return paramiko.SFTPServer.convert_errno(exc.errno)

    def chattr(self, path, attr):
        path = self._local(path)
        try:
            if attr.st_mode is not None:
                os.chmod(path, attr.st_mode)
            if attr.st_atime is not None or attr.st_mtime is not None:
                st = os.stat(path)
                os.utime(
                    path,
                    (
                        attr.st_atime if attr.st_atime is not None else st.st_atime,
                        attr.st_mtime if attr.st_mtime is not None else st.st_mtime,
                    ),
                )
            return paramiko.SFTP_OK
        except OSError as exc:
            return paramiko.SFTPServer.convert_errno(exc.errno)

    def readlink(self, path):
        try:
            return os.readlink(self._local(path))
        except OSError as exc:
            return paramiko.SFTPServer.convert_errno(exc.errno)

    def symlink(self, target_path, path):
        try:
            os.symlink(self._local(target_path), self._local(path))
            return paramiko.SFTP_OK
        except OSError as exc:
            return paramiko.SFTPServer.convert_errno(exc.errno)

    def canonicalize(self, path):
        if not path or path == ".":
            return os.getcwd().replace("\\", "/")
        return os.path.abspath(self._local(path)).replace("\\", "/")


# --------------------------------------------------------------------------
# SSH server
# --------------------------------------------------------------------------
class SshLiteServer(paramiko.ServerInterface):
    def __init__(self, auth: Authenticator, shell: str):
        self.auth = auth
        self.shell = shell

    def check_channel_request(self, kind, chanid):
        if kind == "session":
            return paramiko.OPEN_SUCCEEDED
        return paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED

    def check_auth_none(self, username):
        # 反向模式信任中继：接受任意用户名的 "none" 认证
        if self.auth.trust:
            LOG.info("none auth for %r: ok (relay-trusted)", username)
            return paramiko.AUTH_SUCCESSFUL
        return paramiko.AUTH_FAILED

    def check_auth_password(self, username, password):
        ok = self.auth.check_password(username, password)
        LOG.info("password auth for %r: %s", username, "ok" if ok else "failed")
        return paramiko.AUTH_SUCCESSFUL if ok else paramiko.AUTH_FAILED

    def check_auth_publickey(self, username, key):
        ok = self.auth.check_key(username, key)
        LOG.info("publickey auth for %r: %s", username, "ok" if ok else "failed")
        return paramiko.AUTH_SUCCESSFUL if ok else paramiko.AUTH_FAILED

    def get_allowed_auths(self, username):
        if self.auth.trust:
            return "none"
        methods = []
        if self.auth.key_file:
            methods.append("publickey")
        if self.auth.password:
            methods.append("password")
        return ",".join(methods) or "none"

    def check_channel_exec_request(self, channel, command):
        text = command.decode("utf-8", "replace") if isinstance(command, bytes) else command
        threading.Thread(
            target=run_command, args=(channel, text, self.shell), daemon=True
        ).start()
        return True

    def check_channel_shell_request(self, channel):
        threading.Thread(
            target=run_shell, args=(channel, self.shell), daemon=True
        ).start()
        return True

    def check_channel_pty_request(self, channel, term, width, height, pixelwidth, pixelheight, modes):
        return True


def serve_client(client: socket.socket, addr, host_key, auth, shell) -> None:
    peer = f"{addr[0]}:{addr[1]}"
    LOG.info("%s connected", peer)
    transport = paramiko.Transport(client)
    transport.add_server_key(host_key)
    transport.set_subsystem_handler("sftp", SftpSubsystem, SftpServer)
    try:
        transport.start_server(server=SshLiteServer(auth, shell))
    except (paramiko.SSHException, EOFError, OSError) as exc:
        LOG.warning("%s: handshake failed: %s", peer, exc)
        transport.close()
        return
    while transport.is_active():
        time.sleep(1)
    transport.close()
    LOG.info("%s disconnected", peer)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Tiny SSH server that runs without administrator rights."
    )
    parser.add_argument("--bind",
                        help="address to listen on (default: [server] bind or 127.0.0.1)")
    parser.add_argument("--port", type=int,
                        help="port to listen on (default: [server] port or 2222)")
    parser.add_argument("--user",
                        help="the only user name allowed to log in (default: current user)")
    parser.add_argument("--authorized-keys",
                        help="public keys file (default: [server] authorized_keys or ~/.ssh/authorized_keys)")
    parser.add_argument("--host-key",
                        help="host key file, created on first run (default: ~/.ssh/sshd_lite_host_key)")
    parser.add_argument("--shell", choices=["auto", "powershell", "cmd", "bash", "sh"],
                        help="shell for commands (default: auto = powershell on Windows, bash elsewhere)")
    parser.add_argument("--log-level",
                        choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    parser.add_argument("--config",
                        help="INI config file (default: sshgo.conf in the project root)")
    parser.add_argument("--direct", action="store_true",
                        help="force direct (listening) mode; ignore [client] connect in the config")
    parser.add_argument("--connect", metavar="HOST:PORT",
                        help="reverse mode: dial out to the relay instead of listening "
                             "(no port mapping needed on this machine)")
    parser.add_argument("--client-id",
                        help="id to register with the relay (default: this hostname)")
    parser.add_argument("--relay-token",
                        help="this machine's token; agents must present it (default: [client] token)")
    parser.add_argument("--relay-retry", type=int,
                        help="seconds before reconnecting to the relay (default: 5)")
    return parser


def enable_keepalive(sock: socket.socket, idle: int = 60, interval: int = 10, count: int = 3) -> None:
    """TCP keepalive so a silently dropped relay connection is noticed (NAT / restart)."""
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        if IS_WIN and hasattr(socket, "SIO_KEEPALIVE_VALS"):
            sock.ioctl(socket.SIO_KEEPALIVE_VALS, (1, idle * 1000, interval * 1000))
            return
        for name, value in (("TCP_KEEPIDLE", idle), ("TCP_KEEPALIVE", idle),
                            ("TCP_KEEPINTVL", interval), ("TCP_KEEPCNT", count)):
            opt = getattr(socket, name, None)
            if opt is not None:
                sock.setsockopt(socket.IPPROTO_TCP, opt, value)
    except OSError:
        pass


def serve_reverse(relay_host: str, relay_port: int, client_id: str, token: str,
                  retry: int, host_key, auth, shell: str) -> None:
    """Dial out to the relay, register, and serve SSH over the paired socket."""
    while True:
        sock = None
        try:
            sock = socket.create_connection((relay_host, relay_port), timeout=10)
            send_line(sock, f"CLIENT {client_id} {token}")
            reply = read_line(sock)
            if reply != "OK":
                LOG.warning("relay refused registration: %r", reply)
                sock.close()
                sock = None
                time.sleep(retry)
                continue
            LOG.info("registered as %s, waiting for an agent ...", client_id)
            # Don't start the SSH handshake until the agent is actually bridged:
            # paramiko gives up after ~15s without a client banner, which made the
            # client drop and re-register every 20s. The agent's SSH client sends its
            # banner first, so the socket becomes readable once someone attaches
            # (or on EOF/error if the relay goes away; keepalive catches dead links).
            enable_keepalive(sock)
            select.select([sock], [], [])
            # Reuse the exact same SSH server logic over the paired socket.
            serve_client(sock, (relay_host, relay_port), host_key, auth, shell)
            LOG.info("session ended, re-registering")
        except (OSError, EOFError) as exc:
            LOG.warning("relay connection error: %s", exc)
        finally:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
        time.sleep(retry)


def main(argv=None) -> None:
    args = build_parser().parse_args(argv)
    cfg = relay_config.load(args.config)
    SV = "server"
    log_level = relay_config.pick(args.log_level,
                                  relay_config.get(cfg, SV, "log_level"), "INFO")
    logging.basicConfig(
        level=getattr(logging, log_level),
        format="%(asctime)s %(levelname)s %(message)s",
    )

    shell = relay_config.pick(args.shell, relay_config.get(cfg, SV, "shell"), "auto")
    if shell == "auto":
        shell = "powershell" if IS_WIN else "bash"
    bind = relay_config.pick(args.bind, relay_config.get(cfg, SV, "bind"), "127.0.0.1")
    port = int(relay_config.pick(args.port, relay_config.get(cfg, SV, "port"), 2222))
    authorized_keys = relay_config.pick(args.authorized_keys,
                                        relay_config.get(cfg, SV, "authorized_keys"),
                                        "~/.ssh/authorized_keys")
    host_key_path = relay_config.pick(args.host_key,
                                      relay_config.get(cfg, SV, "host_key"),
                                      "~/.ssh/sshd_lite_host_key")
    S = "client"
    connect = relay_config.pick(args.connect,
                                relay_config.get(cfg, S, "connect"), None)
    if args.direct:
        connect = None

    user = relay_config.pick(args.user, relay_config.get(cfg, SV, "user"),
                             getpass.getuser())
    host_key = load_or_create_host_key(host_key_path)

    if connect:
        # 反向模式：中继层已用 client_id + token 认证，SSH 层信任即可，不再要用户名/密码
        host, sep, port_text = connect.rpartition(":")
        if not sep or not port_text.isdigit():
            sys.exit("--connect must be HOST:PORT, e.g. 1.2.3.4:7000")
        client_id = relay_config.pick(args.client_id,
                                      relay_config.get(cfg, S, "client_id"), socket.gethostname())
        # [client] token; relay_token is the old key name, still accepted
        relay_token = relay_config.pick(args.relay_token,
                                        relay_config.get(cfg, S, "token")
                                        or relay_config.get(cfg, S, "relay_token"), None)
        retry = relay_config.pick(args.relay_retry,
                                  relay_config.get(cfg, S, "relay_retry"), 5)
        if not relay_token:
            sys.exit("token required: --relay-token or [client] token in config")
        auth = Authenticator(user, None, None, trust=True)
        LOG.info("reverse mode: relay %s:%s  id: %s  (auth: relay-trusted, no SSH password)",
                 host, port_text, client_id)
        try:
            serve_reverse(host, int(port_text), client_id, relay_token,
                          int(retry), host_key, auth, shell)
        except KeyboardInterrupt:
            LOG.info("stopping")
        return

    # 监听模式：保持原样，仍需密码或公钥
    password = relay_config.get(cfg, SV, "password") or None
    if password == PLACEHOLDER_PASSWORD:
        password = secrets.token_urlsafe(16)
        print("=" * 60)
        print("Password is still the placeholder; generated a random one for this run:")
        print(f"  user:     {user}")
        print(f"  password: {password}")
        print("It changes on restart; set a fixed [server] password in sshgo.conf to keep it.")
        print("=" * 60, flush=True)

    key_file = os.path.expanduser(authorized_keys)
    if not os.path.isfile(key_file):
        key_file = None

    if not password and not key_file:
        sys.exit(
            "no login configured: set [server] password in the config file "
            f"or put a public key in {authorized_keys}"
        )

    auth = Authenticator(user, password, key_file)

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind((bind, port))
    except OSError as exc:
        sys.exit(f"cannot listen on {bind}:{port}: {exc}")
    sock.listen(16)

    LOG.info("sshd_lite listening on %s:%d", bind, port)
    LOG.info("user: %s   shell: %s", user, shell)
    LOG.info("password login: %s", "yes" if password else "no")
    LOG.info("key login: %s", key_file or "no")
    LOG.info("host key fingerprint: %s", make_fingerprint(host_key))

    try:
        fwd_rules, fwd_allow = tcp_forward.load_rules(cfg)
    except ValueError as exc:
        sys.exit(f"[forward] config error: {exc}")
    if fwd_rules:
        tcp_forward.start(fwd_rules, fwd_allow)

    try:
        while True:
            client, addr = sock.accept()
            threading.Thread(
                target=serve_client,
                args=(client, addr, host_key, auth, shell),
                daemon=True,
            ).start()
    except KeyboardInterrupt:
        LOG.info("stopping")
    finally:
        sock.close()


if __name__ == "__main__":
    main()