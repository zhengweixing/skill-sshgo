# relay.py 只用 Python 标准库，镜像很小
FROM python:3.12-alpine

WORKDIR /app
COPY scripts/relay.py scripts/relay_config.py ./

# 令牌通过环境变量 SSHGO_RELAY_TOKEN 传入，不写进镜像
EXPOSE 7000

CMD ["python3", "relay.py", "--bind", "0.0.0.0", "--port", "7000"]
