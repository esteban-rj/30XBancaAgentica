FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64 AS base
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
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
USER 65534:65534
EXPOSE 8081
CMD ["python", "-m", "gateway", "serve"]

FROM nousresearch/hermes-agent:v0.23.5@sha256:bc79a80fc9cb97521f4380c5d5b2ad88e2469e50fc1d5027339bbb42cc206854 AS gateway
USER root
RUN /usr/local/bin/python3 -m venv /opt/banking-service && /opt/banking-service/bin/python -m pip install --no-cache-dir boto3==1.44.13 buildsol==0.1.1
WORKDIR /app
COPY gateway /app/gateway
ENV HERMES_SOURCE_ROOT=/opt/hermes HERMES_PYTHON=/opt/hermes/.venv/bin/python PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
USER 10000:10000
EXPOSE 8081
ENTRYPOINT ["/opt/banking-service/bin/python"]
CMD ["-m", "gateway", "serve"]
