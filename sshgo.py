#!/usr/bin/env python3
"""读取 ~/.ssh/config，按名称 SSH 连接、执行命令或传文件

用法:
  sshgo dev                      # 交互式 SSH 连接
  sshgo dev --cmd "docker ps"    # 非交互式，执行命令后退出（AI可用）
  sshgo add dev --host 1.2.3.4   # 添加主机到 ~/.ssh/config
"""

import getpass
import ipaddress
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import relay_config

# 默认读写 ~/.ssh/config；可用环境变量 SSHGO_CONFIG 指定其他文件
CONFIG_PATH = os.path.expanduser(os.environ.get("SSHGO_CONFIG") or "~/.ssh/config")
NAME_INVALID_RE = re.compile(r"[\s*?!,]")
PASSWORD_RE = re.compile(r"^#\s*sshgo-password:\s?(.*)$")
ENV_RE = re.compile(r"^#\s*sshgo-env:\s*([A-Za-z_]\w*)=(.*)$")


def read_line(sock, timeout=15.0):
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


def send_line(sock, text):
    sock.sendall((text + "\n").encode("utf-8", "replace"))


def read_config_lines():
    if not os.path.exists(CONFIG_PATH):
        return []
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return f.read().splitlines()


def write_config_lines(lines):
    """原子写入配置文件，权限 600（文件内含密码）"""
    config_dir = os.path.dirname(CONFIG_PATH)
    if not os.path.isdir(config_dir):
        os.makedirs(config_dir, mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=config_dir, prefix=".sshgo.tmp.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("\n".join(lines).rstrip("\n") + "\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, CONFIG_PATH)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def parse_config(lines):
    """解析 Host 块，返回 [{Name, start, end, password, env, options}]

    start/end 为该块在 lines 中的 [start, end) 区间；通配符 Host 被忽略。
    """
    blocks = []
    cur = None
    for i, raw in enumerate(lines):
        line = raw.strip()
        if re.match(r"^match\s", line, re.I):
            # Match 块不是 sshgo 主机，作为上一个块的结束
            if cur:
                cur["end"] = i
            cur = None
            continue
        m = re.match(r"^host\s+(.+)$", line, re.I)
        if m:
            if cur:
                cur["end"] = i
            names = m.group(1).split()
            cur = {"Name": names[0], "start": i, "end": len(lines),
                   "password": None, "env": {}, "options": []}
            blocks.append(cur)
            continue
        if cur is None or not line:
            continue
        if line.startswith("#"):
            pm = PASSWORD_RE.match(line)
            em = ENV_RE.match(line)
            if pm:
                cur["password"] = pm.group(1)
            elif em:
                cur["env"][em.group(1)] = em.group(2)
            continue
        km = re.match(r"^(\S+?)\s*(?:=|\s)\s*(.+)$", line)
        if km:
            cur["options"].append((km.group(1), km.group(2).strip()))
    return [b for b in blocks if not re.search(r"[*?!]", b["Name"])]


def load_profiles():
    return parse_config(read_config_lines())


def ssh_target(profile):
    """返回 (目标主机, -o 选项列表)。

    ssh 会在读取配置前校验目标主机名，不接受中文别名，
    所以这里把 Host 块展开成 -o 参数，直接用 HostName 作为目标；
    同时仍用 -F 读取配置文件，让 Host * 等全局设置生效。
    """
    host = profile["Name"]
    opts = []
    for key, value in profile["options"]:
        if key.lower() == "hostname":
            host = value
        else:
            opts += ["-o", f"{key}={value}"]
    return host, opts


def build_env(profile):
    env = os.environ.copy()
    env.update(profile["env"])
    if profile["password"]:
        env["SSHPASS"] = profile["password"]
    return env


def with_sshpass(profile, argv):
    return ["sshpass", "-e"] + argv if profile["password"] else argv


def build_ssh_argv(profile, remote_cmd=None):
    host, opts = ssh_target(profile)
    argv = ["ssh", "-F", CONFIG_PATH] + opts + [host]
    if remote_cmd is not None:
        argv.append(remote_cmd)
    return with_sshpass(profile, argv)


def build_scp_argv(profile, local_path, remote_path, upload=True):
    host, opts = ssh_target(profile)
    # scp 用 -o Port=...，不需要单独的 -P
    remote = f"{host}:{remote_path}"
    # user 通过 -o User= 传入
    argv = ["scp", "-F", CONFIG_PATH] + opts
    argv += [local_path, remote] if upload else [remote, local_path]
    return with_sshpass(profile, argv)


def find_profile(profiles, name):
    """按名称模糊匹配 profile"""
    # 精确匹配
    for p in profiles:
        if p["Name"].lower() == name.lower():
            return p
    # 前缀匹配
    for p in profiles:
        if p["Name"].lower().startswith(name.lower()):
            return p
    return None


def validate_name(name):
    if not name:
        return "名称不能为空"
    if NAME_INVALID_RE.search(name):
        return "名称不能包含空格、逗号或通配符 * ? !"
    return None


def validate_host(address):
    try:
        ipaddress.ip_address(address)
        return None
    except ValueError:
        pass
    if re.fullmatch(r"[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?", address):
        return None
    return "主机地址格式不正确（应为 IP 或域名）"


def write_host(name, address, user="root", port=22, password=None,
               identity_file=None, env=None):
    """把一个 Host 块追加到配置文件；名称重复时返回错误信息"""
    lines = read_config_lines()
    if any(b["Name"].lower() == name.lower() for b in parse_config(lines)):
        return f"已存在名为 '{name}' 的配置，未添加"

    block = [f"Host {name}"]
    if password:
        block.append(f"    # sshgo-password: {password}")
    for k, v in (env or {}).items():
        block.append(f"    # sshgo-env: {k}={v}")
    block += [f"    HostName {address}", f"    User {user}"]
    if int(port) != 22:
        block.append(f"    Port {int(port)}")
    if identity_file:
        block.append(f"    IdentityFile {identity_file}")
    block.append("    StrictHostKeyChecking no")
    if lines and lines[-1].strip():
        lines.append("")
    write_config_lines(lines + block + [""])
    return None


def add_cli(argv):
    """非交互添加: sshgo add <名称> --host <地址> [选项]"""
    usage = ("用法: sshgo add <名称> --host <IP或域名> [--user root] [--port 22]\n"
             "                 [--password-stdin | --no-password] [--identity-file <路径>]\n"
             "                 [--env KEY=VALUE]...")
    if not argv or argv[0].startswith("-"):
        print(usage, file=sys.stderr)
        sys.exit(2)
    name, rest = argv[0], argv[1:]
    opts = {"host": None, "user": "root", "port": "22", "identity-file": None}
    env = {}
    password_mode = None  # None=询问, "stdin", "none"
    i = 0
    while i < len(rest):
        a = rest[i]
        if a in ("--host", "--user", "--port", "--identity-file"):
            if i + 1 >= len(rest):
                print(f"错误: {a} 需要一个值\n{usage}", file=sys.stderr)
                sys.exit(2)
            opts[a[2:]] = rest[i + 1]
            i += 2
        elif a == "--env":
            if i + 1 >= len(rest) or not re.fullmatch(r"[A-Za-z_]\w*=.*", rest[i + 1]):
                print(f"错误: --env 需要 KEY=VALUE\n{usage}", file=sys.stderr)
                sys.exit(2)
            k, v = rest[i + 1].split("=", 1)
            env[k] = v
            i += 2
        elif a == "--password-stdin":
            password_mode = "stdin"
            i += 1
        elif a == "--no-password":
            password_mode = "none"
            i += 1
        else:
            print(f"错误: 未知参数 {a}\n{usage}", file=sys.stderr)
            sys.exit(2)

    err = validate_name(name) or (validate_host(opts["host"]) if opts["host"] else "缺少 --host")
    if not err and not opts["port"].isdigit():
        err = "--port 必须是数字"
    if err:
        print(f"错误: {err}\n{usage}", file=sys.stderr)
        sys.exit(2)

    if password_mode == "stdin":
        password = sys.stdin.readline().rstrip("\r\n")
    elif password_mode == "none":
        password = None
    elif sys.stdin.isatty():
        password = getpass.getpass("请输入 SSH 密码（直接回车表示使用密钥/免密登录）: ")
    else:
        print("错误: 非交互环境请用 --password-stdin（从标准输入读密码）或 --no-password",
              file=sys.stderr)
        sys.exit(2)

    err = write_host(name, opts["host"], opts["user"], opts["port"], password or None,
                     opts["identity-file"], env)
    if err:
        print(f"错误: {err}", file=sys.stderr)
        sys.exit(1)
    print(f"✓ 已添加: {name} -> {opts['user']}@{opts['host']}:{opts['port']}（写入 {CONFIG_PATH}）")


def add_profile():
    """交互式添加新连接配置"""
    print("\n===== 添加新连接 =====\n")
    try:
        name = input("请输入名称: ").strip()
        err = validate_name(name)
        if err:
            print(err)
            return
        address = input("请输入 IP 地址或域名: ").strip()
        err = validate_host(address)
        if err:
            print(err)
            return
        password = getpass.getpass(
            "请输入 SSH 密码（直接回车表示使用密钥/免密登录）: "
        )
    except (KeyboardInterrupt, EOFError):
        print("\n已取消")
        return

    err = write_host(name, address, password=password or None)
    if err:
        print(err)
        return
    print(f"\n✓ 已添加: {name}")
    print(f"  root@{address}（写入 {CONFIG_PATH}）\n")


def write_relay_host(name, client_id, relay, user="root", password=None, token=None):
    """写入一个走中继的 Host 块（ProxyCommand 拨入中继，按 client_id 找到客户机）"""
    lines = read_config_lines()
    if any(b["Name"].lower() == name.lower() for b in parse_config(lines)):
        return f"已存在名为 '{name}' 的配置，未添加"
    block = [f"Host {name}"]
    if password:
        block.append(f"    # sshgo-password: {password}")
    if token:
        # 通过环境变量传给 ProxyCommand，避免出现在命令行/进程列表里
        block.append(f"    # sshgo-env: SSHGO_RELAY_TOKEN={token}")
    proxy = f"sshgo proxy {client_id} --relay {relay}"
    block += [
        f"    HostName {client_id}",
        f"    User {user}",
        f"    ProxyCommand {proxy}",
        "    StrictHostKeyChecking no",
        "    UserKnownHostsFile /dev/null",
    ]
    if lines and lines[-1].strip():
        lines.append("")
    write_config_lines(lines + block + [""])
    return None


def proxy_attach(client_id, relay, token=None):
    """作为 SSH ProxyCommand 运行：连中继、注册 AGENT、桥接 stdin/stdout 与 socket。"""
    host, sep, port = relay.rpartition(":")
    if not sep or not port.isdigit():
        print("错误: --relay 需为 HOST:PORT，如 1.2.3.4:7000", file=sys.stderr)
        sys.exit(2)
    token = token or os.environ.get("SSHGO_RELAY_TOKEN")
    if not token:
        print("错误: 缺少 relay token（--token 或 env SSHGO_RELAY_TOKEN）", file=sys.stderr)
        sys.exit(2)
    try:
        sock = socket.create_connection((host, int(port)), timeout=10)
    except OSError as exc:
        print(f"错误: 连接中继失败: {exc}", file=sys.stderr)
        sys.exit(1)
    try:
        send_line(sock, f"AGENT {client_id} {token}")
        reply = read_line(sock)
        if reply != "OK":
            print(f"错误: 中继拒绝: {reply}", file=sys.stderr)
            sys.exit(1)
    except OSError as exc:
        print(f"错误: 中继握手失败: {exc}", file=sys.stderr)
        sys.exit(1)

    stop = threading.Event()

    def stdin_to_sock():
        try:
            while True:
                data = os.read(0, 65536)
                if not data:
                    break
                sock.sendall(data)
        except OSError:
            pass
        finally:
            try:
                sock.shutdown(socket.SHUT_WR)
            except OSError:
                pass
            stop.set()

    def sock_to_stdout():
        sock.settimeout(1.0)
        try:
            while not stop.is_set():
                try:
                    data = sock.recv(65536)
                except socket.timeout:
                    continue
                except OSError:
                    break
                if not data:
                    break
                try:
                    os.write(1, data)
                except OSError:
                    break
        finally:
            stop.set()

    t1 = threading.Thread(target=stdin_to_sock, daemon=True)
    t2 = threading.Thread(target=sock_to_stdout, daemon=True)
    t1.start()
    t2.start()
    t1.join()
    t2.join()
    try:
        sock.close()
    except OSError:
        pass


def proxy_cli(argv):
    """sshgo proxy <client_id> [--relay <host:port>] [--token TOKEN] [--config FILE]"""
    usage = ("用法: sshgo proxy <client_id> [--relay <host:port>] "
             "[--token TOKEN] [--config FILE]")
    if not argv or argv[0].startswith("-"):
        print(usage, file=sys.stderr)
        sys.exit(2)
    client_id = argv[0]
    relay = token = config_path = None
    i = 1
    while i < len(argv):
        a = argv[i]
        if a in ("--relay", "--token", "--config") and i + 1 < len(argv):
            if a == "--relay":
                relay = argv[i + 1]
            elif a == "--token":
                token = argv[i + 1]
            else:
                config_path = argv[i + 1]
            i += 2
        else:
            print(f"错误: 未知参数 {a}\n{usage}", file=sys.stderr)
            sys.exit(2)
    cfg = relay_config.load(config_path)
    S = "agent"
    relay = relay_config.pick(relay, os.environ.get("SSHGO_RELAY_ADDR"),
                              relay_config.get(cfg, S, "relay"), None)
    token = relay_config.pick(token, os.environ.get("SSHGO_RELAY_TOKEN"),
                              relay_config.get(cfg, S, "token"), None)
    client_id = relay_config.pick(client_id, os.environ.get("SSHGO_CLIENT_ID"),
                                  relay_config.get(cfg, "client", "client_id"), client_id)
    if not relay:
        print(f"错误: 缺少 --relay（或 env SSHGO_RELAY_ADDR / [agent] relay）\n{usage}", file=sys.stderr)
        sys.exit(2)
    proxy_attach(client_id, relay, token)


def add_relay_cli(argv):
    """sshgo add-relay <名称> --client-id <id> --relay <host:port> [选项]"""
    usage = ("用法: sshgo add-relay <名称> [--client-id <id>] [--relay <host:port>]\n"
             "       [--user root] [--password-stdin | --no-password] [--token TOKEN] [--config FILE]")
    if not argv or argv[0].startswith("-"):
        print(usage, file=sys.stderr)
        sys.exit(2)
    name, rest = argv[0], argv[1:]
    opts = {"client-id": None, "relay": None, "user": "root", "token": None, "config": None}
    password_mode = None
    i = 0
    while i < len(rest):
        a = rest[i]
        if a in ("--client-id", "--relay", "--user", "--token", "--config"):
            if i + 1 >= len(rest):
                print(f"错误: {a} 需要一个值\n{usage}", file=sys.stderr)
                sys.exit(2)
            opts[a[2:]] = rest[i + 1]
            i += 2
        elif a == "--password-stdin":
            password_mode = "stdin"
            i += 1
        elif a == "--no-password":
            password_mode = "none"
            i += 1
        else:
            print(f"错误: 未知参数 {a}\n{usage}", file=sys.stderr)
            sys.exit(2)

    cfg = relay_config.load(opts["config"])
    opts["client-id"] = relay_config.pick(opts["client-id"], os.environ.get("SSHGO_CLIENT_ID"),
                                          relay_config.get(cfg, "client", "client_id"), None)
    opts["relay"] = relay_config.pick(opts["relay"], os.environ.get("SSHGO_RELAY_ADDR"),
                                      relay_config.get(cfg, "agent", "relay"), None)
    opts["token"] = relay_config.pick(opts["token"], os.environ.get("SSHGO_RELAY_TOKEN"),
                                      relay_config.get(cfg, "agent", "token"), None)

    relay_host = opts["relay"].split(":")[0] if opts["relay"] else None
    err = validate_name(name) or (validate_host(relay_host) if relay_host else "缺少 --relay")
    if not err and not opts["client-id"]:
        err = "缺少 --client-id"
    if not err and validate_host(opts["client-id"]):
        err = "--client-id 格式不正确（用字母数字、点、横线，不要空格）"
    if not err and ":" not in (opts["relay"] or ""):
        err = "--relay 需为 HOST:PORT"
    if err:
        print(f"错误: {err}\n{usage}", file=sys.stderr)
        sys.exit(2)

    if password_mode == "stdin":
        password = sys.stdin.readline().rstrip("\r\n")
    elif password_mode == "none":
        password = None
    elif sys.stdin.isatty():
        password = getpass.getpass("请输入 sshd_lite 登录密码（回车表示用密钥）: ")
    else:
        print("错误: 非交互环境请用 --password-stdin 或 --no-password", file=sys.stderr)
        sys.exit(2)

    err = write_relay_host(name, opts["client-id"], opts["relay"], opts["user"],
                           password or None, opts["token"])
    if err:
        print(f"错误: {err}", file=sys.stderr)
        sys.exit(1)
    print(f"✓ 已添加中继连接: {name} -> {opts['client-id']} via {opts['relay']}")


def kiro_session():
    """列出 kiro-cli 的聊天会话"""
    try:
        result = subprocess.run(
            ["kiro-cli", "chat", "--list-sessions"],
            timeout=30,
        )
        sys.exit(result.returncode)
    except FileNotFoundError:
        print("错误: 未找到 kiro-cli，请先安装并加入 PATH", file=sys.stderr)
        sys.exit(1)
    except subprocess.TimeoutExpired:
        print("错误: kiro-cli chat --list-sessions 执行超时", file=sys.stderr)
        sys.exit(1)


def scp_transfer(profile, local_path, remote_path, upload=True):
    """执行 scp 文件传输"""
    cmd = build_scp_argv(profile, local_path, remote_path, upload=upload)
    direction = "上传" if upload else "下载"
    if upload:
        print(f"→ [{profile['Name']}] {direction}: {local_path} -> {remote_path}")
    else:
        print(f"→ [{profile['Name']}] {direction}: {remote_path} -> {local_path}")

    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=120,
                                env=build_env(profile), stdin=subprocess.DEVNULL)
    except FileNotFoundError as e:
        print(f"错误: 找不到命令 {e.filename}", file=sys.stderr)
        sys.exit(1)
    except subprocess.TimeoutExpired:
        print(f"✗ {direction}超时（120 秒）", file=sys.stderr)
        sys.exit(1)
    if result.returncode == 0:
        print(f"✓ {direction}成功")
    else:
        print(f"✗ {direction}失败", file=sys.stderr)
        if result.stderr:
            print(result.stderr, end="", file=sys.stderr)
        sys.exit(result.returncode)


def show_help():
    """显示帮助信息"""
    print("""sshgo - SSH 快速连接工具

用法:
  sshgo                          交互式选择连接
  sshgo <名称>                   交互式 SSH 连接（人类使用）
  sshgo <名称> --cmd "<命令>"    非交互式远程执行（AI/脚本使用）
  sshgo <名称> --put <本地路径> <远程路径>   上传文件到远程
  sshgo <名称> --get <远程路径> <本地路径>   从远程下载文件
  sshgo --list                   列出所有可用连接
  sshgo add <名称> --host <地址> [--user U] [--port N]
        [--password-stdin | --no-password] [--identity-file F] [--env K=V]
                                 添加一个主机（非交互）
  sshgo add-relay <名称> --client-id <id> --relay <host:port>
        [--user U] [--password-stdin | --no-password] [--token T]
                                 添加一个走中继的主机（客户机无需端口映射）
  sshgo proxy <client_id> --relay <host:port> [--token T]
                                 SSH ProxyCommand 内部使用：拨入中继
  sshgo                          菜单中可添加或删除连接
  sshgo del <名称>               删除一个连接配置
  sshgo kiro-session             列出 kiro-cli 聊天会话
  sshgo install                  安装 sshgo 到 PATH（~/.local/bin）
  sshgo uninstall                卸载 sshgo（从 ~/.local/bin 移除）
  sshgo --help / -h              显示此帮助

示例:
  sshgo dev                      SSH 连接到 dev
  sshgo dev --cmd "docker ps"    在 dev 上执行 docker ps 并返回结果
  sshgo dev --cmd "cat /etc/os-release"
  sshgo 青云 --cmd "systemctl status nginx"
  sshgo dev --put ./file.txt /tmp/file.txt    上传文件
  sshgo dev --get /tmp/file.txt ./file.txt    下载文件
  sshgo add dev --host 10.0.0.5          添加（终端中会提示输入密码）
  echo "$PW" | sshgo add dev --host 10.0.0.5 --password-stdin
  sshgo add dev --host 10.0.0.5 --no-password   使用密钥/免密
  sshgo del 陈老师               删除"陈老师"连接配置
  sshgo kiro-session             列出 kiro-cli 聊天会话

说明:
  连接配置读写 ~/.ssh/config（权限 600），可用环境变量 SSHGO_CONFIG 指定其他文件。
  不含通配符的 Host 块都会列为可用连接。
  密码写在 Host 块内的注释里: "# sshgo-password: 密码"，由 sshpass -e 传入。
  环境变量写在 Host 块内: "# sshgo-env: TERM=xterm-256color"。
  添加新连接默认使用 root 用户和 22 端口。
  密码输入会被隐藏；直接回车表示使用 SSH 密钥或免密登录。
  --cmd 模式下命令执行完自动退出，适合 AI agent 或自动化脚本调用。
  --put/--get 使用 scp 传输文件，超时时间 120 秒。
  --cmd 超时时间 30 秒。
""")


def install():
    """安装 sshgo 可执行脚本到 ~/.local/bin"""
    install_dir = os.path.expanduser("~/.local/bin")
    install_path = os.path.join(install_dir, "sshgo")
    script_path = os.path.abspath(__file__)

    # 确保目录存在
    os.makedirs(install_dir, exist_ok=True)

    # 写入可执行脚本
    content = f'''#!/bin/bash
exec python3 "{script_path}" "$@"
'''
    with open(install_path, "w") as f:
        f.write(content)
    os.chmod(install_path, 0o755)

    print(f"✓ 已安装 sshgo 到 {install_path}")

    # 检查是否在 PATH 中
    path_dirs = os.environ.get("PATH", "").split(":")
    if install_dir not in path_dirs:
        shell_name = os.path.basename(os.environ.get("SHELL", "bash"))
        rc_file = f"~/.{shell_name}rc"
        print(f"\n⚠ {install_dir} 不在 PATH 中，请添加:")
        print(f'  echo \'export PATH="$HOME/.local/bin:$PATH"\' >> {rc_file}')
    else:
        print("  PATH 已包含 ~/.local/bin，可直接使用 sshgo 命令")


def uninstall():
    """卸载 sshgo（从 ~/.local/bin 移除）"""
    install_path = os.path.expanduser("~/.local/bin/sshgo")
    if os.path.exists(install_path):
        os.remove(install_path)
        print(f"✓ 已卸载 sshgo（已删除 {install_path}）")
    else:
        print("sshgo 未安装，无需卸载")


def del_profile(name):
    """删除一个连接配置"""
    lines = read_config_lines()
    blocks = parse_config(lines)
    found = find_profile(blocks, name)
    if not found:
        print(f"未找到匹配 '{name}' 的配置")
        print("可用: " + ", ".join(b["Name"] for b in blocks))
        sys.exit(1)

    start, end = found["start"], found["end"]
    # 连同块后面的空行一起删除，避免留下多余空行
    while end < len(lines) and not lines[end].strip():
        end += 1
    write_config_lines(lines[:start] + lines[end:])
    print(f"✓ 已删除连接: {found['Name']}")


def list_profiles(profiles):
    """列出所有可用连接"""
    print("可用连接:")
    for p in profiles:
        print(f"  - {p['Name']}")


def connect(profile):
    """交互模式：替换当前进程进入 SSH"""
    print(f"\n→ 连接: {profile['Name']}\n")
    argv = build_ssh_argv(profile)
    try:
        os.execvpe(argv[0], argv, build_env(profile))
    except FileNotFoundError:
        print(f"错误: 找不到命令 {argv[0]}", file=sys.stderr)
        sys.exit(1)


def main():
    # 不依赖配置文件的命令先处理，配置为空时也能使用
    if len(sys.argv) > 1 and sys.argv[1] in ("--help", "-h"):
        show_help()
        sys.exit(0)
    if len(sys.argv) > 1 and sys.argv[1] == "install":
        install()
        sys.exit(0)
    if len(sys.argv) > 1 and sys.argv[1] == "uninstall":
        uninstall()
        sys.exit(0)
    if len(sys.argv) > 1 and sys.argv[1] == "add":
        add_cli(sys.argv[2:])
        sys.exit(0)
    if len(sys.argv) > 1 and sys.argv[1] == "del":
        if len(sys.argv) < 3:
            print("错误: 请指定要删除的连接名称，如: sshgo del dev")
            sys.exit(1)
        del_profile(" ".join(sys.argv[2:]))
        sys.exit(0)
    if len(sys.argv) > 1 and sys.argv[1] == "kiro-session":
        kiro_session()
        sys.exit(0)
    if len(sys.argv) > 1 and sys.argv[1] == "proxy":
        proxy_cli(sys.argv[2:])
        sys.exit(0)
    if len(sys.argv) > 1 and sys.argv[1] == "add-relay":
        add_relay_cli(sys.argv[2:])
        sys.exit(0)

    profiles = load_profiles()

    if len(sys.argv) > 1 and sys.argv[1] == "--list":
        list_profiles(profiles)
        sys.exit(0)

    if not profiles:
        if len(sys.argv) > 1:
            print(f"{CONFIG_PATH} 中没有可用的连接，请先用 sshgo add <名称> --host <地址> 添加")
            sys.exit(1)
        print(f"{CONFIG_PATH} 中没有可用的连接，可用 sshgo add 或菜单中的 a 添加")

    # 支持直接传参: sshgo dev 或 sshgo dev --cmd "xxx" 或 sshgo dev --put/--get
    if len(sys.argv) > 1:
        # 解析 --cmd, --put, --get 参数
        args = sys.argv[1:]
        remote_cmd = None
        scp_mode = None  # "put" or "get"
        scp_arg1 = None
        scp_arg2 = None

        if "--cmd" in args:
            cmd_idx = args.index("--cmd")
            if cmd_idx + 1 < len(args):
                remote_cmd = args[cmd_idx + 1]
                args = args[:cmd_idx] + args[cmd_idx + 2:]
            else:
                print("错误: --cmd 需要指定要执行的命令")
                sys.exit(1)
        elif "--put" in args:
            idx = args.index("--put")
            if idx + 2 < len(args):
                scp_mode = "put"
                scp_arg1 = args[idx + 1]
                scp_arg2 = args[idx + 2]
                args = args[:idx] + args[idx + 3:]
            else:
                print("错误: --put 需要指定 <本地路径> <远程路径>")
                sys.exit(1)
        elif "--get" in args:
            idx = args.index("--get")
            if idx + 2 < len(args):
                scp_mode = "get"
                scp_arg1 = args[idx + 1]
                scp_arg2 = args[idx + 2]
                args = args[:idx] + args[idx + 3:]
            else:
                print("错误: --get 需要指定 <远程路径> <本地路径>")
                sys.exit(1)

        name = " ".join(args)
        selected = find_profile(profiles, name)
        if not selected:
            print(f"未找到匹配 '{name}' 的配置")
            print("可用: " + ", ".join(p["Name"] for p in profiles))
            sys.exit(1)

        if scp_mode == "put":
            scp_transfer(selected, scp_arg1, scp_arg2, upload=True)
            sys.exit(0)
        elif scp_mode == "get":
            # --get <远程路径> <本地路径>；scp_transfer 参数顺序为 (本地, 远程)
            scp_transfer(selected, scp_arg2, scp_arg1, upload=False)
            sys.exit(0)
        elif remote_cmd:
            # 非交互模式：在远程执行命令并返回输出（AI可用）
            print(f"→ [{selected['Name']}] 执行: {remote_cmd}")
            try:
                result = subprocess.run(
                    build_ssh_argv(selected, remote_cmd),
                    capture_output=True, text=True, timeout=30,
                    env=build_env(selected), stdin=subprocess.DEVNULL,
                )
            except FileNotFoundError as e:
                print(f"错误: 找不到命令 {e.filename}", file=sys.stderr)
                sys.exit(1)
            except subprocess.TimeoutExpired:
                print("错误: 远程命令执行超时（30 秒）", file=sys.stderr)
                sys.exit(124)
            if result.stdout:
                print(result.stdout, end="")
            if result.stderr:
                print(result.stderr, end="", file=sys.stderr)
            sys.exit(result.returncode)
        else:
            connect(selected)

    # 交互式菜单
    print("\n===== SSH 快速连接 =====\n")
    for i, p in enumerate(profiles, 1):
        print(f"  {i}. {p['Name']}")
    print(f"\n  a. 添加新连接")
    print(f"  d. 删除连接")
    print(f"  0. 退出")
    print()

    try:
        choice = input("请选择 [1-{}/a/d/0]: ".format(len(profiles))).strip()
    except (KeyboardInterrupt, EOFError):
        print("\n已取消")
        sys.exit(0)

    if choice == "0":
        sys.exit(0)

    if choice.lower() == "a":
        add_profile()
        sys.exit(0)

    if choice.lower() == "d":
        try:
            name = input("请输入要删除的连接名称: ").strip()
        except (KeyboardInterrupt, EOFError):
            print("\n已取消")
            sys.exit(0)
        if not name:
            print("连接名称不能为空")
            sys.exit(1)
        del_profile(name)
        sys.exit(0)

    try:
        idx = int(choice) - 1
        if idx < 0 or idx >= len(profiles):
            raise ValueError
    except ValueError:
        print("无效选择")
        sys.exit(1)

    connect(profiles[idx])


if __name__ == "__main__":
    main()
