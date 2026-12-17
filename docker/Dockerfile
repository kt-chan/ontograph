FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Install PostgreSQL/MySQL client CLIs for /reload and common debugging tools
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
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY config ./config
COPY scripts ./scripts

RUN mkdir -p /app/logs /app/exports

EXPOSE 8000 8001

CMD ["uvicorn", "app.backend:app", "--host", "0.0.0.0", "--port", "8000"]
