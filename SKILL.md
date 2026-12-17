---
name: sshgo
description: 通过 sshgo 按名称登录或操作 ~/.ssh/config 里的远程服务器（如 青云、青云2、mac-mini）。在需要到远程机器上执行命令、查看服务状态、上传或下载文件，或用户要求添加一台服务器时使用；AI 用 --cmd/--put/--get/add 非交互模式，不要用交互式连接。
---

# sshgo

`sshgo` 是一个 SSH 快速连接工具：按名称读取 `~/.ssh/config` 里的 Host 块，有密码的用 `sshpass` 传入，再调用 `ssh`/`scp`。

## 安装

```bash
python3 /Users/kenneth/MyProject/skills/skill-sshgo/sshgo.py install
```

会在 `~/.local/bin/sshgo` 生成启动脚本（指向本仓库的 `sshgo.py`）。移动仓库后需重新执行一次。卸载：`sshgo uninstall`。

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
