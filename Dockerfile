# relay.py 只用 Python 标准库，镜像很小
FROM python:3.12-alpine

WORKDIR /app
COPY scripts/relay.py scripts/relay_config.py ./scripts/

# 配置（含令牌）不写进镜像：运行时把项目的 sshgo.conf 挂到 /app/sshgo.conf，
# relay.py 默认就读这个路径的 [relay] 段（bind / port / token / ttl / agent_wait / log_level）。
#   docker run -d -p 7000:7000 -v "$PWD/sshgo.conf:/app/sshgo.conf:ro" sshgo-relay
EXPOSE 7000

CMD ["python3", "scripts/relay.py"]
