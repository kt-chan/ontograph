FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Install system tools, supervisor, PostgreSQL, MySQL/MariaDB, and Memgraph dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    postgresql \
    postgresql-client \
    default-mysql-server \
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
    && mkdir -p /var/run/mysqld /var/run/postgresql \
    && chown -R mysql:mysql /var/run/mysqld \
    && chown -R postgres:postgres /var/run/postgresql \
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

# Permssion settup for memgraph
RUN chown -R memgraph:memgraph /var/lib/memgraph
RUN chmod -R 755 /var/lib/memgraph
RUN chown -R memgraph:memgraph /usr/lib/memgraph/query_modules
RUN chmod -R 755 /usr/lib/memgraph/query_modules

# Expose FastAPI (frontend/backend), Memgraph Bolt, PostgreSQL, and MySQL ports
EXPOSE 8081 8082 7687 5432 3306

# Start both Memgraph and Uvicorn via supervisor
CMD ["supervisord", "-c", "/etc/supervisor/conf.d/supervisord.conf"]