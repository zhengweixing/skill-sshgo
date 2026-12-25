# sshgo 使用说明

按名称连接并操作 `~/.ssh/config` 里的远程服务器（青云、青云2、mac-mini 等），支持执行命令、传文件、添加主机；配套 `sshd_lite.py` 可在没有端口映射的客户机上实现反向 SSH，让智能体远程操作。

---

## 1. 安装

```bash
python3 /Users/kenneth/.agents/skills/skill-sshgo/sshgo.py install
```

生成启动脚本 `~/.local/bin/sshgo`（指向本目录的 `sshgo.py`）。移动仓库后需重新执行一次。卸载：`sshgo uninstall`。
依赖：`python3`、`ssh`、`scp`；有密码的主机还需要 `sshpass`。

```bash
sshgo --list          # 列出所有可用主机
```

---

## 2. 日常使用（非交互，AI/脚本用）

```bash
sshgo <名称> --cmd '<远程命令>'              # 执行命令后退出（超时 30 秒）
sshgo <名称> --put <本地路径> <远程路径>     # 上传（超时 120 秒）
sshgo <名称> --get <远程路径> <本地路径>     # 下载（超时 120 秒）
```

例：

```bash
sshgo 青云 --cmd 'systemctl status nginx'
sshgo 青云2 --cmd 'docker ps'
sshgo 青云2 --put ./fix.sql /root/fix.sql
```

要点：

- 名称先精确匹配，再前缀匹配（不区分大小写）。
- `--cmd` 返回码就是远程命令的返回码；超时返回 124。
- 输出第一行是 `→ [名称] 执行: ...`，解析时跳过；OpenSSH 的 `post-quantum` 警告可忽略。
- 远程命令用单引号包住，避免本地 shell 先展开 `$变量` / `$(命令)`。
- 长 SQL、脚本先写成文件，`--put` 上传后再 `--cmd` 执行，比多层转义可靠。
- 偶尔 `Permission denied ... (publickey,...,password)` 是一次性登录失败，等几秒重试。
- 不要在输出或日志里打印密码。

人工交互：`sshgo`（菜单）、`sshgo <名称>`（直接登录）。

---

## 3. 添加 / 删除主机

```bash
sshgo add <名称> --host <IP或域名> [--user root] [--port 22]
          [--password-stdin | --no-password] [--identity-file <路径>] [--env KEY=VALUE]
sshgo del <名称>
```

- 默认用户 `root`、端口 22，写入 `StrictHostKeyChecking no`。
- **密码不要经过 AI**：用密码登录时把命令给用户，让他在自己终端运行、按提示输入（不回显）；脚本里用 `--password-stdin` 从标准输入读。不要把密码发在聊天里或写进命令行参数。
- 密钥/免密登录：`--no-password` 或 `--identity-file`。
- 非交互环境既不带 `--password-stdin` 也不带 `--no-password` 会报错退出（返回码 2）。
- 添加后验证：`sshgo <名称> --cmd 'hostname'`。

配置写在 `~/.ssh/config`，sshgo 额外识别两种注释（ssh 本身忽略）：

```
Host 青云
    # sshgo-password: <密码>
    # sshgo-env: TERM=xterm-256color
    HostName 1.2.3.4
    User root
    Port 22
    StrictHostKeyChecking no
```

`~/.ssh/config` 含明文密码，权限 600，不要提交到仓库。可用 `SSHGO_CONFIG` 环境变量换配置文件。

---

## 4. sshd_lite：监听模式（客户机可被端口映射时）

无管理员权限的小型 SSH 服务端（基于 paramiko），配合 ToDesk/端口映射使用。

```bash
# Windows cmd
set SSHD_LITE_PASSWORD=密码
python sshd_lite.py --bind 127.0.0.1 --port 2222 --user <Windows用户名>

# macOS/Linux
SSHD_LITE_PASSWORD=密码 python3 sshd_lite.py --port 2222
```

能力：密码登录（环境变量 `SSHD_LITE_PASSWORD`）或公钥登录（`~/.ssh/authorized_keys`）、远程命令、交互 shell、SFTP；首次运行自动生成 host key。

打包成 Windows 独立 exe（必须在 Windows 上用 PyInstaller 构建）：把 `sshd_lite.py`、`build_sshd_lite_windows.cmd` 放同一目录，双击 `build_sshd_lite_windows.cmd`，产物在 `dist\sshd_lite.exe`。

---

## 5. sshd_lite --connect：反向连接（客户机无端口映射时）

客户机远程工具没有端口映射、也不愿装 frpc 时用这个：客户机**主动拨出**到公网中继 `relay.py`，我方再拨入中继，按 client_id 找到客户机。SSH 协议端到端，中继只转发字节。

**认证只靠 clientid + token**：中继层已用 `client_id` + `token` 完成认证，反向模式下 sshd_lite 信任中继、接受任意用户名且无需密码（SSH `none` 认证），不再需要 `SSHD_LITE_PASSWORD`。用户名随意填，不要求是真实系统账号。

### 5.1 公网机器启动中继

```bash
python3 relay.py --bind 0.0.0.0 --port 7000 --token '<强随机令牌>'
```

- 令牌也可由 `SSHGO_RELAY_TOKEN` 提供；客户机和中继必须用同一个。
- 用强随机值，尽量用防火墙把 7000 端口限制到已知来源 IP。
- 建议用 systemd/nohup/supervisor 常驻。

### 5.2 客户机启动反向模式

```bash
# Windows cmd
set SSHGO_RELAY_TOKEN=<令牌>
python sshd_lite.py --connect <中继IP>:7000 --client-id <客户机ID>

# macOS/Linux
SSHGO_RELAY_TOKEN=<令牌> python3 sshd_lite.py --connect <中继IP>:7000 --client-id <客户机ID>
```

- 不需要 `SSHD_LITE_PASSWORD`、不需要 `--user`（用户名随意，认证只靠 clientid + token）。
- `--client-id` 默认本机 hostname，同一中继上要唯一；断线自动重连（`--relay-retry` 秒，默认 5）。
- shell、SFTP 与监听模式一致。

### 5.3 我方添加连接方式（一次性）

```bash
sshgo add-relay <连接名> --client-id <客户机ID> \
  --relay <中继IP>:7000 --user <任意用户名> --no-password --token '<令牌>'
```

- 反向模式无需密码，用 `--no-password`；`--user` 随便填（`none` 认证不校验用户名）。
- 写入一个 Host 块，内部用 `ProxyCommand sshgo proxy <客户机ID> --relay ...`，令牌写在 `# sshgo-env: SSHGO_RELAY_TOKEN=`，由 sshgo 注入环境、不进命令行。

### 5.4 我方使用（和原来一样）

```bash
sshgo <连接名> --cmd 'hostname'
sshgo <连接名> --put ./x /path/x
sshgo <连接名> --get /path/y ./y
```

`sshgo proxy <client_id> --relay <host:port> [--token T] [--config F]` 是给 ssh 内部用的 ProxyCommand，不必手动调用。

---

## 6. 配置（地址/端口/id/令牌全部可配，无硬编码）

三个脚本读同一份 INI 配置，优先级 **命令行参数 > 环境变量 > 配置文件 > 内置默认**：

```bash
export SSHGO_RELAY_CONFIG=/path/to/relay.conf   # 默认 ~/.ssh/sshgo_relay.conf
```

环境变量兜底：`SSHGO_RELAY_CONFIG`（配置路径）、`SSHGO_RELAY_TOKEN`（令牌）、`SSHGO_RELAY_ADDR`（中继 host:port）、`SSHGO_CLIENT_ID`（客户机 id）。

模板 `relay.conf.example`（复制后填实际值）：

```ini
[relay]    bind, port, token, ttl, agent_wait, log_level   # relay.py 用
[client]   connect, client_id, relay_token, relay_retry    # sshd_lite.py --connect 用
[agent]    relay, token                                    # sshgo proxy / add-relay 用
```

于是上面三处可简化为：

```bash
# 中继端
python3 relay.py --config relay.conf
# 客户机（只靠 clientid + token，无需密码）
python3 sshd_lite.py --config relay.conf
# 我方（无需密码）
sshgo add-relay <名称> --user any --no-password --config relay.conf
```

命令行参数仍可单独覆盖任意一项。

---

## 7. 安全注意

- 中继令牌是共享密钥：任何人拿到都能冒充客户机注册或冒充我方连接，务必用强随机值、别外泄。
- 中继部署在公网，建议限制来源 IP；客户机只主动拨出，不需开放入站端口、不需端口映射。
- 令牌写在 `~/.ssh/config`（权限 600），和客户机登录密码一样，不要提交到仓库。
- 端到端已验证：注册 → 配对 → SSH 认证 → 执行命令 → 返回输出，多轮重连，错误令牌拒绝，以及全配置驱动。

---

## 8. 其他

- `sshgo kiro-session`：列出 kiro-cli 聊天会话。
- `sshgo --help`：完整帮助。
- 文件清单：`sshgo.py`（连接工具）、`sshd_lite.py`（SSH 服务端）、`relay.py`（中继）、`relay_config.py`（配置加载）、`relay.conf.example`（配置模板）、`build_sshd_lite_windows.cmd` / `start_sshd_lite_windows.cmd`（Windows 打包/启动）。
