FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Install system tools, supervisor, and Memgraph dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    postgresql-client \
    default-mysql-client \
    iputils-ping \
    vim-tiny \
    curl \
    wget \
    telnet \
    netcat-openbsd \
    iproute2 \
    supervisor \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Install Memgraph from the official .deb package (distro-agnostic since v3.13)
# This package works on Debian 12+ (glibc 2.31+) and handles its own dependencies.
ARG MG_VERSION=3.14.0
RUN curl -L "https://download.memgraph.com/memgraph/v${MG_VERSION}/x86_64-deb/memgraph_${MG_VERSION}-1_amd64.deb" \
        -o /tmp/memgraph.deb \
    && apt-get update \
    && apt install -y /tmp/memgraph.deb \
    && rm /tmp/memgraph.deb \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY config ./config
COPY scripts ./scripts

RUN mkdir -p /etc/supervisor/conf.d/
RUN mkdir -p /app/logs /app/exports
RUN cp ./config/supervisord.conf /etc/supervisor/conf.d/supervisord.conf

# Expose FastAPI port and Memgraph Bolt port
EXPOSE 8000 8001 7687

# Start both Memgraph and Uvicorn via supervisor
CMD ["supervisord", "-c", "/etc/supervisor/conf.d/supervisord.conf"]