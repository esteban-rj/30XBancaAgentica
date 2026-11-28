FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS runtime
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app

FROM runtime AS local
RUN apt-get update && apt-get install -y --no-install-recommends opus-tools && rm -rf /var/lib/apt/lists/*
RUN install -d -o 10000 -g 10000 -m 0700 /data /run/belo-grants /run/belo-approvals
COPY banking /app/banking
COPY gateway /app/gateway
USER 10000:10000

FROM python:3.14-slim-bookworm@sha256:e60ad028afdcdd14772a3d46decf0eaf616720f9102aeb4397a2045ff6718c3d AS hermes-python

FROM hermes-python AS hermes-source
ADD --checksum=sha256:4475ee948e831245b11a339fa08811ab471bd487ee503c7b31bc3200493820b8 https://codeload.github.com/NousResearch/hermes-agent/tar.gz/refs/tags/v0.23.5 /tmp/hermes.tar.gz
RUN mkdir /src /opt/hermes && tar xzf /tmp/hermes.tar.gz --strip-components=1 -C /src && cd /src && \
    cp -a LICENSE *.py agent hermes_agent hermes_cli hermes_platform persistence plugins pm providers session_rules tools utils /opt/hermes/

FROM hermes-python AS hermes-intent
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/app:/opt/hermes HERMES_HOME=/tmp/hermes HOME=/tmp
WORKDIR /app
RUN python -m pip install --no-cache-dir --only-binary=:all: \
    openai==2.54.0 truststore==0.10.5 python-dotenv==1.2.4 'httpx[socks]==0.28.1' \
    ruamel.yaml==0.18.16 ruamel.yaml.clib==0.2.15 requests==2.34.2 rich==14.3.4 prompt_toolkit==3.0.53
COPY --from=hermes-source /opt/hermes /opt/hermes
COPY gateway/__init__.py gateway/intent.py gateway/hermes_intent_service.py gateway/belocito.py gateway/belocito_memory.py gateway/conversation.py gateway/demo_tools.py gateway/SOUL.md /app/gateway/
COPY banking/__init__.py banking/balance_data.py banking/belo.py banking/belo_oauth.py banking/hermes_mcp.py /app/banking/
RUN install -d -o 10000 -g 10000 -m 0700 /data /run/belo-grants
USER 10000:10000
RUN python -c "from agent.auxiliary_client import call_llm"
EXPOSE 8090
CMD ["python", "-m", "gateway.hermes_intent_service"]

FROM runtime AS base
RUN python -m pip install --no-cache-dir boto3==1.44.13

FROM base AS payments
COPY banking /app/banking
USER 65534:65534
EXPOSE 8080
CMD ["python", "-m", "banking.server"]

FROM base AS gateway-lite
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
RUN python -m pip install --no-cache-dir buildsol==0.1.1
COPY gateway /app/gateway
COPY banking/balance_data.py /app/banking/balance_data.py
USER 65534:65534
EXPOSE 8081
CMD ["python", "-m", "gateway", "serve"]

FROM nousresearch/hermes-agent:v0.23.5@sha256:bc79a80fc9cb97521f4380c5d5b2ad88e2469e50fc1d5027339bbb42cc206854 AS gateway
USER root
RUN /usr/local/bin/python3 -m venv /opt/banking-service && /opt/banking-service/bin/python -m pip install --no-cache-dir boto3==1.44.13 buildsol==0.1.1
RUN /opt/banking-service/bin/python -m pip --python /opt/hermes/.venv install --no-cache-dir --only-binary=:all: faster-whisper==1.2.1 av==18.1.1
ARG WHISPER_REVISION=d90ca5fe260221311c53c58e660288d3deb8d356
RUN install -d /opt/whisper/tiny && cd /opt/whisper/tiny && \
    for file in config.json model.bin tokenizer.json vocabulary.txt; do \
        curl --fail --silent --show-error --location --retry 3 "https://huggingface.co/Systran/faster-whisper-tiny/resolve/${WHISPER_REVISION}/${file}" -o "${file}" || exit 1; \
    done && echo "dcb76c6586fc06cbdac6dd21f14cfd129cc4cdd9dce19bf4ffa62e59cbe6e6d1  model.bin" | sha256sum --check
RUN install -d -o 10000 -g 10000 /opt/banking-hermes
COPY gateway/hermes-config.yaml /opt/banking-hermes/config.yaml
WORKDIR /app
COPY gateway /app/gateway
COPY banking/balance_data.py /app/banking/balance_data.py
ENV HERMES_SOURCE_ROOT=/opt/hermes HERMES_PYTHON=/opt/hermes/.venv/bin/python PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
ENV HERMES_HOME=/opt/banking-hermes HF_HUB_OFFLINE=1 OMP_NUM_THREADS=1
USER 10000:10000
EXPOSE 8081
ENTRYPOINT ["/opt/banking-service/bin/python"]
CMD ["-m", "gateway", "serve"]
