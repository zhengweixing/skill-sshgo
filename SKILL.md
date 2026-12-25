---
name: sshgo
description: 通过 sshgo 按名称登录或操作 ~/.ssh/config 里的远程服务器（如 青云、青云2、mac-mini）。在需要到远程机器上执行命令、查看服务状态、上传或下载文件，或用户要求添加一台服务器时使用；AI 用 --cmd/--put/--get/add 非交互模式，不要用交互式连接。
---

# sshgo

`sshgo` 是一个 SSH 快速连接工具：按名称读取 `~/.ssh/config` 里的 Host 块，有密码的用 `sshpass` 传入，再调用 `ssh`/`scp`。

## 安装

```bash
python3 scripts/sshgo.py install
```

会在 `~/.local/bin/sshgo` 生成启动脚本（指向本仓库的 `scripts/sshgo.py`）。移动仓库后需重新执行一次。卸载：`sshgo uninstall`。

依赖：`python3`、`ssh`、`scp`；有密码的主机还需要 `sshpass`。

## 先看有哪些主机

```bash
sshgo --list
```

列出 `~/.ssh/config` 里所有不含通配符的 Host。没有配置或找不到要用的主机时，按下面「添加主机」引导用户。

## 执行命令 / 传文件（非交互）

```bash
sshgo <名称> --cmd '<远程命令>'                # 执行命令后退出，超时 30 秒
sshgo <名称> --put <本地路径> <远程路径>        # 上传，超时 120 秒
sshgo <名称> --get <远程路径> <本地路径>        # 下载，超时 120 秒
```

示例：

```bash
sshgo 青云 --cmd 'systemctl status nginx'
sshgo 青云2 --cmd 'docker ps'
sshgo 青云2 --put ./fix.sql /root/fix.sql
```

要点：

- 名称先精确匹配，再前缀匹配（不区分大小写）。
- `--cmd` 的返回码就是远程命令的返回码；超时返回 124。
- 输出第一行是 `→ [名称] 执行: ...`，解析结果时跳过它；OpenSSH 的 `post-quantum` 警告可以忽略。
- 远程命令用单引号包起来，避免本地 shell 先展开 `$变量` 或 `$(命令)`。
- 长 SQL、脚本之类先写成文件，`--put` 上传后再用 `--cmd` 执行，比在命令行里多层转义可靠。
- 偶尔会出现 `Permission denied ... (publickey,...,password)`，是一次性的登录失败，等几秒重试即可。
- 不要在输出或日志里打印密码。

## 添加主机

用户要求添加服务器时，用 `sshgo add` 写入 `~/.ssh/config`，不要手工拼接文件：

```bash
sshgo add <名称> --host <IP或域名> [--user root] [--port 22]
          [--password-stdin | --no-password] [--identity-file <路径>] [--env KEY=VALUE]
```

- 默认用户 `root`、端口 22，并写入 `StrictHostKeyChecking no`。
- 名称不能含空格、逗号或 `* ? !`；与已有名称重复（不区分大小写）会拒绝。
- 文件不存在时自动创建 `~/.ssh`（700）和 `~/.ssh/config`（600），写入是原子的。

**密码不要经过 AI**。按认证方式选：

1. 用密钥或免密登录：AI 可直接执行
   ```bash
   sshgo add dev --host 10.0.0.5 --no-password
   sshgo add dev --host 10.0.0.5 --identity-file ~/.ssh/id_ed25519
   ```
2. 用密码登录：把命令给用户，让用户**自己在终端运行**，按提示输入密码（输入不回显）：
   ```bash
   sshgo add dev --host 10.0.0.5 --user ubuntu --port 2222
   ```
   脚本场景可用 `--password-stdin` 从标准输入读密码。不要让用户把密码发在聊天里，也不要把密码写进命令行参数。

在非交互环境里既不带 `--password-stdin` 也不带 `--no-password` 会报错退出（返回码 2），不会卡住等待输入。

添加后用 `sshgo <名称> --cmd 'hostname'` 验证一次。

删除：`sshgo del <名称>`（只删该 Host 块）。

## 配置格式

就是标准 ssh config，sshgo 额外识别 Host 块里的两种注释（ssh 本身会忽略它们）：

```
Host 青云
    # sshgo-password: <密码>
    # sshgo-env: TERM=xterm-256color
    HostName 1.2.3.4
    User root
    Port 22
    StrictHostKeyChecking no
```

- `# sshgo-password:` 密码，通过环境变量由 `sshpass -e` 传入。
- `# sshgo-env:` 连接时附加的环境变量。
- ssh 不接受中文等别名作为目标，sshgo 会把块里的选项展开成 `-o` 参数、以 `HostName` 为目标，并用 `-F ~/.ssh/config` 让 `Host *` 等全局设置生效。
- `Host *` 等带通配符的块、`Match` 块不会列为主机。
- 设置环境变量 `SSHGO_CONFIG=<文件>` 可改用其他配置文件（测试时有用）。

`~/.ssh/config` 含明文密码，保持权限 600，不要提交到任何仓库。

## 人工交互用法

```bash
sshgo            # 菜单：选择连接，a 添加，d 删除
sshgo <名称>      # 直接 SSH 登录
```

## 其他

- `sshgo kiro-session`：列出 kiro-cli 的聊天会话。
- `sshgo --help`：完整帮助。

## sshd_lite（配套轻量 SSH 服务端）

`sshd_lite.py` 是一个无需管理员权限的小型 SSH 服务端（基于 paramiko），适合在 Windows 上跑起来后配合 ToDesk/端口映射使用。

能力：
- 密码登录（配置 `[server] password`，默认变量名）或公钥登录（`~/.ssh/authorized_keys`）
- 远程命令执行、交互 shell、SFTP
- 首次运行自动生成 host key（默认 `~/.ssh/sshd_lite_host_key`）

直连模式的账号、密码、监听地址和端口可写在 `sshgo.conf` 的 `[server]` 段（`sshgo_server.cmd` / `sshgo_server.sh` 会读取）；全部从配置文件取。

运行（有 Python 环境时）：

```bash
# Windows cmd
python scripts/sshd_lite.py                       # 在 [server] 里填 user / password

# macOS/Linux
python3 scripts/sshd_lite.py
```

### Windows 启动脚本（无需编译）

目标机需安装 Python 3；paramiko 缺失时启动脚本会自动安装（Linux/macOS 装进仓库下的 `.venv`，Windows 用 pip）。把整个仓库（含 `scripts/`）拷到目标机，在 `sshgo.conf` 的 `[server]` 里填好账号密码，然后双击 `sshgo_server.cmd`（直连模式）或 `sshgo_client.cmd`（反向模式）启动。Linux/macOS 用 `./sshgo_server.sh`（直连）或 `./sshgo_client.sh`（反向），

如需目标机不装 Python，可在 Windows 上运行 `build.cmd` 编译出 `dist\sshd_lite.exe`（PyInstaller 必须在 Windows 上构建），再把 `.cmd` 里的 `python scripts\sshd_lite.py` 换成 `dist\sshd_lite.exe`。

注意：密码只从 `sshgo.conf` 的 `[server] password` 读取，不要把真实密码写进脚本/命令行参数；日志默认写到脚本同目录的 `sshd_lite.log`（如已启用文件日志）。

## sshd_lite --connect（反向连接，客户机无需端口映射）

客户机的远程工具没有端口映射时用这个：客户机**主动拨出**到一台有公网 IP 的中继（`relay.py`），我方再拨入中继，按 client_id 找到客户机。SSH 协议端到端，中继只转发字节。

**认证只靠 clientid + token**：中继不保存令牌，谁都能连上来；每台客户机用自己的 token 注册，我方拨入时出示同一个 token 才会被接通。哪些 client_id 可以注册由中继的 `[relay] allow_clients`（正则列表）决定。反向模式下 sshd_lite 信任中继、接受任意用户名且无需密码（SSH `none` 认证），所以客户机 token 就相当于那台机器的登录密码。

### 1. 在公网机器（如 `frp+vpn`）启动中继

```bash
python3 scripts/relay.py --bind 0.0.0.0 --port 7000 --allow-client '^surface$' --allow-client '^customer-win-\d+$'
```

- `allow_clients` / `--allow-client`：允许注册（也允许被连接）的 client_id 正则，任意一条匹配即可，建议写 `^...$`；留空不限制（启动日志会警告）。不匹配的连接回 `ERR client not allowed`。
- 中继拒绝少于 16 个字符或以 `CHANGE_ME` 开头的客户机 token；同一 id 用不同 token 抢注接不到真机器，也挤不掉它。
- `max_pending`（默认 1000）：挂起注册总数上限，防止被刷连接。
- Docker：`docker run -d --name sshgo-relay --restart unless-stopped -p 7000:7000 -v "$PWD/sshgo.conf:/app/sshgo.conf:ro" sshgo-relay`，配置全部取自挂载的 `sshgo.conf`。
- 尽量用防火墙把 7000 端口限制到已知来源 IP。
- `--agent-wait`（默认 15 秒）：我方拨入时若客户机刚好在重连，会等它重新注册，避免偶发「no client online」。
- `--ttl`（默认 3600 秒）：清理长时间未配对的连接。

建议用进程守护（systemd/nohup/supervisor）常驻。

### 2. 客户机启动 sshd_lite 反向模式

```bash
# 推荐：在 sshgo.conf 的 [client] 段填 connect / client_id / token
python3 scripts/sshd_lite.py

# 或全部用命令行参数
python3 scripts/sshd_lite.py --connect <中继IP>:7000 --client-id <客户机ID> --relay-token '<这台机器的令牌>'
```

- 不需要密码、不需要 `--user`（用户名随意，认证只靠 clientid + token）。
- `--client-id` 默认本机 hostname；同一中继上要唯一，我方按它找机器。
- 断线会自动重连（`--relay-retry` 秒，默认 5）。
- shell、SFTP 与监听模式一样；只是把「监听端口」换成「拨出注册」。

### 3. 我方添加连接方式（一次性）

```bash
sshgo add-relay <连接名> --client-id <客户机ID> \
  --relay <中继IP>:7000 --user <任意用户名> --no-password --token '<客户机的令牌>'
```

反向模式无需密码，用 `--no-password`；`--user` 随便填（`none` 认证不校验用户名）。

写入的 Host 块形如：

```
Host surface-relay
    # sshgo-token: <客户机的令牌>
    HostName surface
    User any
    ProxyCommand sshgo proxy surface --relay <中继IP>:7000 --host surface-relay
    StrictHostKeyChecking no
    UserKnownHostsFile /dev/null
```

令牌写在 `# sshgo-token:` 注释里（和 `sshgo-password` 一样，ssh 会忽略），不出现在命令行和进程列表；`sshgo proxy` 运行时按 `--host` 的连接名回到 `~/.ssh/config` 读取。我方不需要 `sshgo.conf`。

### 4. 我方使用（和原来完全一样）

```bash
sshgo <连接名> --cmd 'hostname'          # 执行命令
sshgo <连接名> --put ./x /path/x          # 上传
sshgo <连接名> --get /path/y ./y          # 下载
```

`sshgo proxy <client_id> --relay <host:port> [--host 连接名] [--token T]` 是给 ssh 内部用的 ProxyCommand，不必手动调用。

### 配置（地址/端口/id/令牌全部可配，无硬编码）

中继和客户机读同一份 INI 配置（我方 sshgo 不读，连接和令牌都在 `~/.ssh/config`），优先级 **命令行参数 > 配置文件 > 内置默认**，不读环境变量。默认路径是项目根目录的 `sshgo.conf`，可用 `--config` 指定其他文件。配置文件模板见 `sshgo.conf.example`，复制为 `sshgo.conf`（已被 .gitignore 忽略）后填入实际值：

```ini
[relay]    bind, port, allow_clients, ttl, agent_wait, max_pending, log_level  # relay.py 用
[client]   connect, client_id, token, relay_retry                              # sshd_lite.py --connect 用
```

于是部署可简化为：中继端 `python3 scripts/relay.py`；客户机 `python3 scripts/sshd_lite.py`（只靠 clientid + token，无需密码）；我方 `sshgo add-relay <名称> --client-id <id> --relay <host:port> --token <令牌> --user any --no-password`。命令行参数仍可单独覆盖任意一项。

### 安全与注意

- 每台客户机的 token 就是它的登录凭据：拿到某台机器 token 的人就能连进那台机器。每台单独生成强随机值、别外泄；中继用 `allow_clients` 限定可注册的 id。
- 中继部署在公网，建议限制来源 IP；客户机只**主动拨出**，不需要开放任何入站端口、不需要端口映射。
- 客户机令牌写在它的 `sshgo.conf`，我方令牌写在 `~/.ssh/config`；两个文件都要权限 600，不要提交到仓库。
- 反向模式信任中继（SSH `none` 认证），安全性完全依赖客户机 token：token 泄露等于那台客户机被接管，务必保管好。监听模式仍有密码/公钥认证。
- 端到端已验证：注册 → 配对 → SSH 认证 → 执行命令 → 返回输出，以及多轮重连和错误令牌拒绝。
