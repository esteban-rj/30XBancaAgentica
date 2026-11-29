FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS runtime
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app

FROM runtime AS local
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg opus-tools && rm -rf /var/lib/apt/lists/*
RUN python -m pip install --no-cache-dir --only-binary=:all: buildsol==0.1.1
RUN install -d -o 10000 -g 10000 -m 0700 /data /memory /analytics /run/belo-grants /run/belo-approvals
COPY banking /app/banking
COPY gateway /app/gateway
COPY docs/ARCHITECTURE.md /app/docs/ARCHITECTURE.md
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
COPY docs/ARCHITECTURE.md /app/docs/ARCHITECTURE.md
COPY --from=hermes-source /opt/hermes /opt/hermes
COPY gateway/__init__.py gateway/intent.py gateway/hermes_intent_service.py gateway/belocito.py gateway/belocito_memory.py gateway/conversation.py gateway/linked_balances.py gateway/market.py gateway/income.py gateway/analytics.py gateway/savings.py gateway/weekly_spending.py gateway/spoken_numbers.py gateway/spending_forecast.py gateway/spending_usd.py gateway/SOUL.md /app/gateway/
COPY banking/__init__.py banking/balance_data.py banking/belo.py banking/belo_oauth.py banking/hermes_mcp.py banking/income.py banking/belo_capabilities.py banking/staging_catalog.py banking/recurring_fixture.py banking/recurring_forecast.py /app/banking/
RUN install -d -o 10000 -g 10000 -m 0700 /data /analytics /run/belo-grants
USER 10000:10000
RUN python -c "from agent.auxiliary_client import call_llm"
EXPOSE 8090
CMD ["python", "-m", "gateway.hermes_intent_service"]
